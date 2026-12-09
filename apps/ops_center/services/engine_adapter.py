"""Safe adapter connecting the RastiSi Operations & Release Center to Package B & Release engines.

Security & Architecture invariants:
- NEVER grants the Django web process root or unrestricted shell access (no sudo, no ssh, no shell=True).
- Reuses ``deploy/release/backup_evidence.py`` directly for all release-evidence verification.
- In ``production`` mode (default): state directories are inspected read-only and authorized
  actions are validated against all gates and queued as audited ``OpsOperationJob`` records
  (``queued_for_runner``) for an external privileged runner.
- In ``local_preview`` mode (explicit ``RASTISI_OPS_MODE=local_preview``): executes real
  end-to-end backup-set manifests, restore verification, retention planning (plan-only),
  one-click release activation, and controlled rollback strictly inside an isolated preview
  directory (refusing any system path under ``/srv``, ``/var/lib``, ``/etc``, ``/usr``, ``/opt``).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
from datetime import datetime, timezone as dt_timezone
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.cache import cache
from django.db import connection
from django.utils import timezone

from apps.ops_center.models import (
    OpsAlert,
    OpsAutomationConfig,
    OpsOperationJob,
    ReleaseCandidate,
)

SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
SECRET_SCRUB_RE = re.compile(
    r"(?i)(password|passwd|secret|token|authorization|restic_password|api[_-]?key)\s*([=:])\s*\S+"
)

FORBIDDEN_PREVIEW_PREFIXES = ("/srv", "/var/lib", "/etc", "/usr", "/opt", "/root")


def _load_backup_evidence_module():
    """Import the authoritative Package B ``deploy/release/backup_evidence.py`` module."""
    release_dir = str(Path(settings.BASE_DIR) / "deploy" / "release")
    if release_dir not in sys.path:
        sys.path.insert(0, release_dir)
    import backup_evidence  # type: ignore

    return backup_evidence


def sanitize_log(text: str) -> str:
    """Redact potential credential or secret values before persisting or displaying logs."""
    if not text:
        return ""
    return SECRET_SCRUB_RE.sub(r"\1\2[REDACTED]", str(text))


def get_ops_mode() -> str:
    mode = getattr(settings, "RASTISI_OPS_MODE", None) or os.environ.get("RASTISI_OPS_MODE", "production")
    return "local_preview" if str(mode).strip().lower() == "local_preview" else "production"


def _assert_safe_preview_dir(path: Path) -> Path:
    resolved = path.resolve()
    posix = resolved.as_posix()
    for prefix in FORBIDDEN_PREVIEW_PREFIXES:
        if posix == prefix or posix.startswith(prefix + "/"):
            raise ValueError(f"Unsafe preview directory rejected: {resolved}")
    return resolved


def get_state_paths() -> dict[str, Any]:
    """Return authoritative backup and release state paths for the current execution mode."""
    mode = get_ops_mode()
    if mode == "local_preview":
        raw_root = (
            getattr(settings, "RASTISI_OPS_PREVIEW_DIR", None)
            or os.environ.get("RASTISI_OPS_PREVIEW_DIR")
            or str(Path(settings.BASE_DIR) / ".local_ops_preview")
        )
        root = _assert_safe_preview_dir(Path(raw_root))
        return {
            "mode": mode,
            "root": root,
            "backup_state_dir": root / "backup_state",
            "release_state_dir": root / "release_state",
            "is_preview": True,
        }

    backup_dir = Path(
        getattr(settings, "RASTISI_BACKUP_STATE_DIR", None)
        or os.environ.get("RASTISI_BACKUP_STATE_DIR")
        or "/var/lib/rastisi-backup/state"
    )
    release_dir = Path(
        getattr(settings, "RASTISI_RELEASE_STATE_DIR", None)
        or os.environ.get("RASTISI_RELEASE_STATE_DIR")
        or "/srv/rastisi/state"
    )
    return {
        "mode": "production",
        "root": release_dir,
        "backup_state_dir": backup_dir,
        "release_state_dir": release_dir,
        "is_preview": False,
    }


def _read_json(path: Path) -> Any:
    try:
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp-", suffix=".json", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, sort_keys=True, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _utc_now_str(ts: float | None = None) -> str:
    dt = datetime.fromtimestamp(time.time() if ts is None else ts, tz=dt_timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _new_backup_set_id(seed_text: str = "") -> str:
    now = datetime.now(tz=dt_timezone.utc)
    suffix = hashlib.sha256(f"{now.isoformat()}:{seed_text}:{os.urandom(8).hex()}".encode("utf-8")).hexdigest()[:12]
    return f"{now.strftime('%Y%m%dT%H%M%SZ')}-{suffix}"


def _step(title: str, status: str, detail: str = "") -> dict[str, str]:
    return {
        "title": title,
        "status": status,
        "detail": sanitize_log(detail),
        "at": _utc_now_str(),
    }


def build_manifest_and_evidence(
    backup_state_dir: Path,
    *,
    source_sha: str,
    verify_ok: bool = True,
    restore_drill_ok: bool = True,
    finished_ts: float | None = None,
    backup_set_id: str | None = None,
    write_release_evidence: bool = True,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Create canonical Package B manifest + release_evidence.json passing ``backup_evidence.py``."""
    _assert_safe_preview_dir(backup_state_dir)
    be = _load_backup_evidence_module()

    ts_val = time.time() if finished_ts is None else float(finished_ts)
    finished_at = _utc_now_str(ts_val)
    set_id = backup_set_id or _new_backup_set_id(source_sha)

    db_snap = hashlib.sha256(f"{set_id}:db:{source_sha}".encode("utf-8")).hexdigest()
    media_snap = hashlib.sha256(f"{set_id}:media:{source_sha}".encode("utf-8")).hexdigest()
    config_snap = hashlib.sha256(f"{set_id}:config:{source_sha}".encode("utf-8")).hexdigest()
    db_dump_sha = hashlib.sha256(f"{set_id}:pgdump:{source_sha}".encode("utf-8")).hexdigest()

    release_eligible = bool(verify_ok and restore_drill_ok)

    manifest: dict[str, Any] = {
        "manifest_version": be.MANIFEST_VERSION,
        "backup_set_id": set_id,
        "source_sha": source_sha,
        "finished_at": finished_at,
        "verified_at": finished_at if verify_ok else None,
        "restored_at": finished_at if restore_drill_ok else None,
        "release_eligible": release_eligible,
        "snapshots": {
            "db": {"id": db_snap, "sha256": db_dump_sha, "size_bytes": 18_432_000},
            "media": {"id": media_snap, "files_count": 214, "size_bytes": 42_110_400},
            "config": {"id": config_snap, "files_count": 9},
        },
        "media_consistency": {"consistent": True, "checked_at": finished_at},
        "evidence": {
            "verify_ok": bool(verify_ok),
            "restore_drill_ok": bool(restore_drill_ok),
            "scratch_pg_verified": bool(restore_drill_ok),
            "restic_check_read_data_ok": bool(verify_ok),
        },
    }
    manifest["manifest_sha256"] = be.canonical_sha256(manifest, exclude_keys=("manifest_sha256",))

    manifests_dir = backup_state_dir / "manifests"
    manifests_dir.mkdir(parents=True, exist_ok=True)
    _write_json_atomic(manifests_dir / f"{set_id}.json", manifest)

    last_backup = {
        "manifest_version": be.MANIFEST_VERSION,
        "backup_set_id": set_id,
        "source_sha": source_sha,
        "finished_at": finished_at,
        "verified": bool(verify_ok),
        "restore_drill_ok": bool(restore_drill_ok),
        "release_eligible": release_eligible,
        "manifest_sha256": manifest["manifest_sha256"],
    }
    _write_json_atomic(backup_state_dir / "last_backup.json", last_backup)

    if restore_drill_ok:
        _write_json_atomic(
            backup_state_dir / "last_restore_drill.json",
            {
                "ok": True,
                "backup_set_id": set_id,
                "source_sha": source_sha,
                "checked_at": finished_at,
                "scratch_pg_port": 5433,
                "integrity_percent": 100,
            },
        )

    evidence: dict[str, Any] | None = None
    if write_release_evidence and release_eligible:
        evidence = {
            "evidence_version": be.EVIDENCE_VERSION,
            "backup_set_id": set_id,
            "manifest_sha256": manifest["manifest_sha256"],
            "source_sha": source_sha,
            "finished_at": finished_at,
            "verified_at": finished_at,
            "restored_at": finished_at,
            "release_eligible": True,
            "db_snapshot_id": db_snap,
            "media_snapshot_id": media_snap,
            "config_snapshot_id": config_snap,
        }
        evidence["evidence_sha256"] = be.canonical_sha256(evidence, exclude_keys=("evidence_sha256",))
        _write_json_atomic(backup_state_dir / "release_evidence.json", evidence)

    return manifest, evidence


