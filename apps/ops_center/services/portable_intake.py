"""Quarantine intake, resumable chunked upload, and authoritative offline verification
for Portable Verified Release Bundles.

Security boundaries:
- The web process ONLY writes raw bytes into a server-named quarantine file and queues
  ``JOB_PORTABLE_IMPORT``; it NEVER extracts, parses, or trusts bundle contents.
- The worker independently verifies the Ed25519 signature, root-controlled trust policy,
  required CI jobs, ancestry, migration level, and internal tar digests via
  ``deploy/release/portable_bundle.py`` BEFORE publishing an immutable copy and
  creating/updating a ``ReleaseCandidate``.
- Neither ``JOB_RELEASE_STAGE`` nor ``JOB_RELEASE_ACTIVATE`` trusts DB fields
  (``ci_status``, ``ci_source``) alone: both re-verify the immutable bundle file against
  the root-controlled trust anchor.
"""
from __future__ import annotations

import fcntl
import hashlib
import hmac
import importlib.util
import os
import re
import shutil
import stat
import sys
import tempfile
import uuid
import zipfile
from datetime import datetime, timedelta, timezone as utc_tz
from pathlib import Path
from typing import Any

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.portal.services.platform_config_service import record_platform_audit_event
from apps.ops_center.models import (
    OpsAutomationConfig,
    OpsOperationJob,
    PortableBundleUpload,
    ReleaseCandidate,
)
from apps.ops_center.services import engine_adapter as engine

CHUNK_SIZE_BYTES = 2 * 1024 * 1024      # 2 MiB
MAX_UPLOAD_BYTES = 512 * 1024 * 1024    # 512 MiB
MIN_DISK_HEADROOM_BYTES = 128 * 1024 * 1024
SESSION_TTL_SECONDS = 2 * 3600
MAX_ACTIVE_UPLOADS_PER_PRINCIPAL = 4
MAX_QUARANTINE_TOTAL_BYTES = 2 * 1024 * 1024 * 1024
RATE_LIMIT_WINDOW_SECONDS = 60
RATE_LIMIT_MAX_INITS_PER_WINDOW = 20
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
SOURCE_GITHUB_LIVE = "github_live"
SOURCE_PORTABLE_BUNDLE = "portable_bundle"
PROFILE_HYBRID = "hybrid"


class PortableIntakeError(ValueError):
    """Raised when a portable bundle upload or verification violates security policy."""


def get_release_source_profile() -> str:
    """Return host-controlled release source profile ('portable_bundle', 'github_live', or 'hybrid').

    Canonical key: ``RASTISI_RELEASE_SOURCE`` (deprecated alias ``RASTISI_RELEASE_SOURCE_PROFILE``).
    Strictly read from trusted host settings/environment, never from query params or writable DB.
    Any invalid/unknown profile or conflict between canonical and alias keys fails closed.
    """
    values = {str(v).strip().lower() for key in ("RASTISI_RELEASE_SOURCE", "RASTISI_RELEASE_SOURCE_PROFILE")
              for v in (getattr(settings, key, None), os.environ.get(key))
              if v is not None and str(v).strip()}
    if len(values) > 1:
        raise PortableIntakeError("Conflicting release source configuration (fail-closed)")
    val = next(iter(values), "")
    if not val:
        return SOURCE_GITHUB_LIVE
    if val in (SOURCE_PORTABLE_BUNDLE, SOURCE_GITHUB_LIVE, PROFILE_HYBRID):
        return val
    raise PortableIntakeError(f"پروفایل منبع انتشار نامعتبر است (fail-closed): {val!r}")


def get_trusted_repository_id() -> int | None:
    """Resolve authoritative numeric repository_id from root trust policy or host env/settings."""
    raw_values = [v for v in (getattr(settings, "RASTISI_TRUSTED_GITHUB_REPO_ID", None),
                              os.environ.get("RASTISI_TRUSTED_GITHUB_REPO_ID")) if v not in (None, "")]
    try:
        ids = {int(v) for v in raw_values}
        if len(ids) > 1 or any(v <= 0 for v in ids):
            raise ValueError("conflicting repository IDs")
        if portable_enabled():
            pb = _load_portable_bundle_module()
            policy, _, _ = pb.load_trust_policy(get_portable_trust_dir())
            rid = int(policy["trusted_repository_id"])
            if ids and ids != {rid}:
                raise ValueError("configured repository conflicts with root trust policy")
            return rid
        return next(iter(ids), None)
    except Exception as exc:
        if portable_enabled():
            raise PortableIntakeError("Root trust policy/repository identity unavailable") from exc
        return None


