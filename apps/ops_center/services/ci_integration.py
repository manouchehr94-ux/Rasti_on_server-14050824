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
import hmac
import io
from datetime import datetime, timedelta, timezone as dt_timezone
import json
import os
import re
import stat
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

from django.conf import settings
from django.utils import timezone

from apps.ops_center.models import OpsAutomationConfig, OpsBugReport, ReleaseBuildRequest, ReleaseCandidate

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
RELEASE_CANDIDATE_WORKFLOW_NAME = "Release candidate"
RELEASE_CANDIDATE_WORKFLOW_FILE = "release-candidate.yml"
RELEASE_CANDIDATE_WORKFLOW_PATH = ".github/workflows/release-candidate.yml"
ACCEPTED_WORKFLOWS = (EXPECTED_WORKFLOW_NAME, RELEASE_CANDIDATE_WORKFLOW_NAME)
# A reusable-workflow job is reported as "<caller job> / <called job>"; the caller job of release.yml and
# release-candidate.yml is named exactly like this.
CI_JOB_PREFIX = "Tests for exactly this commit / "
REHEARSAL_JOB = "Release system rehearsal (real app, Gunicorn, PostgreSQL, Redis, restic)"
# Every required job, including the exact-release rehearsal, must succeed.
GITHUB_API = "https://api.github.com"
REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
MAX_JSON_BYTES = 8 * 1024 * 1024
MAX_CANDIDATE_ZIP_BYTES = 1024 * 1024
MAX_RELEASE_ARTIFACT_BYTES = 450 * 1024 * 1024
USER_AGENT = "Mozilla/5.0 (compatible; Google-Agent; +https://developers.google.com/crawling/docs/crawlers-fetchers/google-agent)"
ALLOWED_ARTIFACT_STORAGE_SUFFIXES = (
    ".githubusercontent.com",
    ".blob.core.windows.net",
    ".github.com",
)
SENSITIVE_DIFF_PREFIXES = (
    ".github/",
    "deploy/",
    "tools/ci/",
    "tools/qa/",
    "apps/billing/",
    "apps/subscriptions/",
    "apps/orders/",
    "apps/sms/",
    "apps/portal/",
    "apps/core/",
    "apps/ops_center/",
    "shop_core/",
)
SENSITIVE_DIFF_NAMES = frozenset({
    "requirements.txt",
    "requirements.lock",
    "pyproject.toml",
    "manage.py",
    "AGENTS.md",
})
SENSITIVE_DIFF_PATH_RE = re.compile(
    r"(^|/)(migrations(/|$)|models(\.py|/)|permissions\.py$|middleware[^/]*\.py$|settings[^/]*\.py$|urls[^/]*\.py$|admin\.py$|signals\.py$)"
    r"|(^|/)[^/]*(auth|csrf|security|payment|refund|billing|subscription|checkout|order|signer|owner|otp|webauthn|tenant|isolation|grant)[^/]*\.(py|js|css|html)$",
    re.I,
)


def parse_github_repo_input(raw_value: str) -> str:
    """Strictly parse a GitHub repository slug or https://github.com/owner/repo URL (SSRF-safe)."""
    val = (raw_value or "").strip()
    if not val:
        raise ValueError("آدرس یا نام مخزن GitHub خالی است.")
    if val.startswith(("http://", "https://")):
        parsed = urllib.parse.urlparse(val)
        if parsed.scheme != "https":
            raise ValueError("فقط پروتکل HTTPS برای آدرس مخزن GitHub مجاز است.")
        if (parsed.hostname or "").lower() != "github.com":
            raise ValueError("فقط میزبان رسمی github.com مجاز است؛ میزبان‌های دیگر برای جلوگیری از SSRF مسدود هستند.")
        if parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.port:
            raise ValueError("آدرس مخزن GitHub نباید شامل نام کاربری، رمز، پورت، query یا fragment باشد.")
        path = parsed.path.strip("/")
        if path.endswith(".git"):
            path = path[:-4]
        slug = path
    else:
        slug = val.strip("/")
        if slug.endswith(".git"):
            slug = slug[:-4]
    if ".." in slug or not REPO_SLUG_RE.fullmatch(slug):
        raise ValueError("فرمت مخزن GitHub نامعتبر است؛ باید به صورت owner/repo یا https://github.com/owner/repo باشد.")
    return slug


def _validate_artifact_storage_url(url: str) -> str:
    parsed = urllib.parse.urlparse(url or "")
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not host or parsed.username or parsed.password:
        raise GitHubAPIError("artifact storage URL is not a safe https host")
    if not any(host == suf.lstrip(".") or host.endswith(suf) for suf in ALLOWED_ARTIFACT_STORAGE_SUFFIXES):
        raise GitHubAPIError(f"artifact storage host is not allowlisted: {host}")
    return url



def canonical_json_sha256(obj: dict[str, Any]) -> str:
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()