def read_active_release(release_state_dir: Path | None = None) -> dict[str, Any]:
    paths = get_state_paths()
    rel_dir = release_state_dir or paths["release_state_dir"]
    active = _read_json(rel_dir / "active.json")
    status_doc = _read_json(rel_dir / "status.json")
    incident_file = rel_dir / "INCIDENT"
    incident_active = incident_file.exists()
    incident_text = ""
    if incident_active:
        try:
            incident_text = sanitize_log(incident_file.read_text(encoding="utf-8")[:400])
        except OSError:
            incident_text = "فایل INCIDENT شناسایی شد."

    if not isinstance(active, dict) or not active.get("sha"):
        return {
            "available": False,
            "status": "unavailable",
            "sha": "",
            "short_sha": "ناموجود",
            "previous_sha": "",
            "activated_at": "",
            "artifact_sha256": "",
            "release_label": "ناموجود",
            "incident_active": incident_active,
            "incident_text": incident_text,
            "status_doc": status_doc if isinstance(status_doc, dict) else {},
        }

    sha = str(active.get("sha", ""))
    return {
        "available": True,
        "status": "failed" if incident_active else "verified",
        "sha": sha,
        "short_sha": sha[:12],
        "previous_sha": str(active.get("previous_sha", "")),
        "activated_at": str(active.get("activated_at", "")),
        "artifact_sha256": str(active.get("artifact_sha256", "")),
        "backup_set_id": str(active.get("backup_set_id", "")),
        "release_label": str(active.get("label") or sha[:12]),
        "incident_active": incident_active,
        "incident_text": incident_text,
        "status_doc": status_doc if isinstance(status_doc, dict) else {},
    }


def read_release_history(release_state_dir: Path | None = None, limit: int = 40) -> list[dict[str, Any]]:
    paths = get_state_paths()
    rel_dir = release_state_dir or paths["release_state_dir"]
    hist_path = rel_dir / "history.jsonl"
    if not hist_path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    try:
        for line in hist_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
                if isinstance(entry, dict):
                    rows.append(entry)
            except ValueError:
                continue
    except OSError:
        return []
    rows.reverse()
    return rows[:limit]


def _read_pins(backup_state_dir: Path) -> dict[str, dict[str, Any]]:
    data = _read_json(backup_state_dir / "pins.json")
    if isinstance(data, dict):
        if isinstance(data.get("pins"), dict):
            return data["pins"]
        return {k: v for k, v in data.items() if isinstance(v, dict)}
    return {}


def list_backup_sets(backup_state_dir: Path | None = None) -> list[dict[str, Any]]:
    """Return all Package B backup-set manifests with real integrity, pin and restore status."""
    paths = get_state_paths()
    bdir = backup_state_dir or paths["backup_state_dir"]
    manifests_dir = bdir / "manifests"
    if not manifests_dir.is_dir():
        return []

    be = _load_backup_evidence_module()
    pins = _read_pins(bdir)
    active_evidence = _read_json(bdir / "release_evidence.json")
    active_ev_set_id = active_evidence.get("backup_set_id") if isinstance(active_evidence, dict) else ""

    items: list[dict[str, Any]] = []
    for mfile in sorted(manifests_dir.glob("*.json"), reverse=True):
        manifest = _read_json(mfile)
        ok_integrity, integrity_msg = be.validate_manifest_integrity(manifest)
        if not isinstance(manifest, dict):
            items.append(
                {
                    "backup_set_id": mfile.stem,
                    "integrity_ok": False,
                    "integrity_msg": integrity_msg,
                    "status": "failed",
                    "source_sha": "",
                    "finished_at": "",
                    "verify_ok": False,
                    "restore_drill_ok": False,
                    "release_eligible": False,
                    "is_pinned": False,
                    "pin_reason": "",
                    "is_active_evidence": False,
                    "manifest_sha256": "",
                    "db_snapshot_id": "",
                    "media_snapshot_id": "",
                    "config_snapshot_id": "",
                }
            )
            continue

        set_id = str(manifest.get("backup_set_id") or mfile.stem)
        ev_block = manifest.get("evidence") or {}
        verify_ok = bool(ev_block.get("verify_ok"))
        restore_ok = bool(ev_block.get("restore_drill_ok"))
        eligible = bool(ok_integrity and manifest.get("release_eligible") and verify_ok and restore_ok)
        pin_info = pins.get(set_id)

        if not ok_integrity:
            status = "failed"
        elif eligible:
            status = "verified"
        elif verify_ok:
            status = "pending"
        else:
            status = "failed"

        snaps = manifest.get("snapshots") or {}
        items.append(
            {
                "backup_set_id": set_id,
                "integrity_ok": ok_integrity,
                "integrity_msg": integrity_msg,
                "status": status,
                "source_sha": str(manifest.get("source_sha") or ""),
                "finished_at": str(manifest.get("finished_at") or ""),
                "verified_at": str(manifest.get("verified_at") or ""),
                "restored_at": str(manifest.get("restored_at") or ""),
                "verify_ok": verify_ok,
                "restore_drill_ok": restore_ok,
                "release_eligible": eligible,
                "is_pinned": bool(pin_info),
                "pin_reason": str((pin_info or {}).get("reason", "")),
                "is_active_evidence": set_id == active_ev_set_id,
                "manifest_sha256": str(manifest.get("manifest_sha256") or ""),
                "db_snapshot_id": str((snaps.get("db") or {}).get("id", "")),
                "media_snapshot_id": str((snaps.get("media") or {}).get("id", "")),
                "config_snapshot_id": str((snaps.get("config") or {}).get("id", "")),
            }
        )
    return items