def is_portable_mode() -> bool:
    return get_release_source_profile() == SOURCE_PORTABLE_BUNDLE


def portable_enabled() -> bool:
    return get_release_source_profile() in (SOURCE_PORTABLE_BUNDLE, PROFILE_HYBRID)


def candidate_uses_portable(candidate: ReleaseCandidate) -> bool:
    """Select proof by candidate; never silently downgrade a portable receipt."""
    return bool(getattr(candidate, "ci_source", "") == SOURCE_PORTABLE_BUNDLE
                or getattr(candidate, "receipt_sha256", "")
                or getattr(candidate, "portable_bundle_sha256", ""))


def _intake_dir(key: str, name: str) -> Path:
    explicit = getattr(settings, key, None) or os.environ.get(key)
    preview = engine.get_state_paths()["is_preview"]
    p = Path(str(explicit)) if explicit else (
        engine.get_state_paths()["root"] / name if preview else Path("/var/lib/rastisi-ops") / name
    )
    if preview or os.environ.get("RASTISI_PORTABLE_TRUST_TEST") == "1":
        p.mkdir(parents=True, exist_ok=True)
    if not p.is_dir() or p.is_symlink() or p.resolve() != p.absolute():
        raise PortableIntakeError("Portable intake directory is missing or unsafe; install Ops tooling first")
    return p


def get_quarantine_dir() -> Path:
    return _intake_dir("RASTISI_PORTABLE_QUARANTINE_DIR", "portable-quarantine")


def get_trusted_bundles_dir() -> Path:
    return _intake_dir("RASTISI_PORTABLE_TRUSTED_DIR", "portable-trusted")


def get_portable_trust_dir() -> Path | None:
    explicit = getattr(settings, "RASTISI_PORTABLE_TRUST_DIR", None) or os.environ.get("RASTISI_PORTABLE_TRUST_DIR")
    if explicit:
        return Path(str(explicit))
    return None


def _load_portable_bundle_module():
    candidates = [
        Path("/usr/local/lib/rastisi/portable_bundle.py"),
        Path(settings.BASE_DIR) / "deploy" / "release" / "portable_bundle.py",
    ]
    for path in candidates:
        if path.is_file():
            mod_name = "_rastisi_portable_bundle_mod"
            if mod_name in sys.modules:
                return sys.modules[mod_name]
            spec = importlib.util.spec_from_file_location(mod_name, str(path))
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                sys.modules[mod_name] = mod
                spec.loader.exec_module(mod)
                return mod
    raise PortableIntakeError("ماژول راستی‌آزمایی portable_bundle.py روی سرور یافت نشد.")


def verify_scoped_upload_token(raw_header: str) -> bool:
    """Validate optional scoped Bearer token for laptop launcher upload/status endpoints ONLY.

    This token NEVER grants approve, activate, rollback, or shell permissions.
    """
    expected = (
        getattr(settings, "RASTISI_PORTABLE_UPLOAD_TOKEN", None)
        or os.environ.get("RASTISI_PORTABLE_UPLOAD_TOKEN", "")
    ).strip()
    if not expected or len(expected) < 24:
        return False
    hdr = (raw_header or "").strip()
    if not hdr.lower().startswith("bearer "):
        return False
    provided = hdr[7:].strip()
    return bool(provided) and hmac.compare_digest(provided, expected)


def _safe_basename(filename: str) -> str:
    base = os.path.basename((filename or "").replace("\\", "/")).strip()
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", base)[:160]
    return cleaned or "bundle.rastirelease.zip"


def resolve_principal(*, user=None, auth_header: str = "") -> str:
    """Return a canonical, immutable principal identifier for upload session isolation."""
    hdr = (auth_header or "").strip()
    if hdr and verify_scoped_upload_token(hdr):
        token = hdr[7:].strip()
        return f"token:{hashlib.sha256(token.encode('utf-8')).hexdigest()[:24]}"
    if user is not None and getattr(user, "is_authenticated", False) and getattr(user, "pk", None):
        return f"user:{user.pk}"
    raise PortableIntakeError("هویت مجاز برای نشست بارگذاری مشخص نیست.")