def compute_evidence_sha256(payload: dict[str, Any]) -> str:
    clean = {k: v for k, v in payload.items() if k not in ("evidence_sha256", "evidence_hmac_sha256")}
    raw = json.dumps(clean, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def compute_evidence_hmac(payload: dict[str, Any], secret: str) -> str:
    clean = {k: v for k, v in payload.items() if k not in ("evidence_sha256", "evidence_hmac_sha256")}
    raw = json.dumps(clean, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()


def _configured_ci_hmac_secret() -> str:
    return str(
        getattr(settings, "RASTISI_CI_EVIDENCE_HMAC_SECRET", None)
        or os.environ.get("RASTISI_CI_EVIDENCE_HMAC_SECRET", "")
    ).strip()


def _require_hmac_for_evidence_files() -> bool:
    raw = getattr(settings, "RASTISI_CI_EVIDENCE_REQUIRE_HMAC", None)
    if raw is None:
        raw = os.environ.get("RASTISI_CI_EVIDENCE_REQUIRE_HMAC", "")
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


class TrustedRepoAnchorError(ValueError):
    """Raised when RASTISI_TRUSTED_GITHUB_REPO_ID is invalid or missing in production."""


def _is_production_ops_mode() -> bool:
    """True in real Production (RASTISI_PRODUCTION_MODE=True or gate transport) and never in local_preview."""
    from . import engine_adapter as _engine

    try:
        if _engine.get_ops_mode() == "local_preview":
            return False
        return bool(getattr(settings, "RASTISI_PRODUCTION_MODE", False)) or _engine.is_gate_transport()
    except Exception:
        return True


def _trusted_server_repo_id(*, required_in_production: bool = False) -> int | None:
    """Root-owned server-side GitHub repository ID anchor (fail-closed on invalid values and required in Production)."""
    setting_val = getattr(settings, "RASTISI_TRUSTED_GITHUB_REPO_ID", None)
    raw = str(setting_val if setting_val is not None else os.environ.get("RASTISI_TRUSTED_GITHUB_REPO_ID", "")).strip()
    if raw:
        if not raw.isdigit() or int(raw) <= 0:
            raise TrustedRepoAnchorError(
                "مقدار RASTISI_TRUSTED_GITHUB_REPO_ID روی سرور نامعتبر است (باید شناسه عددی مثبت مخزن GitHub باشد)."
            )
        return int(raw)
    if required_in_production and _is_production_ops_mode():
        raise TrustedRepoAnchorError(
            "شناسه مخزن مورداعتماد سرور (RASTISI_TRUSTED_GITHUB_REPO_ID) در محیط Production تنظیم نشده است؛ عملیات مسدود شد."
        )
    return None


def _github_token() -> str:
    return str(getattr(settings, "RASTISI_GITHUB_TOKEN", None) or os.environ.get("RASTISI_GITHUB_TOKEN", "")).strip()


def _read_dispatch_token_from_file(raw_path: str) -> str:
    """Read RASTISI_GITHUB_DISPATCH_TOKEN from a restricted worker-only file (never symlinks)."""
    path_str = (raw_path or "").strip()
    if not path_str:
        return ""
    # Open once and validate the opened inode, not a path checked before open.
    # No FIFO/device reads, symlink following, or group/world-readable credentials.
    if not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "geteuid"):
        return ""
    try:
        fd = os.open(path_str, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as fh:
            info = os.fstat(fh.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or stat.S_IMODE(info.st_mode) not in (0o400, 0o600)
                    or info.st_nlink != 1 or info.st_size > 16384):
                return ""
            content = fh.read(16385).decode("utf-8")
            if len(content) > 16384:
                return ""
    except (OSError, UnicodeError):
        return ""
    lines = [ln.strip() for ln in content.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    for ln in lines:
        if "=" in ln:
            k, v = ln.split("=", 1)
            if k.strip() == "RASTISI_GITHUB_DISPATCH_TOKEN":
                return v.strip().strip('"').strip("'")
    if len(lines) == 1 and "=" not in lines[0]:
        return lines[0].strip().strip('"').strip("'")
    return ""


def _github_dispatch_token() -> str:
    """Worker-only dedicated GitHub token for workflow_dispatch (strictly isolated from web process).

    Resolution order:
    1. Explicit RASTISI_GITHUB_DISPATCH_TOKEN_FILE (setting or env; e.g. /etc/rastisi/ops-dispatch.env, 0600 rastisi-ops).
    2. Default worker-only path /etc/rastisi/ops-dispatch.env when readable in production worker mode.
    3. Direct RASTISI_GITHUB_DISPATCH_TOKEN setting/env (for isolated worker env or tests; NEVER placed in web ops-center.env).
    """
    file_cfg = str(
        getattr(settings, "RASTISI_GITHUB_DISPATCH_TOKEN_FILE", None)
        or os.environ.get("RASTISI_GITHUB_DISPATCH_TOKEN_FILE", "")
    ).strip()
    if _is_production_ops_mode():
        # The web UID must not be able to acquire the dispatch credential even
        # if a configuration mistake exposes a file path or environment value.
        try:
            import pwd
            if os.geteuid() != pwd.getpwnam("rastisi-ops").pw_uid:
                return ""
        except (ImportError, AttributeError, KeyError):
            return ""
        return _read_dispatch_token_from_file(file_cfg or "/etc/rastisi/ops-dispatch.env")
    if file_cfg:
        return _read_dispatch_token_from_file(file_cfg)
    return str(
        getattr(settings, "RASTISI_GITHUB_DISPATCH_TOKEN", None)
        or os.environ.get("RASTISI_GITHUB_DISPATCH_TOKEN", "")
    ).strip()


def is_github_dispatch_configured() -> bool:
    """Non-secret enable flag ONLY: never read a credential from the web."""
    raw_flag = getattr(settings, "RASTISI_GITHUB_DISPATCH_ENABLED", None)
    if raw_flag is None:
        raw_flag = os.environ.get("RASTISI_GITHUB_DISPATCH_ENABLED", "")
    return str(raw_flag).strip().lower() in ("1", "true", "yes", "on")


def _verify_live_github_repo_identity(
    repo_slug: str,
    *,
    expected_repo_id: int | None = None,
    required_in_production: bool = True,
) -> tuple[bool, int | None, str, str, str]:
    """Independently fetch live numeric repository ID from GitHub API and verify against server trust anchor.

    Returns (ok, live_repo_id, canonical_slug, error_code, error_message).
    Fail-closed whenever live numeric ID cannot be verified or disagrees with server anchor / expected_repo_id.
    """
    try:
        trusted_anchor = _trusted_server_repo_id(required_in_production=required_in_production)
    except TrustedRepoAnchorError as exc:
        return False, None, repo_slug, "missing_trusted_repo_anchor", str(exc)

    if trusted_anchor is not None and expected_repo_id is not None and int(expected_repo_id) != int(trusted_anchor):
        return (
            False,
            None,
            repo_slug,
            "trusted_repo_anchor_mismatch",
            f"شناسه مخزن تنظیم‌شده ({expected_repo_id}) با شناسه مورداعتماد سرور ({trusted_anchor}) منطبق نیست.",
        )

    if not _github_token():
        return (
            False,
            None,
            repo_slug,
            "missing_read_token",
            "توکن فقط‌خواندنی GitHub (RASTISI_GITHUB_TOKEN) برای احراز هویت زنده مخزن تنظیم نشده است.",
        )

    try:
        meta = _gh_get_json(f"/repos/{repo_slug}")
    except GitHubAPIError as exc:
        return (
            False,
            None,
            repo_slug,
            "live_repo_identity_unavailable",
            f"استعلام زنده هویت عددی مخزن از GitHub ناموفق بود؛ عملیات مسدود شد ({exc}).",
        )

    raw_live_id = meta.get("id") if isinstance(meta, dict) else None
    live_id = (
        int(raw_live_id)
        if isinstance(raw_live_id, int) and not isinstance(raw_live_id, bool) and raw_live_id > 0
        else None
    )
    canonical_slug = str((meta or {}).get("full_name") or repo_slug).strip()
    if live_id is None:
        return (
            False,
            None,
            repo_slug,
            "invalid_live_repo_id",
            "پاسخ GitHub فاقد شناسه عددی معتبر مخزن است؛ عملیات مسدود شد.",
        )
    if trusted_anchor is not None and live_id != int(trusted_anchor):
        return (
            False,
            live_id,
            canonical_slug,
            "live_repo_id_mismatch",
            f"شناسه عددی زنده مخزن در GitHub ({live_id}) با شناسه مورداعتماد سرور ({trusted_anchor}) منطبق نیست؛ عملیات مسدود شد.",
        )
    if expected_repo_id is not None and live_id != int(expected_repo_id):
        return (
            False,
            live_id,
            canonical_slug,
            "config_repo_id_mismatch",
            f"شناسه عددی زنده مخزن در GitHub ({live_id}) با شناسه ثبت‌شده مخزن ({expected_repo_id}) منطبق نیست؛ عملیات مسدود شد.",
        )
    return True, live_id, canonical_slug, "", ""


def _configured_ci_max_age_hours() -> int:
    raw = (
        getattr(settings, "RASTISI_CI_EVIDENCE_MAX_AGE_HOURS", None)
        or os.environ.get("RASTISI_CI_EVIDENCE_MAX_AGE_HOURS", "")
    )
    try:
        val = int(raw)
        return val if val > 0 else 168
    except (TypeError, ValueError):
        return 168


def _parse_iso_utc(raw: str) -> datetime | None:
    s = (raw or "").strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=dt_timezone.utc)
        return dt.astimezone(dt_timezone.utc)
    except ValueError:
        return None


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
    expected_repo_id: int | None = None,
    expected_run_id: str = "",
    expected_run_attempt: int | None = None,
    expected_artifact_name: str = "",
    required_jobs: tuple[str, ...] = REQUIRED_CI_JOBS,
    hmac_secret: str | None = None,
    max_age_hours: int | None = None,
    require_hmac: bool = False,
) -> dict[str, Any]:
    """Validate an authoritative CI + migration + artifact evidence payload fail-closed."""
    if not isinstance(payload, dict):
        return _fail_result(ReleaseCandidate.CI_UNAVAILABLE, "داده شواهد CI قابل خواندن نیست.")

    # 0. Integrity, HMAC provenance & freshness checks (WP2 fail-closed)
    declared_ev_sha = str(payload.get("evidence_sha256") or "").strip().lower()
    if declared_ev_sha:
        if not SHA256_RE.fullmatch(declared_ev_sha) or compute_evidence_sha256(payload) != declared_ev_sha:
            return _fail_result(
                ReleaseCandidate.CI_FAILED,
                "اثرانگشت یکپارچگی شواهد CI (evidence_sha256) نامعتبر است؛ دست‌کاری احتمالی شناسایی شد.",
            )

    effective_secret = (hmac_secret if hmac_secret is not None else _configured_ci_hmac_secret()).strip()
    if require_hmac and not effective_secret:
        return _fail_result(
            ReleaseCandidate.CI_UNAVAILABLE,
            "احراز اصالت شواهد فایلی CI الزامی است اما کلید HMAC روی سرور تنظیم نشده است؛ شواهد رد شد.",
        )
    if effective_secret:
        declared_hmac = str(payload.get("evidence_hmac_sha256") or "").strip().lower()
        expected_hmac = compute_evidence_hmac(payload, effective_secret)
        if not SHA256_RE.fullmatch(declared_hmac) or not hmac.compare_digest(declared_hmac, expected_hmac):
            return _fail_result(
                ReleaseCandidate.CI_FAILED,
                "امضای اصالت شواهد CI (HMAC-SHA256) نامعتبر یا ناموجود است؛ شواهد رد شد.",
            )

    effective_max_age = max_age_hours if max_age_hours is not None else _configured_ci_max_age_hours()
    gen_raw = str(payload.get("generated_at") or "").strip()
    if gen_raw and effective_max_age > 0:
        gen_dt = _parse_iso_utc(gen_raw)
        if gen_dt is None:
            return _fail_result(
                ReleaseCandidate.CI_FAILED,
                "برچسب زمانی شواهد CI (generated_at) نامعتبر است.",
            )
        age = datetime.now(dt_timezone.utc) - gen_dt
        if age > timedelta(hours=effective_max_age):
            return _fail_result(
                ReleaseCandidate.CI_FAILED,
                f"شواهد CI منقضی شده است (بیش از {effective_max_age} ساعت از تولید گذشته است).",
            )

    # 1. Exact repository (prefer stable numeric repository_id; enforce server anchor when configured)
    repo = str(payload.get("repository") or "").strip()
    raw_repo_id = payload.get("repository_id")
    payload_repo_id = int(raw_repo_id) if isinstance(raw_repo_id, int) and raw_repo_id > 0 else None
    schema_ver = payload.get("schema")
    if schema_ver == 2 and payload_repo_id is None:
        return _fail_result(
            ReleaseCandidate.CI_FAILED,
            "شواهد CI نسخه ۲ فاقد شناسه پایدار مخزن (repository_id) است و رد شد.",
        )
    try:
        trusted_anchor = _trusted_server_repo_id(required_in_production=True)
    except TrustedRepoAnchorError as exc:
        return _fail_result(ReleaseCandidate.CI_FAILED, str(exc))
    if trusted_anchor is not None:
        if payload_repo_id is None or payload_repo_id != trusted_anchor:
            return _fail_result(
                ReleaseCandidate.CI_FAILED,
                f"شناسه مخزن در شواهد CI ({payload_repo_id or 'ناموجود'}) با شناسه مورداعتماد سرور ({trusted_anchor}) منطبق نیست.",
            )
    if expected_repo_id is not None:
        if payload_repo_id is not None:
            if payload_repo_id != int(expected_repo_id):
                return _fail_result(
                    ReleaseCandidate.CI_FAILED,
                    f"شناسه پایدار مخزن در شواهد CI ({payload_repo_id}) با مخزن مجاز ({expected_repo_id}) منطبق نیست.",
                )
        elif expected_repo_slug and repo.lower() != expected_repo_slug.lower():
            return _fail_result(
                ReleaseCandidate.CI_FAILED,
                f"شواهد فاقد repository_id است و نام مخزن ({repo or 'ناموجود'}) با ({expected_repo_slug}) منطبق نیست.",
            )
    elif expected_repo_slug and repo.lower() != expected_repo_slug.lower():
        return _fail_result(
            ReleaseCandidate.CI_FAILED,
            f"نام مخزن در شواهد CI ({repo or 'ناموجود'}) با مخزن تنظیم‌شده ({expected_repo_slug}) منطبق نیست.",
        )

    workflow = str(payload.get("workflow") or "").strip()
    if workflow not in ACCEPTED_WORKFLOWS:
        return _fail_result(
            ReleaseCandidate.CI_FAILED,
            f"گردش‌کار در شواهد ({workflow or 'ناموجود'}) یکی از گردش‌کارهای معتبر ({'، '.join(ACCEPTED_WORKFLOWS)}) نیست.",
        )

    run_id = str(payload.get("run_id") or "").strip()
    run_attempt = payload.get("run_attempt")
    run_url = str(payload.get("run_url") or "").strip()
    if not run_id or not isinstance(run_attempt, int) or run_attempt < 1:
        return _fail_result(
            ReleaseCandidate.CI_FAILED,
            "شناسه اجرای واحد CI (run_id و run_attempt معتبر) در شواهد وجود ندارد.",
        )
    if expected_run_id and run_id != str(expected_run_id).strip():
        return _fail_result(
            ReleaseCandidate.CI_FAILED,
            f"شناسه اجرای CI ({run_id}) با اجرای مورد انتظار ({expected_run_id}) منطبق نیست.",
            run_id=run_id,
            run_url=run_url,
        )
    if expected_run_attempt is not None and run_attempt != int(expected_run_attempt):
        return _fail_result(
            ReleaseCandidate.CI_FAILED,
            f"شماره تلاش اجرای CI ({run_attempt}) با مقدار مورد انتظار ({expected_run_attempt}) منطبق نیست.",
            run_id=run_id,
            run_url=run_url,
        )
    payload_art_name = str(payload.get("artifact_name") or "").strip()
    if expected_artifact_name and payload_art_name and payload_art_name != expected_artifact_name.strip():
        return _fail_result(
            ReleaseCandidate.CI_FAILED,
            f"نام Artifact در شواهد ({payload_art_name}) با مقدار مورد انتظار ({expected_artifact_name}) منطبق نیست.",
            run_id=run_id,
            run_url=run_url,
        )
    if expected_artifact_name and not payload_art_name:
        return _fail_result(
            ReleaseCandidate.CI_FAILED,
            "نام Artifact در شواهد CI وجود ندارد و با کاندید قابل تطبیق نیست.",
            run_id=run_id,
            run_url=run_url,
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

    def _norm(name: Any) -> str:
        text = str(name or "")
        return text[len(CI_JOB_PREFIX):] if text.startswith(CI_JOB_PREFIX) else text

    def _job_ok(job: dict[str, Any]) -> bool:
        return job.get("status") == "completed" and job.get("conclusion") == "success"

    by_name = {_norm(j.get("name")): j for j in jobs}
    passed = sum(1 for j in jobs if _job_ok(j))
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
    unsuccessful_required = [name for name in required_jobs if name in by_name and not _job_ok(by_name[name])]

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
        "run_attempt": run_attempt,
        "run_url": run_url,
    }


def _get_evidence_dir(override: str | Path | None = None) -> Path | None:
    raw = override or getattr(settings, "RASTISI_CI_EVIDENCE_DIR", None) or os.environ.get("RASTISI_CI_EVIDENCE_DIR", "")
    if not raw:
        return None
    p = Path(str(raw))
    return p if p.is_dir() else None


def _load_evidence_file(target_sha: str, *, evidence_dir: str | Path | None = None) -> dict[str, Any] | None:
    ev_dir = _get_evidence_dir(evidence_dir)
    if ev_dir is None:
        return None
    ev_path = ev_dir / f"{target_sha}.json"
    if not ev_path.is_file():
        return None
    try:
        data = json.loads(ev_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


class GitHubAPIError(Exception):
    """A GitHub API call failed or returned something that cannot be trusted. The message never contains the token."""


class GitHubTransientAPIError(GitHubAPIError):
    """Retryable transport or service failure; not evidence of invalid artifacts."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect automatically: a redirect to a storage host must not receive the API token."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


def _gh_url(path_or_url: str) -> str:
    url = path_or_url if path_or_url.startswith("https://") else GITHUB_API + path_or_url
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or parsed.hostname != "api.github.com":
        raise GitHubAPIError("only https://api.github.com is accepted")
    return url


def _gh_get_json(path_or_url: str, *, timeout: int = 20) -> Any:
    """GET a GitHub REST resource and return parsed JSON. Raises ``GitHubAPIError``."""
    token = _github_token()
    if not token:
        raise GitHubAPIError("RASTISI_GITHUB_TOKEN is not configured")
    req = urllib.request.Request(
        _gh_url(path_or_url),
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "RastiSi-OpsCenter/1.0",
        },
    )
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=timeout) as resp:
            raw = resp.read(MAX_JSON_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raise (GitHubTransientAPIError if exc.code == 429 or exc.code >= 500 else GitHubAPIError)(f"GitHub API answered HTTP {exc.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise GitHubTransientAPIError(f"GitHub API unreachable ({type(exc).__name__})") from None
    if len(raw) > MAX_JSON_BYTES:
        raise GitHubAPIError("GitHub API response is too large")
    try:
        return json.loads(raw.decode("utf-8"))
    except ValueError:
        raise GitHubAPIError("GitHub API response is not valid JSON") from None


def _gh_download(path_or_url: str, sink, *, max_bytes: int, timeout: int = 120) -> tuple[str, int]:
    """Download an Actions artifact zip into ``sink`` (a binary file object). Returns (sha256, size).

    The API answers with a redirect to a signed storage URL. The token is sent to api.github.com only; the signed URL is
    fetched without any Authorization header.
    """
    token = _github_token()
    if not token:
        raise GitHubAPIError("RASTISI_GITHUB_TOKEN is not configured")
    req = urllib.request.Request(
        _gh_url(path_or_url),
        headers={"Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}", "User-Agent": "RastiSi-OpsCenter/1.0"},
    )
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=timeout):
            raise GitHubAPIError("artifact download did not redirect to storage")
    except urllib.error.HTTPError as exc:
        if exc.code not in (301, 302, 303, 307, 308):
            raise (GitHubTransientAPIError if exc.code == 429 or exc.code >= 500 else GitHubAPIError)(f"GitHub API answered HTTP {exc.code}") from None
        location = exc.headers.get("Location", "")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise GitHubTransientAPIError(f"GitHub API unreachable ({type(exc).__name__})") from None
    location = _validate_artifact_storage_url(location)
    digest = hashlib.sha256()
    size = 0
    try:
        storage_req = urllib.request.Request(location, headers={"User-Agent": "RastiSi-OpsCenter/1.0"})
        with urllib.request.build_opener(_NoRedirect).open(storage_req, timeout=timeout) as resp:
            for chunk in iter(lambda: resp.read(1024 * 1024), b""):
                size += len(chunk)
                if size > max_bytes:
                    raise GitHubAPIError("artifact exceeds the size limit")
                digest.update(chunk)
                sink.write(chunk)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise GitHubTransientAPIError(f"artifact storage unreachable ({type(exc).__name__})") from None
    return digest.hexdigest(), size


def _gh_paginate(path: str, key: str, *, pages: int = 5) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    joiner = "&" if "?" in path else "?"
    for page in range(1, pages + 1):
        data = _gh_get_json(f"{path}{joiner}per_page=100&page={page}")
        items = data.get(key) if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise GitHubAPIError("unexpected GitHub API response shape")
        out.extend(i for i in items if isinstance(i, dict))
        if len(items) < 100:
            break
    return out


def _candidate_runs(repo_slug: str) -> list[dict[str, Any]]:
    """Completed Release-candidate runs on the default branch, newest first (workflow definition = reviewed main)."""
    runs = _gh_paginate(
        f"/repos/{repo_slug}/actions/workflows/{RELEASE_CANDIDATE_WORKFLOW_FILE}/runs"
        "?status=completed&event=workflow_dispatch&branch=main&exclude_pull_requests=true",
        "workflow_runs",
        pages=2,
    )
    keep = []
    for run in runs:
        repo_ok = str((run.get("repository") or {}).get("full_name") or "").lower() == repo_slug.lower()
        head_ok = str((run.get("head_repository") or {}).get("full_name") or "").lower() == repo_slug.lower()
        if (
            run.get("path") == RELEASE_CANDIDATE_WORKFLOW_PATH
            and run.get("event") == "workflow_dispatch"
            and run.get("head_branch") == "main"
            and run.get("status") == "completed"
            and repo_ok
            and head_ok
            and str(run.get("display_title") or "").startswith(RELEASE_CANDIDATE_WORKFLOW_NAME + " ")
        ):
            keep.append(run)
    keep.sort(key=lambda r: (str(r.get("created_at") or ""), int(r.get("id") or 0)), reverse=True)
    return keep


def _parse_candidate_title(run: dict[str, Any]) -> tuple[str, str]:
    """Accept historic title or exact target + request UUID, nothing else."""
    title = str(run.get("display_title") or "").strip().lower()
    m = re.fullmatch(r"release candidate ([0-9a-f]{40})(?: request ([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}))?", title)
    return (m.group(1), m.group(2) or "") if m else ("", "")


def _evidence_from_run(repo_slug: str, run: dict[str, Any], expected_sha: str = "") -> dict[str, Any]:
    """Build an evidence payload from one release-candidate run. Raises ``GitHubAPIError`` when it cannot be trusted."""
    run_id = int(run.get("id") or 0)
    attempt = int(run.get("run_attempt") or 0)
    target_sha, request_id = _parse_candidate_title(run)
    if not run_id or attempt < 1 or not SHA40_RE.fullmatch(target_sha) or (expected_sha and target_sha != expected_sha):
        raise GitHubAPIError("run identity is incomplete")

    jobs = _gh_paginate(f"/repos/{repo_slug}/actions/runs/{run_id}/attempts/{attempt}/jobs", "jobs")
    payload_jobs = [
        {
            "name": str(j.get("name") or ""),
            "status": str(j.get("status") or ""),
            "conclusion": j.get("conclusion"),
            "run_id": str(run_id),
            "run_attempt": attempt,
        }
        for j in jobs
    ]
    if run.get("conclusion") != "success":
        payload_jobs.append({"name": "workflow run", "status": "completed", "conclusion": run.get("conclusion") or "failure",
                             "run_id": str(run_id), "run_attempt": attempt})

    record: dict[str, Any] = {}
    if run.get("conclusion") == "success":
        artifacts = _gh_paginate(f"/repos/{repo_slug}/actions/runs/{run_id}/artifacts", "artifacts", pages=2)
        wanted = f"candidate-{target_sha}"
        match = next(
            (a for a in artifacts if a.get("name") == wanted and not a.get("expired")
             and int(((a.get("workflow_run") or {}).get("id")) or 0) == run_id),
            None,
        )
        if match is None:
            raise GitHubAPIError("candidate record artifact is missing or expired")
        declared = str(match.get("digest") or "").lower()
        if not declared.startswith("sha256:") or not SHA256_RE.fullmatch(declared[7:]):
            raise GitHubAPIError("GitHub reported no digest for the candidate record")
        buf = io.BytesIO()
        actual, _size = _gh_download(f"/repos/{repo_slug}/actions/artifacts/{int(match['id'])}/zip", buf, max_bytes=MAX_CANDIDATE_ZIP_BYTES)
        if actual != declared[7:]:
            raise GitHubAPIError("candidate record digest does not match what GitHub reported")
        try:
            with zipfile.ZipFile(io.BytesIO(buf.getvalue())) as zf:
                names = zf.namelist()
                if names != ["candidate.json"] or zf.getinfo("candidate.json").file_size > 256 * 1024:
                    raise GitHubAPIError("candidate record archive has an unexpected layout")
                record = json.loads(zf.read("candidate.json").decode("utf-8"))
        except (zipfile.BadZipFile, ValueError):
            raise GitHubAPIError("candidate record is unreadable") from None
        run_repo_id = int(((run.get("repository") or {}).get("id")) or 0) or None
        schema_val = record.get("schema") if isinstance(record, dict) else None
        rec_repo_id_raw = record.get("repository_id") if isinstance(record, dict) else None
        rec_repo_id = (
            int(rec_repo_id_raw)
            if isinstance(rec_repo_id_raw, int) and not isinstance(rec_repo_id_raw, bool) and rec_repo_id_raw > 0
            else None
        )
        has_invalid_rec_repo_id = (rec_repo_id_raw is not None) and (rec_repo_id is None)
        if schema_val == 2:
            # Schema 2 strictly requires a valid numeric repository_id matching the GitHub run repository
            repo_id_ok = (not has_invalid_rec_repo_id) and (rec_repo_id is not None) and (run_repo_id is not None) and (rec_repo_id == run_repo_id)
            repo_name_ok = repo_id_ok
        elif schema_val == 1:
            # Schema 1 (v12 legacy and v12->v13 transition): if repository_id is present it must be valid & match run_repo_id;
            # exact repository slug match is always required.
            repo_id_ok = (not has_invalid_rec_repo_id) and (
                (rec_repo_id is None) or (run_repo_id is not None and rec_repo_id == run_repo_id)
            )
            repo_name_ok = str(record.get("repository") or "").lower() == repo_slug.lower()
        else:
            repo_id_ok = False
            repo_name_ok = False
        if (
            not isinstance(record, dict)
            or schema_val not in (1, 2)
            or not repo_id_ok
            or not repo_name_ok
            or str(record.get("request_id") or "") != request_id
            or record.get("workflow") != RELEASE_CANDIDATE_WORKFLOW_NAME
            or str(record.get("run_id")) != str(run_id)
            or record.get("run_attempt") != attempt
            or str(record.get("sha")) != target_sha
            or not SHA40_RE.fullmatch(str(record.get("from_sha") or ""))
            or not SHA256_RE.fullmatch(str(record.get("artifact_sha256") or ""))
            or not isinstance(record.get("migration_report"), dict)
        ):
            raise GitHubAPIError("candidate record does not describe this run")

    run_repo_id = int(((run.get("repository") or {}).get("id")) or 0) or None
    rec_repo_id_out_raw = record.get("repository_id") if isinstance(record, dict) else None
    rec_repo_id_out = (
        int(rec_repo_id_out_raw)
        if isinstance(rec_repo_id_out_raw, int) and not isinstance(rec_repo_id_out_raw, bool) and rec_repo_id_out_raw > 0
        else None
    )
    effective_repo_id = rec_repo_id_out if record else run_repo_id
    return {
        "schema": record.get("schema") if isinstance(record, dict) else None,
        "repository": repo_slug,
        "repository_id": effective_repo_id,
        "workflow": RELEASE_CANDIDATE_WORKFLOW_NAME,
        "source": "github_api",
        "target_sha": target_sha,
        "source_sha": str(record.get("from_sha") or ""),
        "request_id": str(record.get("request_id") or ""),
        "run_id": str(run_id),
        "run_attempt": attempt,
        "run_url": str(run.get("html_url") or ""),
        "generated_at": str(run.get("updated_at") or ""),
        "artifact_sha256": str(record.get("artifact_sha256") or ""),
        "artifact_name": str(record.get("artifact_name") or ""),
        "tooling_version": str(record.get("tooling_version") or ""),
        "migration_report": record.get("migration_report") or {},
        "risk_level": str(record.get("risk_level") or ""),
        "release_track": str(record.get("release_track") or ""),
        "risk_profile": str(record.get("risk_profile") or ""),
        "risk_reasons": list(record.get("risk_reasons") or []),
        "changed_paths": list(record.get("changed_paths") or []),
        "changed_paths_truncated": bool(record.get("changed_paths_truncated", False)),
        "diff_ok": bool(record.get("diff_ok", False)) if "diff_ok" in record else bool(record.get("changed_paths")),
        "branch_name": "main",
        "jobs": payload_jobs,
    }


def fetch_release_candidate_evidence(
    repo_slug: str,
    target_sha: str,
    *,
    expected_source_sha: str = "",
    expected_repo_id: int | None = None,
    expected_artifact_sha256: str = "",
    expected_run_id: str = "",
    expected_run_attempt: int | None = None,
    expected_artifact_name: str = "",
) -> tuple[dict[str, Any] | None, str]:
    """Evidence for ONE candidate identity built from GitHub. Strictly matches run, repo, source/target SHA, and artifact."""
    if not REPO_SLUG_RE.fullmatch(repo_slug or "") or not SHA40_RE.fullmatch(target_sha or ""):
        return None, "نام مخزن یا SHA نامعتبر است."
    if not _github_token():
        return None, "توکن فقط‌خواندنی GitHub (RASTISI_GITHUB_TOKEN) روی سرور تنظیم نشده است."
    last_error: GitHubAPIError | None = None
    try:
        for run in _candidate_runs(repo_slug):
            if _parse_candidate_title(run)[0] != target_sha:
                continue
            if expected_run_id and str(run.get("id") or "") != str(expected_run_id).strip():
                continue
            if expected_run_attempt is not None and int(run.get("run_attempt") or 0) != int(expected_run_attempt):
                continue
            run_repo_id = int(((run.get("repository") or {}).get("id")) or 0) or None
            if expected_repo_id is not None and run_repo_id is not None and run_repo_id != int(expected_repo_id):
                continue
            try:
                ev = _evidence_from_run(repo_slug, run, target_sha)
            except GitHubAPIError as exc:
                last_error = exc
                continue
            if expected_source_sha and ev.get("source_sha") != expected_source_sha:
                continue
            if expected_artifact_sha256 and str(ev.get("artifact_sha256") or "").lower() != expected_artifact_sha256.lower():
                continue
            if expected_artifact_name and str(ev.get("artifact_name") or "").strip() != expected_artifact_name.strip():
                continue
            return ev, ""
    except GitHubAPIError as exc:
        return None, f"خطا در دریافت شواهد از GitHub: {exc}"
    if last_error is not None:
        return None, f"خطا در دریافت شواهد از GitHub: {last_error}"
    return None, "اجرای Release candidate منطبق با SHA مبدأ/مقصد این کاندید در شاخهٔ main یافت نشد."


def list_release_candidate_evidence(repo_slug: str, *, limit: int = 8) -> tuple[list[dict[str, Any]], str]:
    """Evidence for recent distinct candidate identities (repo, source_sha, target_sha, artifact_sha256)."""
    if not REPO_SLUG_RE.fullmatch(repo_slug or ""):
        return [], "نام مخزن نامعتبر است."
    if not _github_token():
        return [], "توکن فقط‌خواندنی GitHub (RASTISI_GITHUB_TOKEN) روی سرور تنظیم نشده است."
    out: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    try:
        for run in _candidate_runs(repo_slug):
            sha, _request_id = _parse_candidate_title(run)
            if not SHA40_RE.fullmatch(sha):
                continue
            try:
                ev = _evidence_from_run(repo_slug, run, sha)
            except GitHubAPIError:
                continue
            key = (
                ev.get("repository_id") or ev.get("repository"),
                ev.get("source_sha") or "",
                ev.get("target_sha") or "",
                ev.get("artifact_sha256") or "",
                ev.get("run_id") or "",
                ev.get("run_attempt") or 1,
            )
            if key in seen:
                continue
            seen.add(key)
            out.append(ev)
            if len(out) >= limit:
                break
    except GitHubAPIError as exc:
        return out, f"خطا در دریافت فهرست از GitHub: {exc}"
    return out, ""


def _fetch_check_runs_for_bug_fix(repo_slug: str, target_sha: str) -> dict[str, Any] | None:
    """Check-runs of a fix commit, for the bug-fix indicator only.

    This is NOT release evidence: check-runs carry no artifact digest or migration report, so it can never authorise a
    release. ``sync_candidate_ci`` does not use it.
    """
    if not REPO_SLUG_RE.fullmatch(repo_slug or "") or not SHA40_RE.fullmatch(target_sha or "") or not _github_token():
        return None
    try:
        runs = _gh_paginate(f"/repos/{repo_slug}/commits/{target_sha}/check-runs", "check_runs", pages=2)
    except GitHubAPIError:
        return None
    return {
        "repository": repo_slug,
        "workflow": EXPECTED_WORKFLOW_NAME,
        "target_sha": target_sha,
        "run_url": str(runs[0].get("html_url", "")) if runs else "",
        "jobs": [
            {"name": str(r.get("name", "")), "status": str(r.get("status", "")), "conclusion": r.get("conclusion")}
            for r in runs
        ],
    }


def sync_candidate_ci(
    candidate: ReleaseCandidate,
    *,
    evidence_payload: dict[str, Any] | None = None,
    source_override: str | None = None,
) -> dict[str, Any]:
    """Synchronize authoritative CI & migration evidence onto a ``ReleaseCandidate`` (fail closed)."""
    from . import portable_intake
    if portable_intake.candidate_uses_portable(candidate):
        # Never mutate the proof source or signed receipt via the GitHub refresh path.
        return {"ok": False, "ci_status": candidate.ci_status, "ci_source": candidate.ci_source,
                "summary": "Portable candidates require a fresh signed bundle, not a GitHub CI refresh.",
                "jobs_passed": candidate.ci_jobs_passed, "jobs_total": candidate.ci_jobs_total}
    config = OpsAutomationConfig.get_solo()
    source = ""
    payload = evidence_payload
    unavailable_reason = ""

    if payload is not None:
        if source_override:
            source = source_override
        elif payload.get("simulated") is True or str(payload.get("source") or "").strip() == "preview_synthetic":
            source = "preview_synthetic"
        else:
            source = "ci_evidence_file"
    else:
        from . import engine_adapter as _engine

        # Evidence fetched by the server itself from GitHub (TLS + read-only token) is the authoritative production source.
        if _github_token() and not _engine.get_state_paths()["is_preview"]:
            payload, unavailable_reason = fetch_release_candidate_evidence(
                config.ci_repo_slug,
                candidate.target_sha,
                expected_source_sha=candidate.source_sha,
                expected_repo_id=candidate.ci_repo_id or config.ci_repo_id,
                expected_artifact_sha256=candidate.artifact_sha256,
                expected_run_id=candidate.ci_run_id or "",
                expected_run_attempt=candidate.ci_run_attempt if candidate.ci_run_id else None,
                expected_artifact_name=candidate.artifact_name or "",
            )
            if payload is not None:
                source = "github_api"
        if payload is None:
            file_payload = _load_evidence_file(candidate.target_sha)
            if file_payload is not None:
                payload = file_payload
                source = "ci_evidence_file"

    if payload is None:
        candidate.ci_status = ReleaseCandidate.CI_UNAVAILABLE
        candidate.ci_source = None
        candidate.ci_summary = (unavailable_reason or "منبع معتبر CI (فایل شواهد CI یا دسترسی به GitHub API) در دسترس نیست.")[:500]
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
        expected_repo_id=candidate.ci_repo_id or config.ci_repo_id,
        expected_run_id=candidate.ci_run_id or "",
        expected_run_attempt=candidate.ci_run_attempt if candidate.ci_run_id else None,
        expected_artifact_name=candidate.artifact_name or "",
        # A file anyone with write access to a directory could have produced must carry a verifiable HMAC in production.
        require_hmac=(source == "ci_evidence_file" and _require_hmac_for_evidence_files()),
    )
    candidate.ci_status = result["ci_status"]
    candidate.ci_source = source
    # Never overwrite an already-bound candidate run_id / run_attempt / artifact_name with a mismatched run
    if not candidate.ci_run_id and result["run_id"]:
        candidate.ci_run_id = result["run_id"]
    if not candidate.ci_run_url and result["run_url"]:
        candidate.ci_run_url = result["run_url"]
    elif result["ok"] and result["run_url"]:
        candidate.ci_run_url = result["run_url"]
    candidate.ci_jobs_passed = result["jobs_passed"]
    candidate.ci_jobs_total = result["jobs_total"]
    candidate.ci_summary = result["summary"]
    candidate.ci_verified_at = timezone.now() if result["ok"] else None
    candidate.migration_level = result["migration_level"]
    candidate.new_migrations_json = result["new_migrations"]
    candidate.migration_report_sha256 = result["migration_report_sha256"] or None
    if payload.get("change_summary") and not candidate.change_summary:
        candidate.change_summary = str(payload.get("change_summary"))[:2000]
    if result["ok"] and (
        "changed_paths" in payload
        or "changed_paths_truncated" in payload
        or "diff_ok" in payload
        or payload.get("risk_level") in dict(ReleaseCandidate.RISK_CHOICES)
    ):
        risk_level, release_track, risk_reasons = classify_release_risk(
            result["migration_level"],
            changed_paths=payload.get("changed_paths") if isinstance(payload.get("changed_paths"), list) else None,
            changed_paths_truncated=bool(payload.get("changed_paths_truncated", False)),
            diff_ok=bool(payload.get("diff_ok", False)) if "diff_ok" in payload else bool(payload.get("changed_paths")),
            risk_profile=str(payload.get("risk_profile") or ""),
            risk_level_hint=str(payload.get("risk_level") or ""),
            risk_reasons=payload.get("risk_reasons") if isinstance(payload.get("risk_reasons"), list) else None,
        )
        candidate.risk_level = risk_level
        candidate.release_track = release_track
        candidate.risk_reasons_json = risk_reasons
    if payload.get("expected_downtime_text") and not candidate.expected_downtime_text:
        candidate.expected_downtime_text = str(payload["expected_downtime_text"])[:160]
    if payload.get("artifact_url") and not candidate.artifact_url:
        candidate.artifact_url = str(payload["artifact_url"])[:500]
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
            "change_summary",
            "risk_level",
            "release_track",
            "risk_reasons_json",
            "expected_downtime_text",
            "artifact_url",
            "updated_at",
        ]
    )
    result["ci_source"] = source
    return result


def classify_release_risk(
    migration_level: str,
    *,
    changed_paths: list[str] | tuple[str, ...] | None = None,
    changed_paths_truncated: bool = False,
    diff_ok: bool = True,
    risk_profile: str = "",
    risk_level_hint: str = "",
    risk_reasons: list[str] | None = None,
) -> tuple[str, str, list[str]]:
    """Fail-closed risk and release-track classifier over migration level + actual diff paths.

    Returns ``(risk_level, release_track, reasons)``.
    Absence of a migration (NONE) is NEVER sufficient by itself to mark a release LOW / fast.
    """
    level = (migration_level or "").strip().upper()
    reasons: list[str] = [str(r) for r in (risk_reasons or []) if str(r).strip()]

    if level in (ReleaseCandidate.MIGRATION_REVIEW, ReleaseCandidate.MIGRATION_DESTRUCTIVE):
        reasons.append(f"مهاجرت پایگاه‌داده از نوع {level} نیازمند مسیر آفلاین و نگهداری کنترل‌شده است.")
        return ReleaseCandidate.RISK_HIGH, ReleaseCandidate.TRACK_OFFLINE, reasons

    paths = [str(p).strip() for p in (changed_paths or []) if str(p).strip()]
    sensitive_hits: list[str] = []
    for path in paths:
        if path in SENSITIVE_DIFF_NAMES or path.startswith(SENSITIVE_DIFF_PREFIXES) or SENSITIVE_DIFF_PATH_RE.search(path):
            sensitive_hits.append(path)

    if sensitive_hits:
        sample = "، ".join(sensitive_hits[:4])
        reasons.append(f"تغییر در مسیرهای حساس امنیت/پرداخت/دسترسی/زیرساخت ({sample}) حتی بدون Migration پرریسک محسوب می‌شود.")
        return ReleaseCandidate.RISK_HIGH, ReleaseCandidate.TRACK_STANDARD, reasons

    if level == ReleaseCandidate.MIGRATION_ADDITIVE:
        reasons.append("دارای مهاجرت افزودنی پایگاه‌داده (مسیر استاندارد).")
        return ReleaseCandidate.RISK_MEDIUM, ReleaseCandidate.TRACK_STANDARD, reasons

    profile_u = (risk_profile or "").strip().upper()
    if level == ReleaseCandidate.MIGRATION_NONE:
        if changed_paths_truncated or not diff_ok:
            reasons.append("فهرست فایل‌های تغییرکرده ناقص یا برش‌خورده است؛ مسیر کم‌ریسک مسدود شد (fail-closed).")
            return ReleaseCandidate.RISK_MEDIUM, ReleaseCandidate.TRACK_STANDARD, reasons
        if profile_u in ("DOCS_ONLY", "TEXT_ONLY", "UI_ONLY") or (paths and not sensitive_hits and risk_level_hint == ReleaseCandidate.RISK_LOW):
            if not reasons:
                reasons.append("تغییر کد/رابط کاربری کم‌ریسک بدون مسیر حساس و بدون Migration.")
            return ReleaseCandidate.RISK_LOW, ReleaseCandidate.TRACK_FAST, reasons
        if paths and not sensitive_hits:
            reasons.append("تغییر کد بدون مسیر حساس و بدون Migration (مسیر استاندارد/سریع قابل بررسی).")
            return ReleaseCandidate.RISK_MEDIUM, ReleaseCandidate.TRACK_STANDARD, reasons
        if risk_level_hint in dict(ReleaseCandidate.RISK_CHOICES) and risk_level_hint != ReleaseCandidate.RISK_LOW:
            return risk_level_hint, ReleaseCandidate.TRACK_STANDARD, reasons or ["سطح ریسک اعلام‌شده توسط CI."]
        reasons.append("گزارش تفصیلی اختلاف فایل‌ها ارائه نشده است؛ نبود Migration به تنهایی دلیل کم‌ریسک بودن نیست (fail-closed).")
        return ReleaseCandidate.RISK_MEDIUM, ReleaseCandidate.TRACK_STANDARD, reasons

    reasons.append("سطح مهاجرت نامشخص است؛ طبقه‌بندی محافظه‌کارانه بالا اعمال شد.")
    return ReleaseCandidate.RISK_HIGH, ReleaseCandidate.TRACK_OFFLINE, reasons


def _risk_from_migration_level(level: str) -> str:
    """Conservative fallback when only migration level is known: NEVER returns LOW without diff proof."""
    if level in (ReleaseCandidate.MIGRATION_REVIEW, ReleaseCandidate.MIGRATION_DESTRUCTIVE):
        return ReleaseCandidate.RISK_HIGH
    return ReleaseCandidate.RISK_MEDIUM


def verify_and_bind_repository(
    raw_repo_input: str,
    *,
    active_sha: str = "",
    confirm_repo_switch: bool = False,
    actor=None,
) -> dict[str, Any]:
    """Verify a GitHub repository via read-only API, check ancestry with active_sha, and bind stable repo ID."""
    from django.db import transaction
    from apps.ops_center.models import ReleaseApprovalRecord

    try:
        slug = parse_github_repo_input(raw_repo_input)
    except ValueError as exc:
        return {"ok": False, "error_category": "invalid_repo_input", "message": str(exc)}

    if not _github_token():
        return {"ok": False, "error_category": "missing_github_token", "message": "توکن فقط‌خواندنی GitHub (RASTISI_GITHUB_TOKEN) تنظیم نشده است."}

    try:
        meta = _gh_get_json(f"/repos/{slug}")
    except GitHubAPIError as exc:
        return {"ok": False, "error_category": "github_api_error", "message": f"خطا در استعلام مشخصات مخزن از GitHub: {exc}"}

    repo_id = meta.get("id")
    canonical_slug = str(meta.get("full_name") or slug).strip()
    default_branch = str(meta.get("default_branch") or "main").strip()
    if not isinstance(repo_id, int) or repo_id <= 0 or not REPO_SLUG_RE.fullmatch(canonical_slug):
        return {"ok": False, "error_category": "invalid_repo_metadata", "message": "پاسخ GitHub فاقد شناسه پایدار مخزن است."}

    # Enforce server-side trusted repo ID anchor (fail-closed on invalid values and mandatory in Production)
    try:
        trusted_anchor = _trusted_server_repo_id(required_in_production=True)
    except TrustedRepoAnchorError as exc:
        return {
            "ok": False,
            "error_category": "invalid_or_missing_trusted_repo_anchor",
            "message": str(exc),
        }
    if trusted_anchor is not None and repo_id != trusted_anchor:
        return {
            "ok": False,
            "error_category": "trusted_repo_anchor_mismatch",
            "message": f"شناسه مخزن ({repo_id}) با شناسه مورداعتماد تنظیم‌شده روی سرور ({trusted_anchor}) منطبق نیست.",
        }

    # Block repository changes while a release operation is queued or running
    from apps.ops_center.models import OpsOperationJob
    active_release_jobs = OpsOperationJob.objects.filter(
        job_type__in=(
            OpsOperationJob.JOB_RELEASE_STAGE,
            OpsOperationJob.JOB_RELEASE_ACTIVATE,
            OpsOperationJob.JOB_RELEASE_ROLLBACK,
        ),
        status__in=(OpsOperationJob.STATUS_QUEUED, OpsOperationJob.STATUS_RUNNING),
    ).exists()
    if active_release_jobs:
        return {
            "ok": False,
            "error_category": "release_operation_in_progress",
            "message": "در حال حاضر یک عملیات انتشار یا بازگشت در صف یا در حال اجرا است؛ تغییر مخزن تا پایان آن مسدود است.",
        }

    # Verify history compatibility strictly against branch 'main' and valid active Production SHA
    if not SHA40_RE.fullmatch(active_sha or ""):
        return {
            "ok": False,
            "error_category": "missing_active_sha",
            "message": "SHA معتبر نسخه فعال Production در دسترس نیست؛ تغییر مخزن بدون بررسی سازگاری تاریخچه با شاخه main مجاز نیست.",
        }
    try:
        cmp = _gh_get_json(f"/repos/{canonical_slug}/compare/{active_sha}...main")
        status = str(cmp.get("status") or "").lower()
        merge_base = str(((cmp.get("merge_base_commit") or {}).get("sha")) or "").lower()
        if status not in ("identical", "ahead", "behind") or not SHA40_RE.fullmatch(merge_base):
            return {
                "ok": False,
                "error_category": "unrelated_history",
                "message": f"تاریخچه شاخه main مخزن {canonical_slug} با SHA فعال Production ({active_sha[:12]}) سازگار نیست (status={status or 'unknown'})؛ اتصال مسدود شد.",
            }
        history_status = status
    except GitHubAPIError:
        return {
            "ok": False,
            "error_category": "unrelated_history",
            "message": f"شاخه main یا SHA فعال Production ({active_sha[:12]}) در مخزن {canonical_slug} یافت نشد؛ اتصال مسدود شد.",
        }

    config = OpsAutomationConfig.get_solo()
    prev_id = config.ci_repo_id
    prev_slug = (config.ci_repo_slug or "").strip()
    # First-time binding after migration: if switching to a different slug before prev_id was stored, resolve prev_slug ID first
    if prev_id is None and prev_slug and prev_slug.lower() != canonical_slug.lower():
        try:
            prev_meta = _gh_get_json(f"/repos/{prev_slug}")
            if isinstance(prev_meta, dict) and isinstance(prev_meta.get("id"), int) and prev_meta["id"] > 0:
                prev_id = prev_meta["id"]
        except GitHubAPIError:
            prev_id = -1  # treat unreachable previous slug as a distinct repo requiring explicit switch confirmation
    is_rename = bool(prev_id is not None and prev_id > 0 and prev_id == repo_id)
    is_repo_switch = bool(prev_id is not None and prev_id != repo_id)

    if is_repo_switch and not confirm_repo_switch:
        return {
            "ok": False,
            "error_category": "repo_switch_confirmation_required",
            "requires_confirmation": True,
            "previous_repo_id": prev_id,
            "new_repo_id": repo_id,
            "message": f"شناسه پایدار مخزن تغییر کرده است ({prev_id} ← {repo_id}). برای معرفی مخزن جدید و ابطال کاندیدها و تأییدیه‌های قدیمی، تأیید صریح مالک الزامی است.",
        }

    superseded_count = 0
    revoked_approvals = 0
    with transaction.atomic():
        config.ci_repo_id = repo_id
        config.ci_repo_slug = canonical_slug
        config.ci_repo_url = f"https://github.com/{canonical_slug}"
        config.ci_default_branch = default_branch
        config.ci_repo_verified_at = timezone.now()
        if actor is not None and getattr(actor, "is_authenticated", False):
            config.updated_by = actor
        config.save(
            update_fields=[
                "ci_repo_id",
                "ci_repo_slug",
                "ci_repo_url",
                "ci_default_branch",
                "ci_repo_verified_at",
                "updated_by",
                "updated_at",
            ]
        )
        if is_repo_switch:
            # Preserve all old candidates for audit; mark non-terminal old-repo candidates as superseded & revoke pending approvals
            old_qs = ReleaseCandidate.objects.filter(is_superseded_by_repo_change=False).exclude(ci_repo_id=repo_id)
            superseded_count = old_qs.update(is_superseded_by_repo_change=True, updated_at=timezone.now())
            revoked_approvals = ReleaseApprovalRecord.objects.filter(
                candidate__is_superseded_by_repo_change=True,
                consumed_at__isnull=True,
                revoked_at__isnull=True,
            ).update(revoked_at=timezone.now())
        elif is_rename:
            # Same repository_id renamed: keep candidates already bound to this repo_id valid; never stamp identity-less historical records
            pass

    return {
        "ok": True,
        "repo_id": repo_id,
        "repo_slug": canonical_slug,
        "default_branch": default_branch,
        "history_status": history_status,
        "is_rename": is_rename,
        "is_repo_switch": is_repo_switch,
        "superseded_candidates": superseded_count,
        "revoked_approvals": revoked_approvals,
        "message": (
            f"تغییر نام مخزن با هویت پایدار #{repo_id} ثبت شد ({prev_slug} ← {canonical_slug}) و شواهد تاریخی حفظ شدند."
            if is_rename
            else (
                f"مخزن جدید {canonical_slug} (#{repo_id}) با تأیید مالک ثبت شد؛ {superseded_count} کاندید قدیمی برای حسابرسی حفظ و از چرخه انتشار خارج شدند و {revoked_approvals} تأیید معلق ابطال شد."
                if is_repo_switch
                else f"مخزن معتبر {canonical_slug} با شناسه پایدار #{repo_id} ثبت و راستی‌آزمایی شد."
            )
        ),
    }


def fetch_main_sync_status(config: OpsAutomationConfig, active_sha: str) -> dict[str, Any]:
    """Read-only GitHub API comparison between active Production SHA and branch 'main' HEAD."""
    repo_slug = (config.ci_repo_slug or "").strip()
    branch = "main"
    try:
        trusted_anchor = _trusted_server_repo_id(required_in_production=False)
    except TrustedRepoAnchorError:
        trusted_anchor = None
    base_res = {
        "available": False,
        "repo_slug": repo_slug,
        "repo_id": config.ci_repo_id or trusted_anchor,
        "trusted_repo_id": trusted_anchor,
        "default_branch": branch,
        "active_sha": active_sha or "",
        "main_sha": "",
        "sync_state": "unavailable",
        "ahead_by": None,
        "behind_by": None,
        "commits": [],
        "pr_numbers": [],
        "checked_at": timezone.now().isoformat(),
        "dispatch_configured": is_github_dispatch_configured(),
        "message": "",
    }
    if not REPO_SLUG_RE.fullmatch(repo_slug) or not _github_token():
        base_res["message"] = "اتصال خواندنی GitHub برای مقایسه وضعیت main در دسترس نیست."
        return base_res
    try:
        try:
            branch_data = _gh_get_json(f"/repos/{repo_slug}/branches/main")
        except GitHubAPIError as exc:
            if "404" in str(exc):
                base_res["sync_state"] = "main_missing"
                base_res["message"] = f"شاخه main در مخزن {repo_slug} یافت نشد؛ انتشار بدون شاخه main مجاز نیست."
                return base_res
            raise
        main_sha = str(((branch_data.get("commit") or {}).get("sha")) or "").lower()
        if not SHA40_RE.fullmatch(main_sha):
            base_res["message"] = "SHA شاخه main قابل خواندن نیست."
            return base_res
        base_res["main_sha"] = main_sha
        base_res["available"] = True
        if not SHA40_RE.fullmatch(active_sha or ""):
            base_res["sync_state"] = "unknown_active"
            return base_res
        if main_sha == active_sha:
            base_res["sync_state"] = "synced"
            base_res["ahead_by"] = 0
            base_res["behind_by"] = 0
            base_res["message"] = "نسخه فعال با آخرین وضعیت main به‌روز و همگام است."
            return base_res
        cmp = _gh_get_json(f"/repos/{repo_slug}/compare/{active_sha}...{main_sha}")
        status = str(cmp.get("status") or "").lower()
        ahead_by = int(cmp.get("ahead_by") or 0)
        behind_by = int(cmp.get("behind_by") or 0)
        commits_out = []
        pr_nums: list[int] = []
        pr_re = re.compile(r"#(\d+)")
        for c in (cmp.get("commits") or [])[:40]:
            c_sha = str(c.get("sha") or "").lower()
            c_msg = str(((c.get("commit") or {}).get("message")) or "").splitlines()[0][:140]
            for m in pr_re.findall(c_msg):
                num = int(m)
                if num not in pr_nums:
                    pr_nums.append(num)
            commits_out.append(
                {
                    "sha": c_sha,
                    "short_sha": c_sha[:12],
                    "message": c_msg,
                    "author": str(((c.get("commit") or {}).get("author") or {}).get("name") or ""),
                    "date": str(((c.get("commit") or {}).get("author") or {}).get("date") or ""),
                }
            )
        base_res["ahead_by"] = ahead_by
        base_res["behind_by"] = behind_by
        base_res["commits"] = commits_out
        base_res["pr_numbers"] = pr_nums
        if status == "ahead":
            base_res["sync_state"] = "main_ahead"
            base_res["message"] = f"شاخه {branch} به اندازه {ahead_by} تغییر جلوتر از Production است."
        elif status == "identical":
            base_res["sync_state"] = "synced"
        else:
            base_res["sync_state"] = status or "diverged"
            base_res["message"] = f"وضعیت تاریخچه main نسبت به Production: {base_res['sync_state']}"
        return base_res
    except GitHubAPIError as exc:
        base_res["message"] = f"خطا در دریافت وضعیت همگام‌سازی main: {exc}"
        return base_res


def _upsert_candidate_from_payload(payload: dict[str, Any], *, actor, source_override: str | None) -> tuple[str, int] | None:
    """Create or refresh a ``ReleaseCandidate`` keyed by full composite identity.

    Matches ONLY on exact (repo_id/slug, source_sha, target_sha, artifact_sha256, ci_run_id, ci_run_attempt)
    so a candidate with the same target_sha but different source_sha/run/artifact/repo never collides with
    or corrupts an older candidate.
    """
    target_sha = str(payload.get("target_sha") or "").strip().lower()
    mig = payload.get("migration_report") if isinstance(payload.get("migration_report"), dict) else {}
    source_sha = str(payload.get("source_sha") or mig.get("from_sha") or "").strip().lower()
    artifact_sha256 = str(payload.get("artifact_sha256") or "").strip().lower()
    if not (SHA40_RE.fullmatch(target_sha) and SHA40_RE.fullmatch(source_sha) and SHA256_RE.fullmatch(artifact_sha256)):
        return None

    run_id = str(payload.get("run_id") or "").strip()[:64]
    run_attempt_raw = payload.get("run_attempt")
    run_attempt = int(run_attempt_raw) if isinstance(run_attempt_raw, int) and run_attempt_raw >= 1 else 1
    artifact_name = str(payload.get("artifact_name") or "").strip()[:160]
    repo_slug = str(payload.get("repository") or OpsAutomationConfig.get_solo().ci_repo_slug or "").strip()[:160]
    raw_repo_id = payload.get("repository_id")
    repo_id = (
        int(raw_repo_id)
        if isinstance(raw_repo_id, int) and not isinstance(raw_repo_id, bool) and raw_repo_id > 0
        else None
    )

    pr_number_raw = payload.get("pr_number")
    pr_number = int(pr_number_raw) if isinstance(pr_number_raw, int) and pr_number_raw > 0 else None
    branch_name = str(payload.get("branch_name") or payload.get("head_branch") or "main").strip()[:160]
    title = str(
        payload.get("title")
        or (f"کاندید انتشار PR #{pr_number}" if pr_number else f"کاندید انتشار {target_sha[:12]}")
    ).strip()[:200]
    release_id = str(payload.get("release_id") or "").strip()[:120]
    change_summary = str(payload.get("change_summary") or payload.get("notes") or "").strip()[:2000]

    risk_level, release_track, risk_reasons = classify_release_risk(
        str(mig.get("level") or ""),
        changed_paths=payload.get("changed_paths") if isinstance(payload.get("changed_paths"), list) else None,
        changed_paths_truncated=bool(payload.get("changed_paths_truncated", False)),
        diff_ok=bool(payload.get("diff_ok", False)) if "diff_ok" in payload else bool(payload.get("changed_paths")),
        risk_profile=str(payload.get("risk_profile") or ""),
        risk_level_hint=str(payload.get("risk_level") or ""),
        risk_reasons=payload.get("risk_reasons") if isinstance(payload.get("risk_reasons"), list) else None,
    )
    downtime = str(payload.get("expected_downtime_text") or "نامشخص — برآورد زمان توقف ثبت نشده است").strip()[:160]
    artifact_url = str(payload.get("artifact_url") or "").strip()[:500] or None

    from django.db import transaction
    from . import engine_adapter as _engine

    lock_key = f"candidate:{repo_id or repo_slug}:{source_sha}:{target_sha}:{artifact_sha256}:{run_id}:{run_attempt}"
    with transaction.atomic():
        _engine._acquire_ops_serialization_lock(lock_key)
        qs = ReleaseCandidate.objects.select_for_update().filter(
            source_sha=source_sha,
            target_sha=target_sha,
            artifact_sha256=artifact_sha256,
            ci_run_id=run_id,
            ci_run_attempt=run_attempt,
            is_superseded_by_repo_change=False,
        )
        if repo_id is not None:
            qs = qs.filter(ci_repo_id=repo_id)
        elif repo_slug:
            qs = qs.filter(ci_repo_slug=repo_slug)
        existing = qs.order_by("-created_at").first()

        if existing is not None:
            # Never mutate terminal activated/rolled_back status back to candidate
            existing.title = existing.title or title
            existing.change_summary = change_summary or existing.change_summary
            existing.risk_level = risk_level
            existing.release_track = release_track
            existing.risk_reasons_json = risk_reasons
            existing.expected_downtime_text = downtime
            if artifact_name:
                existing.artifact_name = artifact_name
            if artifact_url:
                existing.artifact_url = artifact_url
            if release_id and not existing.release_id:
                existing.release_id = release_id
            existing.save(
                update_fields=[
                    "title",
                    "change_summary",
                    "risk_level",
                    "release_track",
                    "risk_reasons_json",
                    "expected_downtime_text",
                    "artifact_name",
                    "artifact_url",
                    "release_id",
                    "updated_at",
                ]
            )
            sync_candidate_ci(existing, evidence_payload=payload, source_override=source_override)
            return "updated", existing.pk

        cand = ReleaseCandidate.objects.create(
            title=title,
            pr_number=pr_number,
            branch_name=branch_name,
            ci_repo_id=repo_id,
            ci_repo_slug=repo_slug,
            ci_run_id=run_id,
            ci_run_attempt=run_attempt,
            artifact_name=artifact_name,
            source_sha=source_sha,
            target_sha=target_sha,
            artifact_sha256=artifact_sha256,
            release_id=release_id,
            change_summary=change_summary,
            risk_level=risk_level,
            release_track=release_track,
            risk_reasons_json=risk_reasons,
            expected_downtime_text=downtime,
            artifact_url=artifact_url,
            status=ReleaseCandidate.STATUS_READY,
            created_by=actor if getattr(actor, "is_authenticated", False) else None,
        )
        sync_candidate_ci(cand, evidence_payload=payload, source_override=source_override)
        return "created", cand.pk


def discover_github_candidates(
    actor=None,
    *,
    evidence_dir: str | Path | None = None,
    repo_slug: str | None = None,
) -> dict[str, Any]:
    """UX-05: Automatically discover and import policy-eligible release candidates.

    Sources, in order of authority:
    1. GitHub itself (``release-candidate.yml`` runs on ``main`` read through the REST API with the server's read-only
       token). Nothing here can be supplied by a pull request or a file on disk.
    2. Evidence bundles in ``RASTISI_CI_EVIDENCE_DIR`` (with ``RASTISI_CI_EVIDENCE_REQUIRE_HMAC`` these must carry a valid
       HMAC) and, in the isolated preview only, the synthetic preview fixtures.
    Never auto-merges or activates anything and fails closed if any SHA, artifact digest, or migration report is invalid.
    """
    config = OpsAutomationConfig.get_solo()
    expected_repo = (repo_slug or config.ci_repo_slug or "").strip()
    from . import engine_adapter as engine

    paths = engine.get_state_paths()
    ev_dir = _get_evidence_dir(evidence_dir)
    is_preview_fixture = False
    if ev_dir is None and paths["is_preview"]:
        preview_ev = paths["backup_state_dir"].parent / "ci_evidence"
        if preview_ev.is_dir():
            ev_dir = preview_ev
            is_preview_fixture = True

    discovered = 0
    updated = 0
    skipped = 0
    candidate_ids: list[int] = []
    api_note = ""

    def _count(result):
        nonlocal discovered, updated, skipped
        if result is None:
            skipped += 1
            return
        outcome, pk = result
        if outcome == "created":
            discovered += 1
        else:
            updated += 1
        candidate_ids.append(pk)

    github_attempted = False
    if not paths["is_preview"] and _github_token() and expected_repo:
        github_attempted = True
        payloads, reason = list_release_candidate_evidence(expected_repo)
        api_note = reason
        for api_payload in payloads:
            _count(_upsert_candidate_from_payload(api_payload, actor=actor, source_override="github_api"))

    if ev_dir is None and not github_attempted:
        return {
            "ok": False,
            "discovered": 0,
            "updated": 0,
            "skipped": 0,
            "candidates": [],
            "message": "نه توکن GitHub (RASTISI_GITHUB_TOKEN) و نه پوشه شواهد معتبر CI (RASTISI_CI_EVIDENCE_DIR) تنظیم شده است.",
        }

    require_hmac = _require_hmac_for_evidence_files() and not is_preview_fixture
    for json_file in sorted(ev_dir.glob("*.json")) if ev_dir is not None else []:
        try:
            payload = json.loads(json_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            skipped += 1
            continue
        if not isinstance(payload, dict):
            skipped += 1
            continue

        # Integrity, HMAC provenance & freshness gate (WP2 fail-closed)
        declared_ev_sha = str(payload.get("evidence_sha256") or "").strip().lower()
        if declared_ev_sha:
            if not SHA256_RE.fullmatch(declared_ev_sha) or compute_evidence_sha256(payload) != declared_ev_sha:
                skipped += 1
                continue

        disc_secret = _configured_ci_hmac_secret()
        if (disc_secret or require_hmac) and not is_preview_fixture:
            declared_hmac = str(payload.get("evidence_hmac_sha256") or "").strip().lower()
            expected_hmac = compute_evidence_hmac(payload, disc_secret) if disc_secret else ""
            if not disc_secret or not SHA256_RE.fullmatch(declared_hmac) or not hmac.compare_digest(declared_hmac, expected_hmac):
                skipped += 1
                continue

        gen_raw = str(payload.get("generated_at") or "").strip()
        if gen_raw and not is_preview_fixture:
            gen_dt = _parse_iso_utc(gen_raw)
            if gen_dt is None or (datetime.now(dt_timezone.utc) - gen_dt) > timedelta(hours=_configured_ci_max_age_hours()):
                skipped += 1
                continue

        # Policy gate: must match configured repository
        if expected_repo and str(payload.get("repository") or "").strip() != expected_repo:
            skipped += 1
            continue

        _count(_upsert_candidate_from_payload(payload, actor=actor, source_override="preview_synthetic" if is_preview_fixture else None))

    return {
        "ok": True,
        "discovered": discovered,
        "updated": updated,
        "skipped": skipped,
        "candidates": candidate_ids,
        "is_preview_fixture": is_preview_fixture,
        "message": (
            ("[فیکسچر شبیه‌سازی پیش‌نمایش] " if is_preview_fixture else "")
            + f"کشف خودکار انجام شد: {discovered} کاندید جدید، {updated} به‌روزرسانی، {skipped} مورد نامعتبر/ردشده."
            + (f" ({api_note})" if api_note else "")
        ),
    }


def sync_bug_fix_ci(
    bug: OpsBugReport,
    *,
    evidence_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """UX-16: Verify CI evidence for ``bug.fix_commit_sha`` without auto-closing the bug."""
    fix_sha = (bug.fix_commit_sha or "").strip().lower()
    if not SHA40_RE.fullmatch(fix_sha):
        return {
            "ok": False,
            "verified": False,
            "message": "برای بررسی CI، شناسه کامل ۴۰ کاراکتری کمیت اصلاح (fix_commit_sha) ثبت نشده است.",
        }

    config = OpsAutomationConfig.get_solo()
    payload = evidence_payload if evidence_payload is not None else _load_evidence_file(fix_sha)
    if payload is None:
        payload = _fetch_check_runs_for_bug_fix(config.ci_repo_slug, fix_sha)
    if payload is None:
        bug.fix_ci_verified = False
        bug.save(update_fields=["fix_ci_verified", "updated_at"])
        return {
            "ok": False,
            "verified": False,
            "message": "شواهد معتبر CI برای این کمیت اصلاح یافت نشد.",
        }

    jobs = payload.get("jobs") if isinstance(payload.get("jobs"), list) else []
    by_name = {str(j.get("name", "")): j for j in jobs if isinstance(j, dict)}
    all_required_ok = bool(jobs) and all(
        name in by_name
        and by_name[name].get("status") == "completed"
        and by_name[name].get("conclusion") == "success"
        for name in REQUIRED_CI_JOBS
    )
    run_url = str(payload.get("run_url") or "").strip()[:500] or None
    bug.fix_ci_verified = all_required_ok
    if run_url:
        bug.fix_ci_run_url = run_url
    # STRICT UX-16: NEVER auto-close bug.status merely because CI passed or fix was claimed.
    bug.save(update_fields=["fix_ci_verified", "fix_ci_run_url", "updated_at"])
    return {
        "ok": all_required_ok,
        "verified": all_required_ok,
        "run_url": run_url or "",
        "message": (
            "تمام ۱۰ جاب الزامی CI برای کمیت اصلاح تأیید شدند (بستن نهایی همچنان نیازمند راستی‌آزمایی مالک است)."
            if all_required_ok
            else "تمام ۱۰ جاب الزامی CI برای کمیت اصلاح هنوز تأیید نشده‌اند."
        ),
    }


def _download_release_artifact_from_actions(candidate: ReleaseCandidate, trusted_dir: Path, expected_sha256: str, *, repo_override: str | None = None) -> dict[str, Any]:
    """Fetch ``release-<sha>`` from the candidate's Actions run, verify it, and place the tarball in ``trusted_dir``."""
    config = OpsAutomationConfig.get_solo()
    repo = (repo_override or config.ci_repo_slug or "").strip()
    run_id = int((candidate.ci_run_id or "0").strip() or 0)
    fail = lambda cat, msg: {"ok": False, "error_category": cat, "artifact_path": "", "message": msg}  # noqa: E731
    if not REPO_SLUG_RE.fullmatch(repo):
        return fail("invalid_repository", "نام مخزن GitHub نامعتبر است.")
    tarball_name = f"rastisi-{candidate.target_sha[:12]}.tar.gz"
    try:
        artifacts = _gh_paginate(f"/repos/{repo}/actions/runs/{run_id}/artifacts", "artifacts", pages=2)
        wanted = f"release-{candidate.target_sha}"
        match = next((a for a in artifacts if a.get("name") == wanted and not a.get("expired")
                      and int(((a.get("workflow_run") or {}).get("id")) or 0) == run_id), None)
        if match is None:
            return fail("artifact_not_found", "بستهٔ release-<sha> در اجرای CI این کاندید یافت نشد یا منقضی شده است.")
        declared = str(match.get("digest") or "").lower()
        if not declared.startswith("sha256:") or not SHA256_RE.fullmatch(declared[7:]):
            return fail("artifact_digest_missing", "GitHub اثرانگشت بسته را گزارش نکرده است؛ دریافت مسدود شد.")
        trusted_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=str(trusted_dir), prefix=".dl-", suffix=".zip", delete=False) as tmp_zip:
            zip_path = Path(tmp_zip.name)
            actual_zip, _ = _gh_download(f"/repos/{repo}/actions/artifacts/{int(match['id'])}/zip", tmp_zip, max_bytes=MAX_RELEASE_ARTIFACT_BYTES)
        try:
            if actual_zip != declared[7:]:
                return fail("artifact_zip_digest_mismatch", "اثرانگشت فایل zip دریافتی با گزارش GitHub منطبق نیست.")
            member = f"{tarball_name}"
            with zipfile.ZipFile(zip_path) as zf:
                infos = {i.filename: i for i in zf.infolist()}
                # build_release uploads dist/ itself: the tarball sits at the archive root, next to its .sha256 and the report
                if member not in infos or infos[member].is_dir() or infos[member].file_size > MAX_RELEASE_ARTIFACT_BYTES:
                    return fail("artifact_member_missing", "فایل tar.gz مورد انتظار داخل بستهٔ GitHub یافت نشد.")
                digest = hashlib.sha256()
                part = trusted_dir / f".{tarball_name}.part"
                with zf.open(infos[member]) as src, part.open("wb") as dst:
                    for chunk in iter(lambda: src.read(1024 * 1024), b""):
                        digest.update(chunk)
                        dst.write(chunk)
            if digest.hexdigest() != expected_sha256:
                part.unlink(missing_ok=True)
                return fail("artifact_sha256_mismatch", f"عدم انطباق SHA-256 بسته (انتظار {expected_sha256[:12]}، دریافت {digest.hexdigest()[:12]}).")
            dest = trusted_dir / tarball_name
            os.replace(part, dest)
        finally:
            zip_path.unlink(missing_ok=True)
    except (GitHubAPIError, zipfile.BadZipFile, OSError) as exc:
        return fail("artifact_download_failed", f"خطا در دریافت بسته از GitHub: {type(exc).__name__}: {exc}"[:240])
    return {
        "ok": True,
        "artifact_path": str(dest.resolve()),
        "artifact_sha256": expected_sha256,
        "message": f"بسته انتشار از اجرای CI گیت‌هاب دریافت و دو بار راستی‌آزمایی شد ({dest.name}).",
    }


def artifact_download_possible(candidate: ReleaseCandidate) -> bool:
    """True when the worker could fetch this candidate's artifact from its GitHub Actions run."""
    return bool(_github_token()) and (candidate.ci_run_id or "").strip().isdigit() and bool(_trusted_artifacts_dir())


def _trusted_artifacts_dir() -> Path | None:
    raw_dir = getattr(settings, "RASTISI_RELEASE_ARTIFACTS_DIR", None) or os.environ.get("RASTISI_RELEASE_ARTIFACTS_DIR") or ""
    if str(raw_dir).strip():
        return Path(str(raw_dir)).resolve()
    ev_dir = _get_evidence_dir(None)
    if ev_dir is not None and (ev_dir.parent / "ci_artifacts").is_dir():
        return (ev_dir.parent / "ci_artifacts").resolve()
    return None


def acquire_and_verify_release_artifact(
    candidate: ReleaseCandidate,
    *,
    artifacts_dir: str | Path | None = None,
    allow_download: bool = True,
) -> dict[str, Any]:
    """Locate or download candidate release tarball and verify its exact 64-hex SHA-256 (AUTO-01).

    Fails closed on missing artifact, path traversal outside trusted directory,
    untrusted URL scheme, or SHA-256 mismatch.
    """
    import hashlib as _hl

    expected_sha256 = (candidate.artifact_sha256 or "").strip().lower()
    if not SHA256_RE.fullmatch(expected_sha256):
        return {
            "ok": False,
            "error_category": "invalid_artifact_sha256",
            "artifact_path": "",
            "message": "اثرانگشت SHA-256 بسته نامعتبر است؛ دریافت بسته مسدود شد.",
        }

    raw_dir = (
        artifacts_dir
        or getattr(settings, "RASTISI_RELEASE_ARTIFACTS_DIR", None)
        or os.environ.get("RASTISI_RELEASE_ARTIFACTS_DIR")
        or ""
    )
    trusted_dir = Path(str(raw_dir)).resolve() if str(raw_dir).strip() else None

    if trusted_dir is None:
        ev_dir = _get_evidence_dir(None)
        if ev_dir is not None and (ev_dir.parent / "ci_artifacts").is_dir():
            trusted_dir = (ev_dir.parent / "ci_artifacts").resolve()

    def _hash_file(fpath: Path) -> str:
        h = _hl.sha256()
        with fpath.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()

    # 1. Check trusted local artifacts directory by exact SHA-256 or target_sha filename
    if trusted_dir is not None and trusted_dir.is_dir():
        candidates_to_check = [
            trusted_dir / f"{candidate.target_sha}.tar.gz",
            trusted_dir / f"rastisi-{candidate.target_sha[:12]}.tar.gz",
            trusted_dir / f"{expected_sha256}.tar.gz",
        ]
        for fpath in list(candidates_to_check) + sorted(trusted_dir.glob("*.tar.gz")):
            if not fpath.is_file():
                continue
            resolved = fpath.resolve()
            if trusted_dir not in resolved.parents and resolved != trusted_dir:
                continue
            if _hash_file(resolved) == expected_sha256:
                return {
                    "ok": True,
                    "artifact_path": str(resolved),
                    "artifact_sha256": expected_sha256,
                    "message": f"بسته انتشار در مسیر معتبر یافت و اثرانگشت SHA-256 تأیید شد ({resolved.name}).",
                }

    # 2. Download the exact release artifact GitHub built for this candidate's CI run, then verify it twice:
    #    the zip against the digest GitHub reports, and the tarball inside against the digest the candidate is bound to.
    if allow_download and trusted_dir is not None and _github_token() and (candidate.ci_run_id or "").strip().isdigit():
        return _download_release_artifact_from_actions(candidate, trusted_dir, expected_sha256)

    return {
        "ok": False,
        "error_category": "artifact_not_found",
        "artifact_path": "",
        "message": "فایل بسته انتشار با اثرانگشت SHA-256 منطبق در مسیر معتبر یافت نشد (RASTISI_RELEASE_ARTIFACTS_DIR).",
    }


class GitHubDispatchError(GitHubAPIError):
    """Raised on workflow_dispatch failures with safe structured error code (never contains secrets)."""

    def __init__(self, message: str, *, error_code: str = "github_dispatch_error", http_status: int | None = None, ambiguous: bool = False):
        super().__init__(message)
        self.error_code = error_code
        self.http_status = http_status
        self.ambiguous = ambiguous


def _gh_post_json(path_or_url: str, payload: dict[str, Any], *, token: str, timeout: int = 20) -> tuple[int, Any]:
    """POST JSON to https://api.github.com only with explicit token and no redirect following."""
    if not token:
        raise GitHubDispatchError(
            "توکن مجزا برای شروع ساخت بسته (RASTISI_GITHUB_DISPATCH_TOKEN) روی سرور تنظیم نشده است.",
            error_code="missing_dispatch_token",
        )
    body = json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    req = urllib.request.Request(
        _gh_url(path_or_url),
        data=body,
        method="POST",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "RastiSi-OpsCenter/1.0",
        },
    )
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=timeout) as resp:
            status_code = int(getattr(resp, "status", 200) or 200)
            raw = resp.read(MAX_JSON_BYTES + 1)
    except urllib.error.HTTPError as exc:
        code = int(exc.code)
        if code == 401:
            raise GitHubDispatchError("توکن ارسال درخواست ساخت نامعتبر یا منقضی است (HTTP 401).", error_code="github_http_401", http_status=code) from None
        if code == 403:
            raise GitHubDispatchError("توکن فاقد مجوز Actions برای ارسال درخواست ساخت روی این مخزن است (HTTP 403).", error_code="github_http_403", http_status=code) from None
        if code == 404:
            raise GitHubDispatchError("گردش‌کار release-candidate.yml یا مخزن هدف در GitHub یافت نشد (HTTP 404).", error_code="github_http_404", http_status=code) from None
        if code == 422:
            raise GitHubDispatchError("ورودی‌های ارسال‌شده به گردش‌کار release-candidate.yml توسط GitHub رد شد (HTTP 422).", error_code="github_http_422", http_status=code) from None
        if code == 429:
            raise GitHubDispatchError("محدودیت نرخ درخواست GitHub API فعال شده است (HTTP 429)؛ لطفاً چند لحظه بعد دوباره بررسی کنید.", error_code="github_rate_limited", http_status=code) from None
        if code >= 500:
            raise GitHubDispatchError(
                f"پاسخ خطای موقت سرور GitHub (HTTP {code})؛ برای جلوگیری از ساخت تکراری، ابتدا وضعیت اجرا را همگام‌سازی کنید.",
                error_code=f"github_http_{code}",
                http_status=code,
                ambiguous=True,
            ) from None
        raise GitHubDispatchError(f"درخواست ساخت توسط GitHub رد شد (HTTP {code}).", error_code=f"github_http_{code}", http_status=code) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise GitHubDispatchError(
            f"ارتباط با GitHub پس از ارسال درخواست نامشخص ماند ({type(exc).__name__})؛ برای جلوگیری از ساخت تکراری ابتدا همگام‌سازی کنید.",
            error_code="github_network_ambiguous",
            ambiguous=True,
        ) from None
    if not raw:
        return status_code, None
    if len(raw) > MAX_JSON_BYTES:
        return status_code, None
    try:
        return status_code, json.loads(raw.decode("utf-8"))
    except ValueError:
        return status_code, None