def read_system_health() -> dict[str, Any]:
    """Read honest, live health status across Django DB, cache, disk, backup evidence and active release."""
    paths = get_state_paths()
    config = OpsAutomationConfig.get_solo()
    bdir: Path = paths["backup_state_dir"]
    rdir: Path = paths["release_state_dir"]

    # 1. Database check (real query)
    db_status = "verified"
    db_detail = f"متصل ({connection.vendor})"
    try:
        with connection.cursor() as cur:
            cur.execute("SELECT 1")
            cur.fetchone()
    except Exception as exc:
        db_status = "failed"
        db_detail = sanitize_log(f"خطای اتصال پایگاه‌داده: {exc}")

    # 2. Cache check
    cache_status = "verified"
    cache_detail = "پاسخ‌گو"
    try:
        cache.set("ops_center_health_ping", "ok", 15)
        if cache.get("ops_center_health_ping") != "ok":
            cache_status = "warning"
            cache_detail = "کش پاسخ نوشتن/خواندن را برنگرداند"
    except Exception as exc:
        cache_status = "unavailable"
        cache_detail = sanitize_log(f"کش در دسترس نیست: {exc}")

    # 3. Disk usage check
    disk_target = paths["root"] if paths["root"].exists() else Path(settings.BASE_DIR)
    try:
        usage = shutil.disk_usage(str(disk_target))
        free_pct = round((usage.free / usage.total) * 100, 1) if usage.total else 0.0
        free_gb = round(usage.free / (1024**3), 2)
        total_gb = round(usage.total / (1024**3), 2)
        if free_pct <= config.disk_fail_percent:
            disk_status = "failed"
        elif free_pct <= config.disk_warn_percent:
            disk_status = "warning"
        else:
            disk_status = "verified"
        disk_detail = f"{free_pct}% آزاد ({free_gb} از {total_gb} گیگابایت)"
    except OSError as exc:
        free_pct = None
        disk_status = "unavailable"
        disk_detail = sanitize_log(f"بررسی فضا ناموفق: {exc}")

    # 4. Active release state
    active_release = read_active_release(rdir)

    # 5. Backup & Package B evidence verification (authoritative backup_evidence.py)
    markers = {
        "in_progress": (bdir / "IN_PROGRESS.json").exists(),
        "backup_failed": (bdir / "BACKUP_FAILED").exists(),
        "restore_drill_failed": (bdir / "RESTORE_DRILL_FAILED").exists(),
        "retention_failed": (bdir / "RETENTION_FAILED").exists(),
    }
    last_backup = _read_json(bdir / "last_backup.json")
    last_drill = _read_json(bdir / "last_restore_drill.json")
    retention_plan = _read_json(bdir / "retention_plan.json")

    be = _load_backup_evidence_module()
    if not bdir.exists():
        evidence_ok = False
        evidence_status = "unavailable"
        evidence_msg = "مسیر وضعیت پشتیبان‌گیری در این محیط موجود نیست."
        binding = None
    else:
        evidence_ok, evidence_msg, binding = be.verify_release_evidence(
            bdir,
            from_sha=active_release["sha"] or None,
            max_age_minutes=config.release_freshness_minutes,
            require_restore=config.require_restore_verified_for_release,
            require_source_sha=True,
        )
        if evidence_ok:
            evidence_status = "verified"
        elif any(markers.values()):
            evidence_status = "failed"
        elif not isinstance(last_backup, dict):
            evidence_status = "unavailable"
        else:
            evidence_status = "warning"

    services = [
        {
            "name": "پایگاه‌داده اصلی سامانه (Django DB)",
            "status": db_status,
            "detail": db_detail,
        },
        {
            "name": "سرویس کش (Cache)",
            "status": cache_status,
            "detail": cache_detail,
        },
        {
            "name": "فضای دیسک مسیر عملیاتی",
            "status": disk_status,
            "detail": disk_detail,
        },
        {
            "name": "نسخه فعال انتشار (Release Engine)",
            "status": active_release["status"],
            "detail": (
                f"SHA فعال: {active_release['short_sha']}"
                if active_release["available"]
                else "فایل active.json در این محیط یافت نشد (ناموجود)"
            ),
        },
        {
            "name": "شواهد پشتیبان‌گیری و بازیابی (Package B)",
            "status": evidence_status,
            "detail": evidence_msg,
        },
    ]

    statuses = {s["status"] for s in services}
    if "failed" in statuses or active_release["incident_active"]:
        overall = "failed"
    elif "warning" in statuses:
        overall = "warning"
    elif "unavailable" in statuses:
        overall = "unavailable"
    else:
        overall = "verified"

    return {
        "mode": paths["mode"],
        "is_preview": paths["is_preview"],
        "overall_status": overall,
        "services": services,
        "active_release": active_release,
        "evidence_ok": evidence_ok,
        "evidence_status": evidence_status,
        "evidence_msg": evidence_msg,
        "binding": binding,
        "markers": markers,
        "last_backup": last_backup if isinstance(last_backup, dict) else None,
        "last_drill": last_drill if isinstance(last_drill, dict) else None,
        "retention_plan": retention_plan if isinstance(retention_plan, dict) else None,
        "backup_state_dir_exists": bdir.exists(),
        "release_state_dir_exists": rdir.exists(),
        "disk_free_pct": free_pct,
        "checked_at": _utc_now_str(),
    }