def assert_session_access(upload: PortableBundleUpload, *, principal: str) -> None:
    """Enforce strict principal isolation, expiry, and revocation on an upload session."""
    if not principal or (upload.owner_principal or "") != principal:
        raise PermissionError("این نشست بارگذاری متعلق به کاربر یا توکن دیگری است.")
    if upload.revoked_at is not None:
        raise PortableIntakeError("این نشست بارگذاری لغو شده است.")
    if upload.expires_at is not None and timezone.now() > upload.expires_at:
        raise PortableIntakeError("مهلت زمانی این نشست بارگذاری به پایان رسیده است؛ نشست جدید ایجاد کنید.")


def has_trusted_portable_bundle(candidate: ReleaseCandidate) -> bool:
    digest = (getattr(candidate, "portable_bundle_sha256", "") or "").strip().lower()
    if not SHA256_RE.fullmatch(digest):
        return False
    try:
        bpath = _trusted_bundle_path(digest)
        return bpath.is_file() and not bpath.is_symlink()
    except (PortableIntakeError, OSError):
        return False


def _quarantine_file_path(upload: PortableBundleUpload) -> Path:
    """Derive quarantine file path deterministically from session_id UUID (never trust mutable DB path)."""
    qdir = get_quarantine_dir().resolve()
    sid = str(uuid.UUID(str(upload.session_id)))
    target = qdir / f"{sid}.partial"
    if target.is_symlink():
        raise PortableIntakeError("مسیر فایل قرنطینه symlink غیرمجاز است.")
    if target.parent.resolve() != qdir:
        raise PortableIntakeError("مسیر فایل قرنطینه خارج از پوشه مجاز است.")
    return target


def _trusted_bundle_path(bundle_sha256: str) -> Path:
    digest = (bundle_sha256 or "").strip().lower()
    if not SHA256_RE.fullmatch(digest):
        raise PortableIntakeError("اثرانگشت بسته (bundle_sha256) نامعتبر است.")
    tdir = get_trusted_bundles_dir().resolve()
    return tdir / f"{digest}.rastirelease.zip"