def _build_request_idempotency_key(repo_id: int | None, repo_slug: str, source_sha: str, target_sha: str, attempt_epoch: int = 1) -> str:
    anchor = str(repo_id) if repo_id else repo_slug.lower()
    raw = f"rc-build:{anchor}:{source_sha}:{target_sha}:v{attempt_epoch}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:64]


def _resolve_active_repo_slug(build_req: ReleaseBuildRequest) -> str:
    """Resolve current repository slug when the same repo_id was renamed, while keeping repo_id immutable."""
    config = OpsAutomationConfig.get_solo()
    if (
        build_req.repo_id
        and config.ci_repo_id
        and int(config.ci_repo_id) == int(build_req.repo_id)
        and REPO_SLUG_RE.fullmatch((config.ci_repo_slug or "").strip())
    ):
        return config.ci_repo_slug.strip()
    return build_req.repo_slug


def _list_recent_dispatch_runs(repo_slug: str, *, expected_repo_id: int | None = None) -> list[dict[str, Any]]:
    """List recent Release candidate workflow_dispatch runs on main (any status: queued, in_progress, completed)."""
    runs = _gh_paginate(
        f"/repos/{repo_slug}/actions/workflows/{RELEASE_CANDIDATE_WORKFLOW_FILE}/runs"
        "?event=workflow_dispatch&branch=main&exclude_pull_requests=true",
        "workflow_runs",
        pages=1,
    )
    keep = []
    for run in runs:
        run_repo_id = int(((run.get("repository") or {}).get("id")) or 0) or None
        head_repo_id = int(((run.get("head_repository") or {}).get("id")) or 0) or None
        if expected_repo_id is not None:
            repo_ok = run_repo_id == int(expected_repo_id)
            head_ok = head_repo_id == int(expected_repo_id)
        else:
            repo_ok = str((run.get("repository") or {}).get("full_name") or "").lower() == repo_slug.lower()
            head_ok = str((run.get("head_repository") or {}).get("full_name") or "").lower() == repo_slug.lower()
        if (
            run.get("path") == RELEASE_CANDIDATE_WORKFLOW_PATH
            and run.get("event") == "workflow_dispatch"
            and run.get("head_branch") == "main"
            and repo_ok
            and head_ok
        ):
            keep.append(run)
    keep.sort(key=lambda r: (str(r.get("created_at") or ""), int(r.get("id") or 0)), reverse=True)
    return keep