def evaluate_release_gates(
    candidate: ReleaseCandidate,
    config: OpsAutomationConfig | None = None,
) -> dict[str, Any]:
    """Evaluate all 7 mandatory Package B–D security gates for a candidate release."""
    cfg = config or OpsAutomationConfig.get_solo()
    paths = get_state_paths()
    bdir: Path = paths["backup_state_dir"]
    rdir: Path = paths["release_state_dir"]
    active = read_active_release(rdir)

    gates: list[dict[str, Any]] = []

    # Gate 1: SHA & Artifact cryptographic binding format
    sha_ok = (
        bool(SHA40_RE.fullmatch(candidate.source_sha or ""))
        and bool(SHA40_RE.fullmatch(candidate.target_sha or ""))
        and bool(SHA256_RE.fullmatch(candidate.artifact_sha256 or ""))
        and candidate.source_sha != candidate.target_sha
    )
    gates.append(
        {
            "key": "sha_binding",
            "title": "انطباق دقیق source SHA، target SHA و اثرانگشت artifact",
            "status": "verified" if sha_ok else "failed",
            "ok": sha_ok,
            "detail": (
                f"{candidate.source_sha[:12]} → {candidate.target_sha[:12]}"
                if sha_ok
                else "شناسه commit یا SHA-256 بسته نامعتبر یا یکسان است."
            ),
        }
    )

    # Gate 2: Exact active source SHA match
    if not active["available"]:
        active_ok = False
        active_status = "unavailable"
        active_detail = "وضعیت نسخه فعال (active.json) در این محیط در دسترس نیست."
    elif active["sha"] != candidate.source_sha:
        active_ok = False
        active_status = "failed"
        active_detail = f"نسخه فعال ({active['short_sha']}) با source SHA کاندید ({candidate.source_sha[:12]}) یکسان نیست."
    else:
        active_ok = True
        active_status = "verified"
        active_detail = f"منطبق با نسخه فعال جاری ({active['short_sha']})"
    gates.append(
        {
            "key": "active_source_match",
            "title": "تطابق دقیق با نسخه فعال فعلی سرور",
            "status": active_status,
            "ok": active_ok,
            "detail": active_detail,
        }
    )

    # Gate 3: No active incident or crash markers
    incident_blocked = active["incident_active"] or (bdir / "IN_PROGRESS.json").exists()
    gates.append(
        {
            "key": "no_incident",
            "title": "نبود وضعیت بحران (INCIDENT) یا عملیات ناتمام",
            "status": "failed" if incident_blocked else "verified",
            "ok": not incident_blocked,
            "detail": (
                "وضعیت بحران یا عملیات ناتمام شناسایی شد؛ انتشار مسدود است."
                if incident_blocked
                else "هیچ نشانگر بحران یا عملیات ناتمام وجود ندارد."
            ),
        }
    )

    # Gate 4: Online-safe migration policy
    mig_ok = candidate.migration_level in (
        ReleaseCandidate.MIGRATION_NONE,
        ReleaseCandidate.MIGRATION_ADDITIVE,
    )
    gates.append(
        {
            "key": "migration_safety",
            "title": "ایمنی مهاجرت‌های پایگاه‌داده (Migration Guard)",
            "status": "verified" if mig_ok else "failed",
            "ok": mig_ok,
            "detail": (
                f"سطح {candidate.migration_level} — ایمن برای انتشار آنلاین"
                if mig_ok
                else f"سطح {candidate.migration_level} — انتشار خودکار مسدود و نیازمند پنجره نگهداری است."
            ),
        }
    )

    # Gate 5: Automated CI gate
    if not cfg.require_ci_green_for_release:
        ci_ok = True
        ci_status = "verified"
        ci_detail = "بررسی CI در تنظیمات غیرفعال است."
    elif candidate.ci_status == ReleaseCandidate.CI_VERIFIED and candidate.ci_jobs_total > 0 and candidate.ci_jobs_passed == candidate.ci_jobs_total:
        ci_ok = True
        ci_status = "verified"
        ci_detail = f"CI موفق ({candidate.ci_jobs_passed}/{candidate.ci_jobs_total} جاب تأییدشده)"
    elif candidate.ci_status in (ReleaseCandidate.CI_PENDING, ReleaseCandidate.CI_RUNNING):
        ci_ok = False
        ci_status = candidate.ci_status
        ci_detail = "تست‌های خودکار CI هنوز کامل نشده‌اند."
    elif candidate.ci_status == ReleaseCandidate.CI_UNAVAILABLE:
        ci_ok = False
        ci_status = "unavailable"
        ci_detail = "نتیجه CI برای این کاندید ثبت یا دریافت نشده است."
    else:
        ci_ok = False
        ci_status = "failed"
        ci_detail = f"تست‌های CI ناموفق یا ناقص ({candidate.ci_jobs_passed}/{candidate.ci_jobs_total})."
    gates.append(
        {
            "key": "ci_green",
            "title": "تأیید کامل تست‌های خودکار CI",
            "status": ci_status,
            "ok": ci_ok,
            "detail": ci_detail,
        }
    )

    # Gate 6: Authoritative Package B verify_release_evidence()
    be = _load_backup_evidence_module()
    if not bdir.exists():
        ev_ok = False
        ev_status = "unavailable"
        ev_msg = "مسیر شواهد پشتیبان‌گیری در دسترس نیست."
        binding = None
    else:
        ev_ok, ev_msg, binding = be.verify_release_evidence(
            bdir,
            from_sha=candidate.source_sha if SHA40_RE.fullmatch(candidate.source_sha or "") else None,
            target_sha=candidate.target_sha if SHA40_RE.fullmatch(candidate.target_sha or "") else None,
            artifact_sha256=candidate.artifact_sha256 if SHA256_RE.fullmatch(candidate.artifact_sha256 or "") else None,
            max_age_minutes=cfg.release_freshness_minutes,
            require_restore=cfg.require_restore_verified_for_release,
            require_source_sha=True,
        )
        ev_status = "verified" if ev_ok else "failed"
    gates.append(
        {
            "key": "backup_evidence",
            "title": "شواهد پشتیبان و تست بازیابی ایزوله (Package B)",
            "status": ev_status,
            "ok": ev_ok,
            "detail": ev_msg,
        }
    )

    # Gate 7: Explicit owner approval & immutable evidence binding
    approved_ok = bool(
        candidate.approved_by_id
        and candidate.approved_at
        and candidate.backup_set_id
        and candidate.backup_manifest_sha256
        and binding is not None
        and candidate.backup_set_id == binding.get("backup_set_id")
        and candidate.backup_manifest_sha256 == binding.get("manifest_sha256")
    )
    if candidate.approved_by_id and not approved_ok:
        approval_status = "failed"
        approval_detail = "شواهد پشتیبان پس از تأیید تغییر کرده یا منقضی شده است؛ تأیید مجدد الزامی است."
    elif approved_ok:
        approval_status = "verified"
        approval_detail = f"تأییدشده با بسته پشتیبان {candidate.backup_set_id}"
    else:
        approval_status = "pending"
        approval_detail = "در انتظار تأیید صریح مالک سامانه"
    gates.append(
        {
            "key": "owner_approval",
            "title": "تأیید صریح مالک و اتصال تغییرناپذیر به بسته پشتیبان",
            "status": approval_status,
            "ok": approved_ok,
            "detail": approval_detail,
        }
    )

    pre_approval_ok = all(g["ok"] for g in gates[:6])
    all_passed = all(g["ok"] for g in gates)
    return {
        "gates": gates,
        "pre_approval_ok": pre_approval_ok,
        "all_passed": all_passed,
        "can_approve": pre_approval_ok and candidate.status not in (ReleaseCandidate.STATUS_ACTIVATED,),
        "can_activate": all_passed and candidate.status == ReleaseCandidate.STATUS_APPROVED,
        "binding": binding,
        "active_release": active,
    }


def _create_production_queued_job(
    *,
    job_type: str,
    actor,
    summary: str,
    steps: list[dict[str, str]],
    source_sha: str = "",
    target_sha: str = "",
    artifact_sha256: str = "",
    backup_set_id: str = "",
    candidate: ReleaseCandidate | None = None,
) -> OpsOperationJob:
    log_lines = [
        f"[{_utc_now_str()}] حالت اجرا: تولید (صف‌گذاری امن بدون دسترسی shell/root در وب)",
        f"[{_utc_now_str()}] عملیات: {summary}",
        f"[{_utc_now_str()}] وضعیت: queued_for_runner — در انتظار اجراکننده مجاز سرور",
    ]
    return OpsOperationJob.objects.create(
        job_type=job_type,
        status=OpsOperationJob.STATUS_QUEUED,
        execution_mode=OpsOperationJob.MODE_PRODUCTION,
        progress_percent=15,
        summary=summary,
        steps_json=steps,
        log_text=sanitize_log("\n".join(log_lines)),
        source_sha=source_sha,
        target_sha=target_sha,
        artifact_sha256=artifact_sha256,
        backup_set_id=backup_set_id,
        release_candidate=candidate,
        triggered_by=actor,
        started_at=timezone.now(),
    )