def init_or_resume_upload(
    *,
    user,
    filename: str,
    bundle_sha256: str,
    total_size: int,
    principal: str = "",
) -> PortableBundleUpload:
    """Create or resume an idempotent quarantine upload session bound to principal + digest + size."""
    if not portable_enabled():
        raise PortableIntakeError("Portable intake is disabled in this release source profile")
    eff_principal = principal or resolve_principal(user=user)
    digest = (bundle_sha256 or "").strip().lower()
    if not SHA256_RE.fullmatch(digest):
        raise PortableIntakeError("اثرانگشت SHA-256 بسته نامعتبر است.")
    if not isinstance(total_size, int) or not 0 < total_size <= MAX_UPLOAD_BYTES:
        raise PortableIntakeError(f"حجم بسته خارج از محدوده مجاز است (حداکثر {MAX_UPLOAD_BYTES // (1024 * 1024)} مگابایت).")

    qdir = get_quarantine_dir()
    now = timezone.now()
    with transaction.atomic():
        engine._acquire_ops_serialization_lock("portable-upload-init")
        existing = (
            PortableBundleUpload.objects.select_for_update()
            .filter(
                owner_principal=eff_principal,
                bundle_sha256=digest,
                total_size=total_size,
                revoked_at__isnull=True,
                status__in=(
                    PortableBundleUpload.STATUS_UPLOADING,
                    PortableBundleUpload.STATUS_UPLOADED,
                    PortableBundleUpload.STATUS_VERIFYING,
                    PortableBundleUpload.STATUS_VERIFIED,
                ),
            )
            .order_by("-id")
            .first()
        )
        if existing is not None and (existing.expires_at is None or existing.expires_at > now):
            if existing.status == PortableBundleUpload.STATUS_UPLOADING:
                qpath = _quarantine_file_path(existing)
                if qpath.is_file() and not qpath.is_symlink():
                    disk_sz = qpath.stat().st_size
                    if disk_sz < existing.received_bytes:
                        existing.received_bytes = disk_sz
                        existing.save(update_fields=["received_bytes", "updated_at"])
            return existing

        # Reserve declared remaining capacity across all principals inside the global DB lock.
        # Count orphan/stale files as physical usage as well so an expired session cannot hide disk use.
        physical_bytes = sum(info.st_size for f in qdir.iterdir()
                             if stat.S_ISREG((info := f.lstat()).st_mode))
        remaining = sum(max(0, total - received) for total, received in
                        PortableBundleUpload.objects.filter(
                            status=PortableBundleUpload.STATUS_UPLOADING,
                            revoked_at__isnull=True, expires_at__gt=now
                        ).values_list("total_size", "received_bytes"))
        if physical_bytes + remaining + total_size > MAX_QUARANTINE_TOTAL_BYTES:
            raise PortableIntakeError("Quarantine capacity reservation exceeded")
        if shutil.disk_usage(qdir).free < remaining + total_size + MIN_DISK_HEADROOM_BYTES:
            raise PortableIntakeError("Insufficient disk space for reserved portable uploads")

        window_start = now - timedelta(seconds=RATE_LIMIT_WINDOW_SECONDS)
        recent_count = PortableBundleUpload.objects.filter(
            owner_principal=eff_principal,
            created_at__gte=window_start,
        ).count()
        if recent_count >= RATE_LIMIT_MAX_INITS_PER_WINDOW:
            raise PortableIntakeError("تعداد درخواست‌های شروع بارگذاری بیش از حد مجاز در دقیقه است (rate limit).")

        active_count = PortableBundleUpload.objects.filter(
            owner_principal=eff_principal,
            status=PortableBundleUpload.STATUS_UPLOADING,
            revoked_at__isnull=True,
            expires_at__gt=now,
        ).count()
        if active_count >= MAX_ACTIVE_UPLOADS_PER_PRINCIPAL:
            raise PortableIntakeError("تعداد نشست‌های هم‌زمان بارگذاری این کاربر به سقف مجاز رسیده است.")

        upload = PortableBundleUpload.objects.create(
            uploaded_by=user,
            owner_principal=eff_principal,
            expires_at=now + timedelta(seconds=SESSION_TTL_SECONDS),
            original_filename=_safe_basename(filename),
            bundle_sha256=digest,
            total_size=total_size,
            received_bytes=0,
            status=PortableBundleUpload.STATUS_UPLOADING,
        )
        upload.quarantine_relpath = f"{upload.session_id}.partial"
        upload.save(update_fields=["quarantine_relpath"])

        qpath = _quarantine_file_path(upload)
        fd = os.open(str(qpath), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o640)
        try:
            os.fchmod(fd, 0o640)
        finally:
            os.close(fd)
        return upload


def append_upload_chunk(
    *,
    upload: PortableBundleUpload,
    user,
    offset: int,
    chunk_bytes: bytes,
    chunk_sha256: str,
    principal: str = "",
) -> PortableBundleUpload:
    """Append a verified chunk at the exact server offset under file + DB lock."""
    eff_principal = principal or resolve_principal(user=user)
    assert_session_access(upload, principal=eff_principal)
    if upload.status != PortableBundleUpload.STATUS_UPLOADING:
        raise PortableIntakeError(f"نشست بارگذاری در وضعیت قابل نوشتن نیست ({upload.status}).")
    if not chunk_bytes or len(chunk_bytes) > CHUNK_SIZE_BYTES:
        raise PortableIntakeError("اندازه قطعه (chunk) نامعتبر است.")
    if not SHA256_RE.fullmatch((chunk_sha256 or "").strip().lower()):
        raise PortableIntakeError("اثرانگشت قطعه (X-Chunk-Sha256) نامعتبر است.")
    if hashlib.sha256(chunk_bytes).hexdigest() != chunk_sha256.strip().lower():
        raise PortableIntakeError("عدم انطباق SHA-256 قطعه دریافتی؛ نقطه ادامه بدون تغییر ماند.")

    qpath = _quarantine_file_path(upload)
    with transaction.atomic():
        locked = PortableBundleUpload.objects.select_for_update().get(pk=upload.pk)
        assert_session_access(locked, principal=eff_principal)
        if locked.status != PortableBundleUpload.STATUS_UPLOADING:
            raise PortableIntakeError("نشست بارگذاری قبلاً بسته شده است.")
        if offset != locked.received_bytes:
            raise PortableIntakeError(
                f"عدم تطابق offset: انتظار {locked.received_bytes} اما {offset} ارسال شد."
            )
        if offset + len(chunk_bytes) > locked.total_size:
            raise PortableIntakeError("حجم ارسالی از اندازه اعلام‌شده بسته بیشتر است.")

        flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(str(qpath), flags)
        try:
            with os.fdopen(fd, "r+b") as fh:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                info = os.fstat(fh.fileno())
                if not stat.S_ISREG(info.st_mode):
                    raise PortableIntakeError("فایل قرنطینه regular file نیست.")
                fh.seek(offset)
                fh.write(chunk_bytes)
                fh.flush()
                os.fsync(fh.fileno())
        except PortableIntakeError:
            raise
        except OSError as exc:
            raise PortableIntakeError(f"خطا در نوشتن فایل قرنطینه: {exc}") from None

        locked.received_bytes = offset + len(chunk_bytes)
        locked.save(update_fields=["received_bytes", "updated_at"])
        return locked