def _correlate_dispatched_run(
    build_req: ReleaseBuildRequest,
    *,
    effective_repo_slug: str | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str]:
    """Bind only the exact persisted UUID echoed by the reviewed workflow.

    Legacy/manual runs without the UUID are discoverable as candidates, but
    never prove that this particular dispatch request succeeded.
    """
    if not _github_token():
        return None, None, "missing_read_token"
    repo_slug = effective_repo_slug or _resolve_active_repo_slug(build_req)
    runs = _list_recent_dispatch_runs(repo_slug, expected_repo_id=build_req.repo_id)
    already_bound_ids = set(
        ReleaseBuildRequest.objects.exclude(pk=build_req.pk)
        .exclude(github_run_id="")
        .values_list("github_run_id", flat=True)
    )
    candidates = [
        run for run in runs
        if _parse_candidate_title(run) == (build_req.target_sha, build_req.request_uuid)
        and str(run.get("id") or "").isdigit()
        and str(run["id"]) not in already_bound_ids
        and (not build_req.dispatched_at or (
            _parse_iso_utc(str(run.get("created_at") or "")) is not None
            and _parse_iso_utc(str(run["created_at"])) >= build_req.dispatched_at - timedelta(seconds=15)
        ))
    ]
    if len(candidates) > 1:
        return None, None, "ambiguous"
    if not candidates:
        return None, None, "not_found"
    return candidates[0], None, "matched"