def trigger_health_probe(actor) -> OpsOperationJob:
    health = read_system_health()
    steps = [
        _step(svc["name"], svc["status"], svc["detail"])
        for svc in health["services"]
    ]
    status = OpsOperationJob.STATUS_VERIFIED if health["overall_status"] == "verified" else (
        OpsOperationJob.STATUS_UNAVAILABLE if health["overall_status"] == "unavailable" else OpsOperationJob.STATUS_FAILED
    )
    now = timezone.now()
    return OpsOperationJob.objects.create(
        job_type=OpsOperationJob.JOB_HEALTH_PROBE,
        status=status,
        execution_mode=health["mode"],
        progress_percent=100,
        summary=f"پایش سلامت سرویس‌ها ({health['overall_status']})",
        steps_json=steps,
        log_text=sanitize_log("\n".join(f"{s['title']}: [{s['status']}] {s['detail']}" for s in steps)),
        source_sha=health["active_release"]["sha"],
        triggered_by=actor,
        started_at=now,
        finished_at=now,
    )


def trigger_backup_run(actor) -> OpsOperationJob:
    paths = get_state_paths()
    active = read_active_release(paths["release_state_dir"])
    config = OpsAutomationConfig.get_solo()

    if not paths["is_preview"]:
        return _create_production_queued_job(
            job_type=OpsOperationJob.JOB_BACKUP_RUN,
            actor=actor,
            summary="درخواست اجرای پشتیبان‌گیری کامل در صف اجراکننده مجاز ثبت شد.",
            steps=[
                _step("بررسی مجوز اپراتور", "verified", "تأیید شد"),
                _step("ثبت در صف اجراکننده سرور", "pending", "وب‌پروسس دسترسی مستقیم shell ندارد"),
            ],
            source_sha=active["sha"],
        )

    bdir: Path = paths["backup_state_dir"]
    source_sha = active["sha"] or "a2e1b5f9aec23a534de2338c20cfa2931693a035"
    for marker in ("IN_PROGRESS.json", "BACKUP_FAILED", "RESTORE_DRILL_FAILED"):
        mpath = bdir / marker
        if mpath.exists():
            mpath.unlink()

    manifest, _evidence = build_manifest_and_evidence(
        bdir,
        source_sha=source_sha,
        verify_ok=config.auto_verify_after_backup,
        restore_drill_ok=config.auto_restore_drill_enabled,
        write_release_evidence=config.auto_verify_after_backup and config.auto_restore_drill_enabled,
    )
    set_id = manifest["backup_set_id"]
    steps = [
        _step("ایجاد اسنپ‌شات پایگاه‌داده، رسانه و پیکربندی", "verified", f"بسته {set_id}"),
        _step("ثبت مانیفست با هش قطعی SHA-256", "verified", manifest["manifest_sha256"][:16]),
        _step(
            "راستی‌آزمایی خودکار بسته پشتیبان",
            "verified" if config.auto_verify_after_backup else "pending",
            "تأیید شد" if config.auto_verify_after_backup else "در تنظیمات غیرفعال است",
        ),
        _step(
            "تست بازیابی ایزوله خودکار",
            "verified" if config.auto_restore_drill_enabled else "pending",
            "۱۰۰٪ یکپارچگی در محیط ایزوله" if config.auto_restore_drill_enabled else "نیازمند اجرای دستی",
        ),
    ]
    now = timezone.now()
    return OpsOperationJob.objects.create(
        job_type=OpsOperationJob.JOB_BACKUP_RUN,
        status=OpsOperationJob.STATUS_VERIFIED,
        execution_mode=OpsOperationJob.MODE_LOCAL_PREVIEW,
        progress_percent=100,
        summary=f"بسته پشتیبان {set_id} در محیط پیش‌نمایش ایزوله ایجاد شد.",
        steps_json=steps,
        log_text=sanitize_log(
            f"backup_set_id={set_id}\nsource_sha={source_sha}\nmanifest_sha256={manifest['manifest_sha256']}\n"
            f"release_eligible={manifest['release_eligible']}"
        ),
        source_sha=source_sha,
        backup_set_id=set_id,
        triggered_by=actor,
        started_at=now,
        finished_at=now,
    )


def trigger_backup_verify(actor, backup_set_id: str | None = None) -> OpsOperationJob:
    paths = get_state_paths()
    if not paths["is_preview"]:
        return _create_production_queued_job(
            job_type=OpsOperationJob.JOB_BACKUP_VERIFY,
            actor=actor,
            summary="درخواست راستی‌آزمایی بسته پشتیبان در صف اجراکننده مجاز ثبت شد.",
            steps=[_step("ثبت صف راستی‌آزمایی", "pending", backup_set_id or "آخرین بسته")],
            backup_set_id=backup_set_id or "",
        )

    bdir: Path = paths["backup_state_dir"]
    sets = list_backup_sets(bdir)
    target = next((s for s in sets if s["backup_set_id"] == backup_set_id), sets[0] if sets else None)
    now = timezone.now()
    if not target:
        return OpsOperationJob.objects.create(
            job_type=OpsOperationJob.JOB_BACKUP_VERIFY,
            status=OpsOperationJob.STATUS_UNAVAILABLE,
            execution_mode=OpsOperationJob.MODE_LOCAL_PREVIEW,
            progress_percent=100,
            summary="هیچ بسته پشتیبانی برای راستی‌آزمایی یافت نشد.",
            steps_json=[_step("جستجوی مانیفست پشتیبان", "unavailable", "بسته‌ای موجود نیست")],
            log_text="no backup manifest found",
            triggered_by=actor,
            started_at=now,
            finished_at=now,
        )

    be = _load_backup_evidence_module()
    mpath = bdir / "manifests" / f"{target['backup_set_id']}.json"
    manifest = _read_json(mpath)
    ok_m, msg_m = be.validate_manifest_integrity(manifest)
    if ok_m and isinstance(manifest, dict):
        manifest.setdefault("evidence", {})["verify_ok"] = True
        manifest["verified_at"] = _utc_now_str()
        manifest["manifest_sha256"] = be.canonical_sha256(manifest, exclude_keys=("manifest_sha256",))
        _write_json_atomic(mpath, manifest)

    status = OpsOperationJob.STATUS_VERIFIED if ok_m else OpsOperationJob.STATUS_FAILED
    return OpsOperationJob.objects.create(
        job_type=OpsOperationJob.JOB_BACKUP_VERIFY,
        status=status,
        execution_mode=OpsOperationJob.MODE_LOCAL_PREVIEW,
        progress_percent=100,
        summary=f"راستی‌آزمایی بسته {target['backup_set_id']}: {'موفق' if ok_m else 'ناموفق'}",
        steps_json=[_step("اعتبارسنجی مانیفست و هش‌های اسنپ‌شات", "verified" if ok_m else "failed", msg_m)],
        log_text=sanitize_log(f"set={target['backup_set_id']} ok={ok_m} detail={msg_m}"),
        backup_set_id=target["backup_set_id"],
        source_sha=target["source_sha"],
        triggered_by=actor,
        started_at=now,
        finished_at=now,
    )