def finalize_upload(
    *,
    upload: PortableBundleUpload,
    user,
    principal: str = "",
) -> tuple[PortableBundleUpload, OpsOperationJob]:
    """Verify completed quarantine bytes match declared SHA-256 and queue worker import job."""
    eff_principal = principal or resolve_principal(user=user)
    assert_session_access(upload, principal=eff_principal)

    with transaction.atomic():
        engine._acquire_ops_serialization_lock("portable-upload-finalize")
        locked = PortableBundleUpload.objects.select_for_update().get(pk=upload.pk)
        assert_session_access(locked, principal=eff_principal)
        if locked.import_job_id and locked.status in (
            PortableBundleUpload.STATUS_UPLOADED,
            PortableBundleUpload.STATUS_VERIFYING,
            PortableBundleUpload.STATUS_VERIFIED,
        ):
            return locked, locked.import_job
        if locked.status != PortableBundleUpload.STATUS_UPLOADING:
            raise PortableIntakeError(f"امکان نهایی‌سازی در وضعیت {locked.status} وجود ندارد.")
        if locked.received_bytes != locked.total_size:
            raise PortableIntakeError(
                f"بارگذاری ناقص است ({locked.received_bytes} از {locked.total_size} بایت)."
            )

        qpath = _quarantine_file_path(locked)
        h = hashlib.sha256()
        actual_size = 0
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(str(qpath), flags), "rb") as fh:
            if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                raise PortableIntakeError("Quarantine file must be regular")
            for block in iter(lambda: fh.read(1 << 20), b""):
                actual_size += len(block)
                if actual_size > locked.total_size:
                    raise PortableIntakeError("Quarantine file exceeds declared size")
                h.update(block)
        if actual_size != locked.total_size or h.hexdigest() != locked.bundle_sha256:
            locked.status = PortableBundleUpload.STATUS_REJECTED
            locked.rejection_reason = "عدم انطباق اندازه یا SHA-256 فایل قرنطینه با مقدار اعلام‌شده."
            locked.save(update_fields=["status", "rejection_reason", "updated_at"])
            raise PortableIntakeError(locked.rejection_reason)

        idem_key = f"portable-import:{locked.session_id}:{locked.bundle_sha256[:32]}"
        job = OpsOperationJob.objects.filter(idempotency_key=idem_key).first()
        if job is None:
            job = OpsOperationJob.objects.create(
                job_type=OpsOperationJob.JOB_PORTABLE_IMPORT,
                status=OpsOperationJob.STATUS_QUEUED,
                execution_mode=engine.get_state_paths()["mode"],
                summary=f"در صف راستی‌آزمایی رمزنگاری بسته قابل حمل ({locked.bundle_sha256[:12]})",
                artifact_sha256=locked.bundle_sha256,
                triggered_by=user,
                idempotency_key=idem_key,
                steps_json=[
                    engine._step(
                        "قرنطینه بسته دریافتی",
                        "verified",
                        f"فایل {locked.original_filename} ({locked.total_size} بایت) با SHA-256 منطبق ثبت شد.",
                    )
                ],
            )
        locked.status = PortableBundleUpload.STATUS_UPLOADED
        locked.import_job = job
        locked.save(update_fields=["status", "import_job", "updated_at"])

        record_platform_audit_event(
            actor=user,
            action_code="ops.portable.uploaded",
            object_type="PortableBundleUpload",
            object_id=str(locked.session_id),
            object_label=f"{locked.original_filename} ({locked.bundle_sha256[:12]})"[:200],
            result="queued",
        )
        return locked, job