def enqueue_release_candidate_build(
    actor,
    *,
    source_sha: str,
    target_sha: str,
    ahead_commits_count: int | None = None,
) -> dict[str, Any]:
    """Web-safe step 1: verify live repo identity and enqueue a durable ReleaseBuildRequest (ZERO write token).

    Strictly fail-closed:
    - Web process NEVER holds or uses RASTISI_GITHUB_DISPATCH_TOKEN (B03).
    - Verifies live numeric repo ID from GitHub API against RASTISI_TRUSTED_GITHUB_REPO_ID (B07).
    - Uses pg_advisory_xact_lock + OpsAutomationConfig serialization lock inside transaction.atomic()
      with zero IntegrityError recovery inside atomic() (B06).
    """
    from django.db import transaction
    from . import engine_adapter as _engine

    src = (source_sha or "").strip().lower()
    tgt = (target_sha or "").strip().lower()
    if not SHA40_RE.fullmatch(src) or not SHA40_RE.fullmatch(tgt):
        return {
            "ok": False,
            "error_code": "invalid_sha",
            "message": "شناسه SHA مبدأ یا مقصد معتبر نیست (باید ۴۰ کاراکتر هگزادسیمال باشد).",
        }
    if src == tgt:
        return {
            "ok": False,
            "error_code": "already_up_to_date",
            "message": "نسخه فعال با آخرین وضعیت شاخه main برابر است؛ ساخت بسته تکراری عادی انجام نشد.",
        }

    config = OpsAutomationConfig.get_solo()
    repo_slug = (config.ci_repo_slug or "").strip()
    if not REPO_SLUG_RE.fullmatch(repo_slug):
        return {
            "ok": False,
            "error_code": "invalid_repo_slug",
            "message": "نام مخزن GitHub در تنظیمات مرکز عملیات معتبر نیست.",
        }

    if not is_github_dispatch_configured():
        return {
            "ok": False,
            "error_code": "missing_dispatch_token",
            "message": (
                "مسیر مجزای ارسال درخواست ساخت بسته در اجراکننده (ops-dispatch.env) فعال نشده است. "
                "توکن فقط‌خواندنی وب برای ارسال درخواست ساخت استفاده نمی‌شود."
            ),
        }

    # B07: Independently fetch live numeric repo ID from GitHub API and match server anchor BEFORE queueing.
    id_ok, live_repo_id, live_slug, err_code, err_msg = _verify_live_github_repo_identity(
        repo_slug,
        expected_repo_id=config.ci_repo_id,
        required_in_production=True,
    )
    if not id_ok or live_repo_id is None:
        return {"ok": False, "error_code": err_code, "message": err_msg}

    workflow_url = f"https://github.com/{live_slug}/actions/workflows/{RELEASE_CANDIDATE_WORKFLOW_FILE}"
    lock_key = f"build_request:{live_repo_id}:{src}:{tgt}"

    with transaction.atomic():
        _engine._acquire_ops_serialization_lock(lock_key)
        existing_active = (
            ReleaseBuildRequest.objects.select_for_update()
            .filter(
                repo_id=live_repo_id,
                source_sha=src,
                target_sha=tgt,
                status__in=(*ReleaseBuildRequest.ACTIVE_STATUSES, ReleaseBuildRequest.STATUS_AMBIGUOUS),
            )
            .order_by("-id")
            .first()
        )
        if existing_active is not None:
            if existing_active.status == ReleaseBuildRequest.STATUS_AMBIGUOUS:
                return {
                    "ok": False,
                    "reused": True,
                    "build_request": existing_active,
                    "error_code": "ambiguous_existing_request",
                    "message": (
                        f"درخواست ساخت #{existing_active.pk} برای همین نسخه در وضعیت نامعلوم قرار دارد؛ "
                        "برای جلوگیری از ساخت تکراری، ابتدا دکمه «بررسی و همگام‌سازی» را بزنید."
                    ),
                }
            return {
                "ok": True,
                "reused": True,
                "build_request": existing_active,
                "message": f"درخواست ساخت فعال #{existing_active.pk} برای این نسخه از قبل ثبت شده است و همان پیگیری می‌شود.",
            }

        prior_count = ReleaseBuildRequest.objects.filter(
            repo_id=live_repo_id, source_sha=src, target_sha=tgt
        ).count()
        idem_key = _build_request_idempotency_key(live_repo_id, live_slug, src, tgt, attempt_epoch=prior_count + 1)
        build_req = ReleaseBuildRequest.objects.create(
            idempotency_key=idem_key,
            repo_id=live_repo_id,
            repo_slug=live_slug,
            workflow_path=RELEASE_CANDIDATE_WORKFLOW_PATH,
            git_ref="main",
            source_sha=src,
            target_sha=tgt,
            ahead_commits_count=ahead_commits_count,
            status=ReleaseBuildRequest.STATUS_REQUESTED,
            github_workflow_url=workflow_url,
            status_message="درخواست ساخت بسته در صف اجراکننده مجزا (Ops Worker) ثبت شد و به‌زودی به GitHub ارسال می‌شود.",
            requested_by=actor if getattr(actor, "is_authenticated", False) else None,
        )

    return {
        "ok": True,
        "reused": False,
        "build_request": build_req,
        "message": build_req.status_message,
    }