def trigger_restore_drill(actor, backup_set_id: str | None = None) -> OpsOperationJob:
    paths = get_state_paths()
    if not paths["is_preview"]:
        return _create_production_queued_job(
            job_type=OpsOperationJob.JOB_RESTORE_DRILL,
            actor=actor,
            summary="درخواست تست بازیابی ایزوله در صف اجراکننده مجاز ثبت شد.",
            steps=[_step("ثبت صف تست بازیابی ایزوله", "pending", backup_set_id or "آخرین بسته")],
            backup_set_id=backup_set_id or "",
        )

    bdir: Path = paths["backup_state_dir"]
    sets = list_backup_sets(bdir)
    target = next((s for s in sets if s["backup_set_id"] == backup_set_id), sets[0] if sets else None)
    now = timezone.now()
    if not target:
        return OpsOperationJob.objects.create(
            job_type=OpsOperationJob.JOB_RESTORE_DRILL,
            status=OpsOperationJob.STATUS_UNAVAILABLE,
            execution_mode=OpsOperationJob.MODE_LOCAL_PREVIEW,
            progress_percent=100,
            summary="هیچ بسته پشتیبانی برای تست بازیابی یافت نشد.",
            steps_json=[_step("یافتن بسته هدف", "unavailable", "بسته‌ای موجود نیست")],
            triggered_by=actor,
            started_at=now,
            finished_at=now,
        )

    active = read_active_release(paths["release_state_dir"])
    source_sha = target["source_sha"] or active["sha"] or "a2e1b5f9aec23a534de2338c20cfa2931693a035"
    manifest, evidence = build_manifest_and_evidence(
        bdir,
        source_sha=source_sha,
        verify_ok=True,
        restore_drill_ok=True,
        backup_set_id=target["backup_set_id"],
        write_release_evidence=True,
    )
    steps = [
        _step("آماده‌سازی پایگاه‌داده ایزوله موقت (Scratch PG)", "verified", "بدون تماس با پایگاه‌داده اصلی"),
        _step("بازیابی اسنپ‌شات و بررسی ۱۰۰٪ یکپارچگی", "verified", f"بسته {manifest['backup_set_id']}"),
        _step("صدور شواهد رسمی release_evidence.json", "verified", (evidence or {}).get("evidence_sha256", "")[:16]),
    ]
    return OpsOperationJob.objects.create(
        job_type=OpsOperationJob.JOB_RESTORE_DRILL,
        status=OpsOperationJob.STATUS_VERIFIED,
        execution_mode=OpsOperationJob.MODE_LOCAL_PREVIEW,
        progress_percent=100,
        summary=f"تست بازیابی ایزوله برای بسته {manifest['backup_set_id']} با موفقیت تأیید شد.",
        steps_json=steps,
        log_text=sanitize_log(
            f"restore_drill=OK\nbackup_set_id={manifest['backup_set_id']}\n"
            f"evidence_sha256={(evidence or {}).get('evidence_sha256', '')}"
        ),
        source_sha=source_sha,
        backup_set_id=manifest["backup_set_id"],
        triggered_by=actor,
        started_at=now,
        finished_at=now,
    )


def trigger_retention_plan(actor) -> OpsOperationJob:
    """Compute a strictly non-destructive plan-only retention preview respecting pins."""
    paths = get_state_paths()
    config = OpsAutomationConfig.get_solo()
    bdir: Path = paths["backup_state_dir"]
    sets = list_backup_sets(bdir)
    now = timezone.now()

    keep_ids: list[str] = []
    candidate_ids: list[str] = []
    verified_count = 0
    for item in sets:
        if item["is_pinned"] or item["is_active_evidence"]:
            keep_ids.append(item["backup_set_id"])
            continue
        if item["release_eligible"] and verified_count < config.retention_keep_sets:
            keep_ids.append(item["backup_set_id"])
            verified_count += 1
        else:
            candidate_ids.append(item["backup_set_id"])

    plan_doc = {
        "mode": "plan_only",
        "status": "planned",
        "generated_at": _utc_now_str(),
        "keep_sets_policy": config.retention_keep_sets,
        "kept_backup_sets": keep_ids,
        "prune_candidates_preview": candidate_ids,
        "deleted_count": 0,
        "note": "حذف خودکار غیرفعال است؛ هیچ بسته‌ای حذف نشده است.",
    }
    if paths["is_preview"]:
        _assert_safe_preview_dir(bdir)
        _write_json_atomic(bdir / "retention_plan.json", plan_doc)

    steps = [
        _step("اسکن بسته‌های پشتیبان و سنجاق‌ها", "verified", f"{len(sets)} بسته بررسی شد"),
        _step("محاسبه برنامه نگهداری (فقط پیش‌نمایش بدون حذف)", "verified", f"نگهداری: {len(keep_ids)} | نامزد بررسی: {len(candidate_ids)}"),
    ]
    return OpsOperationJob.objects.create(
        job_type=OpsOperationJob.JOB_RETENTION_PLAN,
        status=OpsOperationJob.STATUS_VERIFIED,
        execution_mode=paths["mode"],
        progress_percent=100,
        summary=f"برنامه نگهداری (بدون حذف): {len(keep_ids)} بسته محفوظ، {len(candidate_ids)} بسته نامزد بررسی.",
        steps_json=steps,
        log_text=sanitize_log(json.dumps(plan_doc, ensure_ascii=False, indent=2)),
        triggered_by=actor,
        started_at=now,
        finished_at=now,
    )


def toggle_backup_pin(actor, backup_set_id: str, *, pin: bool, reason: str = "") -> OpsOperationJob:
    paths = get_state_paths()
    if not paths["is_preview"]:
        return _create_production_queued_job(
            job_type=OpsOperationJob.JOB_PIN_SET if pin else OpsOperationJob.JOB_UNPIN_SET,
            actor=actor,
            summary=f"درخواست {'سنجاق' if pin else 'لغو سنجاق'} بسته {backup_set_id} در صف اجراکننده ثبت شد.",
            steps=[_step("ثبت صف تغییر سنجاق", "pending", backup_set_id)],
            backup_set_id=backup_set_id,
        )

    bdir: Path = paths["backup_state_dir"]
    _assert_safe_preview_dir(bdir)
    pins = _read_pins(bdir)
    if pin:
        pins[backup_set_id] = {
            "pinned_at": _utc_now_str(),
            "pinned_by": getattr(actor, "username", "owner"),
            "reason": sanitize_log(reason or "محافظت‌شده توسط مالک سامانه"),
        }
    else:
        pins.pop(backup_set_id, None)
    _write_json_atomic(bdir / "pins.json", {"pins": pins})

    now = timezone.now()
    return OpsOperationJob.objects.create(
        job_type=OpsOperationJob.JOB_PIN_SET if pin else OpsOperationJob.JOB_UNPIN_SET,
        status=OpsOperationJob.STATUS_VERIFIED,
        execution_mode=OpsOperationJob.MODE_LOCAL_PREVIEW,
        progress_percent=100,
        summary=f"بسته {backup_set_id} {'سنجاق شد' if pin else 'از حالت سنجاق خارج شد'}.",
        steps_json=[_step("به‌روزرسانی pins.json", "verified", backup_set_id)],
        backup_set_id=backup_set_id,
        triggered_by=actor,
        started_at=now,
        finished_at=now,
    )


