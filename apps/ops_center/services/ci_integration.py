"""Authoritative CI, artifact digest, and migration-guard evidence ingestion.

Never trusts manual UI POST claims for CI status or migration safety.
Evaluates exact target_sha against either:
  1. A verified CI evidence JSON document (for offline CI / isolated tests / runner intake), or
  2. Live GitHub Actions check-runs API for the exact commit SHA.
Fails closed (``unavailable`` or ``failed``) whenever mandatory jobs are missing, pending,
or unsuccessful, or when SHA / artifact digest / migration report bindings do not match.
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

REQUIRED_CI_JOBS = (
    "Django tests",
    "Secret scan",
    "Migration guard",
    "Backup evidence & Package B tests",
)

USER_AGENT = "Mozilla/5.0 (compatible; Google-Agent; +https://developers.google.com/crawling/docs/crawlers-fetchers/google-agent)"


def canonical_json_sha256(obj: dict[str, Any]) -> str:
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def verify_ci_evidence_payload(
    payload: dict[str, Any],
    *,
    expected_source_sha: str,
    expected_target_sha: str,
    expected_artifact_sha256: str,
    required_jobs: tuple[str, ...] = REQUIRED_CI_JOBS,
) -> dict[str, Any]:
    """Validate an authoritative CI + migration + artifact evidence payload fail-closed."""
    if not isinstance(payload, dict):
        return {
            "ok": False,
            "ci_status": ReleaseCandidate.CI_UNAVAILABLE,
            "summary": "داده شواهد CI قابل خواندن نیست.",
            "jobs_passed": 0,
            "jobs_total": 0,
            "migration_level": ReleaseCandidate.MIGRATION_REVIEW,
            "new_migrations": [],
            "migration_report_sha256": "",
        }

    if payload.get("target_sha") != expected_target_sha:
        return {
            "ok": False,
            "ci_status": ReleaseCandidate.CI_FAILED,
            "summary": "target_sha موجود در شواهد CI با کاندید انتشار منطبق نیست.",
            "jobs_passed": 0,
            "jobs_total": 0,
            "migration_level": ReleaseCandidate.MIGRATION_REVIEW,
            "new_migrations": [],
            "migration_report_sha256": "",
        }

    if payload.get("artifact_sha256") and payload.get("artifact_sha256") != expected_artifact_sha256:
        return {
            "ok": False,
            "ci_status": ReleaseCandidate.CI_FAILED,
            "summary": "اثرانگشت artifact_sha256 در شواهد CI با بسته کاندید منطبق نیست.",
            "jobs_passed": 0,
            "jobs_total": 0,
            "migration_level": ReleaseCandidate.MIGRATION_REVIEW,
            "new_migrations": [],
            "migration_report_sha256": "",
        }

    jobs = payload.get("jobs")
    if not isinstance(jobs, list) or not jobs:
        return {
            "ok": False,
            "ci_status": ReleaseCandidate.CI_UNAVAILABLE,
            "summary": "فهرست جاب‌های CI در شواهد یافت نشد.",
            "jobs_passed": 0,
            "jobs_total": 0,
            "migration_level": ReleaseCandidate.MIGRATION_REVIEW,
            "new_migrations": [],
            "migration_report_sha256": "",
        }

    by_name = {str(j.get("name", "")): j for j in jobs if isinstance(j, dict)}
    passed = sum(1 for j in jobs if isinstance(j, dict) and j.get("conclusion") == "success")
    failed = sum(
        1
        for j in jobs
        if isinstance(j, dict)
        and j.get("conclusion") in ("failure", "cancelled", "timed_out", "action_required")
    )
    pending = sum(
        1
        for j in jobs
        if isinstance(j, dict) and j.get("status") in ("queued", "in_progress")
    )
    total = len(jobs)

    missing_required = [name for name in required_jobs if name not in by_name]
    unsuccessful_required = [
        name
        for name in required_jobs
        if name in by_name and by_name[name].get("conclusion") != "success"
    ]

    # Verify migration report if provided; fail closed to REVIEW if absent or mismatched
    mig_report = payload.get("migration_report")
    mig_level = ReleaseCandidate.MIGRATION_REVIEW
    new_migs: list[str] = []
    mig_digest = ""
    if isinstance(mig_report, dict):
        if (
            mig_report.get("from_sha") == expected_source_sha
            and mig_report.get("to_sha") == expected_target_sha
            and mig_report.get("level") in dict(ReleaseCandidate.MIGRATION_LEVEL_CHOICES)
        ):
            mig_level = str(mig_report["level"])
            new_migs = list(mig_report.get("new_migrations") or [])
            mig_digest = canonical_json_sha256(mig_report)

    if failed > 0 or unsuccessful_required:
        return {
            "ok": False,
            "ci_status": ReleaseCandidate.CI_FAILED,
            "summary": f"جاب‌های ناموفق یا ناقص CI ({passed}/{total}): {', '.join(unsuccessful_required) or 'شکست در اجرا'}",
            "jobs_passed": passed,
            "jobs_total": total,
            "migration_level": mig_level,
            "new_migrations": new_migs,
            "migration_report_sha256": mig_digest,
            "run_id": str(payload.get("run_id") or ""),
            "run_url": str(payload.get("run_url") or ""),
        }

    if pending > 0 or missing_required:
        return {
            "ok": False,
            "ci_status": ReleaseCandidate.CI_PENDING if pending > 0 else ReleaseCandidate.CI_UNAVAILABLE,
            "summary": (
                f"جاب‌های الزامی CI هنوز تکمیل یا گزارش نشده‌اند: {', '.join(missing_required)}"
                if missing_required
                else f"اجرای CI در جریان است ({passed}/{total})."
            ),
            "jobs_passed": passed,
            "jobs_total": total,
            "migration_level": mig_level,
            "new_migrations": new_migs,
            "migration_report_sha256": mig_digest,
            "run_id": str(payload.get("run_id") or ""),
            "run_url": str(payload.get("run_url") or ""),
        }

    return {
        "ok": True,
        "ci_status": ReleaseCandidate.CI_VERIFIED,
        "summary": f"همه {passed}/{total} جاب الزامی CI برای SHA {expected_target_sha[:12]} تأیید شدند.",
        "jobs_passed": passed,
        "jobs_total": total,
        "migration_level": mig_level,
        "new_migrations": new_migs,
        "migration_report_sha256": mig_digest,
        "run_id": str(payload.get("run_id") or ""),
        "run_url": str(payload.get("run_url") or ""),
    }


def fetch_github_check_runs(repo_slug: str, target_sha: str, timeout: int = 12) -> dict[str, Any] | None:
    """Fetch authoritative GitHub check-runs for an exact commit SHA."""
    if not repo_slug or not SHA40_RE.fullmatch(target_sha or ""):
        return None
    url = f"https://api.github.com/repos/{repo_slug}/commits/{target_sha}/check-runs?per_page=100"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": USER_AGENT,
    }
    token = os.environ.get("RASTISI_GITHUB_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return None
    runs = data.get("check_runs") if isinstance(data, dict) else None
    if not isinstance(runs, list):
        return None
    return {
        "target_sha": target_sha,
        "run_id": str(runs[0].get("id", "")) if runs else "",
        "run_url": str(runs[0].get("html_url", "")) if runs else "",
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


def sync_candidate_ci(
    candidate: ReleaseCandidate,
    *,
    evidence_file: Path | None = None,
    required_jobs: tuple[str, ...] = REQUIRED_CI_JOBS,
) -> dict[str, Any]:
    """Synchronize authoritative CI and migration evidence onto a ReleaseCandidate."""
    source_name = ""
    payload: dict[str, Any] | None = None

    ev_path = evidence_file
    if ev_path is None:
        cfg_dir = getattr(settings, "RASTISI_CI_EVIDENCE_DIR", None) or os.environ.get("RASTISI_CI_EVIDENCE_DIR")
        if cfg_dir:
            cand_file = Path(cfg_dir) / f"{candidate.target_sha}.json"
            if cand_file.is_file():
                ev_path = cand_file

    if ev_path is not None and ev_path.is_file():
        try:
            payload = json.loads(ev_path.read_text(encoding="utf-8"))
            source_name = "ci_evidence_file"
        except (OSError, ValueError):
            payload = None
    else:
        cfg = OpsAutomationConfig.get_solo()
        payload = fetch_github_check_runs(cfg.ci_repo_slug, candidate.target_sha)
        if payload is not None:
            source_name = "github_api"

    if payload is None:
        candidate.ci_status = ReleaseCandidate.CI_UNAVAILABLE
        candidate.ci_source = source_name or "unavailable"
        candidate.ci_summary = "شواهد معتبر CI برای این SHA در دسترس نیست (fail-closed)."
        candidate.save(update_fields=["ci_status", "ci_source", "ci_summary", "updated_at"])
        return {
            "ok": False,
            "ci_status": ReleaseCandidate.CI_UNAVAILABLE,
            "summary": candidate.ci_summary,
            "source": candidate.ci_source,
        }

    result = verify_ci_evidence_payload(
        payload,
        expected_source_sha=candidate.source_sha,
        expected_target_sha=candidate.target_sha,
        expected_artifact_sha256=candidate.artifact_sha256,
        required_jobs=required_jobs,
    )
    candidate.ci_status = result["ci_status"]
    candidate.ci_jobs_passed = result["jobs_passed"]
    candidate.ci_jobs_total = result["jobs_total"]
    candidate.ci_summary = result["summary"]
    candidate.ci_run_id = result.get("run_id", "") or candidate.ci_run_id
    candidate.ci_run_url = result.get("run_url", "") or candidate.ci_run_url
    candidate.ci_source = source_name
    candidate.ci_verified_at = timezone.now() if result["ok"] else None
    if result.get("migration_report_sha256"):
        candidate.migration_level = result["migration_level"]
        candidate.new_migrations_json = result["new_migrations"]
        candidate.migration_report_sha256 = result["migration_report_sha256"]
    candidate.save()
    result["source"] = source_name
    return result