def execute_pending_build_dispatch(build_req_or_pk: ReleaseBuildRequest | int) -> dict[str, Any]:
    """Worker-only step 2: atomically claim a STATUS_REQUESTED build request and POST workflow_dispatch to GitHub.

    Security & concurrency invariants:
    - Reads isolated dispatch token from worker-only env/file (B03).
    - Re-verifies live GitHub numeric repository ID against server anchor before POST (B07).
    - Claims requested -> dispatched BEFORE network POST so a worker crash mid-POST NEVER leaves a stuck
      'requested' row or causes blind duplicate dispatches (B06).
    - On HTTP 204 without workflow_run_id, stays 'dispatched' and waits for deterministic evidence (B05).
    """
    from django.db import transaction

    pk = build_req_or_pk.pk if isinstance(build_req_or_pk, ReleaseBuildRequest) else int(build_req_or_pk)
    now = timezone.now()

    with transaction.atomic():
        locked = ReleaseBuildRequest.objects.select_for_update().filter(pk=pk).first()
        if locked is None:
            return {"ok": False, "error_code": "not_found", "message": "درخواست ساخت یافت نشد."}
        if locked.status != ReleaseBuildRequest.STATUS_REQUESTED:
            return {
                "ok": not locked.is_terminal or locked.status == ReleaseBuildRequest.STATUS_VERIFIED,
                "reused": True,
                "build_request": locked,
                "message": locked.status_message,
            }
        locked.status = ReleaseBuildRequest.STATUS_DISPATCHED
        locked.dispatched_at = now
        locked.status_message = "اجراکننده مجزا در حال ارسال درخواست ساخت به گردش‌کار رسمی GitHub است..."
        locked.save(update_fields=["status", "dispatched_at", "status_message", "updated_at"])
        build_req = locked

    def _finish_failed(err_code: str, msg: str, *, ambiguous: bool = False) -> dict[str, Any]:
        done_at = timezone.now()
        with transaction.atomic():
            row = ReleaseBuildRequest.objects.select_for_update().get(pk=pk)
            if not row.is_terminal and not row.github_run_id:
                row.last_error_code = err_code
                row.status_message = msg
                if ambiguous:
                    row.status = ReleaseBuildRequest.STATUS_AMBIGUOUS
                else:
                    row.status = ReleaseBuildRequest.STATUS_FAILED
                    row.completed_at = done_at
                row.save(update_fields=["last_error_code", "status_message", "status", "completed_at", "updated_at"])
            return {
                "ok": False,
                "reused": False,
                "build_request": row,
                "error_code": err_code,
                "message": row.status_message,
            }

    if not is_github_dispatch_configured():
        return _finish_failed("dispatch_disabled", "ارسال درخواست ساخت غیرفعال است.")
    effective_slug = _resolve_active_repo_slug(build_req)
    id_ok, live_repo_id, live_slug, err_code, err_msg = _verify_live_github_repo_identity(
        effective_slug,
        expected_repo_id=build_req.repo_id,
        required_in_production=True,
    )
    if not id_ok or live_repo_id is None:
        return _finish_failed(err_code, err_msg, ambiguous=False)

    dispatch_token = _github_dispatch_token()
    if not dispatch_token:
        return _finish_failed(
            "missing_dispatch_token",
            "توکن مجزا برای ارسال درخواست ساخت (ops-dispatch.env / RASTISI_GITHUB_DISPATCH_TOKEN) در اجراکننده تنظیم نشده است.",
            ambiguous=False,
        )

    dispatch_payload = {
        "ref": "main",
        "inputs": {
            "sha": build_req.target_sha,
            "from_sha": build_req.source_sha,
            "request_id": build_req.request_uuid,
        },
        "return_run_details": True,
    }
    if not is_github_dispatch_configured():
        return _finish_failed("dispatch_disabled", "ارسال درخواست ساخت غیرفعال است.")
    try:
        status_code, resp_data = _gh_post_json(
            f"/repos/{live_slug}/actions/workflows/{RELEASE_CANDIDATE_WORKFLOW_FILE}/dispatches",
            dispatch_payload,
            token=dispatch_token,
        )
    except GitHubDispatchError as exc:
        return _finish_failed(exc.error_code, str(exc), ambiguous=exc.ambiguous)

    run_id_val = ""
    run_url_val = ""
    if isinstance(resp_data, dict):
        raw_rid = resp_data.get("workflow_run_id") or resp_data.get("id")
        if raw_rid and str(raw_rid).isdigit():
            run_id_val = str(raw_rid)
        raw_url = str(resp_data.get("html_url") or "").strip()
        if run_id_val:
            run_url_val = f"https://github.com/{live_slug}/actions/runs/{run_id_val}"

    with transaction.atomic():
        row = ReleaseBuildRequest.objects.select_for_update().get(pk=pk)
        if not row.is_terminal and not row.github_run_id:
            row.repo_slug = live_slug
            row.repo_id = live_repo_id
            if run_id_val:
                row.github_run_id = run_id_val
                row.github_run_url = run_url_val
                row.status = ReleaseBuildRequest.STATUS_QUEUED
                row.status_message = f"ساخت بسته با شناسه یکتای اجرای #{run_id_val} در GitHub ثبت و در صف اجرا قرار گرفت."
            else:
                row.status = ReleaseBuildRequest.STATUS_DISPATCHED
                row.status_message = (
                    "درخواست ساخت بسته به GitHub ارسال شد (HTTP 204 بدون شناسه یکتا)؛ "
                    "اتصال صرفاً پس از راستی‌آزمایی قطعی شواهد کامل انجام می‌شود."
                )
            row.save(
                update_fields=[
                    "repo_slug",
                    "repo_id",
                    "github_run_id",
                    "github_run_url",
                    "status",
                    "status_message",
                    "updated_at",
                ]
            )
        build_req = row

    return {
        "ok": True,
        "reused": False,
        "build_request": build_req,
        "http_status": status_code,
        "message": build_req.status_message,
    }