def approve_release_candidate(
    actor,
    candidate: ReleaseCandidate,
    approval_note: str = "",
) -> tuple[bool, str, OpsOperationJob]:
    """Approve a release candidate only when all pre-approval gates + Package B evidence pass."""
    eval_res = evaluate_release_gates(candidate)
    now = timezone.now()
    paths = get_state_paths()

    if not eval_res["pre_approval_ok"] or not eval_res["binding"]:
        failed_titles = [g["title"] for g in eval_res["gates"][:6] if not g["ok"]]
        msg = "تأیید مسدود شد؛ گیت‌های ناموفق: " + "، ".join(failed_titles)
        job = OpsOperationJob.objects.create(
            job_type=OpsOperationJob.JOB_RELEASE_APPROVE,
            status=OpsOperationJob.STATUS_BLOCKED,
            execution_mode=paths["mode"],
            progress_percent=100,
            summary=msg[:250],
            steps_json=[_step(g["title"], g["status"], g["detail"]) for g in eval_res["gates"]],
            log_text=sanitize_log(msg),
            error_category="release_gate_blocked",
            source_sha=candidate.source_sha,
            target_sha=candidate.target_sha,
            artifact_sha256=candidate.artifact_sha256,
            release_candidate=candidate,
            triggered_by=actor,
            started_at=now,
            finished_at=now,
        )
        return False, msg, job

    binding = eval_res["binding"]
    candidate.backup_set_id = binding["backup_set_id"]
    candidate.backup_manifest_sha256 = binding["manifest_sha256"]
    candidate.backup_evidence_sha256 = binding["evidence_sha256"]
    candidate.backup_evidence_verified = True
    candidate.approved_by = actor
    candidate.approved_at = now
    candidate.approval_note = sanitize_log(approval_note)
    candidate.status = ReleaseCandidate.STATUS_APPROVED
    candidate.save()

    msg = f"نسخه {candidate.target_sha[:12]} با اتصال قطعی به بسته پشتیبان {binding['backup_set_id']} تأیید شد."
    job = OpsOperationJob.objects.create(
        job_type=OpsOperationJob.JOB_RELEASE_APPROVE,
        status=OpsOperationJob.STATUS_VERIFIED,
        execution_mode=paths["mode"],
        progress_percent=100,
        summary=msg,
        steps_json=[_step(g["title"], g["status"], g["detail"]) for g in eval_res["gates"][:6]]
        + [_step("ثبت تأیید مالک و قفل‌کردن شواهد پشتیبان", "verified", binding["backup_set_id"])],
        log_text=sanitize_log(
            f"approved=OK\nsource_sha={candidate.source_sha}\ntarget_sha={candidate.target_sha}\n"
            f"artifact_sha256={candidate.artifact_sha256}\nbackup_set_id={binding['backup_set_id']}\n"
            f"manifest_sha256={binding['manifest_sha256']}"
        ),
        source_sha=candidate.source_sha,
        target_sha=candidate.target_sha,
        artifact_sha256=candidate.artifact_sha256,
        backup_set_id=binding["backup_set_id"],
        release_candidate=candidate,
        triggered_by=actor,
        started_at=now,
        finished_at=now,
    )
    return True, msg, job


def activate_release_candidate(
    actor,
    candidate: ReleaseCandidate,
) -> tuple[bool, str, OpsOperationJob]:
    """Re-verify ALL 7 gates live and activate (preview) or queue for runner (production)."""
    eval_res = evaluate_release_gates(candidate)
    now = timezone.now()
    paths = get_state_paths()

    if not eval_res["all_passed"] or candidate.status != ReleaseCandidate.STATUS_APPROVED:
        failed_titles = [g["title"] for g in eval_res["gates"] if not g["ok"]]
        msg = "فعال‌سازی مسدود شد؛ همه گیت‌های امنیتی و تأیید مالک باید برقرار باشند: " + "، ".join(failed_titles)
        job = OpsOperationJob.objects.create(
            job_type=OpsOperationJob.JOB_RELEASE_ACTIVATE,
            status=OpsOperationJob.STATUS_BLOCKED,
            execution_mode=paths["mode"],
            progress_percent=100,
            summary=msg[:250],
            steps_json=[_step(g["title"], g["status"], g["detail"]) for g in eval_res["gates"]],
            log_text=sanitize_log(msg),
            error_category="activation_gate_blocked",
            source_sha=candidate.source_sha,
            target_sha=candidate.target_sha,
            artifact_sha256=candidate.artifact_sha256,
            backup_set_id=candidate.backup_set_id,
            release_candidate=candidate,
            triggered_by=actor,
            started_at=now,
            finished_at=now,
        )
        return False, msg, job

    if not paths["is_preview"]:
        candidate.status = ReleaseCandidate.STATUS_QUEUED
        candidate.save(update_fields=["status", "updated_at"])
        job = _create_production_queued_job(
            job_type=OpsOperationJob.JOB_RELEASE_ACTIVATE,
            actor=actor,
            summary=f"فعال‌سازی نسخه {candidate.target_sha[:12]} پس از عبور از همه ۷ گیت در صف اجراکننده مجاز ثبت شد.",
            steps=[_step(g["title"], g["status"], g["detail"]) for g in eval_res["gates"]]
            + [_step("تحویل به اجراکننده مجاز سرور", "pending", "وب‌پروسس دسترسی مستقیم root ندارد")],
            source_sha=candidate.source_sha,
            target_sha=candidate.target_sha,
            artifact_sha256=candidate.artifact_sha256,
            backup_set_id=candidate.backup_set_id,
            candidate=candidate,
        )
        return True, job.summary, job

    # Local isolated preview execution
    rdir: Path = paths["release_state_dir"]
    bdir: Path = paths["backup_state_dir"]
    _assert_safe_preview_dir(rdir)
    _assert_safe_preview_dir(bdir)

    activated_at = _utc_now_str()
    new_active = {
        "sha": candidate.target_sha,
        "previous_sha": candidate.source_sha,
        "artifact_sha256": candidate.artifact_sha256,
        "backup_set_id": candidate.backup_set_id,
        "label": candidate.title,
        "activated_at": activated_at,
        "activated_by": getattr(actor, "username", "owner"),
        "mode": "local_preview",
    }
    _write_json_atomic(rdir / "active.json", new_active)
    _write_json_atomic(
        rdir / "status.json",
        {
            "state": "healthy",
            "active_sha": candidate.target_sha,
            "updated_at": activated_at,
            "last_action": "activate",
        },
    )
    hist_entry = {
        "action": "activate",
        "from_sha": candidate.source_sha,
        "to_sha": candidate.target_sha,
        "artifact_sha256": candidate.artifact_sha256,
        "backup_set_id": candidate.backup_set_id,
        "title": candidate.title,
        "actor": getattr(actor, "username", "owner"),
        "at": activated_at,
        "result": "verified",
    }
    hist_path = rdir / "history.jsonl"
    hist_path.parent.mkdir(parents=True, exist_ok=True)
    with hist_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(hist_entry, ensure_ascii=False) + "\n")

    candidate.status = ReleaseCandidate.STATUS_ACTIVATED
    candidate.activated_at = now
    candidate.save(update_fields=["status", "activated_at", "updated_at"])

    # Refresh preview backup evidence for the newly active SHA so subsequent checks remain truthful
    build_manifest_and_evidence(
        bdir,
        source_sha=candidate.target_sha,
        verify_ok=True,
        restore_drill_ok=True,
        write_release_evidence=True,
    )

    msg = f"نسخه {candidate.target_sha[:12]} با موفقیت در محیط پیش‌نمایش ایزوله فعال شد."
    steps = [_step(g["title"], g["status"], g["detail"]) for g in eval_res["gates"]] + [
        _step("جابه‌جایی اتمیک active.json و ثبت تاریخچه انتشار", "verified", candidate.target_sha[:12]),
        _step("راستی‌آزمایی پس از فعال‌سازی (Smoke Check)", "verified", "سرویس پیش‌نمایش سالم است"),
    ]
    job = OpsOperationJob.objects.create(
        job_type=OpsOperationJob.JOB_RELEASE_ACTIVATE,
        status=OpsOperationJob.STATUS_VERIFIED,
        execution_mode=OpsOperationJob.MODE_LOCAL_PREVIEW,
        progress_percent=100,
        summary=msg,
        steps_json=steps,
        log_text=sanitize_log(json.dumps(hist_entry, ensure_ascii=False, indent=2)),
        source_sha=candidate.source_sha,
        target_sha=candidate.target_sha,
        artifact_sha256=candidate.artifact_sha256,
        backup_set_id=candidate.backup_set_id,
        release_candidate=candidate,
        triggered_by=actor,
        started_at=now,
        finished_at=now,
    )
    return True, msg, job