def ingest_direct_uploaded_file(*, user, uploaded_file) -> tuple[PortableBundleUpload, OpsOperationJob]:
    """Stream a browser-uploaded .rastirelease.zip safely into quarantine and queue worker verification."""
    if not portable_enabled():
        raise PortableIntakeError("Portable intake is disabled in this release source profile")
    total_size = int(getattr(uploaded_file, "size", 0) or 0)
    if not 0 < total_size <= MAX_UPLOAD_BYTES:
        raise PortableIntakeError("حجم فایل ارسالی نامعتبر یا بیش از سقف مجاز است.")

    # Compute SHA-256 while streaming to a temporary file inside quarantine
    qdir = get_quarantine_dir()
    fd, tmp_name = tempfile.mkstemp(prefix=".direct-", dir=str(qdir))
    h = hashlib.sha256()
    written = 0
    try:
        with os.fdopen(fd, "wb") as out_fh:
            for chunk in uploaded_file.chunks(chunk_size=CHUNK_SIZE_BYTES):
                written += len(chunk)
                if written > MAX_UPLOAD_BYTES:
                    raise PortableIntakeError("حجم فایل از سقف مجاز فراتر رفت.")
                h.update(chunk)
                out_fh.write(chunk)
            out_fh.flush()
            os.fsync(out_fh.fileno())
        os.chmod(tmp_name, 0o640)
        bundle_sha = h.hexdigest()

        upload = init_or_resume_upload(
            user=user,
            filename=getattr(uploaded_file, "name", "bundle.rastirelease.zip"),
            bundle_sha256=bundle_sha,
            total_size=written,
        )
        if upload.status == PortableBundleUpload.STATUS_UPLOADING:
            qpath = _quarantine_file_path(upload)
            os.replace(tmp_name, qpath)
            tmp_name = ""
            upload.received_bytes = written
            upload.save(update_fields=["received_bytes", "updated_at"])
        return finalize_upload(upload=upload, user=user)
    finally:
        if tmp_name and os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def process_portable_bundle_import(job: OpsOperationJob) -> dict[str, Any]:
    """Worker-only authoritative verification of a quarantined portable bundle."""
    PB = _load_portable_bundle_module()
    upload = PortableBundleUpload.objects.filter(import_job=job).order_by("-id").first()
    if upload is None:
        return {"ok": False, "message": "رکورد بارگذاری قرنطینه برای این عملیات یافت نشد."}

    upload.status = PortableBundleUpload.STATUS_VERIFYING
    upload.save(update_fields=["status", "updated_at"])

    active = engine.read_active_release()
    active_sha = (active.get("sha") or "").strip().lower() or None

    tmp_t = None
    try:
        qpath = _quarantine_file_path(upload)
        if not portable_enabled():
            raise PortableIntakeError("Portable intake disabled by host configuration")
        if upload.revoked_at or not upload.expires_at or upload.expires_at <= timezone.now():
            raise PortableIntakeError("Upload session expired or revoked")
        if not active_sha or not re.fullmatch(r"[a-f0-9]{40}", active_sha):
            raise PortableIntakeError("Active release SHA unavailable")
        trusted_path = _trusted_bundle_path(upload.bundle_sha256)
        fd_t, tmp_t = tempfile.mkstemp(prefix=".pub-", dir=str(trusted_path.parent))
        with os.fdopen(fd_t, "wb") as dst:
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            with os.fdopen(os.open(str(qpath), flags), "rb") as src:
                info = os.fstat(src.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_size != upload.total_size:
                    raise PortableIntakeError("Quarantine file has invalid type or size")
                written = 0
                for block in iter(lambda: src.read(1 << 20), b""):
                    written += len(block)
                    if written > upload.total_size or written > MAX_UPLOAD_BYTES:
                        raise PortableIntakeError("Quarantine file exceeded declared size")
                    dst.write(block)
                if written != upload.total_size:
                    raise PortableIntakeError("Quarantine size changed")
            dst.flush()
            os.fsync(dst.fileno())
        # Verify the exact private, worker-owned bytes that will be published.
        verified = PB.verify_portable_bundle(Path(tmp_t), trust_dir=get_portable_trust_dir(),
                                             expected_source_sha=active_sha)
        if int(verified["receipt"]["repository_id"]) != get_trusted_repository_id():
            raise PortableIntakeError("Portable receipt repository differs from host trust anchor")
        if verified["bundle_sha256"] != upload.bundle_sha256:
            raise PortableIntakeError("Quarantine digest changed after finalization")
        os.chmod(tmp_t, 0o440)
        os.replace(tmp_t, trusted_path)
    except (PB.PortableBundleRefused, PortableIntakeError, OSError, zipfile.BadZipFile, RuntimeError) as exc:
        msg = f"راستی‌آزمایی رمزنگاری بسته رد شد: {exc}"
        upload.status = PortableBundleUpload.STATUS_REJECTED
        upload.rejection_reason = msg
        upload.save(update_fields=["status", "rejection_reason", "updated_at"])
        record_platform_audit_event(actor=upload.uploaded_by, action_code="ops.portable.rejected",
                                    object_type="PortableBundleUpload", object_id=str(upload.session_id),
                                    object_label=msg[:200], result="blocked")
        return {"ok": False, "message": msg}
    finally:
        if tmp_t:
            Path(tmp_t).unlink(missing_ok=True)

    receipt = verified["receipt"]
    mig = verified["migration_report"]
    expires_dt = datetime.fromtimestamp(int(receipt["expires_at"]), tz=utc_tz.utc)
    observed_dt = parse_datetime(receipt["main_observed_at"])

    with transaction.atomic():
        engine._acquire_ops_serialization_lock("portable-candidate-upsert")
        cand = ReleaseCandidate.objects.filter(
            ci_repo_id=int(receipt["repository_id"]),
            source_sha=receipt["source_sha"],
            target_sha=receipt["target_sha"],
            ci_run_id=str(receipt["run_id"]),
            ci_run_attempt=int(receipt["run_attempt"]),
            artifact_sha256=receipt["artifact_sha256"],
            receipt_sha256=verified["receipt_sha256"],
        ).first()
        if cand is None:
            cand = ReleaseCandidate.objects.create(
                title=f"بسته تأییدشده قابل حمل {receipt['target_sha'][:12]}",
                branch_name="main",
                source_sha=receipt["source_sha"],
                target_sha=receipt["target_sha"],
                artifact_sha256=receipt["artifact_sha256"],
                artifact_name=receipt["artifact_name"],
                migration_level=receipt["migration_level"],
                new_migrations_json=list(mig.get("new_migrations") or []),
                migration_report_sha256=receipt["migration_report_sha256"],
                ci_status=ReleaseCandidate.CI_VERIFIED,
                ci_source=SOURCE_PORTABLE_BUNDLE,
                ci_repo_id=int(receipt["repository_id"]),
                ci_repo_slug=receipt["repository_slug"],
                ci_run_id=str(receipt["run_id"]),
                ci_run_attempt=int(receipt["run_attempt"]),
                ci_jobs_passed=len(receipt["jobs"]),
                ci_jobs_total=len(receipt["jobs"]),
                ci_summary=(
                    f"رسید امضاشده Ed25519 تأیید شد (کلید {receipt['key_id']}، "
                    f"Run #{receipt['run_id']}/attempt {receipt['run_attempt']}، "
                    f"{len(receipt['jobs'])}/{len(receipt['jobs'])} جاب موفق)."
                ),
                ci_verified_at=timezone.now(),
                receipt_sha256=verified["receipt_sha256"],
                portable_bundle_sha256=verified["bundle_sha256"],
                portable_policy_epoch=int(verified["policy_epoch"]),
                receipt_expires_at=expires_dt,
                main_observed_at=observed_dt,
                status=ReleaseCandidate.STATUS_DRAFT,
                created_by=upload.uploaded_by,
            )

        # Update OpsAutomationConfig display metadata (slug/id) without bypassing trust anchor
        cfg = OpsAutomationConfig.get_solo()
        if not cfg.ci_repo_id or cfg.ci_repo_id == int(receipt["repository_id"]):
            cfg.ci_repo_id = int(receipt["repository_id"])
            cfg.ci_repo_slug = receipt["repository_slug"]
            cfg.ci_repo_verified_at = timezone.now()
            cfg.save(update_fields=["ci_repo_id", "ci_repo_slug", "ci_repo_verified_at", "updated_at"])

        upload.status = PortableBundleUpload.STATUS_VERIFIED
        upload.receipt_sha256 = verified["receipt_sha256"]
        upload.release_candidate = cand
        upload.verified_at = timezone.now()
        upload.save(update_fields=["status", "receipt_sha256", "release_candidate", "verified_at", "updated_at"])

        job.release_candidate = cand
        job.source_sha = cand.source_sha
        job.target_sha = cand.target_sha
        job.artifact_sha256 = cand.artifact_sha256
        job.save(update_fields=["release_candidate", "source_sha", "target_sha", "artifact_sha256"])

    try:
        qpath.unlink()
    except OSError:
        pass

    return {
        "ok": True,
        "candidate": cand,
        "receipt_sha256": verified["receipt_sha256"],
        "message": f"بسته تأییدشده {cand.target_sha[:12]} با امضای معتبر Ed25519 ثبت شد (کاندید #{cand.pk}).",
    }


def verify_candidate_portable_bundle_authoritative(
    cand: ReleaseCandidate,
    *,
    extract_tar_to: Path | None = None,
) -> dict[str, Any]:
    """Authoritative offline re-verification of a candidate's immutable portable bundle.

    Used by worker in Stage and Activate when ``RASTISI_RELEASE_SOURCE=portable_bundle``.
    Never trusts writable DB fields alone: re-verifies cryptographic signature, trust policy,
    active source SHA, and exact candidate bindings directly against the immutable bundle file.
    """
    if not portable_enabled():
        raise PermissionError("Portable release proof disabled by host policy")
    if cand.is_superseded_by_repo_change:
        raise PermissionError("Candidate was superseded by a repository identity change")
    if cand.ci_source != SOURCE_PORTABLE_BUNDLE or not cand.portable_bundle_sha256 or not cand.receipt_sha256:
        raise PermissionError("Candidate lacks portable_bundle cryptographic receipt binding")

    trusted_path = _trusted_bundle_path(cand.portable_bundle_sha256)
    if not trusted_path.is_file() or trusted_path.is_symlink():
        raise PermissionError("Immutable trusted portable bundle file is missing or unsafe")

    PB = _load_portable_bundle_module()
    try:
        verified = PB.verify_portable_bundle(
            trusted_path,
            trust_dir=get_portable_trust_dir(),
            expected_source_sha=cand.source_sha,
            expected_target_sha=cand.target_sha,
            extract_tar_to=extract_tar_to,
        )
    except PB.PortableBundleRefused as exc:
        raise PermissionError(f"Offline portable bundle verification failed: {exc}") from None

    receipt = verified["receipt"]
    if int(receipt["repository_id"]) != get_trusted_repository_id():
        raise PermissionError("Portable receipt repository differs from host trust anchor")
    if (
        verified["receipt_sha256"] != cand.receipt_sha256
        or verified["bundle_sha256"] != cand.portable_bundle_sha256
        or receipt["artifact_sha256"] != cand.artifact_sha256
        or receipt["migration_level"] != cand.migration_level
        or receipt["migration_report_sha256"] != (cand.migration_report_sha256 or "")
        or int(receipt["repository_id"]) != int(cand.ci_repo_id or 0)
        or str(receipt["run_id"]) != str(cand.ci_run_id or "")
        or int(receipt["run_attempt"]) != int(cand.ci_run_attempt or 0)
    ):
        raise PermissionError("Immutable portable bundle conflicts with queued candidate metadata (possible DB tampering)")

    verified["trusted_bundle_path"] = str(trusted_path)
    return verified