def dispatch_release_candidate_build(
    actor,
    *,
    source_sha: str,
    target_sha: str,
    ahead_commits_count: int | None = None,
) -> dict[str, Any]:
    """Convenience wrapper for worker/internal callers: enqueue + immediately execute dispatch."""
    enq = enqueue_release_candidate_build(
        actor,
        source_sha=source_sha,
        target_sha=target_sha,
        ahead_commits_count=ahead_commits_count,
    )
    if not enq.get("ok") or enq.get("reused"):
        return enq
    return execute_pending_build_dispatch(enq["build_request"])


def reconcile_build_request(build_req: ReleaseBuildRequest, *, actor=None) -> dict[str, Any]:
    """Independently query GitHub API, verify deterministic provenance + CI/artifact/migration evidence, and upsert candidate.

    NEVER trusts an operator button click ('بسته سبز شد؛ بررسی و ادامه') as proof of success.
    NEVER regresses a terminal ReleaseBuildRequest back to an active/running status (B06).
    Always fails closed on missing/invalid/expired evidence, ambiguous correlation, wrong repo/ref/SHA/attempt/workflow,
    or incomplete jobs (B05, B07).
    """
    from django.db import transaction

    now = timezone.now()
    fresh = ReleaseBuildRequest.objects.select_related("release_candidate").get(pk=build_req.pk)
    if fresh.is_terminal:
        return {
            "ok": fresh.status == ReleaseBuildRequest.STATUS_VERIFIED,
            "verified": fresh.status == ReleaseBuildRequest.STATUS_VERIFIED and bool(fresh.release_candidate_id),
            "status": fresh.status,
            "build_request": fresh,
            "candidate": fresh.release_candidate,
            "message": fresh.status_message or "این درخواست ساخت به وضعیت نهایی رسیده است.",
        }

    if fresh.status == ReleaseBuildRequest.STATUS_REQUESTED:
        return {
            "ok": True,
            "verified": False,
            "status": fresh.status,
            "build_request": fresh,
            "message": fresh.status_message or "درخواست ساخت در صف اجراکننده مجزا قرار دارد و هنوز ارسال نشده است.",
        }

    if not _github_token():
        return {
            "ok": False,
            "verified": False,
            "status": fresh.status,
            "build_request": fresh,
            "error_code": "missing_read_token",
            "message": "توکن فقط‌خواندنی GitHub (RASTISI_GITHUB_TOKEN) برای راستی‌آزمایی مستقل روی سرور تنظیم نشده است.",
        }

    try:
        trusted_anchor = _trusted_server_repo_id(required_in_production=True)
    except TrustedRepoAnchorError as exc:
        return {
            "ok": False,
            "verified": False,
            "status": fresh.status,
            "build_request": fresh,
            "error_code": "missing_trusted_repo_anchor",
            "message": str(exc),
        }

    def _commit_update(**fields) -> ReleaseBuildRequest:
        with transaction.atomic():
            row = ReleaseBuildRequest.objects.select_for_update().get(pk=fresh.pk)
            if row.is_terminal or row.updated_at != fresh.updated_at:
                return row
            row.poll_attempts = (row.poll_attempts or 0) + 1
            row.last_polled_at = now
            update_cols = ["poll_attempts", "last_polled_at", "updated_at"]
            for k, v in fields.items():
                setattr(row, k, v)
                if k not in update_cols:
                    update_cols.append(k)
            row.save(update_fields=update_cols)
            return row

    if trusted_anchor is not None and fresh.repo_id is not None and int(fresh.repo_id) != int(trusted_anchor):
        row = _commit_update(
            status=ReleaseBuildRequest.STATUS_INVALID_EVIDENCE,
            last_error_code="trusted_repo_anchor_mismatch",
            status_message=f"شناسه مخزن درخواست ({fresh.repo_id}) با شناسه مورداعتماد سرور ({trusted_anchor}) منطبق نیست.",
            completed_at=now,
        )
        return {"ok": False, "verified": False, "status": row.status, "build_request": row, "message": row.status_message}

    effective_slug = _resolve_active_repo_slug(fresh)
    run_obj: dict[str, Any] | None = None
    pre_verified_ev: dict[str, Any] | None = None
    try:
        if not fresh.github_run_id:
            matched, ev_from_corr, corr_state = _correlate_dispatched_run(fresh, effective_repo_slug=effective_slug)
            if corr_state == "ambiguous":
                row = _commit_update(
                    status=ReleaseBuildRequest.STATUS_AMBIGUOUS,
                    last_error_code="ambiguous_run_correlation",
                    status_message=(
                        "چند اجرای همزمان یا غیرقطعی برای همین SHA بدون شناسه متمایز یافت شد؛ "
                        "برای حفظ ایمنی، اتصال خودکار متوقف شد (fail-closed)."
                    ),
                )
                return {"ok": False, "verified": False, "status": row.status, "build_request": row, "message": row.status_message}
            if corr_state == "source_sha_mismatch":
                row = _commit_update(
                    status=ReleaseBuildRequest.STATUS_AMBIGUOUS,
                    last_error_code="source_sha_mismatch",
                    status_message=(
                        "اجرای یافت‌شده در GitHub دارای SHA مبدأ متفاوت از این درخواست است؛ اتصال خودکار مسدود شد (fail-closed)."
                    ),
                )
                return {"ok": False, "verified": False, "status": row.status, "build_request": row, "message": row.status_message}
            if matched is None:
                ref_dt = fresh.dispatched_at or fresh.created_at
                elapsed_min = ((now - ref_dt).total_seconds() / 60.0) if ref_dt else 0
                if elapsed_min > 10 and fresh.status != ReleaseBuildRequest.STATUS_AMBIGUOUS:
                    row = _commit_update(
                        status=ReleaseBuildRequest.STATUS_AMBIGUOUS,
                        last_error_code="run_id_timeout",
                        status_message=(
                            "بیش از ۱۰ دقیقه از ارسال درخواست گذشته اما اجرای قطعی متناظر در GitHub یافت نشد؛ "
                            "وضعیت نامعلوم ثبت شد. پیش از تلاش مجدد صفحه Actions را بررسی کنید."
                        ),
                    )
                else:
                    msg = (
                        "اجرای بدون شناسه یکتا هنوز کامل نشده است؛ اتصال صرفاً پس از دریافت شواهد قطعی انجام می‌شود."
                        if corr_state == "pending_deterministic_evidence"
                        else "درخواست ثبت شد، منتظر دریافت شواهد قطعی اجرا در GitHub..."
                    )
                    row = _commit_update(status_message=msg)
                return {"ok": True, "verified": False, "status": row.status, "build_request": row, "message": row.status_message}
            run_obj = matched
            pre_verified_ev = ev_from_corr
            resolved_run_id = str(run_obj.get("id") or "")
            resolved_run_attempt = int(run_obj.get("run_attempt") or 1)
            resolved_run_url = f"https://github.com/{effective_slug}/actions/runs/{resolved_run_id}"
        else:
            run_obj = _gh_get_json(f"/repos/{effective_slug}/actions/runs/{fresh.github_run_id}")
            resolved_run_id = fresh.github_run_id
            resolved_run_attempt = int(run_obj.get("run_attempt") or fresh.github_run_attempt or 1)
            resolved_run_url = f"https://github.com/{effective_slug}/actions/runs/{resolved_run_id}"
    except GitHubAPIError as exc:
        err_msg = str(exc)
        err_code = "github_rate_limited" if "429" in err_msg else "github_api_error"
        row = _commit_update(
            last_error_code=err_code,
            status_message=f"خطای موقت در استعلام وضعیت از GitHub ({err_msg})؛ وضعیت بدون تغییر حفظ شد.",
        )
        return {"ok": False, "verified": False, "status": row.status, "build_request": row, "error_code": err_code, "message": row.status_message}

    # Verify strict run identity provenance (repo_id immutable even across rename)
    run_repo_id = int(((run_obj.get("repository") or {}).get("id")) or 0) or None
    head_repo_id = int(((run_obj.get("head_repository") or {}).get("id")) or 0) or None
    if (
        _parse_candidate_title(run_obj) != (fresh.target_sha, fresh.request_uuid)
        or run_obj.get("path") != RELEASE_CANDIDATE_WORKFLOW_PATH
        or run_obj.get("event") != "workflow_dispatch"
        or run_obj.get("head_branch") != "main"
        or (fresh.repo_id and (run_repo_id is None or run_repo_id != int(fresh.repo_id)))
        or (fresh.repo_id and (head_repo_id is None or head_repo_id != int(fresh.repo_id)))
    ):
        row = _commit_update(
            status=ReleaseBuildRequest.STATUS_INVALID_EVIDENCE,
            last_error_code="run_provenance_mismatch",
            status_message="مشخصات اجرا (شناسه مخزن، شاخه main، یا مسیر گردش‌کار release-candidate.yml) منطبق نیست؛ شواهد رد شد.",
            completed_at=now,
        )
        return {"ok": False, "verified": False, "status": row.status, "build_request": row, "message": row.status_message}

    gh_status = str(run_obj.get("status") or "").lower()
    gh_conclusion = str(run_obj.get("conclusion") or "").lower()

    if gh_status in ("queued", "waiting", "pending", "requested"):
        row = _commit_update(
            repo_slug=effective_slug,
            github_run_id=resolved_run_id,
            github_run_attempt=resolved_run_attempt,
            github_run_url=resolved_run_url,
            status=ReleaseBuildRequest.STATUS_QUEUED,
            last_error_code="",
            status_message=f"اجرای #{resolved_run_id} (تلاش #{resolved_run_attempt}) در صف Runner گیت‌هاب قرار دارد.",
        )
        return {"ok": True, "verified": False, "status": row.status, "build_request": row, "message": row.status_message}

    if gh_status == "in_progress":
        row = _commit_update(
            repo_slug=effective_slug,
            github_run_id=resolved_run_id,
            github_run_attempt=resolved_run_attempt,
            github_run_url=resolved_run_url,
            status=ReleaseBuildRequest.STATUS_IN_PROGRESS,
            last_error_code="",
            status_message=f"اجرای #{resolved_run_id} (تلاش #{resolved_run_attempt}) در حال ساخت بسته و اجرای تست‌های CI در GitHub است.",
        )
        return {"ok": True, "verified": False, "status": row.status, "build_request": row, "message": row.status_message}

    if gh_status != "completed":
        row = _commit_update(
            status=ReleaseBuildRequest.STATUS_AMBIGUOUS,
            last_error_code="unknown_run_status",
            status_message=f"وضعیت ناشناخته از GitHub دریافت شد ({gh_status or 'empty'}).",
        )
        return {"ok": False, "verified": False, "status": row.status, "build_request": row, "message": row.status_message}

    if gh_conclusion == "cancelled":
        row = _commit_update(
            repo_slug=effective_slug,
            github_run_id=resolved_run_id,
            github_run_attempt=resolved_run_attempt,
            github_run_url=resolved_run_url,
            status=ReleaseBuildRequest.STATUS_CANCELLED,
            last_error_code="ci_cancelled",
            status_message=f"اجرای #{resolved_run_id} در GitHub لغو شد.",
            completed_at=now,
        )
        return {"ok": False, "verified": False, "status": row.status, "build_request": row, "message": row.status_message}

    if gh_conclusion == "timed_out":
        row = _commit_update(
            repo_slug=effective_slug,
            github_run_id=resolved_run_id,
            github_run_attempt=resolved_run_attempt,
            github_run_url=resolved_run_url,
            status=ReleaseBuildRequest.STATUS_TIMED_OUT,
            last_error_code="ci_timed_out",
            status_message=f"مهلت اجرای #{resolved_run_id} در GitHub به پایان رسید.",
            completed_at=now,
        )
        return {"ok": False, "verified": False, "status": row.status, "build_request": row, "message": row.status_message}

    if gh_conclusion != "success":
        row = _commit_update(
            repo_slug=effective_slug,
            github_run_id=resolved_run_id,
            github_run_attempt=resolved_run_attempt,
            github_run_url=resolved_run_url,
            status=ReleaseBuildRequest.STATUS_FAILED,
            last_error_code=f"ci_{gh_conclusion or 'failed'}",
            status_message=f"اجرای #{resolved_run_id} در GitHub با نتیجه ناموفق ({gh_conclusion or 'failure'}) پایان یافت.",
            completed_at=now,
        )
        return {"ok": False, "verified": False, "status": row.status, "build_request": row, "message": row.status_message}

    # Run succeeded on GitHub — perform FULL independent evidence verification (never trust conclusion alone!)
    try:
        ev = pre_verified_ev if pre_verified_ev is not None else _evidence_from_run(effective_slug, run_obj, fresh.target_sha)
    except GitHubTransientAPIError:
        row = _commit_update(
            repo_slug=effective_slug, github_run_id=resolved_run_id,
            github_run_attempt=resolved_run_attempt, github_run_url=resolved_run_url,
            status=ReleaseBuildRequest.STATUS_SUCCEEDED_UNVERIFIED,
            last_error_code="github_evidence_temporarily_unavailable",
            status_message="اجرای CI پایان یافته؛ دریافت شواهد موقتاً ممکن نیست، راستی‌آزمایی تکرار خواهد شد.",
        )
        return {"ok": False, "verified": False, "status": row.status,
                "build_request": row, "message": row.status_message}
    except GitHubAPIError as exc:
        row = _commit_update(
            repo_slug=effective_slug,
            github_run_id=resolved_run_id,
            github_run_attempt=resolved_run_attempt,
            github_run_url=resolved_run_url,
            status=ReleaseBuildRequest.STATUS_INVALID_EVIDENCE,
            last_error_code="invalid_candidate_artifact",
            status_message=f"اجرای گیت‌هاب سبز شد اما شواهد/بسته کاندید معتبر یا کامل نیست: {exc}",
            completed_at=now,
        )
        return {"ok": False, "verified": False, "status": row.status, "build_request": row, "message": row.status_message}

    if ev.get("request_id") != fresh.request_uuid or ev.get("source_sha") != fresh.source_sha:
        row = _commit_update(
            repo_slug=effective_slug,
            github_run_id=resolved_run_id,
            github_run_attempt=resolved_run_attempt,
            github_run_url=resolved_run_url,
            status=ReleaseBuildRequest.STATUS_INVALID_EVIDENCE,
            last_error_code="source_sha_mismatch",
            status_message=(
                "شناسه درخواست یا SHA مبدأ در شواهد بسته با درخواست ثبت‌شده منطبق نیست."
            ),
            completed_at=now,
        )
        return {"ok": False, "verified": False, "status": row.status, "build_request": row, "message": row.status_message}

    if int(ev.get("run_attempt") or 1) != resolved_run_attempt:
        row = _commit_update(
            repo_slug=effective_slug,
            github_run_id=resolved_run_id,
            github_run_attempt=resolved_run_attempt,
            github_run_url=resolved_run_url,
            status=ReleaseBuildRequest.STATUS_INVALID_EVIDENCE,
            last_error_code="run_attempt_mismatch",
            status_message=(
                f"شماره تلاش در شواهد بسته ({ev.get('run_attempt')}) با شماره تلاش اجرای GitHub ({resolved_run_attempt}) منطبق نیست."
            ),
            completed_at=now,
        )
        return {"ok": False, "verified": False, "status": row.status, "build_request": row, "message": row.status_message}

    ver = verify_ci_evidence_payload(
        ev,
        expected_source_sha=fresh.source_sha,
        expected_target_sha=fresh.target_sha,
        expected_artifact_sha256=str(ev.get("artifact_sha256") or ""),
        expected_repo_slug=effective_slug,
        expected_repo_id=fresh.repo_id,
        expected_run_id=resolved_run_id,
        expected_run_attempt=resolved_run_attempt,
        expected_artifact_name=str(ev.get("artifact_name") or ""),
    )
    if not ver.get("ok"):
        row = _commit_update(
            repo_slug=effective_slug,
            github_run_id=resolved_run_id,
            github_run_attempt=resolved_run_attempt,
            github_run_url=resolved_run_url,
            status=ReleaseBuildRequest.STATUS_INVALID_EVIDENCE,
            last_error_code="ci_policy_verification_failed",
            status_message=ver.get("summary") or "راستی‌آزمایی مستقل شواهد CI ناموفق بود.",
            completed_at=now,
        )
        return {"ok": False, "verified": False, "status": row.status, "build_request": row, "message": row.status_message}

    # Match the existing candidate-upsert lock order: advisory candidate key,
    # singleton configuration, then request row. Never invert config -> row.
    from . import engine_adapter as _engine
    candidate_lock_key = (
        f"candidate:{ev.get('repository_id') or ev.get('repository')}:{fresh.source_sha}:"
        f"{fresh.target_sha}:{ev.get('artifact_sha256')}:{resolved_run_id}:{resolved_run_attempt}"
    )
    with transaction.atomic():
        _engine._acquire_ops_serialization_lock(candidate_lock_key)
        current = ReleaseBuildRequest.objects.select_for_update().get(pk=fresh.pk)
        if current.is_terminal or current.updated_at != fresh.updated_at:
            return {
                "ok": current.status == ReleaseBuildRequest.STATUS_VERIFIED,
                "verified": current.status == ReleaseBuildRequest.STATUS_VERIFIED and bool(current.release_candidate_id),
                "status": current.status, "build_request": current,
                "candidate": current.release_candidate, "message": current.status_message,
            }
        upserted = _upsert_candidate_from_payload(ev, actor=actor or fresh.requested_by, source_override="github_api")
        if upserted is None:
            row = _commit_update(
                status=ReleaseBuildRequest.STATUS_INVALID_EVIDENCE,
                last_error_code="candidate_upsert_rejected",
                status_message="ثبت کاندید از شواهد دریافتی امکان‌پذیر نشد.",
                completed_at=now,
            )
            return {"ok": False, "verified": False, "status": row.status, "build_request": row, "message": row.status_message}

        _outcome, cand_pk = upserted
        cand = ReleaseCandidate.objects.get(pk=cand_pk)
        row = _commit_update(
            repo_slug=effective_slug,
            github_run_id=resolved_run_id,
            github_run_attempt=resolved_run_attempt,
            github_run_url=resolved_run_url,
            release_candidate=cand,
            status=ReleaseBuildRequest.STATUS_VERIFIED,
            last_error_code="",
            status_message=f"شواهد مستقل اجرای #{resolved_run_id} تأیید شد و کاندید انتشار #{cand.pk} آماده مرحله‌بندی و تأیید مالک است.",
            completed_at=now,
        )
    return {
        "ok": True,
        "verified": True,
        "status": row.status,
        "build_request": row,
        "candidate": cand,
        "message": row.status_message,
    }