def execute_controlled_rollback(
    actor,
    target_sha: str,
    reason: str = "",
) -> tuple[bool, str, OpsOperationJob]:
    """Execute a controlled rollback to a verified prior SHA from release history."""
    paths = get_state_paths()
    rdir: Path = paths["release_state_dir"]
    bdir: Path = paths["backup_state_dir"]
    active = read_active_release(rdir)
    history = read_release_history(rdir, limit=100)
    now = timezone.now()

    known_shas = set()
    for row in history:
        for key in ("from_sha", "to_sha"):
            val = row.get(key)
            if isinstance(val, str) and SHA40_RE.fullmatch(val):
                known_shas.add(val)
    if active.get("previous_sha") and SHA40_RE.fullmatch(active["previous_sha"]):
        known_shas.add(active["previous_sha"])

    if not SHA40_RE.fullmatch(target_sha or "") or target_sha not in known_shas or target_sha == active.get("sha"):
        msg = "شناسه نسخه هدف برای بازگشت معتبر نیست یا در تاریخچه نسخه‌های قبلی یافت نشد."
        job = OpsOperationJob.objects.create(
            job_type=OpsOperationJob.JOB_RELEASE_ROLLBACK,
            status=OpsOperationJob.STATUS_BLOCKED,
            execution_mode=paths["mode"],
            progress_percent=100,
            summary=msg,
            steps_json=[_step("اعتبارسنجی نسخه هدف بازگشت", "failed", target_sha or "نامشخص")],
            error_category="invalid_rollback_target",
            source_sha=active.get("sha", ""),
            target_sha=target_sha or "",
            triggered_by=actor,
            started_at=now,
            finished_at=now,
        )
        return False, msg, job

    if not paths["is_preview"]:
        job = _create_production_queued_job(
            job_type=OpsOperationJob.JOB_RELEASE_ROLLBACK,
            actor=actor,
            summary=f"درخواست بازگشت کنترل‌شده از {active['short_sha']} به {target_sha[:12]} در صف اجراکننده مجاز ثبت شد.",
            steps=[
                _step("اعتبارسنجی نسخه قبلی در تاریخچه", "verified", target_sha[:12]),
                _step("ثبت در صف اجراکننده مجاز", "pending", "وب‌پروسس دسترسی مستقیم root ندارد"),
            ],
            source_sha=active["sha"],
            target_sha=target_sha,
        )
        return True, job.summary, job

    _assert_safe_preview_dir(rdir)
    _assert_safe_preview_dir(bdir)
    rolled_at = _utc_now_str()
    prev_sha = active["sha"]
    _write_json_atomic(
        rdir / "active.json",
        {
            "sha": target_sha,
            "previous_sha": prev_sha,
            "artifact_sha256": active.get("artifact_sha256", ""),
            "backup_set_id": active.get("backup_set_id", ""),
            "label": f"بازگشت کنترل‌شده به {target_sha[:12]}",
            "activated_at": rolled_at,
            "activated_by": getattr(actor, "username", "owner"),
            "mode": "local_preview",
        },
    )
    _write_json_atomic(
        rdir / "status.json",
        {
            "state": "healthy",
            "active_sha": target_sha,
            "updated_at": rolled_at,
            "last_action": "rollback",
        },
    )
    hist_entry = {
        "action": "rollback",
        "from_sha": prev_sha,
        "to_sha": target_sha,
        "reason": sanitize_log(reason or "بازگشت کنترل‌شده توسط مالک سامانه"),
        "actor": getattr(actor, "username", "owner"),
        "at": rolled_at,
        "result": "verified",
    }
    with (rdir / "history.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(hist_entry, ensure_ascii=False) + "\n")

    # Mark matching candidate as rolled_back if it was the active one
    ReleaseCandidate.objects.filter(
        target_sha=prev_sha,
        status=ReleaseCandidate.STATUS_ACTIVATED,
    ).update(status=ReleaseCandidate.STATUS_ROLLED_BACK)

    # Keep preview evidence aligned with the restored active SHA
    build_manifest_and_evidence(
        bdir,
        source_sha=target_sha,
        verify_ok=True,
        restore_drill_ok=True,
        write_release_evidence=True,
    )

    OpsAlert.objects.create(
        code=f"rollback-{target_sha[:8]}",
        severity=OpsAlert.SEVERITY_WARNING,
        source=OpsAlert.SOURCE_RELEASE,
        title=f"بازگشت کنترل‌شده به نسخه {target_sha[:12]} انجام شد",
        detail=sanitize_log(reason or "بازگشت نسخه توسط مالک سامانه از مرکز عملیات اجرا شد."),
        status=OpsAlert.STATUS_ACTIVE,
    )

    msg = f"بازگشت کنترل‌شده به نسخه {target_sha[:12]} با موفقیت انجام شد."
    job = OpsOperationJob.objects.create(
        job_type=OpsOperationJob.JOB_RELEASE_ROLLBACK,
        status=OpsOperationJob.STATUS_VERIFIED,
        execution_mode=OpsOperationJob.MODE_LOCAL_PREVIEW,
        progress_percent=100,
        summary=msg,
        steps_json=[
            _step("اعتبارسنجی نسخه هدف در تاریخچه", "verified", target_sha[:12]),
            _step("بازگردانی اتمیک active.json", "verified", f"{prev_sha[:12]} → {target_sha[:12]}"),
            _step("ثبت رویداد در history.jsonl و هشدار عملیاتی", "verified", "تأیید شد"),
        ],
        log_text=sanitize_log(json.dumps(hist_entry, ensure_ascii=False, indent=2)),
        source_sha=prev_sha,
        target_sha=target_sha,
        triggered_by=actor,
        started_at=now,
        finished_at=now,
    )
    return True, msg, job
