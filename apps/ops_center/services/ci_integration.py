"""Authoritative CI, artifact digest, and migration-guard evidence ingestion.

Never trusts manual UI POST claims for CI status or migration safety.
Enforces the EXACT 10 mandatory job names from ``.github/workflows/ci.yml`` (including
``CI Policy Gate``), single-run/single-attempt consistency, exact repository + workflow +
commit + artifact SHA-256 binding, and an actual verified migration-guard report.
Fails closed whenever artifact digest, migration report, or any mandatory job is missing,
pending, from a mixed run, or unsuccessful.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from django.conf import settings
from django.utils import timezone

from apps.ops_center.models import OpsAutomationConfig, ReleaseCandidate

SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

# Exact 10 mandatory job display names from .github/workflows/ci.yml (verified in CI #268)
REQUIRED_CI_JOBS = (
    "Classify changes and check documentation",
    "Complete source and test reference files",
    "One production dependency lock for every job",
    "Static checks, tooling tests, secret scan, dependency audit",
    "Tests (fast tier, SQLite)",
    "Tests (tenant and storefront tier, SQLite)",
    "Tests (security + finance tiers, PostgreSQL 16 and Redis)",
    "Migrations (classification, upgrade path from production, N-1 code on N schema)",
    "Release system rehearsal (real app, Gunicorn, PostgreSQL, Redis, restic)",
    "CI Policy Gate",
)

EXPECTED_WORKFLOW_NAME = "CI"
USER_AGENT = "Mozilla/5.0 (compatible; Google-Agent; +https://developers.google.com/crawling/docs/crawlers-fetchers/google-agent)"


def canonical_json_sha256(obj: dict[str, Any]) -> str:
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _fail_result(
    ci_status: str,
    summary: str,
    *,
    jobs_passed: int = 0,
    jobs_total: int = 0,
    migration_level: str = ReleaseCandidate.MIGRATION_REVIEW,
    new_migrations: list[str] | None = None,
    migration_report_sha256: str = "",
    run_id: str = "",
    run_url: str = "",
) -> dict[str, Any]:
    return {
        "ok": False,
        "ci_status": ci_status,
        "summary": summary,
        "jobs_passed": jobs_passed,
        "jobs_total": jobs_total,
        "migration_level": migration_level,
        "new_migrations": new_migrations or [],
        "migration_report_sha256": migration_report_sha256,
        "run_id": run_id,
        "run_url": run_url,
    }


def verify_ci_evidence_payload(
    payload: dict[str, Any],
    *,
    expected_source_sha: str,
    expected_target_sha: str,
    expected_artifact_sha256: str,
    expected_repo_slug: str = "",
    required_jobs: tuple[str, ...] = REQUIRED_CI_JOBS,
) -> dict[str, Any]:
    """Validate an authoritative CI + migration + artifact evidence payload fail-closed."""
    if not isinstance(payload, dict):
        return _fail_result(ReleaseCandidate.CI_UNAVAILABLE, "داده شواهد CI قابل خواندن نیست.")

    # 1. Exact repository, workflow, run_id, run_attempt, target_sha, and REQUIRED artifact_sha256
    repo = str(payload.get("repository") or "").strip()
    if expected_repo_slug and repo != expected_repo_slug:
        return _fail_result(
            ReleaseCandidate.CI_FAILED,
            f"نام مخزن در شواهد CI ({repo or 'ناموجود'}) با مخزن تنظیم‌شده ({expected_repo_slug}) منطبق نیست.",
        )

    workflow = str(payload.get("workflow") or "").strip()
    if workflow != EXPECTED_WORKFLOW_NAME:
        return _fail_result(
            ReleaseCandidate.CI_FAILED,
            f"گردش‌کار CI در شواهد ({workflow or 'ناموجود'}) با {EXPECTED_WORKFLOW_NAME} منطبق نیست.",
        )

    run_id = str(payload.get("run_id") or "").strip()
    run_attempt = payload.get("run_attempt")
    run_url = str(payload.get("run_url") or "").strip()
    if not run_id or not isinstance(run_attempt, int) or run_attempt < 1:
        return _fail_result(
            ReleaseCandidate.CI_FAILED,
            "شناسه اجرای واحد CI (run_id و run_attempt معتبر) در شواهد وجود ندارد.",
        )

    if payload.get("target_sha") != expected_target_sha:
        return _fail_result(
            ReleaseCandidate.CI_FAILED,
            "target_sha موجود در شواهد CI با کاندید انتشار منطبق نیست.",
            run_id=run_id,
            run_url=run_url,
        )

    # STRICT: artifact_sha256 is MANDATORY and must match exact expected digest (never allow absent!)
    art_sha = str(payload.get("artifact_sha256") or "").strip().lower()
    if not SHA256_RE.fullmatch(art_sha) or art_sha != (expected_artifact_sha256 or "").strip().lower():
        return _fail_result(
            ReleaseCandidate.CI_FAILED,
            "اثرانگشت artifact_sha256 در شواهد CI موجود نیست یا با بسته کاندید منطبق نیست.",
            run_id=run_id,
            run_url=run_url,
        )

    # 2. Verify jobs list belongs strictly to this single run_id + run_attempt (never mix runs!)
    jobs = payload.get("jobs")
    if not isinstance(jobs, list) or not jobs:
        return _fail_result(
            ReleaseCandidate.CI_UNAVAILABLE,
            "فهرست جاب‌های CI در شواهد یافت نشد.",
            run_id=run_id,
            run_url=run_url,
        )

    for j in jobs:
        if not isinstance(j, dict):
            return _fail_result(ReleaseCandidate.CI_FAILED, "ساختار جاب‌های CI نامعتبر است.", run_id=run_id, run_url=run_url)
        j_run_id = str(j.get("run_id") or run_id).strip()
        j_attempt = j.get("run_attempt", run_attempt)
        if j_run_id != run_id or j_attempt != run_attempt:
            return _fail_result(
                ReleaseCandidate.CI_FAILED,
                "ترکیب جاب‌ها از چند اجرای متفاوت CI شناسایی شد؛ شواهد رد شد.",
                run_id=run_id,
                run_url=run_url,
            )

    by_name = {str(j.get("name", "")): j for j in jobs}
    passed = sum(
        1
        for j in jobs
        if j.get("status") == "completed" and j.get("conclusion") == "success"
    )
    failed = sum(
        1
        for j in jobs
        if j.get("conclusion") in ("failure", "cancelled", "timed_out", "action_required")
    )
    pending = sum(
        1
        for j in jobs
        if j.get("status") in ("queued", "in_progress")
    )
    total = len(jobs)

    missing_required = [name for name in required_jobs if name not in by_name]
    unsuccessful_required = [
        name
        for name in required_jobs
        if name in by_name
        and (by_name[name].get("status") != "completed" or by_name[name].get("conclusion") != "success")
    ]

    # 3. Verify ACTUAL migration_report (mandatory; fail closed to REVIEW if missing/mismatched)
    mig_report = payload.get("migration_report")
    if not isinstance(mig_report, dict):
        return _fail_result(
            ReleaseCandidate.CI_FAILED,
            "گزارش معتبر Migration Guard در شواهد CI وجود ندارد (fail-closed).",
            jobs_passed=passed,
            jobs_total=total,
            run_id=run_id,
            run_url=run_url,
        )

    mig_level = str(mig_report.get("level") or "")
    if (
        mig_report.get("from_sha") != expected_source_sha
        or mig_report.get("to_sha") != expected_target_sha
        or mig_level not in dict(ReleaseCandidate.MIGRATION_LEVEL_CHOICES)
        or not isinstance(mig_report.get("rollback_safe"), bool)
    ):
        return _fail_result(
            ReleaseCandidate.CI_FAILED,
            "گزارش Migration Guard با source_sha/target_sha کاندید منطبق یا معتبر نیست.",
            jobs_passed=passed,
            jobs_total=total,
            run_id=run_id,
            run_url=run_url,
        )

    new_migs = list(mig_report.get("new_migrations") or [])
    mig_digest = canonical_json_sha256(mig_report)

    if failed > 0 or unsuccessful_required:
        return _fail_result(
            ReleaseCandidate.CI_FAILED,
            f"جاب‌های ناموفق یا ناقص CI ({passed}/{total}): {', '.join(unsuccessful_required) or 'شکست در اجرا'}",
            jobs_passed=passed,
            jobs_total=total,
            migration_level=mig_level,
            new_migrations=new_migs,
            migration_report_sha256=mig_digest,
            run_id=run_id,
            run_url=run_url,
        )

    if pending > 0:
        return _fail_result(
            ReleaseCandidate.CI_RUNNING,
            f"اجرای CI هنوز در حال تکمیل است ({passed}/{total} جاب تکمیل‌شده).",
            jobs_passed=passed,
            jobs_total=total,
            migration_level=mig_level,
            new_migrations=new_migs,
            migration_report_sha256=mig_digest,
            run_id=run_id,
            run_url=run_url,
        )

    if missing_required:
        return _fail_result(
            ReleaseCandidate.CI_FAILED,
            f"جاب‌های الزامی CI (از جمله CI Policy Gate) یافت نشدند: {', '.join(missing_required)}",
            jobs_passed=passed,
            jobs_total=total,
            migration_level=mig_level,
            new_migrations=new_migs,
            migration_report_sha256=mig_digest,
            run_id=run_id,
            run_url=run_url,
        )

    return {
        "ok": True,
        "ci_status": ReleaseCandidate.CI_VERIFIED,
        "summary": f"همه {passed}/{total} جاب الزامی CI (اجرای #{run_id} تلاش {run_attempt}) همراه با اثرانگشت بسته و گزارش مهاجرت تأیید شدند.",
        "jobs_passed": passed,
        "jobs_total": total,
        "migration_level": mig_level,
        "new_migrations": new_migs,
        "migration_report_sha256": mig_digest,
        "run_id": run_id,
        "run_url": run_url,
    }


def _load_evidence_file(target_sha: str) -> dict[str, Any] | None:
    ev_dir_raw = getattr(settings, "RASTISI_CI_EVIDENCE_DIR", None) or os.environ.get("RASTISI_CI_EVIDENCE_DIR", "")
    if not ev_dir_raw:
        return None
    ev_path = Path(ev_dir_raw) / f"{target_sha}.json"
    if not ev_path.is_file():
        return None
    try:
        data = json.loads(ev_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _fetch_github_workflow_runs(repo_slug: str, target_sha: str) -> dict[str, Any] | None:
    """Query GitHub Actions API for check-runs on exact commit SHA.

    NOTE: GitHub check-runs alone do NOT carry a trusted ``artifact_sha256`` or
    ``migration_report``; callers must fail closed for release authorization unless
    complete artifact + migration evidence is also present.
    """
    if not repo_slug or not SHA40_RE.fullmatch(target_sha or ""):
        return None
    url = f"https://api.github.com/repos/{repo_slug}/commits/{target_sha}/check-runs?per_page=100"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": USER_AGENT,
    }
    token = os.environ.get("RASTISI_GITHUB_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return None
    runs = data.get("check_runs")
    if not isinstance(runs, list):
        return None
    return {
        "repository": repo_slug,
        "workflow": EXPECTED_WORKFLOW_NAME,
        "target_sha": target_sha,
        "run_id": str(runs[0].get("id", "")) if runs else "",
        "run_attempt": 1,
        "run_url": str(runs[0].get("html_url", "")) if runs else "",
        # Intentionally NO artifact_sha256 / migration_report from check-runs API alone -> fails closed!
        "jobs": [
            {
                "name": str(r.get("name", "")),
                "status": str(r.get("status", "")),
                "conclusion": r.get("conclusion"),
            }
            for r in runs
            if isinstance(r, dict)
        ],
    }


def sync_candidate_ci(candidate: ReleaseCandidate, *, evidence_payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Synchronize authoritative CI & migration evidence onto a ``ReleaseCandidate`` (fail closed)."""
    config = OpsAutomationConfig.get_solo()
    source = ""
    payload = evidence_payload

    if payload is not None:
        source = "ci_evidence_file"
    else:
        file_payload = _load_evidence_file(candidate.target_sha)
        if file_payload is not None:
            payload = file_payload
            source = "ci_evidence_file"
        else:
            gh_payload = _fetch_github_workflow_runs(config.ci_repo_slug, candidate.target_sha)
            if gh_payload is not None:
                payload = gh_payload
                source = "github_api"

    if payload is None:
        candidate.ci_status = ReleaseCandidate.CI_UNAVAILABLE
        candidate.ci_source = None
        candidate.ci_summary = "منبع معتبر CI (فایل شواهد CI یا دسترسی به GitHub API) در دسترس نیست."
        candidate.save(update_fields=["ci_status", "ci_source", "ci_summary", "updated_at"])
        return {
            "ok": False,
            "ci_status": ReleaseCandidate.CI_UNAVAILABLE,
            "ci_source": "",
            "summary": candidate.ci_summary,
            "jobs_passed": 0,
            "jobs_total": 0,
            "migration_level": candidate.migration_level,
        }

    result = verify_ci_evidence_payload(
        payload,
        expected_source_sha=candidate.source_sha,
        expected_target_sha=candidate.target_sha,
        expected_artifact_sha256=candidate.artifact_sha256,
        expected_repo_slug=config.ci_repo_slug,
    )
    candidate.ci_status = result["ci_status"]
    candidate.ci_source = source
    candidate.ci_run_id = result["run_id"] or candidate.ci_run_id
    candidate.ci_run_url = result["run_url"] or candidate.ci_run_url
    candidate.ci_jobs_passed = result["jobs_passed"]
    candidate.ci_jobs_total = result["jobs_total"]
    candidate.ci_summary = result["summary"]
    candidate.ci_verified_at = timezone.now() if result["ok"] else None
    candidate.migration_level = result["migration_level"]
    candidate.new_migrations_json = result["new_migrations"]
    candidate.migration_report_sha256 = result["migration_report_sha256"] or None
    candidate.save(
        update_fields=[
            "ci_status",
            "ci_source",
            "ci_run_id",
            "ci_run_url",
            "ci_jobs_passed",
            "ci_jobs_total",
            "ci_summary",
            "ci_verified_at",
            "migration_level",
            "new_migrations_json",
            "migration_report_sha256",
            "updated_at",
        ]
    )
    result["ci_source"] = source
    return result
