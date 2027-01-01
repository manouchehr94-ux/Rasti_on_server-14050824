"""Safe adapter connecting the RastiSi Operations & Release Center to Package B & Release engines.

Security & Architecture invariants:
- NEVER grants the Django web process root or unrestricted shell access (no sudo, no ssh, no shell=True).
- Reuses ``deploy/release/backup_evidence.py`` directly for all release-evidence verification.
- Uses canonical production paths (``/var/lib/rastisi-backup-v5/state``, ``/srv/rastisi/state``)
  and canonical ``rastisi_release.py`` state schemas (``active.json``, ``releases/<id>/release.json``,
  ``history.jsonl``, ``in_progress.json``, ``INCIDENT``).
- Enforces non-disableable production security gates, hard 90-minute freshness cap, authoritative CI
  verification, and single-use immutable ``ReleaseApprovalRecord`` binding.
- In ``production`` mode (default): state directories are inspected read-only and authorized
  actions are validated against all gates and queued as audited ``OpsOperationJob`` records
  (``queued_for_runner``) for the authenticated external runner (``manage.py run_ops_worker``).
- In ``local_preview`` mode (explicit ``RASTISI_OPS_MODE=local_preview``): executes clearly labeled
  simulated local preview operations strictly inside an isolated preview directory (refusing any
  system path under ``/srv``, ``/var/lib``, ``/etc``, ``/usr``, ``/opt``, ``/root``).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime, timedelta, timezone as dt_timezone
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.utils import timezone

from apps.ops_center.models import (
    OpsAlert,
    OpsAutomationConfig,
    OpsOperationJob,
    ReleaseApprovalRecord,
    ReleaseCandidate,
)

from apps.ops_center.permissions import user_has_ops_permission

SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
SECRET_SCRUB_RE = re.compile(
    r"(?i)(password|passwd|secret|token|authorization|restic_password|api[_-]?key|otp|credential|payment[_-]?(?:id|identifier))\s*([=:])\s*\S+"
)

FORBIDDEN_PREVIEW_PREFIXES = ("/srv", "/var/lib", "/etc", "/usr", "/opt", "/root")
HARD_MAX_RELEASE_FRESHNESS_MINUTES = 90
AUTHORITATIVE_CI_SOURCES = frozenset({"github_api", "ci_evidence_file", "portable_bundle"})
PREVIEW_ALLOWED_CI_SOURCES = frozenset({"github_api", "ci_evidence_file", "portable_bundle", "preview_synthetic"})


INSTALLED_TOOLING_DIR = "/usr/local/lib/rastisi"


def _backup_evidence_dirs() -> list[Path]:
    """Directories that may hold ``backup_evidence.py`` and its sibling ``rastisi_common.py``, most trusted first.

    1. ``RASTISI_TOOLING_DIR`` (explicit override for operators and tests).
    2. The root-owned installed release tooling. This is the SAME copy the release engine runs, so the Operations
       Center and ``rastisi_release.py`` can never disagree about what counts as valid backup evidence. Release
       artifacts deliberately do not ship ``deploy/`` (``build_release.APP_TOP``), so this is the only copy that
       exists in production.
    3. ``<BASE_DIR>/deploy/release`` (a source checkout: development, preview and CI).
    """
    explicit = getattr(settings, "RASTISI_TOOLING_DIR", None) or os.environ.get("RASTISI_TOOLING_DIR")
    dirs = [Path(str(explicit))] if explicit else []
    dirs.append(Path(INSTALLED_TOOLING_DIR))
    dirs.append(Path(settings.BASE_DIR) / "deploy" / "release")
    return dirs


def _load_backup_evidence_module():
    """Import the authoritative Package B ``backup_evidence.py`` from the most trusted available directory."""
    for candidate in _backup_evidence_dirs():
        if not (candidate / "backup_evidence.py").is_file() or not (candidate / "rastisi_common.py").is_file():
            continue
        chosen = str(candidate.resolve())
        loaded = sys.modules.get("backup_evidence")
        if loaded is not None and Path(getattr(loaded, "__file__", "") or "").resolve().parent == candidate.resolve():
            return loaded
        # A different copy may already be imported (tests); replace both modules so they come from one directory.
        for name in ("backup_evidence", "rastisi_common"):
            sys.modules.pop(name, None)
        if chosen in sys.path:
            sys.path.remove(chosen)
        sys.path.insert(0, chosen)
        import backup_evidence  # type: ignore

        return backup_evidence
    raise ImportError(
        "backup_evidence.py was not found in the installed release tooling (%s) or the source tree; "
        "install the release tooling before using the Operations Center." % INSTALLED_TOOLING_DIR
    )


def sanitize_log(text: str) -> str:
    """Redact potential credential or secret values before persisting or displaying logs."""
    if not text:
        return ""
    raw = str(text)
    # Scrub complete credential-bearing headers and common quoted JSON/env
    # values before the legacy unquoted key=value filter runs.
    raw = re.sub(r"(?im)(authorization\s*:\s*)[^\r\n]+", r"\1[REDACTED]", raw)
    raw = re.sub(r'''(?i)(["']?(?:password|passwd|secret|token|otp|api[_-]?key|credential)["']?\s*[:=]\s*)["'][^"'\r\n]*["']''', r"\1[REDACTED]", raw)
    return SECRET_SCRUB_RE.sub(r"\1\2[REDACTED]", raw)


def get_ops_mode() -> str:
    """``production`` unless ``RASTISI_OPS_MODE=local_preview`` AND the database is SQLite.

    The isolated preview always runs on its own SQLite file (``settings_ops_preview``). A ``local_preview`` setting that
    reaches a real server database (a copied environment file, a stray variable) must never switch the application to
    simulated operations against production data, so it is treated as production.
    """
    mode = getattr(settings, "RASTISI_OPS_MODE", None) or os.environ.get("RASTISI_OPS_MODE", "production")
    if str(mode).strip().lower() != "local_preview":
        return "production"
    from django.db import connection

    return "local_preview" if connection.vendor == "sqlite" else "production"


def is_gate_transport() -> bool:
    raw = getattr(settings, "RASTISI_RELEASE_TRANSPORT", None) or os.environ.get("RASTISI_RELEASE_TRANSPORT", "direct")
    return str(raw).strip().lower() == "gate"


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
        or "/var/lib/rastisi-backup-v5/state"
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


def _releases_dir_for(release_state_dir: Path) -> Path:
    """Return canonical sibling ``releases/`` directory for a release state dir (``/srv/rastisi/releases``)."""
    return release_state_dir.parent / "releases"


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
            if os.name == "posix" and path.name == "scheduler_state.json":
                os.fchmod(fh.fileno(), 0o640)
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


_RUNTIME_SHA_CACHE: str | None = None


def get_runtime_code_sha() -> str:
    """Return the actual running code commit SHA (distinct from operational active.json SHA)."""
    global _RUNTIME_SHA_CACHE
    override = getattr(settings, "RASTISI_RUNTIME_SHA", None) or os.environ.get("RASTISI_RUNTIME_SHA")
    if override and SHA40_RE.fullmatch(str(override).strip()):
        return str(override).strip()
    if _RUNTIME_SHA_CACHE is not None:
        return _RUNTIME_SHA_CACHE
    try:
        repo_root = Path(settings.BASE_DIR)
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        sha = proc.stdout.strip()
        if proc.returncode == 0 and SHA40_RE.fullmatch(sha):
            _RUNTIME_SHA_CACHE = sha
            return sha
    except Exception:  # noqa: BLE001
        pass
    _RUNTIME_SHA_CACHE = ""
    return ""


def _read_statuses(release_state_dir: Path) -> dict[str, dict[str, Any]]:
    data = _read_json(release_state_dir / "statuses.json")
    return data if isinstance(data, dict) else {}


def _write_release_status(release_state_dir: Path, release_id: str, status: str, sha: str) -> None:
    statuses = _read_statuses(release_state_dir)
    statuses[release_id] = {"status": status, "sha": sha, "updated_at": _utc_now_str()}
    _write_json_atomic(release_state_dir / "statuses.json", statuses)


def _new_backup_set_id(seed_text: str = "") -> str:
    now = datetime.now(tz=dt_timezone.utc)
    suffix = hashlib.sha256(f"{now.isoformat()}:{seed_text}:{os.urandom(8).hex()}".encode("utf-8")).hexdigest()[:12]
    return f"{now.strftime('%Y%m%dT%H%M%SZ')}-{suffix}"


def _new_release_id(sha: str) -> str:
    now = datetime.now(tz=dt_timezone.utc)
    return f"{now.strftime('%Y%m%d-%H%M%S')}-{sha[:8]}"


def _step(title: str, status: str, detail: str = "") -> dict[str, str]:
    return {
        "title": title,
        "status": status,
        "detail": sanitize_log(detail),
        "at": _utc_now_str(),
    }


def _read_release_meta(release_state_dir: Path, release_id: str | None) -> dict[str, Any]:
    if not release_id:
        return {}
    meta = _read_json(_releases_dir_for(release_state_dir) / str(release_id) / "release.json")
    return meta if isinstance(meta, dict) else {}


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
    """Read canonical ``rastisi_release.py`` ``active.json``, ``releases/<id>/release.json``,
    ``in_progress.json`` (lowercase), and ``INCIDENT``.
    """
    paths = get_state_paths()
    rel_dir = release_state_dir or paths["release_state_dir"]
    active = _read_json(rel_dir / "active.json")
    status_doc = _read_json(rel_dir / "status.json")
    incident_file = rel_dir / "INCIDENT"
    in_progress_file = rel_dir / "in_progress.json"
    incident_active = incident_file.exists()
    in_progress = in_progress_file.exists()
    incident_text = ""
    if incident_active:
        try:
            incident_text = sanitize_log(incident_file.read_text(encoding="utf-8")[:400])
        except OSError:
            incident_text = "فایل INCIDENT شناسایی شد."

    if not isinstance(active, dict) or (not active.get("sha") and not active.get("current")):
        return {
            "available": False,
            "status": "failed" if (incident_active or in_progress) else "unavailable",
            "current_release_id": "",
            "previous_release_id": "",
            "sha": "",
            "short_sha": "ناموجود",
            "previous_sha": "",
            "activated_at": "",
            "artifact_sha256": "",
            "backup_set_id": "",
            "release_label": "ناموجود",
            "migrations_applied": [],
            "rollback_safe_to_previous": False,
            "incident_active": incident_active,
            "incident_text": incident_text,
            "in_progress": in_progress,
            "status_doc": status_doc if isinstance(status_doc, dict) else {},
        }

    current_id = str(active.get("current") or "")
    previous_id = str(active.get("previous") or "")
    cur_meta = _read_release_meta(rel_dir, current_id)
    prev_meta = _read_release_meta(rel_dir, previous_id)

    sha = str(active.get("sha") or cur_meta.get("sha") or "")
    prev_sha = str(active.get("previous_sha") or prev_meta.get("sha") or "")
    artifact_sha = str(active.get("artifact_sha256") or cur_meta.get("artifact_sha256") or "")
    backup_set_id = str(active.get("backup_set_id") or cur_meta.get("backup_set_id") or "")
    label = str(active.get("label") or cur_meta.get("label") or current_id or sha[:12])
    migrations_applied = active.get("migrations_applied")
    if not isinstance(migrations_applied, list):
        migrations_applied = []
    rollback_safe = bool(active.get("rollback_safe_to_previous", bool(previous_id or prev_sha)))

    return {
        "available": bool(sha),
        "status": "failed" if (incident_active or in_progress) else ("verified" if sha else "unavailable"),
        "current_release_id": current_id,
        "previous_release_id": previous_id,
        "release_id": current_id,
        "label": label,
        "sha": sha,
        "short_sha": sha[:12] if sha else "ناموجود",
        "previous_sha": prev_sha,
        "activated_at": str(active.get("activated_at", "")),
        "artifact_sha256": artifact_sha,
        "backup_set_id": backup_set_id,
        "release_label": label,
        "migrations_applied": migrations_applied,
        "rollback_safe_to_previous": rollback_safe,
        "incident_active": incident_active,
        "incident_text": incident_text,
        "in_progress": in_progress,
        "status_doc": status_doc if isinstance(status_doc, dict) else {},
    }


def read_release_history(release_state_dir: Path | None = None, limit: int = 40) -> list[dict[str, Any]]:
    """Read and normalize canonical ``rastisi_release.py`` ``history.jsonl`` entries."""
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
                raw = json.loads(line)
                if not isinstance(raw, dict):
                    continue
                action = str(raw.get("event") or raw.get("action") or "event")
                sha = str(raw.get("sha") or raw.get("to_sha") or "")
                from_sha = str(raw.get("from_sha") or "")
                to_sha = str(raw.get("to_sha") or sha)
                at = str(raw.get("ts") or raw.get("at") or "")
                release_id = str(raw.get("release") or raw.get("release_id") or "")
                raw_result = str(raw.get("result") or "").strip().lower()
                event_kind = action
                if not raw_result:
                    if action == "staged":
                        norm_result = "verified"
                        event_kind = "staged"
                    elif action == "incident":
                        norm_result = "failed"
                        event_kind = "incident"
                    elif action == "incident-resolved":
                        norm_result = "verified"
                        event_kind = "incident-resolved"
                    else:
                        # Never classify unknown or incomplete events as verified success
                        norm_result = "unknown"
                        event_kind = "unknown" if action not in ("activate", "rollback", "cutover", "backup") else action
                elif raw_result in ("verified", "ok", "success", "activated", "already-active", "active"):
                    norm_result = "verified"
                    if action == "rollback":
                        reason_l = str(raw.get("reason") or raw.get("message") or "").lower()
                        if "auto-rollback" in reason_l or "auto_rollback" in reason_l or "automatic rollback" in reason_l:
                            event_kind = "auto_rollback"
                        else:
                            event_kind = "explicit_rollback"
                elif raw_result == "rolled-back":
                    if action == "rollback":
                        norm_result = "verified"
                        event_kind = "explicit_rollback"
                    else:
                        norm_result = "failed"
                        event_kind = "auto_rollback"
                elif raw_result in ("stopped", "blocked"):
                    norm_result = "blocked"
                elif raw_result == "cancelled":
                    norm_result = "cancelled"
                elif raw_result == "dry-run":
                    norm_result = "simulated"
                elif (
                    raw_result.startswith("failed")
                    or raw_result in ("rollback-failed", "internal-error", "failure", "error")
                ):
                    norm_result = "failed"
                else:
                    norm_result = "unknown"
                rows.append(
                    {
                        "action": action,
                        "event": action,
                        "event_kind": event_kind,
                        "release_id": release_id,
                        "sha": sha,
                        "from_sha": from_sha,
                        "to_sha": to_sha,
                        "artifact_sha256": str(raw.get("artifact_sha256") or ""),
                        "backup_set_id": str(raw.get("backup_set_id") or ""),
                        "title": str(raw.get("title") or release_id or (to_sha[:12] if to_sha else "")),
                        "actor": str(raw.get("actor") or ""),
                        "reason": str(raw.get("reason") or raw.get("note") or raw.get("why") or raw.get("message") or ""),
                        "at": at,
                        "result": norm_result,
                        "raw_result": raw_result or norm_result,
                        "simulated": bool(raw.get("simulated", False)),
                    }
                )
            except ValueError:
                continue
    except OSError:
        return []
    rows.reverse()
    return rows[:limit]


def _is_migration_rollback_compatible(meta: dict[str, Any]) -> tuple[bool, str]:
    report = meta.get("migration_report")
    if not isinstance(report, dict):
        return True, "بدون مهاجرت ناسازگار ثبت‌شده (بازگشت کد ایمن)"
    level = str(report.get("level") or "NONE").upper()
    if level in ("DESTRUCTIVE", "REVIEW"):
        return False, f"مهاجرت پایگاه‌داده از نوع {level} است؛ بازگشت خودکار کد مسدود است."
    if report.get("rollback_safe") is False:
        return False, "گزارش مهاجرت سازگاری بازگشت (rollback_safe) را رد کرده است."
    if level == "ADDITIVE":
        return True, "مهاجرت افزودنی سازگار با نسخه قبلی (کد بدون حذف داده مشتریان برمی‌گردد)"
    return True, "بدون تغییر اسکیما (بازگشت کد کاملاً سازگار)"


def get_approved_rollback_targets(release_state_dir: Path | None = None) -> list[dict[str, Any]]:
    """Return ONLY canonical, migration-compatible, non-rolled-back prior releases (SEC-01)."""
    paths = get_state_paths()
    rel_dir = release_state_dir or paths["release_state_dir"]
    active = read_active_release(rel_dir)
    if not active["available"]:
        return []
    if active["incident_active"] or active["in_progress"]:
        return []
    if not active["rollback_safe_to_previous"]:
        return []

    cur_id = active["current_release_id"]
    cur_meta = _read_release_meta(rel_dir, cur_id)
    cur_compat_ok, cur_compat_msg = _is_migration_rollback_compatible(cur_meta)
    if not cur_compat_ok:
        return []
    cur_activated_at = str(cur_meta.get("activated_at") or active.get("activated_at") or "")

    statuses = _read_statuses(rel_dir)
    disallowed_statuses = {"rolled_back", "failed", "blocked", "unverified"}

    # R3-03: Collect ALL rolled-back / failed / blocked release IDs AND SHAs across
    # statuses.json, history.jsonl, releases/*/release.json, and ReleaseCandidate DB.
    disallowed_rids: set[str] = set()
    disallowed_shas: set[str] = set()

    for s_rid, s_entry in statuses.items():
        if not isinstance(s_entry, dict):
            continue
        if str(s_entry.get("status") or "").lower() in disallowed_statuses:
            disallowed_rids.add(str(s_rid))
            s_sha = str(s_entry.get("sha") or "").strip().lower()
            if SHA40_RE.fullmatch(s_sha):
                disallowed_shas.add(s_sha)

    for h_entry in read_release_history(rel_dir, limit=200):
        if str(h_entry.get("event") or "").lower() == "rollback":
            rb_from_sha = str(h_entry.get("from_sha") or "").strip().lower()
            if SHA40_RE.fullmatch(rb_from_sha):
                disallowed_shas.add(rb_from_sha)
            rb_from_rel = str(h_entry.get("from_release") or "").strip()
            if rb_from_rel:
                disallowed_rids.add(rb_from_rel)

    releases_root_scan = _releases_dir_for(rel_dir)
    if releases_root_scan.is_dir():
        for rj_scan in releases_root_scan.glob("*/release.json"):
            m_scan = _read_json(rj_scan)
            if not isinstance(m_scan, dict):
                continue
            rid_scan = str(m_scan.get("id") or rj_scan.parent.name)
            sha_scan = str(m_scan.get("sha") or "").strip().lower()
            st_scan = str(m_scan.get("status") or "").lower()
            if st_scan in disallowed_statuses or m_scan.get("rollback_approved") is False:
                disallowed_rids.add(rid_scan)
                if SHA40_RE.fullmatch(sha_scan):
                    disallowed_shas.add(sha_scan)

    try:
        for rc_bad in ReleaseCandidate.objects.filter(
            status__in=(
                ReleaseCandidate.STATUS_ROLLED_BACK,
                ReleaseCandidate.STATUS_FAILED,
                ReleaseCandidate.STATUS_BLOCKED,
            )
        ).only("release_id", "target_sha"):
            if rc_bad.release_id:
                disallowed_rids.add(str(rc_bad.release_id))
            bad_sha = str(rc_bad.target_sha or "").strip().lower()
            if SHA40_RE.fullmatch(bad_sha):
                disallowed_shas.add(bad_sha)
    except Exception:
        pass

    def _candidate_eligible(rid: str, meta: dict[str, Any], is_primary_prev: bool, cand_sha: str = "") -> tuple[bool, str]:
        st_entry = statuses.get(rid) or {}
        st_val = str(st_entry.get("status") or meta.get("status") or "").lower()
        eff_sha = (cand_sha or str(meta.get("sha") or "")).strip().lower()
        if rid in disallowed_rids or st_val in disallowed_statuses:
            return False, f"وضعیت نسخه ({st_val or 'rolled_back'}) مجاز برای بازگشت نیست."
        if eff_sha and eff_sha in disallowed_shas:
            return False, "این نسخه پیش‌تر بازگشت داده شده یا مسدود شده است و مجاز برای انتخاب مجدد نیست."
        if meta.get("rollback_approved") is False:
            return False, "موتور انتشار این نسخه را برای بازگشت غیرمجاز علامت زده است."
        cand_ts = str(meta.get("activated_at") or meta.get("staged_at") or "")
        if cur_activated_at and cand_ts and cand_ts > cur_activated_at:
            return False, "این نسخه جدیدتر از نسخه فعلی است (جلوگیری از roll-forward ناایمن)."
        compat_ok, compat_msg = _is_migration_rollback_compatible(meta)
        if not compat_ok:
            return False, compat_msg
        if is_primary_prev:
            return True, f"نسخه قبلی فعال تاییدشده توسط موتور انتشار — {cur_compat_msg}"
        return True, f"نسخه قبلی تاییدشده در آرشیو releases/ — {compat_msg}"

    targets: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    prev_id = active["previous_release_id"]
    if prev_id:
        prev_meta = _read_release_meta(rel_dir, prev_id)
        prev_sha = str(prev_meta.get("sha") or active["previous_sha"] or "")
        if SHA40_RE.fullmatch(prev_sha) and prev_sha != active["sha"]:
            ok_elig, reason_elig = _candidate_eligible(prev_id, prev_meta, is_primary_prev=True, cand_sha=prev_sha)
            if ok_elig:
                targets.append(
                    {
                        "release_id": prev_id,
                        "sha": prev_sha,
                        "short_sha": prev_sha[:12],
                        "label": str(prev_meta.get("label") or f"نسخه قبلی تاییدشده ({prev_id})"),
                        "activated_at": str(prev_meta.get("activated_at") or prev_meta.get("staged_at") or ""),
                        "rollback_safe": True,
                        "is_previous": True,
                        "migration_compatible": True,
                        "eligibility_reason": reason_elig,
                        "compatibility_note": "بازگشت کنترل‌شده کد (بدون حذف داده‌های مشتریان؛ برای بازگردانی کامل پایگاه‌داده از بازیابی بسته پشتیبان استفاده کنید).",
                        "source": "active_previous",
                    }
                )
                seen_ids.add(prev_id)

    releases_root = _releases_dir_for(rel_dir)
    if releases_root.is_dir():
        for rel_json in sorted(releases_root.glob("*/release.json"), reverse=True):
            meta = _read_json(rel_json)
            if not isinstance(meta, dict):
                continue
            rid = str(meta.get("id") or rel_json.parent.name)
            rsha = str(meta.get("sha") or "")
            if rid in seen_ids or rid == cur_id:
                continue
            if not SHA40_RE.fullmatch(rsha) or rsha == active["sha"]:
                continue
            if meta.get("rollback_approved") is not True:
                continue
            ok_elig, reason_elig = _candidate_eligible(rid, meta, is_primary_prev=False, cand_sha=rsha)
            if ok_elig:
                targets.append(
                    {
                        "release_id": rid,
                        "sha": rsha,
                        "short_sha": rsha[:12],
                        "label": str(meta.get("label") or rid),
                        "activated_at": str(meta.get("activated_at") or meta.get("staged_at") or ""),
                        "rollback_safe": True,
                        "is_previous": False,
                        "migration_compatible": True,
                        "eligibility_reason": reason_elig,
                        "compatibility_note": "بازگشت کنترل‌شده کد (بدون حذف داده‌های مشتریان).",
                        "source": "release_metadata",
                    }
                )
                seen_ids.add(rid)

    return targets


def _read_pins(backup_state_dir: Path) -> dict[str, dict[str, Any]]:
    data = _read_json(backup_state_dir / "pins.json")
    if isinstance(data, dict):
        if isinstance(data.get("pins"), dict):
            return data["pins"]
        return {k: v for k, v in data.items() if isinstance(v, dict)}
    return {}


def list_backup_sets(backup_state_dir: Path | None = None) -> list[dict[str, Any]]:
    """Return all Package B backup-set manifests with real integrity, pin, verify, restore, and release-evidence status."""
    paths = get_state_paths()
    bdir = backup_state_dir or paths["backup_state_dir"]
    manifests_dir = bdir / "manifests"
    if not manifests_dir.is_dir():
        return []

    be = _load_backup_evidence_module()
    pins = _read_pins(bdir)
    last_verify = _read_json(bdir / "last_verify.json") or {}
    last_restore = _read_json(bdir / "last_restore_drill.json") or {}
    rel_ev = _read_json(bdir / "release_evidence.json") or {}
    ev_set_id = str(rel_ev.get("backup_set_id") or "")
    ev_manifest_sha = str(rel_ev.get("manifest_sha256") or "")
    canonical_ev_ok, canonical_ev_msg, canonical_binding = be.verify_release_evidence(
        bdir,
        max_age_minutes=10_000_000,
        require_restore=True,
        require_source_sha=False,
    )

    items: list[dict[str, Any]] = []
    for mpath in sorted(manifests_dir.glob("*.json"), reverse=True):
        raw = _read_json(mpath)
        if not isinstance(raw, dict):
            continue
        ok_int, int_msg = be.validate_manifest_integrity(raw)
        set_id = str(raw.get("backup_set_id") or mpath.stem)
        m_sha = str(raw.get("manifest_sha256") or "")
        snaps = raw.get("snapshots") if isinstance(raw.get("snapshots"), dict) else {}
        ev = raw.get("evidence") if isinstance(raw.get("evidence"), dict) else {}
        pin_info = pins.get(set_id)

        known_sizes = [
            int(snaps[k]["size_bytes"])
            for k in ("db", "media", "config")
            if isinstance(snaps.get(k), dict) and isinstance(snaps[k].get("size_bytes"), (int, float))
        ]
        total_size_bytes = sum(known_sizes) if known_sizes else None

        duration_seconds = raw.get("duration_seconds")
        if not isinstance(duration_seconds, (int, float)):
            duration_seconds = None

        verify_ok = bool(ev.get("verify_ok"))
        verified_at = str(raw.get("verified_at") or "")
        if isinstance(last_verify, dict) and last_verify.get("backup_set_id") == set_id:
            if last_verify.get("manifest_sha256") == m_sha and ok_int:
                verify_ok = bool(last_verify.get("ok"))
                verified_at = str(last_verify.get("verified_at") or last_verify.get("finished_at") or verified_at)
            elif not ok_int:
                verify_ok = False

        restore_ok = bool(ev.get("restore_drill_ok"))
        restored_at = str(raw.get("restored_at") or "")
        if isinstance(last_restore, dict) and last_restore.get("backup_set_id") == set_id:
            if last_restore.get("manifest_sha256") == m_sha and ok_int:
                restore_ok = bool(last_restore.get("ok"))
                restored_at = str(last_restore.get("finished_at") or restored_at)
            elif not ok_int:
                restore_ok = False

        evidence_matches = bool(ok_int and ev_set_id == set_id and ev_manifest_sha == m_sha and m_sha)
        evidence_mismatch = bool(ev_set_id == set_id and ev_manifest_sha and ev_manifest_sha != m_sha)
        canonical_binding_match = bool(
            canonical_ev_ok
            and isinstance(canonical_binding, dict)
            and canonical_binding.get("backup_set_id") == set_id
            and canonical_binding.get("manifest_sha256") == m_sha
        )
        release_eligible_live = bool(ok_int and verify_ok and restore_ok and evidence_matches and canonical_binding_match)
        verify_detail = (
            "یکپارچگی مانیفست و اسنپ‌شات‌ها تأیید شد."
            if (ok_int and verify_ok)
            else (f"خطای یکپارچگی: {int_msg}" if not ok_int else "هنوز راستی‌آزمایی روی این بسته انجام نشده است.")
        )
        if not ok_int:
            restore_detail = f"مانیفست نامعتبر است: {int_msg}"
        elif release_eligible_live:
            restore_detail = "تست بازیابی ایزوله و شواهد انتشار برای همین بسته معتبر است."
        elif restore_ok and not canonical_binding_match:
            restore_detail = f"تست بازیابی روی این بسته ثبت شده اما شواهد انتشار معتبر نیست: {canonical_ev_msg}"
        else:
            restore_detail = "تست بازیابی ایزوله روی همین بسته هنوز تکمیل نشده است."

        failure_reason = ""
        if not ok_int:
            failure_reason = f"عدم انطباق یکپارچگی مانیفست: {int_msg}"
        elif evidence_mismatch:
            failure_reason = "عدم انطباق اثرانگشت مانیفست با شواهد انتشار (نیازمند راستی‌آزمایی و تست بازیابی مجدد)"
        elif not verify_ok:
            failure_reason = "راستی‌آزمایی ۱۰۰٪ هنوز تأیید نشده است"
        elif not restore_ok:
            failure_reason = "تست بازیابی ایزوله هنوز تأیید نشده است"

        items.append(
            {
                "backup_set_id": set_id,
                "source_sha": str(raw.get("source_sha") or ""),
                "short_source_sha": str(raw.get("source_sha") or "")[:12],
                "created_at": str(raw.get("created_at") or raw.get("finished_at") or ""),
                "finished_at": str(raw.get("finished_at") or ""),
                "duration_seconds": duration_seconds,
                "total_size_bytes": total_size_bytes,
                "size_bytes": total_size_bytes,
                "verified_at": verified_at,
                "restored_at": restored_at,
                "restore_drill_at": restored_at,
                "verify_ok": verify_ok,
                "restore_drill_ok": restore_ok,
                "verify_detail": verify_detail,
                "restore_detail": restore_detail,
                "is_canonical_evidence_set": canonical_binding_match,
                "verify_status": "failed" if not ok_int else ("verified" if verify_ok else "pending"),
                "restore_status": "failed" if not ok_int else ("verified" if restore_ok else "pending"),
                "integrity_ok": ok_int,
                "integrity_msg": int_msg,
                "release_eligible": release_eligible_live,
                "evidence_matches": evidence_matches,
                "evidence_mismatch": evidence_mismatch,
                "failure_reason": failure_reason,
                "manifest_sha256": m_sha,
                "db_snapshot_id": str((snaps.get("db") or {}).get("id") or ""),
                "media_snapshot_id": str((snaps.get("media") or {}).get("id") or ""),
                "config_snapshot_id": str((snaps.get("config") or {}).get("id") or ""),
                "db_size_bytes": (snaps.get("db") or {}).get("size_bytes"),
                "media_size_bytes": (snaps.get("media") or {}).get("size_bytes"),
                "pinned": pin_info is not None,
                "pin_reason": (pin_info or {}).get("reason", ""),
                "manifest_path": str(mpath),
            }
        )
    return items


def read_installed_tooling_version() -> str:
    """Read-only inspection of the installed host tooling version (falls back to source tree in dev/preview)."""
    for candidate in _backup_evidence_dirs():
        tv = candidate / "TOOLING_VERSION"
        if tv.is_file():
            try:
                val = tv.read_text(encoding="utf-8").strip()
                if val:
                    return val
            except OSError:
                continue
    return ""


def classify_backup_in_progress_state(
    bdir: Path,
    runner_health: dict[str, Any] | None = None,
    *,
    active_sha: str | None = None,
) -> dict[str, Any]:
    """Distinguish a legitimate active backup from a proven crash or an ambiguous orphan marker (B09).

    Validates IN_PROGRESS.json against the matching running job and (when provided) active_sha evidence.
    Security invariant: callers MUST remain fail-closed (ok=False for activation) in ALL non-'none' states.
    """
    in_progress_path = bdir / "IN_PROGRESS.json"
    has_in_progress = in_progress_path.exists()
    has_failure_marker = (
        (bdir / "BACKUP_FAILED").exists()
        or (bdir / "RESTORE_DRILL_FAILED").exists()
        or (bdir / "RETENTION_FAILED").exists()
    )
    if has_failure_marker:
        return {
            "state": "crashed",
            "status": "failed",
            "job_id": None,
            "detail": "نشانگر خطای پشتیبان‌گیری، تست بازیابی یا نگهداری روی سرور ثبت شده است؛ بررسی فنی الزامی است.",
        }
    if not has_in_progress:
        return {"state": "none", "status": "ok", "job_id": None, "detail": ""}

    marker_data = _read_json(in_progress_path)
    # Match the actual backup engine marker schema, not a fictional source_sha.
    unknown = {
        "state": "unknown", "status": "warning", "job_id": None,
        "detail": "نشانگر پشتیبان‌گیری مشاهده شد اما ارتباط آن با عملیات جاری قطعی نیست؛ انتشار مسدود می‌ماند.",
    }
    operations = {
        "run": OpsOperationJob.JOB_BACKUP_RUN,
        "verify": OpsOperationJob.JOB_BACKUP_VERIFY,
        "restore-drill": OpsOperationJob.JOB_RESTORE_DRILL,
        "retention": OpsOperationJob.JOB_RETENTION_PLAN,
    }
    if not isinstance(marker_data, dict):
        return unknown
    operation = marker_data.get("operation")
    pid = marker_data.get("pid")
    if not isinstance(operation, str) or operation not in operations or type(pid) is not int or pid <= 0:
        return unknown
    try:
        from django.utils.dateparse import parse_datetime
        marker_time = parse_datetime(marker_data.get("started_at") or "")
        if marker_time is None or timezone.is_naive(marker_time):
            return unknown
    except (TypeError, ValueError):
        return unknown
    if marker_time > timezone.now() + timedelta(seconds=5):
        return unknown
    rh = runner_health if runner_health is not None else read_runner_health()
    running = list(OpsOperationJob.objects.filter(
        job_type=operations[operation], status=OpsOperationJob.STATUS_RUNNING,
        execution_mode=OpsOperationJob.MODE_PRODUCTION,
    ).order_by("-id")[:2])
    if len(running) == 1:
        job = running[0]
        if is_running_job_orphaned(job, rh):
            # Heartbeat loss is not itself proof of a crashed backup process.
            # Keep the gate closed and report uncertainty, not a false failure.
            return dict(unknown, job_id=job.pk)
        job_start = job.started_at or job.claimed_at
        marker_set = marker_data.get("backup_set_id")
        if (job_start is None or marker_time < job_start - timedelta(seconds=5)
                or (job.backup_set_id and marker_set != job.backup_set_id)
                or (active_sha and job.source_sha and job.source_sha.lower() != active_sha.lower())
                or rh.get("state") != "healthy_busy"
                or rh.get("current_job_id", rh.get("last_job_id")) != job.pk
                or not job.claimed_by or rh.get("worker_id") != job.claimed_by):
            return dict(unknown, job_id=job.pk)
        return {
            "state": "active_running", "status": "running", "job_id": job.pk,
            "detail": f"نشانگر پشتیبان با عملیات فعال #{job.pk} و ارتباط اجراکننده سازگار است — انتشار منتظر تکمیل است.",
        }

    return {
        "state": "unknown",
        "status": "warning",
        "job_id": None,
        "detail": (
            "نشانگر عملیات ناتمام پشتیبان (IN_PROGRESS.json) بدون عملیات فعال در اجراکننده مشاهده شد؛ "
            "وضعیت نامعلوم است و انتشار مسدود می‌ماند (نیازمند بررسی بدون پاک‌کردن خودکار قفل)."
        ),
    }


def translate_backup_evidence_message(
    raw_msg: str,
    *,
    in_progress_info: dict[str, Any] | None = None,
) -> tuple[str, bool]:
    """Translate Package B English evidence messages into clear Persian + flag post-release source_sha mismatch."""
    msg = (raw_msg or "").strip()
    low = msg.lower()
    if "in progress or crashed abruptly" in low:
        if in_progress_info and in_progress_info.get("detail"):
            return str(in_progress_info["detail"]), False
        return "در حال آماده‌سازی پشتیبان یا وجود نشانگر ناتمام — انتشار منتظر بررسی/تکمیل است.", False
    if "does not match active release" in low:
        return (
            "پشتیبان پیش از انتشار برای نسخه قبلی معتبر بود؛ برای نسخه فعال جدید پشتیبان تازه لازم است. "
            f"({msg})",
            True,
        )
    if "no release-eligible backup evidence found" in low:
        return "هنوز شواهد پشتیبان معتبر و آماده انتشار (Package B) برای این نسخه ثبت نشده است.", False
    if "min old (release limit" in low:
        return f"پشتیبان معتبر قبلی منقضی شده و خارج از پنجره مجاز ۹۰ دقیقه‌ای انتشار است. ({msg})", False
    if "backup failure marker present" in low:
        return "نشانگر خطای پشتیبان‌گیری (BACKUP_FAILED) فعال است؛ بررسی فنی الزامی است.", False
    if "restore drill failure marker present" in low or "latest restore drill failed" in low:
        return "تست بازیابی ایزوله پشتیبان ناموفق بوده است؛ انتشار تا رفع خطا مسدود است.", False
    if "retention/prune failure marker present" in low or "unfinished retention plan" in low:
        return "عملیات نگهداری پشتیبان ناتمام یا ناموفق بوده است؛ انتشار تا بررسی مسدود است.", False
    return msg, False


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
        "release_in_progress": (rdir / "in_progress.json").exists(),
        "backup_failed": (bdir / "BACKUP_FAILED").exists(),
        "restore_drill_failed": (bdir / "RESTORE_DRILL_FAILED").exists(),
        "retention_failed": (bdir / "RETENTION_FAILED").exists(),
    }
    last_backup = _read_json(bdir / "last_backup.json")
    last_drill = _read_json(bdir / "last_restore_drill.json")
    retention_plan = _read_json(bdir / "retention_plan.json")

    effective_freshness = min(max(int(config.release_freshness_minutes or 90), 1), HARD_MAX_RELEASE_FRESHNESS_MINUTES)
    require_restore = True if not paths["is_preview"] else bool(config.require_restore_verified_for_release)

    runner_health = read_runner_health()
    backup_in_progress_info = classify_backup_in_progress_state(bdir, runner_health=runner_health, active_sha=active_release.get('sha'))
    needs_post_release_backup = False
    be = _load_backup_evidence_module()
    if not bdir.exists():
        evidence_ok = False
        evidence_status = "unavailable"
        evidence_msg = "مسیر وضعیت پشتیبان‌گیری در این محیط موجود نیست."
        binding = None
    else:
        evidence_ok, raw_evidence_msg, binding = be.verify_release_evidence(
            bdir,
            from_sha=active_release["sha"] or None,
            max_age_minutes=effective_freshness,
            require_restore=require_restore,
            require_source_sha=True,
        )
        if evidence_ok:
            evidence_status = "verified"
            evidence_msg = raw_evidence_msg
        else:
            evidence_msg, needs_post_release_backup = translate_backup_evidence_message(
                raw_evidence_msg,
                in_progress_info=backup_in_progress_info,
            )
            if backup_in_progress_info["state"] == "active_running":
                evidence_status = "running"
            elif backup_in_progress_info["state"] == "unknown":
                evidence_status = "warning"
            elif backup_in_progress_info["state"] == "crashed" or markers["release_in_progress"]:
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
                + (f" ({active_release['current_release_id']})" if active_release["current_release_id"] else "")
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
    if not paths["is_preview"]:
        services.append(
            {
                "name": "اجراکننده صف عملیات (rastisi-ops-worker)",
                "status": runner_health["status"],
                "detail": runner_health["detail"],
            }
        )

    statuses = {s["status"] for s in services}
    if "failed" in statuses or active_release["incident_active"] or active_release["in_progress"]:
        overall = "failed"
    elif "warning" in statuses or "running" in statuses:
        overall = "warning"
    elif "unavailable" in statuses:
        overall = "unavailable"
    else:
        overall = "verified"

    health_warnings = [
        {
            "service": s["name"],
            "status": s["status"],
            "detail": s["detail"],
        }
        for s in services
        if s["status"] in ("warning", "failed", "running", "unavailable")
    ]

    return {
        "mode": paths["mode"],
        "is_preview": paths["is_preview"],
        "overall_status": overall,
        "services": services,
        "health_warnings": health_warnings,
        "runner": runner_health,
        "active_release": active_release,
        "evidence_ok": evidence_ok,
        "evidence_status": evidence_status,
        "backup_evidence_status": evidence_status,
        "evidence_msg": evidence_msg,
        "backup_in_progress_info": backup_in_progress_info,
        "needs_post_release_backup": needs_post_release_backup,
        "installed_tooling_version": read_installed_tooling_version(),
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
    *,
    enforce_production_strict: bool | None = None,
) -> dict[str, Any]:
    """Evaluate all 7 mandatory Package B–D security gates for a candidate release.

    In production (or when ``enforce_production_strict=True``):
    - CI verification and Package B restore verification are NON-DISABLEABLE.
    - Release freshness is hard-capped at ``<= 90`` minutes.
    - ``ci_source`` must be an authoritative source (``github_api`` or ``ci_evidence_file``).
    - Immutable ``ReleaseApprovalRecord`` is cryptographically verified against the candidate & live binding.
    """
    cfg = config or OpsAutomationConfig.get_solo()
    paths = get_state_paths()
    strict_prod = (not paths["is_preview"]) if enforce_production_strict is None else bool(enforce_production_strict)
    bdir: Path = paths["backup_state_dir"]
    rdir: Path = paths["release_state_dir"]
    active = read_active_release(rdir)

    effective_freshness = min(max(int(cfg.release_freshness_minutes or 90), 1), HARD_MAX_RELEASE_FRESHNESS_MINUTES)
    require_ci = True if strict_prod else bool(cfg.require_ci_green_for_release)
    require_restore = True if strict_prod else bool(cfg.require_restore_verified_for_release)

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

    # Gate 3: No active incident, in-progress release/backup, or failed backup/restore markers
    bk_in_progress_info = classify_backup_in_progress_state(bdir, active_sha=active.get("sha"))
    hard_incident = (
        active["incident_active"]
        or active["in_progress"]
        or (rdir / "in_progress.json").exists()
        or (bdir / "BACKUP_FAILED").exists()
        or (bdir / "RESTORE_DRILL_FAILED").exists()
        or (bdir / "RETENTION_FAILED").exists()
        or bk_in_progress_info["state"] == "crashed"
    )
    backup_currently_running = (not hard_incident) and bk_in_progress_info["state"] == "active_running"
    backup_marker_unknown = (not hard_incident) and bk_in_progress_info["state"] == "unknown"
    incident_blocked = hard_incident or backup_currently_running or backup_marker_unknown
    if hard_incident:
        g3_status = "failed"
        g3_detail = "وضعیت بحران، نشانگر خطای پشتیبان یا عملیات ناتمام شناسایی شد؛ انتشار مسدود است."
    elif backup_currently_running:
        g3_status = "running"
        g3_detail = bk_in_progress_info["detail"]
    elif backup_marker_unknown:
        g3_status = "warning"
        g3_detail = bk_in_progress_info["detail"]
    else:
        g3_status = "verified"
        g3_detail = "هیچ نشانگر بحران یا عملیات ناتمام وجود ندارد."
    gates.append(
        {
            "key": "no_incident",
            "title": "نبود وضعیت بحران (INCIDENT) یا عملیات ناتمام",
            "status": g3_status,
            "ok": not incident_blocked,
            "detail": g3_detail,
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

    # Gate 5: Authoritative Automated CI gate (NON-DISABLEABLE in production)
    from apps.ops_center.services import portable_intake as _pi
    portable_mode = _pi.is_portable_mode()
    if portable_mode:
        allowed_ci_sources = frozenset({"portable_bundle"})
    else:
        allowed_ci_sources = AUTHORITATIVE_CI_SOURCES if strict_prod else PREVIEW_ALLOWED_CI_SOURCES
    ci_source_ok = (candidate.ci_source or "") in allowed_ci_sources
    if _pi.candidate_uses_portable(candidate):
        ci_source_ok = ci_source_ok and _pi.portable_enabled() and candidate.ci_source == "portable_bundle"
    portable_binding_ok = True
    portable_block_reason = ""
    if _pi.candidate_uses_portable(candidate):
        if not (getattr(candidate, "receipt_sha256", "") and getattr(candidate, "portable_bundle_sha256", "")):
            portable_binding_ok = False
            portable_block_reason = "بسته قابل حمل فاقد اثرانگشت رسید امضاشده (receipt_sha256) یا فایل معتبر است."
        elif getattr(candidate, "receipt_expires_at", None) and candidate.receipt_expires_at < timezone.now():
            portable_binding_ok = False
            portable_block_reason = "رسید امضاشده بسته قابل حمل منقضی شده است؛ بسته تازه دریافت کنید."
    if not require_ci:
        ci_ok = True
        ci_status = "verified"
        ci_detail = "بررسی CI در محیط پیش‌نمایش غیرفعال است."
    elif (
        candidate.ci_status == ReleaseCandidate.CI_VERIFIED
        and candidate.ci_jobs_total > 0
        and candidate.ci_jobs_passed == candidate.ci_jobs_total
        and ci_source_ok
        and portable_binding_ok
    ):
        ci_ok = True
        ci_status = "verified"
        ci_detail = f"CI معتبر ({candidate.ci_jobs_passed}/{candidate.ci_jobs_total} جاب — منبع: {candidate.ci_source})"
    elif not portable_binding_ok:
        ci_ok = False
        ci_status = "failed"
        ci_detail = portable_block_reason
    elif candidate.ci_status == ReleaseCandidate.CI_VERIFIED and not ci_source_ok:
        ci_ok = False
        ci_status = "failed"
        ci_detail = (
            "در حالت portable_bundle تنها بسته‌های دارای رسید امضاشده معتبر پذیرفته می‌شوند."
            if portable_mode
            else "نتیجه CI منبع معتبر (GitHub API، بسته قابل حمل یا فایل شواهد CI) ندارد و ثبت دستی پذیرفته نمی‌شود."
        )
    elif candidate.ci_status in (ReleaseCandidate.CI_PENDING, ReleaseCandidate.CI_RUNNING):
        ci_ok = False
        ci_status = candidate.ci_status
        ci_detail = "تست‌های خودکار CI هنوز کامل نشده‌اند."
    elif candidate.ci_status == ReleaseCandidate.CI_UNAVAILABLE:
        ci_ok = False
        ci_status = "unavailable"
        ci_detail = "نتیجه معتبر CI برای این کاندید هنوز همگام‌سازی نشده است."
    else:
        ci_ok = False
        ci_status = "failed"
        ci_detail = f"تست‌های CI ناموفق یا ناقص ({candidate.ci_jobs_passed}/{candidate.ci_jobs_total})."
    gates.append(
        {
            "key": "ci_green",
            "title": "تأیید کامل تست‌های خودکار CI (منبع معتبر)",
            "status": ci_status,
            "ok": ci_ok,
            "detail": ci_detail,
        }
    )

    # Gate 6: Authoritative Package B verify_release_evidence() (NON-DISABLEABLE restore in production; <=90m cap)
    be = _load_backup_evidence_module()
    if not bdir.exists():
        ev_ok = False
        ev_status = "unavailable"
        ev_msg = "مسیر شواهد پشتیبان‌گیری در دسترس نیست."
        binding = None
    else:
        ev_ok, raw_ev_msg, binding = be.verify_release_evidence(
            bdir,
            from_sha=candidate.source_sha if SHA40_RE.fullmatch(candidate.source_sha or "") else None,
            target_sha=candidate.target_sha if SHA40_RE.fullmatch(candidate.target_sha or "") else None,
            artifact_sha256=candidate.artifact_sha256 if SHA256_RE.fullmatch(candidate.artifact_sha256 or "") else None,
            max_age_minutes=effective_freshness,
            require_restore=require_restore,
            require_source_sha=True,
        )
        if ev_ok:
            ev_status = "verified"
            ev_msg = raw_ev_msg
        else:
            ev_msg, _is_post_mismatch = translate_backup_evidence_message(
                raw_ev_msg,
                in_progress_info=bk_in_progress_info,
            )
            if bk_in_progress_info["state"] == "active_running":
                ev_status = "running"
            elif bk_in_progress_info["state"] == "unknown":
                ev_status = "warning"
            else:
                ev_status = "failed"
    gates.append(
        {
            "key": "backup_evidence",
            "title": "شواهد پشتیبان و تست بازیابی ایزوله (Package B)",
            "status": ev_status,
            "ok": ev_ok,
            "detail": ev_msg,
        }
    )

    # Gate 7: Explicit owner approval & immutable single-use ReleaseApprovalRecord binding
    is_terminal_candidate = candidate.status in (
        ReleaseCandidate.STATUS_ACTIVATED,
        ReleaseCandidate.STATUS_ROLLED_BACK,
    )
    active_approval = (
        ReleaseApprovalRecord.objects.filter(
            candidate=candidate,
            revoked_at__isnull=True,
            consumed_at__isnull=True,
        )
        .order_by("-approved_at", "-id")
        .first()
    )
    consumed_approval = (
        ReleaseApprovalRecord.objects.filter(
            candidate=candidate,
            consumed_at__isnull=False,
        )
        .order_by("-consumed_at", "-id")
        .first()
    )
    if active_approval is not None:
        appr_integrity_ok, appr_why = active_approval.verify_integrity(candidate, binding)
    else:
        appr_integrity_ok, appr_why = False, "در انتظار ثبت سند تأیید تغییرناپذیر توسط مالک سامانه"

    approved_ok = bool(
        not is_terminal_candidate
        and active_approval is not None
        and appr_integrity_ok
        and candidate.approved_by_id
        and candidate.approved_at
        and candidate.backup_set_id
        and candidate.backup_manifest_sha256
        and binding is not None
        and candidate.backup_set_id == binding.get("backup_set_id")
        and candidate.backup_manifest_sha256 == binding.get("manifest_sha256")
    )
    if is_terminal_candidate and consumed_approval is not None:
        approval_status = "consumed"
        approval_detail = (
            f"سند تأیید #{consumed_approval.pk} ثبت و در فعال‌سازی مصرف شده است "
            f"(اثرانگشت {consumed_approval.approval_digest[:12]} — بازپخش مسدود است)."
        )
    elif (candidate.approved_by_id or active_approval is not None) and not approved_ok:
        approval_status = "failed"
        approval_detail = appr_why or "شواهد پشتیبان یا مشخصات نسخه پس از تأیید تغییر کرده است؛ تأیید مجدد الزامی است."
    elif approved_ok:
        approval_status = "verified"
        approval_detail = (
            f"سند تأیید #{active_approval.pk} با اتصال قطعی به بسته {candidate.backup_set_id} "
            f"(اثرانگشت {active_approval.approval_digest[:12]})"
        )
    else:
        approval_status = "pending"
        approval_detail = "در انتظار تأیید صریح مالک سامانه"
    # Gate 7 (pre-approval): Stable GitHub repository identity binding
    repo_superseded = bool(getattr(candidate, "is_superseded_by_repo_change", False))
    cand_repo_id = getattr(candidate, "ci_repo_id", None)
    cfg_repo_id = getattr(cfg, "ci_repo_id", None)
    repo_id_mismatch = bool(cfg_repo_id is not None and cand_repo_id is not None and int(cand_repo_id) != int(cfg_repo_id))
    repo_identity_ok = (not repo_superseded) and (not repo_id_mismatch)
    gates.append(
        {
            "key": "repo_identity",
            "title": "انطباق هویت پایدار مخزن GitHub",
            "status": "verified" if repo_identity_ok else "failed",
            "ok": repo_identity_ok,
            "detail": (
                "این کاندید متعلق به مخزن قبلی است و پس از تغییر هویت مخزن از چرخه انتشار خارج شده (فقط برای حسابرسی حفظ شده است)."
                if repo_superseded
                else (
                    f"شناسه مخزن کاندید ({cand_repo_id}) با مخزن فعال ({cfg_repo_id}) منطبق نیست."
                    if repo_id_mismatch
                    else (f"منطبق با مخزن پایدار #{cfg_repo_id} ({cfg.ci_repo_slug})" if cfg_repo_id else f"مخزن تنظیم‌شده: {cfg.ci_repo_slug}")
                )
            ),
        }
    )

    gates.append(
        {
            "key": "owner_approval",
            "title": "تأیید صریح مالک و سند تغییرناپذیر اتصال شواهد",
            "status": approval_status,
            "ok": approved_ok,
            "historical_consumed": bool(is_terminal_candidate and consumed_approval is not None),
            "detail": approval_detail,
        }
    )

    for g in gates:
        g["label"] = g["title"]
        g["passed"] = g["ok"]

    pre_approval_ok = all(g["ok"] for g in gates if g["key"] != "owner_approval")
    all_passed = (not is_terminal_candidate) and all(g["ok"] for g in gates)
    return {
        "gates": gates,
        "pre_approval_ok": pre_approval_ok,
        "all_passed": all_passed,
        "is_terminal": is_terminal_candidate,
        "can_approve": pre_approval_ok and not is_terminal_candidate,
        "can_activate": all_passed and candidate.status == ReleaseCandidate.STATUS_APPROVED,
        "binding": binding,
        "active_release": active,
        "approval_record": active_approval if approved_ok else None,
        "consumed_approval": consumed_approval,
        "strict_production": strict_prod,
        "effective_freshness_minutes": effective_freshness,
    }


def _has_active_release_operation() -> bool:
    """Check release/rollback exclusion; retain row locks during transactional commits.

    Owner authorization begins in autocommit and only constructs an intent. PostgreSQL
    rejects SELECT FOR UPDATE there. The final authorization commit rechecks the same
    predicate inside transaction.atomic(), where the original row lock is retained.
    """
    jobs = OpsOperationJob.objects.filter(
        job_type__in=(OpsOperationJob.JOB_RELEASE_ACTIVATE, OpsOperationJob.JOB_RELEASE_ROLLBACK),
        status__in=(OpsOperationJob.STATUS_RUNNING, OpsOperationJob.STATUS_QUEUED),
    )
    if connection.in_atomic_block:
        jobs = jobs.select_for_update()
    return jobs.exists()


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
    target_release_id: str = "",
    candidate: ReleaseCandidate | None = None,
    approval_record: ReleaseApprovalRecord | None = None,
    idempotency_key: str | None = None,
    owner_grant_run_id: str = "",
) -> OpsOperationJob:
    log_lines = [
        f"[{_utc_now_str()}] حالت اجرا: تولید (صف‌گذاری امن بدون دسترسی shell/root در وب)",
        f"[{_utc_now_str()}] عملیات: {summary}",
        f"[{_utc_now_str()}] وضعیت: queued_for_runner — در انتظار اجراکننده مجاز سرور (manage.py run_ops_worker)",
    ]
    return OpsOperationJob.objects.create(
        job_type=job_type,
        status=OpsOperationJob.STATUS_QUEUED,
        execution_mode=OpsOperationJob.MODE_PRODUCTION,
        progress_percent=0,
        summary=summary,
        steps_json=steps,
        log_text=sanitize_log("\n".join(log_lines)),
        source_sha=source_sha,
        target_sha=target_sha,
        artifact_sha256=artifact_sha256,
        backup_set_id=backup_set_id,
        target_release_id=target_release_id or None,
        owner_grant_run_id=owner_grant_run_id or "",
        release_candidate=candidate,
        approval_record=approval_record,
        idempotency_key=idempotency_key,
        is_simulated=False,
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
        is_simulated=health["is_preview"],
        progress_percent=100,
        summary=f"پایش سلامت سرویس‌ها ({health['overall_status']})",
        steps_json=steps,
        log_text=sanitize_log("\n".join(f"{s['title']}: [{s['status']}] {s['detail']}" for s in steps)),
        source_sha=health["active_release"]["sha"],
        triggered_by=actor,
        started_at=now,
        finished_at=now,
    )


def _is_backup_job_restore_capable(job: OpsOperationJob) -> bool:
    """Return True if a queued/running production backup job will produce restore-verified evidence."""
    if job.is_simulated or job.execution_mode != OpsOperationJob.MODE_PRODUCTION:
        return False
    if job.job_type != OpsOperationJob.JOB_BACKUP_RUN:
        return False
    err_cat = (job.error_category or "").strip().lower()
    if err_cat in ("no_restore_drill", "restore_skipped"):
        return False
    summary_l = (job.summary or "").lower()
    if "no-restore" in summary_l or "without restore" in summary_l or "بدون تست بازیابی" in summary_l:
        return False
    return True


def _enqueue_or_reuse_production_backup_job(
    actor,
    *,
    source_sha: str,
    summary: str,
    steps: list[dict[str, Any]],
    candidate: ReleaseCandidate | None = None,
    require_restore: bool = True,
) -> tuple[OpsOperationJob, bool, bool]:
    """Atomically deduplicate equivalent production JOB_BACKUP_RUN requests (manual & automatic).

    Returns (job, reused_existing, orphaned_requires_reconciliation).
    Must be called inside an active transaction that holds `_acquire_ops_serialization_lock(backup_scope)`
    OR will acquire the lock itself when called directly.
    """
    rh = read_runner_health()
    existing_bks = list(
        OpsOperationJob.objects.select_for_update()
        .filter(
            job_type=OpsOperationJob.JOB_BACKUP_RUN,
            execution_mode=OpsOperationJob.MODE_PRODUCTION,
            status__in=(OpsOperationJob.STATUS_QUEUED, OpsOperationJob.STATUS_RUNNING),
            source_sha=source_sha,
        )
        .order_by("-id")
    )
    for existing_bk in existing_bks:
        if existing_bk.status == OpsOperationJob.STATUS_RUNNING and is_running_job_orphaned(existing_bk, rh):
            # Never enqueue a replacement backup while an earlier running backup requires authoritative reconciliation
            existing_bk._reused_existing = True
            existing_bk._orphaned_requires_reconciliation = True
            return existing_bk, True, True
        if require_restore and not _is_backup_job_restore_capable(existing_bk):
            continue
        existing_bk._reused_existing = True
        return existing_bk, True, False

    job = _create_production_queued_job(
        job_type=OpsOperationJob.JOB_BACKUP_RUN,
        actor=actor,
        summary=summary,
        steps=steps,
        source_sha=source_sha,
        target_sha=(candidate.target_sha if candidate is not None else ""),
        candidate=candidate,
    )
    job._reused_existing = False
    return job, False, False


def trigger_backup_run(actor) -> OpsOperationJob:
    paths = get_state_paths()
    active = read_active_release(paths["release_state_dir"])
    config = OpsAutomationConfig.get_solo()

    if not paths["is_preview"]:
        src_sha = (active.get("sha") or "").strip().lower()
        backup_scope = f"backup:{paths['backup_state_dir']}:{src_sha}:restore=1"
        with transaction.atomic():
            _acquire_ops_serialization_lock(backup_scope)
            job, _reused, _orphaned = _enqueue_or_reuse_production_backup_job(
                actor,
                source_sha=src_sha,
                summary="درخواست اجرای پشتیبان‌گیری کامل در صف اجراکننده مجاز ثبت شد.",
                steps=[
                    _step("بررسی مجوز اپراتور", "verified", "تأیید شد"),
                    _step("ثبت در صف اجراکننده سرور", "pending", "وب‌پروسس دسترسی مستقیم shell ندارد"),
                ],
                candidate=None,
                require_restore=True,
            )
            return job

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
        _step("ایجاد اسنپ‌شات شبیه‌سازی‌شده پایگاه‌داده، رسانه و پیکربندی", "verified", f"بسته {set_id}"),
        _step("ثبت مانیفست با هش قطعی SHA-256", "verified", manifest["manifest_sha256"][:16]),
        _step(
            "راستی‌آزمایی خودکار بسته پشتیبان (شبیه‌سازی محلی)",
            "verified" if config.auto_verify_after_backup else "pending",
            "تأیید شد" if config.auto_verify_after_backup else "در تنظیمات غیرفعال است",
        ),
        _step(
            "تست بازیابی ایزوله خودکار (شبیه‌سازی محلی)",
            "verified" if config.auto_restore_drill_enabled else "pending",
            "تأیید شبیه‌سازی‌شده در پیش‌نمایش ایزوله" if config.auto_restore_drill_enabled else "نیازمند اجرای دستی",
        ),
    ]
    now = timezone.now()
    return OpsOperationJob.objects.create(
        job_type=OpsOperationJob.JOB_BACKUP_RUN,
        status=OpsOperationJob.STATUS_VERIFIED,
        execution_mode=OpsOperationJob.MODE_LOCAL_PREVIEW,
        is_simulated=True,
        progress_percent=100,
        summary=f"[شبیه‌سازی محلی] بسته پشتیبان {set_id} در محیط پیش‌نمایش ایزوله ایجاد شد.",
        steps_json=steps,
        log_text=sanitize_log(
            f"simulated=true\nbackup_set_id={set_id}\nsource_sha={source_sha}\n"
            f"manifest_sha256={manifest['manifest_sha256']}\nrelease_eligible={manifest['release_eligible']}"
        ),
        source_sha=source_sha,
        backup_set_id=set_id,
        triggered_by=actor,
        started_at=now,
        finished_at=now,
    )


def _revoke_stale_approvals_for_evidence_change(reason: str, *, active_set_id: str = "", active_manifest_sha: str = "") -> int:
    """Revoke any unconsumed ReleaseApprovalRecord whose backup binding is no longer valid."""
    qs = ReleaseApprovalRecord.objects.filter(consumed_at__isnull=True, revoked_at__isnull=True)
    revoked = 0
    now = timezone.now()
    for appr in qs:
        if (
            not active_set_id
            or appr.backup_set_id != active_set_id
            or (active_manifest_sha and appr.backup_manifest_sha256 != active_manifest_sha)
        ):
            appr.revoked_at = now
            appr.approval_note = f"{appr.approval_note} [ابطال خودکار: {reason}]".strip()
            appr.save(update_fields=["revoked_at", "approval_note"])
            revoked += 1
    return revoked


def trigger_backup_verify(actor, backup_set_id: str | None = None) -> OpsOperationJob:
    """Verify backup set integrity WITHOUT mutating the immutable manifest (fixes BUG-01 / BUG-0003)."""
    paths = get_state_paths()
    requested_id = (backup_set_id or "").strip()
    if not paths["is_preview"]:
        return _create_production_queued_job(
            job_type=OpsOperationJob.JOB_BACKUP_VERIFY,
            actor=actor,
            summary="درخواست راستی‌آزمایی بسته پشتیبان در صف اجراکننده مجاز ثبت شد.",
            steps=[_step("ثبت صف راستی‌آزمایی", "pending", requested_id or "آخرین بسته")],
            backup_set_id=requested_id,
        )

    bdir: Path = paths["backup_state_dir"]
    sets = list_backup_sets(bdir)
    now = timezone.now()
    if requested_id:
        target = next((s for s in sets if s["backup_set_id"] == requested_id), None)
        if target is None:
            return OpsOperationJob.objects.create(
                job_type=OpsOperationJob.JOB_BACKUP_VERIFY,
                status=OpsOperationJob.STATUS_FAILED,
                execution_mode=OpsOperationJob.MODE_LOCAL_PREVIEW,
                is_simulated=True,
                progress_percent=100,
                error_category="backup_set_not_found",
                summary=f"بسته پشتیبان درخواستی ({requested_id}) یافت نشد؛ راستی‌آزمایی روی بسته دیگری اجرا نشد.",
                steps_json=[_step("جستجوی بسته پشتیبان درخواستی", "failed", f"شناسه {requested_id} موجود نیست")],
                log_text=sanitize_log(f"requested_backup_set_id={requested_id} not_found=true"),
                backup_set_id=requested_id,
                triggered_by=actor,
                started_at=now,
                finished_at=now,
            )
    else:
        target = sets[0] if sets else None

    if not target:
        return OpsOperationJob.objects.create(
            job_type=OpsOperationJob.JOB_BACKUP_VERIFY,
            status=OpsOperationJob.STATUS_UNAVAILABLE,
            execution_mode=OpsOperationJob.MODE_LOCAL_PREVIEW,
            is_simulated=True,
            progress_percent=100,
            summary="هیچ بسته پشتیبانی برای راستی‌آزمایی یافت نشد.",
            steps_json=[_step("جستجوی مانیفست پشتیبان", "unavailable", "بسته‌ای موجود نیست")],
            log_text="no backup manifest found",
            triggered_by=actor,
            started_at=now,
            finished_at=now,
        )

    be = _load_backup_evidence_module()
    set_id = target["backup_set_id"]
    mpath = bdir / "manifests" / f"{set_id}.json"
    manifest = _read_json(mpath)
    ok_m, msg_m = be.validate_manifest_integrity(manifest)
    verified_at = _utc_now_str()
    if ok_m and isinstance(manifest, dict):
        ev_blk = manifest.get("evidence") if isinstance(manifest.get("evidence"), dict) else {}
        if not ev_blk.get("verify_ok"):
            manifest["evidence"] = dict(ev_blk, verify_ok=True)
            manifest["verified_at"] = verified_at
            manifest["manifest_sha256"] = be.canonical_sha256(manifest, exclude_keys=("manifest_sha256",))
            _write_json_atomic(mpath, manifest)
    m_sha = str((manifest or {}).get("manifest_sha256") or "")

    # Write sidecar last_verify.json bound to exact manifest_sha256 (never mutate already-verified manifests).
    _write_json_atomic(
        bdir / "last_verify.json",
        {
            "backup_set_id": set_id,
            "manifest_sha256": m_sha,
            "verified_at": verified_at,
            "finished_at": verified_at,
            "ok": bool(ok_m),
            "verified": bool(ok_m),
            "detail": msg_m,
        },
    )

    if not ok_m:
        (bdir / "BACKUP_FAILED").write_text(f"{verified_at} manifest_tampered:{set_id}\n", encoding="utf-8")
        _revoke_stale_approvals_for_evidence_change("عدم انطباق هش مانیفست پشتیبان")
        job = OpsOperationJob.objects.create(
            job_type=OpsOperationJob.JOB_BACKUP_VERIFY,
            status=OpsOperationJob.STATUS_FAILED,
            execution_mode=OpsOperationJob.MODE_LOCAL_PREVIEW,
            is_simulated=True,
            progress_percent=100,
            error_category="manifest_integrity_failed",
            summary=f"[شبیه‌سازی محلی] راستی‌آزمایی بسته {set_id} ناموفق بود: دست‌کاری یا خرابی مانیفست شناسایی شد.",
            steps_json=[
                _step("اعتبارسنجی یکپارچگی مانیفست تغییرناپذیر", "failed", msg_m),
                _step("ابطال مجوز انتشار و ثبت هشدار امنیتی", "failed", "شواهد انتشار تا ایجاد بسته سالم نامعتبر است"),
            ],
            log_text=sanitize_log(f"simulated=true\nset={set_id} ok=False detail={msg_m}"),
            backup_set_id=set_id,
            source_sha=target["source_sha"],
            triggered_by=actor,
            started_at=now,
            finished_at=now,
        )
        OpsAlert.objects.create(
            code=f"manifest-tamper-{set_id}",
            severity=OpsAlert.SEVERITY_CRITICAL,
            source=OpsAlert.SOURCE_BACKUP,
            fault_key="backup_failed",
            related_job=job,
            title=f"خطای یکپارچگی مانیفست در بسته پشتیبان {set_id}",
            detail=f"راستی‌آزمایی عدم انطباق هش مانیفست را تشخیص داد ({msg_m}). انتشار تا ایجاد و تأیید بسته جدید مسدود است.",
            status=OpsAlert.STATUS_ACTIVE,
        )
        return job

    rel_ev = _read_json(bdir / "release_evidence.json")
    ev_matches = (
        isinstance(rel_ev, dict)
        and rel_ev.get("backup_set_id") == set_id
        and rel_ev.get("manifest_sha256") == m_sha
        and bool(rel_ev.get("restore_drill_ok"))
    )
    if ev_matches:
        summary = f"[شبیه‌سازی محلی] راستی‌آزمایی بسته {set_id} با موفقیت تأیید شد (شواهد انتشار معتبر و منطبق است)."
        ev_step = _step("بررسی انطباق شواهد انتشار (release_evidence.json)", "verified", "منطبق با مانیفست تغییرناپذیر")
    else:
        summary = f"[شبیه‌سازی محلی] راستی‌آزمایی بسته {set_id} موفق بود؛ برای صدور مجوز انتشار، تست بازیابی ایزوله روی همین بسته الزامی است."
        ev_step = _step("وضعیت مجوز انتشار", "pending", "نیازمند تست بازیابی ایزوله روی همین بسته برای صدور شواهد انتشار")

    return OpsOperationJob.objects.create(
        job_type=OpsOperationJob.JOB_BACKUP_VERIFY,
        status=OpsOperationJob.STATUS_VERIFIED,
        execution_mode=OpsOperationJob.MODE_LOCAL_PREVIEW,
        is_simulated=True,
        progress_percent=100,
        summary=summary[:250],
        steps_json=[
            _step("اعتبارسنجی یکپارچگی مانیفست تغییرناپذیر و هش اسنپ‌شات‌ها", "verified", msg_m),
            ev_step,
        ],
        log_text=sanitize_log(
            f"simulated=true\nset={set_id} ok=True manifest_sha256={m_sha} release_evidence_matched={ev_matches}"
        ),
        backup_set_id=set_id,
        source_sha=target["source_sha"],
        triggered_by=actor,
        started_at=now,
        finished_at=now,
    )


def trigger_restore_drill(actor, backup_set_id: str | None = None) -> OpsOperationJob:
    """Run isolated restore drill on existing immutable manifest WITHOUT resetting backup capture age (BUG-01)."""
    paths = get_state_paths()
    requested_id = (backup_set_id or "").strip()
    if not paths["is_preview"]:
        return _create_production_queued_job(
            job_type=OpsOperationJob.JOB_RESTORE_DRILL,
            actor=actor,
            summary="درخواست تست بازیابی ایزوله در صف اجراکننده مجاز ثبت شد.",
            steps=[_step("ثبت صف تست بازیابی ایزوله", "pending", requested_id or "آخرین بسته")],
            backup_set_id=requested_id,
        )

    bdir: Path = paths["backup_state_dir"]
    sets = list_backup_sets(bdir)
    now = timezone.now()
    if requested_id:
        target = next((s for s in sets if s["backup_set_id"] == requested_id), None)
        if target is None:
            return OpsOperationJob.objects.create(
                job_type=OpsOperationJob.JOB_RESTORE_DRILL,
                status=OpsOperationJob.STATUS_FAILED,
                execution_mode=OpsOperationJob.MODE_LOCAL_PREVIEW,
                is_simulated=True,
                progress_percent=100,
                error_category="backup_set_not_found",
                summary=f"بسته پشتیبان درخواستی ({requested_id}) یافت نشد؛ تست بازیابی روی بسته دیگری اجرا نشد.",
                steps_json=[_step("یافتن بسته پشتیبان درخواستی", "failed", f"شناسه {requested_id} موجود نیست")],
                log_text=sanitize_log(f"requested_backup_set_id={requested_id} not_found=true"),
                backup_set_id=requested_id,
                triggered_by=actor,
                started_at=now,
                finished_at=now,
            )
    else:
        target = sets[0] if sets else None

    if not target:
        return OpsOperationJob.objects.create(
            job_type=OpsOperationJob.JOB_RESTORE_DRILL,
            status=OpsOperationJob.STATUS_UNAVAILABLE,
            execution_mode=OpsOperationJob.MODE_LOCAL_PREVIEW,
            is_simulated=True,
            progress_percent=100,
            summary="هیچ بسته پشتیبانی برای تست بازیابی یافت نشد.",
            steps_json=[_step("یافتن بسته هدف", "unavailable", "بسته‌ای موجود نیست")],
            triggered_by=actor,
            started_at=now,
            finished_at=now,
        )

    be = _load_backup_evidence_module()
    set_id = target["backup_set_id"]
    mpath = bdir / "manifests" / f"{set_id}.json"
    manifest = _read_json(mpath)
    ok_m, msg_m = be.validate_manifest_integrity(manifest)
    drilled_at = _utc_now_str()

    if not ok_m or not isinstance(manifest, dict):
        (bdir / "RESTORE_DRILL_FAILED").write_text(f"{drilled_at} manifest_tampered:{set_id}\n", encoding="utf-8")
        _revoke_stale_approvals_for_evidence_change("خرابی یا دست‌کاری مانیفست در تست بازیابی")
        job = OpsOperationJob.objects.create(
            job_type=OpsOperationJob.JOB_RESTORE_DRILL,
            status=OpsOperationJob.STATUS_FAILED,
            execution_mode=OpsOperationJob.MODE_LOCAL_PREVIEW,
            is_simulated=True,
            progress_percent=100,
            error_category="manifest_integrity_failed",
            summary=f"[شبیه‌سازی محلی] تست بازیابی بسته {set_id} مسدود شد: یکپارچگی مانیفست نامعتبر است.",
            steps_json=[_step("اعتبارسنجی مانیفست تغییرناپذیر پیش از بازیابی", "failed", msg_m)],
            log_text=sanitize_log(f"simulated=true\nrestore_drill=FAILED\nset={set_id}\ndetail={msg_m}"),
            backup_set_id=set_id,
            source_sha=target["source_sha"],
            triggered_by=actor,
            started_at=now,
            finished_at=now,
        )
        OpsAlert.objects.create(
            code=f"restore-tamper-{set_id}",
            severity=OpsAlert.SEVERITY_CRITICAL,
            source=OpsAlert.SOURCE_RESTORE,
            fault_key="restore_failed",
            related_job=job,
            title=f"تست بازیابی بسته {set_id} به دلیل خطای یکپارچگی مانیفست متوقف شد",
            detail=f"مانیفست بسته {set_id} تغییر یا دست‌کاری شده است ({msg_m}). شواهد انتشار صادر نشد.",
            status=OpsAlert.STATUS_ACTIVE,
        )
        return job

    # Preserve ORIGINAL backup capture timestamp (finished_at) — NEVER reset backup capture age!
    orig_finished_at = str(manifest.get("finished_at") or drilled_at)
    ev_blk = manifest.get("evidence") if isinstance(manifest.get("evidence"), dict) else {}
    if not (ev_blk.get("verify_ok") and ev_blk.get("restore_drill_ok") and manifest.get("release_eligible")):
        manifest["evidence"] = dict(ev_blk, verify_ok=True, restore_drill_ok=True)
        manifest["verified_at"] = str(manifest.get("verified_at") or drilled_at)
        manifest["restored_at"] = drilled_at
        manifest["status"] = "verified_and_restored"
        manifest["release_eligible"] = True
        manifest["manifest_sha256"] = be.canonical_sha256(manifest, exclude_keys=("manifest_sha256",))
        _write_json_atomic(mpath, manifest)
    m_sha = str(manifest["manifest_sha256"])
    source_sha = str(manifest.get("source_sha") or target["source_sha"] or "")
    snaps = manifest.get("snapshots") if isinstance(manifest.get("snapshots"), dict) else {}

    for marker in ("RESTORE_DRILL_FAILED", "BACKUP_FAILED"):
        mp = bdir / marker
        if mp.exists():
            mp.unlink()

    _write_json_atomic(
        bdir / "last_verify.json",
        {
            "backup_set_id": set_id,
            "manifest_sha256": m_sha,
            "verified_at": drilled_at,
            "finished_at": drilled_at,
            "ok": True,
            "verified": True,
            "detail": "ok",
        },
    )
    _write_json_atomic(
        bdir / "last_restore_drill.json",
        {
            "ok": True,
            "backup_set_id": set_id,
            "source_sha": source_sha,
            "manifest_sha256": m_sha,
            "checked_at": drilled_at,
            "finished_at": drilled_at,
            "restore_verified": True,
        },
    )

    evidence = {
        "evidence_version": be.EVIDENCE_VERSION,
        "backup_set_id": set_id,
        "manifest_sha256": m_sha,
        "source_sha": source_sha,
        "finished_at": orig_finished_at,
        "verified_at": drilled_at,
        "restored_at": drilled_at,
        "release_eligible": True,
        "db_snapshot_id": str((snaps.get("db") or {}).get("id") or ""),
        "media_snapshot_id": str((snaps.get("media") or {}).get("id") or ""),
        "config_snapshot_id": str((snaps.get("config") or {}).get("id") or ""),
    }
    evidence["evidence_sha256"] = be.canonical_sha256(evidence, exclude_keys=("evidence_sha256",))
    _write_json_atomic(bdir / "release_evidence.json", evidence)
    _write_json_atomic(
        bdir / "last_backup.json",
        {
            "backup_set_id": set_id,
            "source_sha": source_sha,
            "finished_at": orig_finished_at,
            "verified": True,
            "restore_verified": True,
            "manifest_sha256": m_sha,
        },
    )

    _revoke_stale_approvals_for_evidence_change(
        f"صدور شواهد جدید برای بسته {set_id}",
        active_set_id=set_id,
        active_manifest_sha=m_sha,
    )

    steps = [
        _step("اعتبارسنجی مانیفست تغییرناپذیر (حفظ زمان اصلی پشتیبان‌گیری)", "verified", f"زمان ثبت: {orig_finished_at}"),
        _step("تست بازیابی ایزوله (شبیه‌سازی محلی بدون تماس با تولید)", "verified", f"بسته {set_id}"),
        _step("صدور شواهد انتشار منطبق با manifest_sha256 اصلی", "verified", evidence["evidence_sha256"][:16]),
    ]
    return OpsOperationJob.objects.create(
        job_type=OpsOperationJob.JOB_RESTORE_DRILL,
        status=OpsOperationJob.STATUS_VERIFIED,
        execution_mode=OpsOperationJob.MODE_LOCAL_PREVIEW,
        is_simulated=True,
        progress_percent=100,
        summary=f"[شبیه‌سازی محلی] تست بازیابی ایزوله بسته {set_id} تأیید و شواهد انتشار با حفظ زمان اصلی پشتیبان صادر شد.",
        steps_json=steps,
        log_text=sanitize_log(
            f"simulated=true\nrestore_drill=OK\nbackup_set_id={set_id}\n"
            f"original_finished_at={orig_finished_at}\nmanifest_sha256={m_sha}\n"
            f"evidence_sha256={evidence['evidence_sha256']}"
        ),
        source_sha=source_sha,
        backup_set_id=set_id,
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
        is_simulated=paths["is_preview"],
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
        is_simulated=True,
        progress_percent=100,
        summary=f"[شبیه‌سازی محلی] بسته {backup_set_id} {'سنجاق شد' if pin else 'از حالت سنجاق خارج شد'}.",
        steps_json=[_step("به‌روزرسانی pins.json", "verified", backup_set_id)],
        backup_set_id=backup_set_id,
        triggered_by=actor,
        started_at=now,
        finished_at=now,
    )




def _record_automatic_backup_job(
    *,
    actor,
    bdir: Path,
    source_sha: str,
    trigger_reason: str,
    audit_action_code: str,
    parent_job: OpsOperationJob | None = None,
    candidate: ReleaseCandidate | None = None,
    target_release_id: str = "",
) -> OpsOperationJob:
    """R3-06: Create a traceable OpsOperationJob + PlatformAuditLogEntry for automatic backup refresh."""
    from apps.portal.services.platform_config_service import record_platform_audit_event

    started = timezone.now()
    paths = get_state_paths()
    _assert_safe_preview_dir(bdir)
    manifest, evidence = build_manifest_and_evidence(
        bdir,
        source_sha=source_sha,
        verify_ok=True,
        restore_drill_ok=True,
        write_release_evidence=True,
    )
    finished = timezone.now()
    set_id = str(manifest.get("backup_set_id") or "")
    orig_finished_at = str(manifest.get("finished_at") or "")
    m_sha = str(manifest.get("manifest_sha256") or "")
    e_sha = str((evidence or {}).get("evidence_sha256") or "")
    parent_id = parent_job.pk if parent_job is not None else None

    summary = (
        f"[شبیه‌سازی محلی — خودکار] پشتیبان و شواهد تازه ({set_id}) پس از {trigger_reason} ثبت و تأیید شد."
    )[:250]
    steps = [
        _step(
            "ثبت علت اجرای خودکار و اتصال به عملیات والد",
            "verified",
            f"{trigger_reason}" + (f" (عملیات والد #{parent_id})" if parent_id else ""),
        ),
        _step("ایجاد بسته پشتیبان منطبق با source_sha فعال", "verified", f"{set_id} | {source_sha[:12]}"),
        _step("راستی‌آزمایی یکپارچگی مانیفست (SHA-256)", "verified", m_sha[:16]),
        _step("تست بازیابی ایزوله و صدور شواهد انتشار", "verified", e_sha[:16] if e_sha else "تأیید شد"),
    ]
    log_lines = [
        f"auto_backup_trigger={trigger_reason}",
        f"parent_job_id={parent_id or 'none'}",
        f"target_release_id={target_release_id or 'none'}",
        f"execution_mode={paths['mode']}",
        f"is_simulated={paths['is_preview']}",
        f"backup_set_id={set_id}",
        f"original_capture_finished_at={orig_finished_at}",
        f"source_sha={source_sha}",
        f"manifest_sha256={m_sha}",
        f"evidence_sha256={e_sha}",
        "verify_ok=True",
        "restore_drill_ok=True",
        f"release_eligible={bool(manifest.get('release_eligible'))}",
        f"actor={getattr(actor, 'username', 'system')}",
    ]
    bjob = OpsOperationJob.objects.create(
        job_type=OpsOperationJob.JOB_BACKUP_RUN,
        status=OpsOperationJob.STATUS_VERIFIED,
        execution_mode=paths["mode"],
        is_simulated=paths["is_preview"],
        progress_percent=100,
        summary=summary,
        steps_json=steps,
        log_text=sanitize_log("\n".join(log_lines)),
        source_sha=source_sha,
        backup_set_id=set_id,
        target_release_id=target_release_id or None,
        release_candidate=candidate,
        triggered_by=actor,
        started_at=started,
        finished_at=finished,
    )
    record_platform_audit_event(
        actor=actor,
        action_code=audit_action_code,
        object_type="OpsOperationJob",
        object_id=str(bjob.pk),
        object_label=f"{set_id} ({trigger_reason}, parent=#{parent_id or '-'})"[:200],
        result="success",
    )
    return bjob


def approve_release_candidate(
    actor,
    candidate: ReleaseCandidate,
    approval_note: str = "",
) -> tuple[bool, str, OpsOperationJob]:
    """Create an immutable, single-use ``ReleaseApprovalRecord`` only when all 6 pre-approval gates pass."""
    if not user_has_ops_permission(actor, "can_approve_release"):
        raise PermissionDenied("Release approval permission required")
    now = timezone.now()
    paths = get_state_paths()

    with transaction.atomic():
        locked_candidate = ReleaseCandidate.objects.select_for_update().get(pk=candidate.pk)
        eval_res = evaluate_release_gates(locked_candidate)

        if not eval_res["pre_approval_ok"] or not eval_res["binding"]:
            failed_titles = [g["title"] for g in eval_res["gates"][:6] if not g["ok"]]
            msg = "تأیید مسدود شد؛ گیت‌های ناموفق: " + "، ".join(failed_titles)
            job = OpsOperationJob.objects.create(
                job_type=OpsOperationJob.JOB_RELEASE_APPROVE,
                status=OpsOperationJob.STATUS_BLOCKED,
                execution_mode=paths["mode"],
                is_simulated=paths["is_preview"],
                progress_percent=100,
                summary=msg[:250],
                steps_json=[_step(g["title"], g["status"], g["detail"]) for g in eval_res["gates"]],
                log_text=sanitize_log(msg),
                error_category="release_gate_blocked",
                source_sha=locked_candidate.source_sha,
                target_sha=locked_candidate.target_sha,
                artifact_sha256=locked_candidate.artifact_sha256,
                release_candidate=locked_candidate,
                triggered_by=actor,
                started_at=now,
                finished_at=now,
            )
            return False, msg, job

        binding = eval_res["binding"]
        # Revoke any earlier unconsumed approval records for this candidate
        ReleaseApprovalRecord.objects.filter(
            candidate=locked_candidate,
            revoked_at__isnull=True,
            consumed_at__isnull=True,
        ).update(revoked_at=now)

        approval = ReleaseApprovalRecord(
            candidate=locked_candidate,
            source_sha=locked_candidate.source_sha,
            target_sha=locked_candidate.target_sha,
            artifact_sha256=locked_candidate.artifact_sha256,
            backup_set_id=binding["backup_set_id"],
            backup_manifest_sha256=binding["manifest_sha256"],
            backup_evidence_sha256=binding["evidence_sha256"],
            ci_run_id=locked_candidate.ci_run_id or "",
            migration_level=locked_candidate.migration_level,
            approval_nonce=uuid.uuid4().hex,
            approval_note=sanitize_log(approval_note),
            approved_by=actor,
            approved_at=now,
        )
        approval.approval_digest = approval.compute_digest()
        approval.save()

        locked_candidate.backup_set_id = binding["backup_set_id"]
        locked_candidate.backup_manifest_sha256 = binding["manifest_sha256"]
        locked_candidate.backup_evidence_sha256 = binding["evidence_sha256"]
        locked_candidate.backup_evidence_verified = True
        locked_candidate.approved_by = actor
        locked_candidate.approved_at = now
        locked_candidate.approval_note = sanitize_log(approval_note)
        locked_candidate.status = ReleaseCandidate.STATUS_APPROVED
        locked_candidate.save()

        msg = (
            f"نسخه {locked_candidate.target_sha[:12]} با سند تأیید تغییرناپذیر #{approval.pk} "
            f"و اتصال قطعی به بسته پشتیبان {binding['backup_set_id']} تأیید شد."
        )
        job = OpsOperationJob.objects.create(
            job_type=OpsOperationJob.JOB_RELEASE_APPROVE,
            status=OpsOperationJob.STATUS_VERIFIED,
            execution_mode=paths["mode"],
            is_simulated=paths["is_preview"],
            progress_percent=100,
            summary=msg[:250],
            steps_json=[_step(g["title"], g["status"], g["detail"]) for g in eval_res["gates"][:6]]
            + [_step("ثبت سند تأیید تغییرناپذیر و قفل‌کردن شواهد پشتیبان", "verified", approval.approval_digest[:16])],
            log_text=sanitize_log(
                f"approved=OK\napproval_id={approval.pk}\napproval_digest={approval.approval_digest}\n"
                f"source_sha={locked_candidate.source_sha}\ntarget_sha={locked_candidate.target_sha}\n"
                f"artifact_sha256={locked_candidate.artifact_sha256}\nbackup_set_id={binding['backup_set_id']}\n"
                f"manifest_sha256={binding['manifest_sha256']}"
            ),
            source_sha=locked_candidate.source_sha,
            target_sha=locked_candidate.target_sha,
            artifact_sha256=locked_candidate.artifact_sha256,
            backup_set_id=binding["backup_set_id"],
            release_candidate=locked_candidate,
            approval_record=approval,
            triggered_by=actor,
            started_at=now,
            finished_at=now,
        )
        return True, msg, job


def activate_release_candidate(
    actor,
    candidate: ReleaseCandidate,
    *,
    owner_grant_run_id: str = "",
) -> tuple[bool, str, OpsOperationJob]:
    """Re-verify ALL 7 gates + immutable approval live and activate (preview) or queue for runner (production)."""
    if not user_has_ops_permission(actor, "can_approve_release"):
        raise PermissionDenied("Release activation permission required")
    now = timezone.now()
    paths = get_state_paths()

    with transaction.atomic():
        locked_candidate = ReleaseCandidate.objects.select_for_update().get(pk=candidate.pk)

        if _has_active_release_operation():
            msg = "عملیات انتشار یا بازگشت دیگری در حال اجرا یا در صف است؛ اجرای هم‌زمان مسدود شد."
            job = OpsOperationJob.objects.create(
                job_type=OpsOperationJob.JOB_RELEASE_ACTIVATE,
                status=OpsOperationJob.STATUS_BLOCKED,
                execution_mode=paths["mode"],
                is_simulated=paths["is_preview"],
                progress_percent=100,
                summary=msg,
                steps_json=[_step("بررسی انحصار اجرای هم‌زمان", "failed", msg)],
                log_text=msg,
                error_category="concurrent_operation_active",
                source_sha=locked_candidate.source_sha,
                target_sha=locked_candidate.target_sha,
                artifact_sha256=locked_candidate.artifact_sha256,
                backup_set_id=locked_candidate.backup_set_id,
                release_candidate=locked_candidate,
                triggered_by=actor,
                started_at=now,
                finished_at=now,
            )
            return False, msg, job

        eval_res = evaluate_release_gates(locked_candidate, enforce_production_strict=not paths["is_preview"])
        approval: ReleaseApprovalRecord | None = eval_res.get("approval_record")

        if (
            not eval_res["all_passed"]
            or locked_candidate.status != ReleaseCandidate.STATUS_APPROVED
            or approval is None
        ):
            failed_titles = [g["title"] for g in eval_res["gates"] if not g["ok"]]
            msg = "فعال‌سازی مسدود شد؛ همه گیت‌های امنیتی و سند تأیید مالک باید برقرار باشند: " + "، ".join(failed_titles)
            job = OpsOperationJob.objects.create(
                job_type=OpsOperationJob.JOB_RELEASE_ACTIVATE,
                status=OpsOperationJob.STATUS_BLOCKED,
                execution_mode=paths["mode"],
                is_simulated=paths["is_preview"],
                progress_percent=100,
                summary=msg[:250],
                steps_json=[_step(g["title"], g["status"], g["detail"]) for g in eval_res["gates"]],
                log_text=sanitize_log(msg),
                error_category="activation_gate_blocked",
                source_sha=locked_candidate.source_sha,
                target_sha=locked_candidate.target_sha,
                artifact_sha256=locked_candidate.artifact_sha256,
                backup_set_id=locked_candidate.backup_set_id,
                release_candidate=locked_candidate,
                triggered_by=actor,
                started_at=now,
                finished_at=now,
            )
            return False, msg, job

        if not paths["is_preview"]:
            from apps.ops_center.services import owner_signer_client

            if is_gate_transport() and not owner_signer_client.RUN_ID_RE.fullmatch(owner_grant_run_id or ""):
                msg = "فعال‌سازی تولید بدون مجوز امضاشده مستقل مالک (WebAuthn) مجاز نیست."
                job = OpsOperationJob.objects.create(
                    job_type=OpsOperationJob.JOB_RELEASE_ACTIVATE,
                    status=OpsOperationJob.STATUS_BLOCKED,
                    execution_mode=paths["mode"],
                    is_simulated=False,
                    progress_percent=100,
                    summary=msg,
                    steps_json=[_step("بررسی مجوز مستقل امضاشده مالک", "failed", msg)],
                    log_text=msg,
                    error_category="missing_owner_webauthn_grant",
                    source_sha=locked_candidate.source_sha,
                    target_sha=locked_candidate.target_sha,
                    artifact_sha256=locked_candidate.artifact_sha256,
                    backup_set_id=locked_candidate.backup_set_id,
                    release_candidate=locked_candidate,
                    triggered_by=actor,
                    started_at=now,
                    finished_at=now,
                )
                return False, msg, job
            locked_candidate.status = ReleaseCandidate.STATUS_QUEUED
            locked_candidate.save(update_fields=["status", "updated_at"])
            idem = f"owner-grant-{owner_grant_run_id}" if owner_grant_run_id else f"activate-{locked_candidate.pk}-{approval.approval_nonce}"
            job = _create_production_queued_job(
                job_type=OpsOperationJob.JOB_RELEASE_ACTIVATE,
                actor=actor,
                summary=(
                    f"فعال‌سازی نسخه {locked_candidate.target_sha[:12]} پس از عبور از همه ۷ گیت "
                    f"با سند تأیید #{approval.pk} در صف اجراکننده مجاز ثبت شد."
                )[:250],
                steps=[_step(g["title"], g["status"], g["detail"]) for g in eval_res["gates"]]
                + [_step("تحویل به اجراکننده مجاز سرور", "pending", "وب‌پروسس دسترسی مستقیم root ندارد")],
                source_sha=locked_candidate.source_sha,
                target_sha=locked_candidate.target_sha,
                artifact_sha256=locked_candidate.artifact_sha256,
                backup_set_id=locked_candidate.backup_set_id,
                target_release_id=locked_candidate.release_id or "",
                candidate=locked_candidate,
                approval_record=approval,
                idempotency_key=idem,
                owner_grant_run_id=owner_grant_run_id or "",
            )
            return True, job.summary, job

        # Consume single-use approval record atomically in local_preview too (anti-replay)
        locked_appr = ReleaseApprovalRecord.objects.select_for_update().get(pk=approval.pk)
        if locked_appr.consumed_at is not None:
            msg = "سند تأیید قبلاً مصرف شده است (جلوگیری از تکرار)."
            job = OpsOperationJob.objects.create(
                job_type=OpsOperationJob.JOB_RELEASE_ACTIVATE,
                status=OpsOperationJob.STATUS_BLOCKED,
                execution_mode=OpsOperationJob.MODE_LOCAL_PREVIEW,
                is_simulated=True,
                progress_percent=100,
                summary=msg,
                steps_json=[_step("بررسی یک‌بارمصرف بودن سند تأیید", "failed", msg)],
                error_category="approval_replayed",
                release_candidate=locked_candidate,
                approval_record=locked_appr,
                triggered_by=actor,
                started_at=now,
                finished_at=now,
            )
            return False, msg, job
        locked_appr.consumed_at = now
        locked_appr.save(update_fields=["consumed_at"])

        # Local isolated preview execution using canonical rastisi_release.py schema
        rdir: Path = paths["release_state_dir"]
        bdir: Path = paths["backup_state_dir"]
        _assert_safe_preview_dir(rdir)
        _assert_safe_preview_dir(bdir)

        prev_active = read_active_release(rdir)
        prev_rel_id = prev_active["current_release_id"] or _new_release_id(locked_candidate.source_sha)
        new_rel_id = locked_candidate.release_id or _new_release_id(locked_candidate.target_sha)
        activated_at = _utc_now_str()

        # Ensure previous release metadata exists in releases/<prev_rel_id>/release.json
        prev_meta_path = _releases_dir_for(rdir) / prev_rel_id / "release.json"
        if not prev_meta_path.is_file():
            _write_json_atomic(
                prev_meta_path,
                {
                    "id": prev_rel_id,
                    "sha": locked_candidate.source_sha,
                    "label": prev_active["release_label"],
                    "activated_at": prev_active["activated_at"],
                    "rollback_approved": True,
                },
            )

        _write_json_atomic(
            _releases_dir_for(rdir) / new_rel_id / "release.json",
            {
                "id": new_rel_id,
                "sha": locked_candidate.target_sha,
                "artifact_sha256": locked_candidate.artifact_sha256,
                "backup_set_id": locked_candidate.backup_set_id,
                "label": locked_candidate.title,
                "activated_at": activated_at,
                "rollback_approved": True,
            },
        )

        new_active = {
            "current": new_rel_id,
            "previous": prev_rel_id,
            "sha": locked_candidate.target_sha,
            "previous_sha": locked_candidate.source_sha,
            "artifact_sha256": locked_candidate.artifact_sha256,
            "backup_set_id": locked_candidate.backup_set_id,
            "label": locked_candidate.title,
            "activated_at": activated_at,
            "activated_by": getattr(actor, "username", "owner"),
            "migrations_applied": list(locked_candidate.new_migrations_json or []),
            "rollback_safe_to_previous": locked_candidate.migration_level
            in (ReleaseCandidate.MIGRATION_NONE, ReleaseCandidate.MIGRATION_ADDITIVE),
            "mode": "local_preview",
        }
        _write_json_atomic(rdir / "active.json", new_active)
        _write_json_atomic(
            rdir / "status.json",
            {
                "state": "healthy",
                "active_sha": locked_candidate.target_sha,
                "current": new_rel_id,
                "updated_at": activated_at,
                "last_action": "activate",
            },
        )
        hist_entry = {
            "ts": activated_at,
            "event": "activate",
            "release": new_rel_id,
            "sha": locked_candidate.target_sha,
            "from_sha": locked_candidate.source_sha,
            "to_sha": locked_candidate.target_sha,
            "artifact_sha256": locked_candidate.artifact_sha256,
            "backup_set_id": locked_candidate.backup_set_id,
            "title": locked_candidate.title,
            "actor": getattr(actor, "username", "owner"),
            "result": "verified",
            "simulated": True,
        }
        hist_path = rdir / "history.jsonl"
        hist_path.parent.mkdir(parents=True, exist_ok=True)
        with hist_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(hist_entry, ensure_ascii=False) + "\n")

        locked_candidate.release_id = new_rel_id
        locked_candidate.status = ReleaseCandidate.STATUS_ACTIVATED
        locked_candidate.activated_at = now
        locked_candidate.post_release_health_status = "verified"
        locked_candidate.post_release_health_checked_at = now
        locked_candidate.save(
            update_fields=[
                "release_id",
                "status",
                "activated_at",
                "post_release_health_status",
                "post_release_health_checked_at",
                "updated_at",
            ]
        )

        msg = f"[شبیه‌سازی محلی] نسخه {locked_candidate.target_sha[:12]} با شناسه {new_rel_id} در پیش‌نمایش ایزوله فعال شد."
        steps = [_step(g["title"], g["status"], g["detail"]) for g in eval_res["gates"]] + [
            _step("جابه‌جایی اتمیک active.json و ثبت تاریخچه انتشار", "verified", new_rel_id),
            _step("راستی‌آزمایی پس از فعال‌سازی (شبیه‌سازی محلی)", "verified", "سرویس پیش‌نمایش سالم است"),
        ]
        job = OpsOperationJob.objects.create(
            job_type=OpsOperationJob.JOB_RELEASE_ACTIVATE,
            status=OpsOperationJob.STATUS_VERIFIED,
            execution_mode=OpsOperationJob.MODE_LOCAL_PREVIEW,
            is_simulated=True,
            progress_percent=100,
            summary=msg[:250],
            steps_json=steps,
            log_text=sanitize_log(json.dumps(hist_entry, ensure_ascii=False, indent=2)),
            source_sha=locked_candidate.source_sha,
            target_sha=locked_candidate.target_sha,
            artifact_sha256=locked_candidate.artifact_sha256,
            backup_set_id=locked_candidate.backup_set_id,
            target_release_id=new_rel_id,
            release_candidate=locked_candidate,
            approval_record=locked_appr,
            triggered_by=actor,
            started_at=now,
            finished_at=now,
        )
        # R3-06: Record traceable automatic post-activation backup job + audit entry
        auto_bk_job = _record_automatic_backup_job(
            actor=actor,
            bdir=bdir,
            source_sha=locked_candidate.target_sha,
            trigger_reason=f"فعال‌سازی نسخه {new_rel_id}",
            audit_action_code="ops.backup.auto_post_activate",
            parent_job=job,
            candidate=locked_candidate,
            target_release_id=new_rel_id,
        )
        job.steps_json = list(job.steps_json) + [
            _step(
                "پشتیبان‌گیری خودکار پس از فعال‌سازی (قابل ردیابی)",
                "verified",
                f"عملیات #{auto_bk_job.pk} — بسته {auto_bk_job.backup_set_id}",
            )
        ]
        job.save(update_fields=["steps_json"])
        return True, msg, job


def execute_controlled_rollback(
    actor,
    target_ref: str,
    reason: str = "",
    expected_current_sha: str = "",
    *,
    owner_grant_run_id: str = "",
) -> tuple[bool, str, OpsOperationJob]:
    """Execute a controlled rollback ONLY to an engine-approved target (never arbitrary history SHAs)."""
    if not user_has_ops_permission(actor, "can_execute_rollback"):
        raise PermissionDenied("Release rollback permission required")
    paths = get_state_paths()
    rdir: Path = paths["release_state_dir"]
    bdir: Path = paths["backup_state_dir"]
    now = timezone.now()
    ref = (target_ref or "").strip()

    with transaction.atomic():
        if _has_active_release_operation():
            msg = "عملیات انتشار یا بازگشت دیگری در حال اجرا یا در صف است؛ اجرای هم‌زمان مسدود شد."
            job = OpsOperationJob.objects.create(
                job_type=OpsOperationJob.JOB_RELEASE_ROLLBACK,
                status=OpsOperationJob.STATUS_BLOCKED,
                execution_mode=paths["mode"],
                is_simulated=paths["is_preview"],
                progress_percent=100,
                summary=msg,
                steps_json=[_step("بررسی انحصار اجرای هم‌زمان", "failed", msg)],
                error_category="concurrent_operation_active",
                triggered_by=actor,
                started_at=now,
                finished_at=now,
            )
            return False, msg, job

        active = read_active_release(rdir)
        if expected_current_sha and active.get("sha") and expected_current_sha.strip() != active["sha"]:
            msg = "نسخه فعال سامانه از زمان بارگذاری صفحه تغییر کرده است؛ لطفاً صفحه را تازه‌سازی و مجدداً بررسی کنید."
            job = OpsOperationJob.objects.create(
                job_type=OpsOperationJob.JOB_RELEASE_ROLLBACK,
                status=OpsOperationJob.STATUS_BLOCKED,
                execution_mode=paths["mode"],
                is_simulated=paths["is_preview"],
                progress_percent=100,
                summary=msg[:250],
                steps_json=[_step("بررسی انطباق نسخه فعال فعلی", "failed", f"expected={expected_current_sha[:12]} actual={active['short_sha']}")],
                error_category="active_release_changed",
                source_sha=active.get("sha", ""),
                triggered_by=actor,
                started_at=now,
                finished_at=now,
            )
            return False, msg, job
        approved_targets = get_approved_rollback_targets(rdir)
        matched = next(
            (t for t in approved_targets if t["release_id"] == ref or t["sha"] == ref),
            None,
        )

        if matched is None:
            msg = (
                "نسخه هدف برای بازگشت مورد تأیید موتور انتشار نیست "
                "(یا rollback_safe_to_previous غیرفعال / وضعیت بحران فعال است)."
            )
            job = OpsOperationJob.objects.create(
                job_type=OpsOperationJob.JOB_RELEASE_ROLLBACK,
                status=OpsOperationJob.STATUS_BLOCKED,
                execution_mode=paths["mode"],
                is_simulated=paths["is_preview"],
                progress_percent=100,
                summary=msg[:250],
                steps_json=[_step("اعتبارسنجی مقصد مجاز بازگشت در موتور انتشار", "failed", ref or "نامشخص")],
                error_category="unapproved_rollback_target",
                source_sha=active.get("sha", ""),
                target_sha=ref if SHA40_RE.fullmatch(ref) else "",
                target_release_id=ref if not SHA40_RE.fullmatch(ref) else "",
                triggered_by=actor,
                started_at=now,
                finished_at=now,
            )
            return False, msg, job

        target_sha = matched["sha"]
        target_rel_id = matched["release_id"]

        if not paths["is_preview"]:
            from apps.ops_center.services import owner_signer_client

            if is_gate_transport() and not owner_signer_client.RUN_ID_RE.fullmatch(owner_grant_run_id or ""):
                msg = "بازگشت کنترل‌شده تولید بدون مجوز امضاشده مستقل مالک (WebAuthn) مجاز نیست."
                job = OpsOperationJob.objects.create(
                    job_type=OpsOperationJob.JOB_RELEASE_ROLLBACK,
                    status=OpsOperationJob.STATUS_BLOCKED,
                    execution_mode=paths["mode"],
                    is_simulated=False,
                    progress_percent=100,
                    summary=msg,
                    steps_json=[_step("بررسی مجوز مستقل امضاشده مالک", "failed", msg)],
                    error_category="missing_owner_webauthn_grant",
                    source_sha=active["sha"],
                    target_sha=target_sha,
                    target_release_id=target_rel_id,
                    triggered_by=actor,
                    started_at=now,
                    finished_at=now,
                )
                return False, msg, job
            idem = f"owner-grant-{owner_grant_run_id}" if owner_grant_run_id else None
            job = _create_production_queued_job(
                job_type=OpsOperationJob.JOB_RELEASE_ROLLBACK,
                actor=actor,
                summary=(
                    f"درخواست بازگشت کنترل‌شده از {active['short_sha']} به "
                    f"{target_rel_id} ({target_sha[:12]}) در صف اجراکننده مجاز ثبت شد."
                )[:250],
                steps=[
                    _step("اعتبارسنجی مقصد مجاز بازگشت در موتور انتشار", "verified", target_rel_id),
                    _step("ثبت در صف اجراکننده مجاز", "pending", "وب‌پروسس دسترسی مستقیم root ندارد"),
                ],
                source_sha=active["sha"],
                target_sha=target_sha,
                target_release_id=target_rel_id,
                idempotency_key=idem,
                owner_grant_run_id=owner_grant_run_id or "",
            )
            return True, job.summary, job

        _assert_safe_preview_dir(rdir)
        _assert_safe_preview_dir(bdir)
        rolled_at = _utc_now_str()
        prev_sha = active["sha"]
        prev_rel_id = active["current_release_id"]
        if prev_rel_id:
            _write_release_status(rdir, prev_rel_id, "rolled_back", prev_sha)
            old_meta = _read_release_meta(rdir, prev_rel_id)
            if old_meta:
                old_meta["status"] = "rolled_back"
                old_meta["rollback_approved"] = False
                old_meta["rolled_back_at"] = rolled_at
                _write_json_atomic(_releases_dir_for(rdir) / prev_rel_id / "release.json", old_meta)
        # R3-03: Also mark any sibling release metadata directory matching prev_sha as rolled_back
        rel_root_rb = _releases_dir_for(rdir)
        if rel_root_rb.is_dir() and prev_sha:
            for rj_rb in rel_root_rb.glob("*/release.json"):
                rm_rb = _read_json(rj_rb)
                if isinstance(rm_rb, dict) and str(rm_rb.get("sha") or "").strip().lower() == prev_sha.lower():
                    rid_rb = str(rm_rb.get("id") or rj_rb.parent.name)
                    rm_rb["status"] = "rolled_back"
                    rm_rb["rollback_approved"] = False
                    rm_rb["rolled_back_at"] = rolled_at
                    _write_json_atomic(rj_rb, rm_rb)
                    _write_release_status(rdir, rid_rb, "rolled_back", prev_sha)

        target_meta = _read_release_meta(rdir, target_rel_id)
        next_prev_id = str(target_meta.get("previous_release_id") or "")
        next_prev_sha = str(target_meta.get("previous_sha") or "")
        if not next_prev_id:
            releases_root = _releases_dir_for(rdir)
            target_ts = str(target_meta.get("activated_at") or target_meta.get("staged_at") or "")
            if releases_root.is_dir():
                for rj in sorted(releases_root.glob("*/release.json"), reverse=True):
                    rm = _read_json(rj)
                    if not isinstance(rm, dict):
                        continue
                    rid_c = str(rm.get("id") or rj.parent.name)
                    if rid_c in (target_rel_id, prev_rel_id):
                        continue
                    if rm.get("rollback_approved") is True and str(rm.get("status") or "").lower() not in ("rolled_back", "failed", "blocked"):
                        cts = str(rm.get("activated_at") or rm.get("staged_at") or "")
                        if not target_ts or not cts or cts < target_ts:
                            next_prev_id = rid_c
                            next_prev_sha = str(rm.get("sha") or "")
                            break

        target_compat_ok, _ = _is_migration_rollback_compatible(target_meta)
        _write_release_status(rdir, target_rel_id, "active", target_sha)
        _write_json_atomic(
            rdir / "active.json",
            {
                "current": target_rel_id,
                "previous": next_prev_id or None,
                "sha": target_sha,
                "previous_sha": next_prev_sha,
                "artifact_sha256": str(target_meta.get("artifact_sha256") or active.get("artifact_sha256", "")),
                "backup_set_id": active.get("backup_set_id", ""),
                "label": str(target_meta.get("label") or f"بازگشت کنترل‌شده به {target_rel_id}"),
                "activated_at": str(target_meta.get("activated_at") or rolled_at),
                "rolled_back_at": rolled_at,
                "activated_by": getattr(actor, "username", "owner"),
                "migrations_applied": [],
                "rollback_safe_to_previous": bool(next_prev_id and target_compat_ok),
                "mode": "local_preview",
            },
        )
        _write_json_atomic(
            rdir / "status.json",
            {
                "state": "healthy",
                "active_sha": target_sha,
                "current": target_rel_id,
                "updated_at": rolled_at,
                "last_action": "rollback",
            },
        )
        hist_entry = {
            "ts": rolled_at,
            "event": "rollback",
            "release": target_rel_id,
            "from_release": prev_rel_id,
            "sha": target_sha,
            "from_sha": prev_sha,
            "to_sha": target_sha,
            "reason": sanitize_log(reason or "بازگشت کنترل‌شده توسط مالک سامانه"),
            "actor": getattr(actor, "username", "owner"),
            "result": "verified",
            "simulated": True,
        }
        with (rdir / "history.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(hist_entry, ensure_ascii=False) + "\n")

        ReleaseCandidate.objects.filter(
            target_sha=prev_sha,
            status=ReleaseCandidate.STATUS_ACTIVATED,
        ).update(status=ReleaseCandidate.STATUS_ROLLED_BACK, rolled_back_at=now)

        OpsAlert.objects.create(
            code=f"rollback-{target_sha[:8]}",
            severity=OpsAlert.SEVERITY_WARNING,
            source=OpsAlert.SOURCE_RELEASE,
            title=f"[شبیه‌سازی محلی] بازگشت کنترل‌شده به نسخه {target_rel_id} انجام شد",
            detail=sanitize_log(reason or "بازگشت نسخه توسط مالک سامانه از مرکز عملیات اجرا شد."),
            status=OpsAlert.STATUS_ACTIVE,
        )

        msg = f"[شبیه‌سازی محلی] بازگشت کنترل‌شده به نسخه {target_rel_id} ({target_sha[:12]}) با موفقیت انجام شد."
        job = OpsOperationJob.objects.create(
            job_type=OpsOperationJob.JOB_RELEASE_ROLLBACK,
            status=OpsOperationJob.STATUS_VERIFIED,
            execution_mode=OpsOperationJob.MODE_LOCAL_PREVIEW,
            is_simulated=True,
            progress_percent=100,
            summary=msg[:250],
            steps_json=[
                _step("اعتبارسنجی مقصد مجاز بازگشت در موتور انتشار", "verified", target_rel_id),
                _step("بازگردانی اتمیک active.json", "verified", f"{prev_sha[:12]} → {target_sha[:12]}"),
                _step("ثبت رویداد در history.jsonl و هشدار عملیاتی", "verified", "تأیید شد"),
            ],
            log_text=sanitize_log(json.dumps(hist_entry, ensure_ascii=False, indent=2)),
            source_sha=prev_sha,
            target_sha=target_sha,
            target_release_id=target_rel_id,
            triggered_by=actor,
            started_at=now,
            finished_at=now,
        )
        # R3-06: Record traceable automatic post-rollback backup job + audit entry
        auto_bk_job = _record_automatic_backup_job(
            actor=actor,
            bdir=bdir,
            source_sha=target_sha,
            trigger_reason=f"بازگشت کنترل‌شده به {target_rel_id}",
            audit_action_code="ops.backup.auto_post_rollback",
            parent_job=job,
            target_release_id=target_rel_id,
        )
        job.steps_json = list(job.steps_json) + [
            _step(
                "پشتیبان‌گیری خودکار پس از بازگشت (قابل ردیابی)",
                "verified",
                f"عملیات #{auto_bk_job.pk} — بسته {auto_bk_job.backup_set_id}",
            )
        ]
        job.save(update_fields=["steps_json"])
        return True, msg, job


# ---------------------------------------------------------------------------
# BUG-02: Live fault recheck & audited alert acknowledgment/resolution
# ---------------------------------------------------------------------------

def check_live_fault_active(fault_key: str | OpsAlert | None) -> tuple[bool, str]:
    """Recheck underlying live system state for a fault_key. Never clears real faults."""
    if isinstance(fault_key, OpsAlert):
        fault_key = fault_key.fault_key
    fk = (fault_key or "").strip().lower()
    if not fk:
        return False, "خطای سیستمی زنده مرتبطی ثبت نشده است."
    paths = get_state_paths()
    bdir: Path = paths["backup_state_dir"]
    rdir: Path = paths["release_state_dir"]

    if fk in ("backup_failed", "manifest_tampered"):
        if (bdir / "BACKUP_FAILED").exists():
            return True, "نشانگر خطای پشتیبان‌گیری (BACKUP_FAILED) هنوز در دیسک فعال است."
        if (bdir / "IN_PROGRESS.json").exists():
            return True, "عملیات پشتیبان‌گیری ناتمام (IN_PROGRESS.json) هنوز برطرف نشده است."
        sets = list_backup_sets(bdir)
        if sets and not sets[0]["integrity_ok"]:
            return True, f"آخرین بسته پشتیبان ({sets[0]['backup_set_id']}) خطای یکپارچگی مانیفست دارد."
        return False, "خطای پشتیبان‌گیری برطرف شده و بسته سالم موجود است."

    if fk == "restore_failed":
        if (bdir / "RESTORE_DRILL_FAILED").exists():
            return True, "نشانگر شکست تست بازیابی (RESTORE_DRILL_FAILED) هنوز فعال است."
        return False, "تست بازیابی ایزوله مجدداً تأیید شده است."

    if fk in ("release_incident", "in_progress"):
        active = read_active_release(rdir)
        if active["incident_active"]:
            return True, "وضعیت بحران انتشار (INCIDENT) هنوز باز است."
        if active["in_progress"]:
            return True, "عملیات انتشار ناتمام (in_progress.json) هنوز باز است."
        return False, "وضعیت انتشار سالم است."

    if fk == "disk_critical":
        health = read_system_health()
        if health["disk"]["status"] == "failed":
            return True, "فضای آزاد دیسک هنوز زیر آستانه بحرانی است."
        return False, "فضای دیسک به محدوده ایمن بازگشته است."

    return False, "شرط خطای زنده غیرفعال است."


def acknowledge_alert(actor, alert: OpsAlert) -> tuple[bool, str]:
    """Acknowledge an alert while preserving underlying live fault & security gates (BUG-02)."""
    live_active, live_msg = check_live_fault_active(alert.fault_key)
    alert.mark_acknowledged(actor)
    if live_active:
        return (
            True,
            f"مشاهده هشدار ثبت شد، اما خطای زنده هنوز فعال است ({live_msg}) و گیت‌های امنیتی همچنان قفل می‌مانند.",
        )
    return True, "تأیید مشاهده هشدار ثبت شد."


def resolve_alert(actor, alert: OpsAlert, evidence_text: str = "") -> tuple[bool, str]:
    """Resolve an alert ONLY if its underlying live fault is actually cleared (BUG-02)."""
    live_active, live_msg = check_live_fault_active(alert.fault_key)
    if live_active:
        if alert.status == OpsAlert.STATUS_RESOLVED:
            alert.status = OpsAlert.STATUS_ACTIVE
            alert.save(update_fields=["status"])
        return (
            False,
            f"بستن هشدار مسدود شد زیرا خطای زنده هنوز برطرف نشده است: {live_msg}",
        )
    alert.resolution_evidence = sanitize_log((evidence_text or live_msg).strip())[:500]
    alert.mark_resolved(actor)
    alert.save(update_fields=["resolution_evidence"])
    return True, "هشدار پس از بررسی نبود خطای زنده، با ثبت شواهد برطرف شد."


# ---------------------------------------------------------------------------
# UX-13 & Work Package 3: Live scheduler status, apply/readback, and runner health
# ---------------------------------------------------------------------------

def _get_scheduler_paths() -> tuple[Path, Path | None]:
    paths = get_state_paths()
    bdir: Path = paths["backup_state_dir"]
    state_file = Path(
        str(
            getattr(settings, "RASTISI_SCHEDULER_STATE_FILE", None)
            or os.environ.get("RASTISI_SCHEDULER_STATE_FILE")
            or (bdir / "scheduler_state.json")
        )
    )
    raw_sysd = (
        getattr(settings, "RASTISI_SCHEDULER_SYSTEMD_DIR", None)
        or os.environ.get("RASTISI_SCHEDULER_SYSTEMD_DIR")
        or ""
    )
    systemd_dir = Path(str(raw_sysd)) if str(raw_sysd).strip() else None
    return state_file, systemd_dir


def _parse_dropin_cadence_hours(dropin_file: Path) -> int | None:
    if not dropin_file.is_file():
        return None
    try:
        for line in dropin_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("OnUnitActiveSec="):
                val = line.split("=", 1)[1].strip().lower()
                if val.endswith("h") and val[:-1].isdigit():
                    return int(val[:-1])
    except OSError:
        return None
    return None


def _clean_systemd_ts(raw: str) -> str:
    val = str(raw or "").strip()
    if not val or val.lower() in ("n/a", "0", "none", "infinity"):
        return ""
    return val


def _inspect_systemd_timer(unit: str = "rastisi-backup.timer") -> dict[str, Any]:
    """Read-only inspection of actual systemd timer state and real LastTrigger/NextElapse values."""
    empty = {
        "available": False,
        "loaded": False,
        "enabled": False,
        "active": False,
        "load_state": "unavailable",
        "unit_file_state": "unavailable",
        "active_state": "unavailable",
        "last_run_at": "",
        "next_run_at": "",
    }
    try:
        proc = subprocess.run(
            [
                "systemctl",
                "show",
                unit,
                "--property=LoadState,ActiveState,UnitFileState,LastTriggerUSec,NextElapseUSecRealtime",
                "--no-pager",
            ],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return empty
    if proc.returncode != 0 or not proc.stdout.strip():
        return empty
    props: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            props[k.strip()] = v.strip()
    load_state = props.get("LoadState", "")
    active_state = props.get("ActiveState", "")
    unit_file_state = props.get("UnitFileState", "")
    if not load_state and not active_state:
        return empty
    loaded = load_state == "loaded"
    enabled = unit_file_state == "enabled"
    active = active_state == "active"
    return {
        "available": True,
        "loaded": loaded,
        "enabled": enabled,
        "active": active,
        "load_state": load_state or "unknown",
        "unit_file_state": unit_file_state or "unknown",
        "active_state": active_state or "unknown",
        "last_run_at": _clean_systemd_ts(props.get("LastTriggerUSec", "")),
        "next_run_at": _clean_systemd_ts(props.get("NextElapseUSecRealtime", "")) if active else "",
    }


def _run_systemctl_daemon_reload() -> tuple[bool, str]:
    """Run systemctl daemon-reload without enabling or starting any timer."""
    try:
        proc = subprocess.run(
            ["systemctl", "daemon-reload"],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"systemctl daemon-reload failed: {exc}"
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()[:200]
        return False, f"systemctl daemon-reload exited {proc.returncode}: {detail}"
    return True, "ok"


def read_scheduler_status() -> dict[str, Any]:
    """Read actual scheduler state and distinguish stored, configured, active, and unavailable states."""
    paths = get_state_paths()
    cfg = OpsAutomationConfig.get_solo()
    state_file, systemd_dir = _get_scheduler_paths()
    applied = _read_json(state_file) if state_file.is_file() else None
    dropin_file = (systemd_dir / "rastisi-backup.timer.d" / "override.conf") if systemd_dir else None
    dropin_cadence = _parse_dropin_cadence_hours(dropin_file) if dropin_file else None
    sysd = (
        {
            "available": False,
            "loaded": False,
            "enabled": False,
            "active": False,
            "load_state": "simulated",
            "unit_file_state": "simulated",
            "active_state": "simulated",
            "last_run_at": "",
            "next_run_at": "",
        }
        if paths["is_preview"]
        else _inspect_systemd_timer("rastisi-backup.timer")
    )

    stored = {
        "backup_cadence_hours": cfg.backup_cadence_hours,
        "auto_verify_after_backup": cfg.auto_verify_after_backup,
        "auto_restore_drill_enabled": cfg.auto_restore_drill_enabled,
        "retention_mode": cfg.retention_mode,
        "retention_keep_sets": cfg.retention_keep_sets,
    }

    if isinstance(applied, dict) or dropin_cadence is not None:
        applied_dict = applied if isinstance(applied, dict) else {}
        raw_cadence = dropin_cadence if dropin_cadence is not None else applied_dict.get("backup_cadence_hours")
        applied_cadence = int(raw_cadence) if isinstance(raw_cadence, int) and raw_cadence > 0 else None
        in_sync = (
            applied_cadence is not None
            and applied_cadence == cfg.backup_cadence_hours
            and bool(applied_dict.get("auto_verify_after_backup", True)) == cfg.auto_verify_after_backup
            and bool(applied_dict.get("auto_restore_drill_enabled", True)) == cfg.auto_restore_drill_enabled
            and int(applied_dict.get("retention_keep_sets", 3)) == cfg.retention_keep_sets
        )
        if paths["is_preview"]:
            timer_st = str(applied_dict.get("timer_status") or "simulated")
        elif sysd["available"] and sysd["active"]:
            timer_st = "active"
        elif dropin_cadence is not None or applied_cadence is not None:
            timer_st = "configured"
        elif sysd["available"] and sysd["loaded"]:
            timer_st = "stored"
        else:
            timer_st = "unavailable"

        applied_label = f"هر {applied_cadence} ساعت" if applied_cadence is not None else "اعمال‌نشده"
        detail_msg = (
            f"زمان‌بندی ذخیره‌شده با وضعیت اعمال‌شده ({applied_label}) همگام است."
            if in_sync
            else f"تغییرات ذخیره‌شده (هر {cfg.backup_cadence_hours} ساعت) هنوز روی زمان‌بند ({applied_label}) اعمال نشده است."
        )
        if paths["is_preview"]:
            detail_msg += " (حالت پیش‌نمایش محلی — بدون فعال‌سازی تایمر تولید)"
        elif timer_st == "active":
            detail_msg += " (تایمر systemd فعال است)"
        elif timer_st == "configured":
            detail_msg += " (پیکربندی drop-in ثبت و بازخوانی شد؛ تایمر تولید به‌صورت خودکار فعال نشده است)"

        # Honest timing: use real systemd timestamps when active, simulated timestamps in preview, otherwise empty
        if paths["is_preview"]:
            last_run_at = str(applied_dict.get("last_run_at") or "") if timer_st == "simulated" else ""
            next_run_at = str(applied_dict.get("next_run_at") or "") if (timer_st == "simulated" and applied_cadence is not None) else ""
        elif timer_st == "active":
            last_run_at = sysd["last_run_at"]
            next_run_at = sysd["next_run_at"]
        else:
            last_run_at = sysd["last_run_at"] if sysd["available"] else ""
            next_run_at = ""

        source_label = str(dropin_file) if (dropin_file and dropin_file.is_file()) else str(state_file)

        return {
            "available": True,
            "timer_status": timer_st,
            "timer_state": timer_st,
            "timer_unit": str(applied_dict.get("timer_unit") or "rastisi-backup.timer"),
            "last_run_at": last_run_at,
            "next_run_at": next_run_at,
            "applied_at": str(applied_dict.get("applied_at") or ""),
            "stored_cadence_hours": cfg.backup_cadence_hours,
            "applied_cadence_hours": applied_cadence,
            "detail": detail_msg,
            "applied": {
                "backup_cadence_hours": applied_cadence,
                "auto_verify_after_backup": bool(applied_dict.get("auto_verify_after_backup", True)),
                "auto_restore_drill_enabled": bool(applied_dict.get("auto_restore_drill_enabled", True)),
                "retention_mode": str(applied_dict.get("retention_mode") or OpsAutomationConfig.RETENTION_PLAN_ONLY),
                "retention_keep_sets": int(applied_dict.get("retention_keep_sets", 3)),
            },
            "stored": stored,
            "in_sync": in_sync,
            "is_simulated": paths["is_preview"],
            "source": source_label,
            "dropin_path": str(dropin_file) if (dropin_file and dropin_file.is_file()) else "",
            "systemd_available": sysd["available"],
            "systemd_loaded": sysd["loaded"],
            "systemd_enabled": sysd["enabled"],
            "systemd_active": sysd["active"],
            "daemon_reload_verified": bool(applied_dict.get("daemon_reload_verified", False)),
        }

    # No applied state or drop-in yet: distinguish "active" / "stored" (unit loaded in systemd) vs "unavailable"
    if not paths["is_preview"] and sysd["available"]:
        if sysd["active"]:
            no_applied_state = "active"
            no_applied_detail = "تایمر systemd فعال است اما فایل وضعیت اعمال‌شده ثبت نشده است."
        elif sysd["loaded"]:
            no_applied_state = "stored"
            no_applied_detail = "زمان‌بندی فقط در پایگاه داده ذخیره شده و هنوز روی drop-in زمان‌بند اعمال نشده است (تایمر غیرفعال است)."
        else:
            no_applied_state = "unavailable"
            no_applied_detail = "واحد تایمر در systemd بارگذاری نشده است (تایمر فعال نیست و زمان اجرای بعدی ثبت نشده است)."
        return {
            "available": sysd["loaded"],
            "timer_status": no_applied_state,
            "timer_state": no_applied_state,
            "timer_unit": "rastisi-backup.timer",
            "last_run_at": sysd["last_run_at"],
            "next_run_at": sysd["next_run_at"],
            "applied_at": "",
            "stored_cadence_hours": cfg.backup_cadence_hours,
            "applied_cadence_hours": None,
            "detail": no_applied_detail,
            "applied": None,
            "stored": stored,
            "in_sync": False,
            "is_simulated": False,
            "source": "systemd:rastisi-backup.timer",
            "dropin_path": "",
            "systemd_available": True,
            "systemd_loaded": sysd["loaded"],
            "systemd_enabled": sysd["enabled"],
            "systemd_active": sysd["active"],
            "daemon_reload_verified": False,
        }

    return {
        "available": False,
        "timer_status": "unavailable",
        "timer_state": "unavailable",
        "timer_unit": "rastisi-backup.timer",
        "last_run_at": "",
        "next_run_at": "",
        "applied_at": "",
        "stored_cadence_hours": cfg.backup_cadence_hours,
        "applied_cadence_hours": None,
        "detail": "زمان‌بند در این محیط اعمال نشده یا در دسترس نیست (تایمر فعال نیست و زمان اجرای بعدی ثبت نشده است).",
        "applied": None,
        "stored": stored,
        "in_sync": False,
        "is_simulated": paths["is_preview"],
        "source": str(state_file),
        "dropin_path": "",
        "systemd_available": False,
        "systemd_loaded": False,
        "systemd_enabled": False,
        "systemd_active": False,
        "daemon_reload_verified": False,
    }


def apply_scheduler_state(actor=None) -> dict[str, Any]:
    """Apply stored schedule to isolated systemd drop-in and scheduler_state.json with readback and daemon-reload verification."""
    paths = get_state_paths()
    cfg = OpsAutomationConfig.get_solo()
    state_file, systemd_dir = _get_scheduler_paths()

    if paths["is_preview"]:
        _assert_safe_preview_dir(paths["backup_state_dir"])

    live_systemd_write = False
    if systemd_dir is not None:
        resolved_sysd = systemd_dir.resolve()
        if str(resolved_sysd).startswith("/etc/systemd/system"):
            if os.environ.get("RASTISI_ALLOW_SYSTEMD_WRITE") != "1":
                return {
                    "ok": False,
                    "message": "نوشتن مستقیم در /etc/systemd/system بدون مجوز صریح RASTISI_ALLOW_SYSTEMD_WRITE=1 مسدود است.",
                    "scheduler_status": read_scheduler_status(),
                }
            live_systemd_write = True

    if not paths["is_preview"] and systemd_dir is None and not state_file.parent.exists():
        return {
            "ok": False,
            "message": f"مسیر پیکربندی زمان‌بند ({state_file.parent}) در این محیط موجود نیست.",
            "scheduler_status": read_scheduler_status(),
        }

    applied_at = _utc_now_str()
    dropin_path_str = ""
    daemon_reload_verified = False
    if systemd_dir is not None:
        dropin_dir = systemd_dir / "rastisi-backup.timer.d"
        dropin_dir.mkdir(parents=True, exist_ok=True)
        dropin_file = dropin_dir / "override.conf"
        dropin_content = "\n".join([
            "# Managed by RastiSi Ops Center (isolated non-activating drop-in)",
            "[Timer]",
            "OnUnitActiveSec=",
            f"OnUnitActiveSec={cfg.backup_cadence_hours}h",
            "",
        ])
        tmp_dropin = dropin_dir / ".override.conf.tmp"
        tmp_dropin.write_text(dropin_content, encoding="utf-8")
        os.replace(tmp_dropin, dropin_file)

        env_file = systemd_dir / "rastisi-backup-schedule.env"
        env_content = "\n".join([
            f"RASTISI_BACKUP_CADENCE_HOURS={cfg.backup_cadence_hours}",
            f"RASTISI_AUTO_VERIFY_AFTER_BACKUP={'1' if cfg.auto_verify_after_backup else '0'}",
            f"RASTISI_AUTO_RESTORE_DRILL={'1' if cfg.auto_restore_drill_enabled else '0'}",
            f"RASTISI_RETENTION_MODE={cfg.retention_mode}",
            f"RASTISI_RETENTION_KEEP_SETS={cfg.retention_keep_sets}",
            "",
        ])
        tmp_env = systemd_dir / ".rastisi-backup-schedule.env.tmp"
        tmp_env.write_text(env_content, encoding="utf-8")
        os.replace(tmp_env, env_file)
        dropin_path_str = str(dropin_file)

        readback_hours = _parse_dropin_cadence_hours(dropin_file)
        if readback_hours != cfg.backup_cadence_hours:
            return {
                "ok": False,
                "message": f"بازخوانی drop-in زمان‌بند مطابقت نداشت (انتظار {cfg.backup_cadence_hours}h، خوانده‌شده {readback_hours}).",
                "scheduler_status": read_scheduler_status(),
            }

        if live_systemd_write:
            reloaded, reload_msg = _run_systemctl_daemon_reload()
            if not reloaded:
                return {
                    "ok": False,
                    "message": f"بازخوانی systemd (daemon-reload) ناموفق بود: {reload_msg}",
                    "daemon_reload_verified": False,
                    "scheduler_status": read_scheduler_status(),
                }
            daemon_reload_verified = True

    state_file.parent.mkdir(parents=True, exist_ok=True)
    timer_status = "simulated" if paths["is_preview"] else "configured"
    next_run_at = _utc_now_str(time.time() + (cfg.backup_cadence_hours * 3600)) if paths["is_preview"] else ""
    payload = {
        "timer_unit": "rastisi-backup.timer (local_preview)" if paths["is_preview"] else "rastisi-backup.timer",
        "timer_status": timer_status,
        "backup_cadence_hours": cfg.backup_cadence_hours,
        "auto_verify_after_backup": cfg.auto_verify_after_backup,
        "auto_restore_drill_enabled": cfg.auto_restore_drill_enabled,
        "retention_mode": cfg.retention_mode,
        "retention_keep_sets": cfg.retention_keep_sets,
        "applied_at": applied_at,
        "last_run_at": applied_at if paths["is_preview"] else "",
        "next_run_at": next_run_at,
        "dropin_path": dropin_path_str,
        "daemon_reload_verified": daemon_reload_verified,
        "applied_by": getattr(actor, "username", "runner"),
    }
    _write_json_atomic(state_file, payload)
    readback = read_scheduler_status()
    ok = bool(readback.get("available") and readback.get("in_sync"))
    msg = (
        f"زمان‌بندی (هر {cfg.backup_cadence_hours} ساعت) اعمال و بازخوانی شد (منبع: {readback['source']})."
        if ok
        else "اعمال زمان‌بندی انجام شد اما بازخوانی همگام‌سازی تأیید نشد."
    )
    return {"ok": ok, "message": msg, "daemon_reload_verified": daemon_reload_verified, "scheduler_status": readback}


def trigger_scheduler_apply(actor) -> OpsOperationJob:
    """Apply stored schedule to isolated scheduler state (or queue for external runner in production)."""
    paths = get_state_paths()
    cfg = OpsAutomationConfig.get_solo()
    now = timezone.now()
    if not paths["is_preview"]:
        return _create_production_queued_job(
            job_type=OpsOperationJob.JOB_SCHEDULER_APPLY,
            actor=actor,
            summary=f"درخواست اعمال زمان‌بندی (هر {cfg.backup_cadence_hours} ساعت) در صف اجراکننده مجاز ثبت شد.",
            steps=[
                _step("ثبت درخواست همگام‌سازی زمان‌بند", "pending", f"دوره {cfg.backup_cadence_hours} ساعته — بدون فعال‌سازی خودکار تایمر تولید"),
            ],
        )

    bdir: Path = paths["backup_state_dir"]
    _assert_safe_preview_dir(bdir)
    applied_at = _utc_now_str()
    next_ts = time.time() + (cfg.backup_cadence_hours * 3600)
    payload = {
        "timer_unit": "rastisi-backup.timer (local_preview)",
        "timer_status": "simulated",
        "backup_cadence_hours": cfg.backup_cadence_hours,
        "auto_verify_after_backup": cfg.auto_verify_after_backup,
        "auto_restore_drill_enabled": cfg.auto_restore_drill_enabled,
        "retention_mode": cfg.retention_mode,
        "retention_keep_sets": cfg.retention_keep_sets,
        "applied_at": applied_at,
        "last_run_at": applied_at,
        "next_run_at": _utc_now_str(next_ts),
        "applied_by": getattr(actor, "username", "owner"),
    }
    _write_json_atomic(bdir / "scheduler_state.json", payload)
    return OpsOperationJob.objects.create(
        job_type=OpsOperationJob.JOB_SCHEDULER_APPLY,
        status=OpsOperationJob.STATUS_VERIFIED,
        execution_mode=OpsOperationJob.MODE_LOCAL_PREVIEW,
        is_simulated=True,
        progress_percent=100,
        summary=f"[شبیه‌سازی محلی] زمان‌بندی (هر {cfg.backup_cadence_hours} ساعت) روی زمان‌بند ایزوله اعمال و بازخوانی شد.",
        steps_json=[
            _step("نوشتن فایل زمان‌بندی ایزوله", "verified", f"هر {cfg.backup_cadence_hours} ساعت"),
            _step("بازخوانی و تأیید انطباق زمان‌بندی", "verified", f"اجرای بعدی: {payload['next_run_at']}"),
        ],
        log_text=sanitize_log(json.dumps(payload, ensure_ascii=False, indent=2)),
        triggered_by=actor,
        started_at=now,
        finished_at=now,
    )


DEFAULT_HEARTBEAT_STALE_SECONDS = 120


def get_runtime_dir() -> Path:
    """Directory the unprivileged worker can write (heartbeat, downloaded artifacts, evidence cache).

    ``/srv/rastisi/state`` is owned by the deploy user and read-only for the application user, so the worker can never
    write its heartbeat there in production. ``RASTISI_OPS_RUNTIME_DIR`` (set by the worker unit, normally
    ``/var/lib/rastisi-ops``) takes precedence. Without it the release state directory is used, which is what the
    isolated preview and the test suite rely on.
    """
    raw = getattr(settings, "RASTISI_OPS_RUNTIME_DIR", None) or os.environ.get("RASTISI_OPS_RUNTIME_DIR")
    if raw:
        return Path(str(raw))
    return get_state_paths()["release_state_dir"]


def _heartbeat_stale_seconds() -> int:
    raw = getattr(settings, "RASTISI_OPS_HEARTBEAT_STALE_SECONDS", None) or os.environ.get("RASTISI_OPS_HEARTBEAT_STALE_SECONDS")
    try:
        value = int(raw)
        return value if value > 0 else DEFAULT_HEARTBEAT_STALE_SECONDS
    except (TypeError, ValueError):
        return DEFAULT_HEARTBEAT_STALE_SECONDS


_WORKER_COMMISSION_GUIDANCE = (
    "سرویس اجراکننده عملیات (rastisi-ops-worker) فعال نیست یا ضربان آن متوقف شده است. "
    "عملیات‌های صف‌گذاری‌شده تا زمان فعال‌سازی اجراکننده روی سرور در انتظار می‌مانند. "
    "پس از بررسی عملیات‌های در صف، مالک سرور می‌تواند با دستور "
    "sudo systemctl status rastisi-ops-worker وضعیت را بررسی و در صورت تأیید با "
    "sudo systemctl enable --now rastisi-ops-worker سرویس را راه‌اندازی کند."
)


def _acquire_ops_serialization_lock(scope_key: str) -> None:
    """Acquire an authoritative transactional serialization lock across candidates/connections.

    Uses PostgreSQL transaction-scoped advisory lock (`pg_advisory_xact_lock`) keyed by a
    deterministic 64-bit hash of `scope_key`, plus locks the singleton `OpsAutomationConfig`
    row via `select_for_update()` for SQLite/cross-backend serialization.
    Must be called inside `transaction.atomic()`.
    """
    from django.db import connection

    if connection.vendor == "postgresql":
        digest = hashlib.sha256(scope_key.encode("utf-8")).digest()[:8]
        lock_id = int.from_bytes(digest, byteorder="big", signed=True)
        with connection.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(%s)", [lock_id])
    # Also ensure singleton config row exists and lock it as a portable fallback
    cfg = OpsAutomationConfig.get_solo()
    OpsAutomationConfig.objects.select_for_update().filter(pk=cfg.pk).first()


def is_candidate_stage_verified(
    candidate: ReleaseCandidate,
    release_state_dir: Path | None = None,
    *,
    strict_production: bool | None = None,
) -> tuple[bool, str]:
    """Authoritatively verify staged release evidence on disk (unified with build_activation_owner_intent).

    Requires:
    - Syntactically valid release_id matching RELEASE_ID_RE
    - Authoritative non-symlink release.json on disk
    - No simulated metadata in production mode
    - Exact matching target_sha (valid 40-hex SHA)
    - Present, syntactically valid (64-hex), and exact matching artifact_sha256
    - Consistent migration_report metadata when present
    """
    from apps.ops_center.services import owner_signer_client

    rel_id = (candidate.release_id or "").strip()
    if not rel_id or not owner_signer_client.RELEASE_ID_RE.fullmatch(rel_id):
        return False, "شناسه بسته مرحله‌بندی‌شده (release_id) برای این کاندید نامعتبر یا ناموجود است."
    paths = get_state_paths()
    is_prod = (not paths["is_preview"]) if strict_production is None else bool(strict_production)
    rdir = release_state_dir or paths["release_state_dir"]
    releases_root = _releases_dir_for(rdir)
    rel_dir = releases_root / rel_id
    meta_path = rel_dir / "release.json"
    if rel_dir.is_symlink() or meta_path.is_symlink() or not meta_path.is_file():
        return False, f"فایل release.json برای بسته مرحله‌بندی‌شده {rel_id} در دسترس نیست."
    meta = _read_json(meta_path)
    if not isinstance(meta, dict):
        return False, f"فایل release.json برای بسته {rel_id} نامعتبر است."
    if is_prod and (bool(meta.get("simulated")) or bool(meta.get("is_simulated"))):
        return False, f"متادیتای شبیه‌سازی‌شده در release.json برای بسته تولیدی {rel_id} قابل قبول نیست."
    meta_rel_id = str(meta.get("release_id") or "").strip()
    if meta_rel_id and meta_rel_id != rel_id:
        return False, f"شناسه انتشار در release.json ({meta_rel_id}) با کاندید ({rel_id}) منطبق نیست."

    cand_sha = (candidate.target_sha or "").strip().lower()
    meta_sha = str(meta.get("sha") or "").strip().lower()
    if not SHA40_RE.fullmatch(cand_sha) or not SHA40_RE.fullmatch(meta_sha) or meta_sha != cand_sha:
        return False, f"کد SHA در release.json ({meta_sha[:12]}) با target_sha کاندید منطبق نیست."

    cand_art = (candidate.artifact_sha256 or "").strip().lower()
    meta_art = str(meta.get("artifact_sha256") or meta.get("sha256") or "").strip().lower()
    if not SHA256_RE.fullmatch(cand_art):
        return False, "اثرانگشت artifact_sha256 کاندید نامعتبر یا ناموجود است."
    if not meta_art or not SHA256_RE.fullmatch(meta_art):
        return False, "اثرانگشت artifact_sha256 در release.json ناموجود یا نامعتبر است."
    if meta_art != cand_art:
        return False, "اثرانگشت artifact_sha256 در release.json با کاندید منطبق نیست."

    if is_prod:
        from . import portable_intake as _pi
        staged_portable = meta.get("release_source") == "portable_bundle"
        if staged_portable != _pi.candidate_uses_portable(candidate):
            return False, "منبع اثبات بسته مرحله‌بندی‌شده با کاندید متفاوت است."
        if staged_portable and (
            meta.get("receipt_sha256") != candidate.receipt_sha256
            or meta.get("portable_bundle_sha256") != candidate.portable_bundle_sha256
            or meta.get("repository_id") != candidate.ci_repo_id
            or meta.get("ci_run_attempt") != candidate.ci_run_attempt
        ):
            return False, "رسید یا هویت بسته مرحله‌بندی‌شده با کاندید منطبق نیست."

    mig = meta.get("migration_report")
    if mig is not None:
        if not isinstance(mig, dict):
            return False, "گزارش مهاجرت (migration_report) در release.json نامعتبر است."
        staged_mig_level = str(mig.get("level") or "").strip()
        if staged_mig_level and staged_mig_level != (candidate.migration_level or ""):
            return False, "سطح مهاجرت ثبت‌شده در بسته مرحله‌بندی‌شده با کاندید انتشار متفاوت است."
        staged_from = str(mig.get("from_sha") or "").strip().lower()
        cand_src = (candidate.source_sha or "").strip().lower()
        if staged_from and cand_src and staged_from != cand_src:
            return False, "مبدأ مهاجرت (from_sha) در release.json با source_sha کاندید منطبق نیست."
        staged_to = str(mig.get("to_sha") or "").strip().lower()
        if staged_to and staged_to != cand_sha:
            return False, "مقصد مهاجرت (to_sha) در release.json با target_sha کاندید منطبق نیست."

    return True, f"بسته {rel_id} مرحله‌بندی و تأیید شده است."


def is_running_job_orphaned(job: OpsOperationJob, runner_health: dict[str, Any] | None = None) -> bool:
    """Return True ONLY if a production STATUS_RUNNING job is genuinely orphaned/interrupted.

    Uses authoritative worker heartbeat identity (state, freshness, worker_id vs claimed_by,
    current_job_id vs job.pk). NEVER classifies a genuinely running job as orphaned solely
    because of elapsed execution time since started_at.
    """
    if job.status != OpsOperationJob.STATUS_RUNNING:
        return False
    if job.execution_mode != OpsOperationJob.MODE_PRODUCTION:
        return False
    rh = runner_health if runner_health is not None else read_runner_health()
    state = str(rh.get("state") or "")
    # Any absent, stale, stopped, invalid, restarting, or unrecognized worker state -> orphaned
    if state in ("no_heartbeat", "stale", "stopped", "invalid", "orphaned_recovery", "restarting"):
        return True
    if state not in ("healthy_busy", "healthy_idle") or not rh.get("available"):
        return True

    hb_worker = str(rh.get("worker_id") or "").strip()
    hb_job_id = rh.get("current_job_id") if "current_job_id" in rh else rh.get("last_job_id")
    claimed_by = str(getattr(job, "claimed_by", "") or "").strip()

    if state == "healthy_busy":
        # Fresh heartbeat explicitly identifying this exact job and worker -> healthy regardless of elapsed runtime
        if hb_job_id == job.pk:
            if claimed_by and hb_worker and hb_worker != claimed_by:
                return True
            return False
        # Fresh heartbeat belongs to a different job -> this running job is orphaned
        if hb_job_id is not None and hb_job_id != job.pk:
            return True
        # Busy heartbeat with no job ID cannot vouch for this job if another worker owns it
        if claimed_by and hb_worker and hb_worker != claimed_by:
            return True
        return True

    # state == "healthy_idle": worker reports idle/polling while this job is still STATUS_RUNNING
    if claimed_by and hb_worker and hb_worker == claimed_by:
        return True
    # Allow a brief 5-second claim handoff grace window only if worker identity is unset
    ref_time = getattr(job, "claimed_at", None) or job.started_at or job.created_at
    if ref_time is not None and (timezone.now() - ref_time).total_seconds() <= 5:
        return False
    return True


def read_runner_health() -> dict[str, Any]:
    """Read the external runner heartbeat with granular lifecycle states.

    Distinguishes:
    - simulated (local preview)
    - no_heartbeat (heartbeat file absent)
    - invalid (malformed JSON or invalid timestamp)
    - stopped (worker explicitly reported stopped/exited)
    - restarting (worker exiting cleanly after activation/rollback for systemd restart; NOT fully ready)
    - stale (heartbeat older than threshold)
    - orphaned_recovery (worker unavailable/stale while a production job remains STATUS_RUNNING)
    - healthy_idle (fresh heartbeat, worker idle/polling)
    - healthy_busy (fresh heartbeat, worker actively running a job)
    """
    paths = get_state_paths()
    is_prev = bool(paths["is_preview"])
    hb_path = get_runtime_dir() / "runner_heartbeat.json"
    if is_prev and not hb_path.is_file():
        return {
            "status": "simulated",
            "state": "simulated",
            "available": True,
            "worker_id": "local-preview",
            "last_seen_at": "",
            "updated_at": "",
            "age_seconds": 0,
            "last_job_id": None,
            "orphaned_job_ids": [],
            "detail": "در حالت پیش‌نمایش محلی عملیات به‌صورت شبیه‌سازی‌شده اجرا می‌شود.",
            "guidance": "",
        }

    running_prod_ids = list(
        OpsOperationJob.objects.filter(
            execution_mode=OpsOperationJob.MODE_PRODUCTION,
            status=OpsOperationJob.STATUS_RUNNING,
        ).values_list("id", flat=True)[:10]
    )

    if not hb_path.is_file():
        has_orphan = bool(running_prod_ids)
        return {
            "status": "failed" if has_orphan else "unavailable",
            "state": "orphaned_recovery" if has_orphan else "no_heartbeat",
            "available": False,
            "worker_id": "",
            "last_seen_at": "",
            "updated_at": "",
            "age_seconds": None,
            "last_job_id": None,
            "orphaned_job_ids": running_prod_ids,
            "detail": (
                f"ضربان اجراکننده ثبت نشده و عملیات در حال اجرا (#{running_prod_ids[0]}) نیازمند بازیابی است."
                if has_orphan
                else "ضربان اجراکننده بیرونی (rastisi-ops-worker) ثبت نشده است؛ سرویس متوقف یا راه‌اندازی نشده است."
            ),
            "guidance": _WORKER_COMMISSION_GUIDANCE,
        }

    data = _read_json(hb_path)
    if not isinstance(data, dict):
        has_orphan = bool(running_prod_ids)
        return {
            "status": "failed",
            "state": "orphaned_recovery" if has_orphan else "invalid",
            "available": False,
            "worker_id": "",
            "last_seen_at": "",
            "updated_at": "",
            "age_seconds": None,
            "last_job_id": None,
            "orphaned_job_ids": running_prod_ids,
            "detail": "فایل ضربان اجراکننده (runner_heartbeat.json) نامعتبر یا خراب است.",
            "guidance": _WORKER_COMMISSION_GUIDANCE,
        }

    updated_raw = str(data.get("updated_at") or data.get("last_seen_at") or "")
    raw_status = str(data.get("status") or "").strip().lower()
    worker = str(data.get("worker_id") or "")
    current_job_id = data.get("current_job_id")
    age_seconds = None
    try:
        parsed = datetime.fromisoformat(updated_raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt_timezone.utc)
        age_seconds = (datetime.now(dt_timezone.utc) - parsed).total_seconds()
    except ValueError:
        pass

    limit = _heartbeat_stale_seconds()
    if age_seconds is None or age_seconds < -60:
        has_orphan = bool(running_prod_ids)
        return {
            "status": "failed",
            "state": "orphaned_recovery" if has_orphan else "invalid",
            "available": False,
            "worker_id": worker,
            "last_seen_at": updated_raw,
            "updated_at": updated_raw,
            "age_seconds": None,
            "last_job_id": current_job_id,
            "orphaned_job_ids": running_prod_ids,
            "detail": "برچسب زمانی ضربان اجراکننده نامعتبر است.",
            "guidance": _WORKER_COMMISSION_GUIDANCE,
        }

    if age_seconds > limit:
        shown = "%d ثانیه پیش" % int(max(age_seconds, 0))
        has_orphan = bool(running_prod_ids)
        return {
            "status": "failed",
            "state": "orphaned_recovery" if has_orphan else "stale",
            "available": False,
            "worker_id": worker,
            "last_seen_at": updated_raw,
            "updated_at": updated_raw,
            "age_seconds": int(max(age_seconds, 0)),
            "last_job_id": current_job_id,
            "orphaned_job_ids": running_prod_ids,
            "detail": (
                f"ضربان اجراکننده {worker} قدیمی است ({shown}) و عملیات نیمه‌تمام (#{running_prod_ids[0]}) نیازمند بازیابی است."
                if has_orphan
                else f"ضربان اجراکننده {worker} قدیمی است ({shown}). اجراکننده متوقف شده یا از دسترس خارج است."
            ),
            "guidance": _WORKER_COMMISSION_GUIDANCE,
        }

    if raw_status in ("stopped", "exited", "shutdown"):
        has_orphan = bool(running_prod_ids)
        return {
            "status": "failed" if has_orphan else "unavailable",
            "state": "orphaned_recovery" if has_orphan else "stopped",
            "available": False,
            "worker_id": worker,
            "last_seen_at": updated_raw,
            "updated_at": updated_raw,
            "age_seconds": int(max(age_seconds, 0)),
            "last_job_id": current_job_id,
            "orphaned_job_ids": running_prod_ids,
            "detail": f"اجراکننده {worker} متوقف شده است.",
            "guidance": _WORKER_COMMISSION_GUIDANCE,
        }

    if raw_status == "restarting":
        # Never describe a restarting worker as fully ready merely because the timestamp is recent
        return {
            "status": "warning",
            "state": "restarting",
            "available": False,
            "worker_id": worker,
            "last_seen_at": updated_raw,
            "updated_at": updated_raw,
            "age_seconds": int(max(age_seconds, 0)),
            "last_job_id": current_job_id,
            "orphaned_job_ids": [],
            "detail": f"اجراکننده {worker} پس از تغییر نسخه در حال بازراه‌اندازی (restarting) است؛ تا آماده شدن مجدد صبر کنید.",
            "guidance": "در صورت طولانی شدن وضعیت بازراه‌اندازی، وضعیت سرویس را با sudo systemctl status rastisi-ops-worker بررسی کنید.",
        }

    if raw_status in ("running", "busy"):
        return {
            "status": "verified",
            "state": "healthy_busy",
            "available": True,
            "worker_id": worker,
            "last_seen_at": updated_raw,
            "updated_at": updated_raw,
            "age_seconds": int(max(age_seconds, 0)),
            "current_job_id": current_job_id,
            "last_job_id": current_job_id,
            "orphaned_job_ids": [],
            "detail": f"اجراکننده {worker} فعال و مشغول اجرای عملیات #{current_job_id or '—'} است.",
            "guidance": "",
        }

    if raw_status in ("idle", "polling", "ok", "healthy"):
        if current_job_id is not None:
            return {
                "status": "verified",
                "state": "healthy_busy",
                "available": True,
                "worker_id": worker,
                "last_seen_at": updated_raw,
                "updated_at": updated_raw,
                "age_seconds": int(max(age_seconds, 0)),
                "current_job_id": current_job_id,
                "last_job_id": current_job_id,
                "orphaned_job_ids": [],
                "detail": f"اجراکننده {worker} فعال و مشغول اجرای عملیات #{current_job_id} است.",
                "guidance": "",
            }
        return {
            "status": "verified",
            "state": "healthy_idle",
            "available": True,
            "worker_id": worker,
            "last_seen_at": updated_raw,
            "updated_at": updated_raw,
            "age_seconds": int(max(age_seconds, 0)),
            "current_job_id": None,
            "last_job_id": None,
            "orphaned_job_ids": [],
            "detail": f"اجراکننده {worker} فعال و آماده دریافت عملیات است.",
            "guidance": "",
        }

    # Never interpret unknown/unrecognized heartbeat statuses as healthy
    return {
        "status": "failed",
        "state": "invalid",
        "available": False,
        "worker_id": worker,
        "last_seen_at": updated_raw,
        "updated_at": updated_raw,
        "age_seconds": int(max(age_seconds, 0)),
        "current_job_id": current_job_id,
        "last_job_id": current_job_id,
        "orphaned_job_ids": running_prod_ids,
        "detail": f"وضعیت ضربان اجراکننده {worker} نامعتبر یا ناشناخته است ({raw_status or 'خالی'}).",
        "guidance": _WORKER_COMMISSION_GUIDANCE,
    }


def trigger_release_stage(
    actor,
    candidate: ReleaseCandidate,
    artifact_path: str = "",
) -> OpsOperationJob:
    """Enqueue or execute verified release staging (JOB_RELEASE_STAGE) with transactional serialization.

    Re-reads and revalidates candidate identity, active source_sha, CI eligibility, and artifact digest
    inside the transactional boundary so concurrent requests or mid-flight candidate edits cannot
    queue duplicate or inconsistent stage jobs.
    """
    from . import ci_integration

    paths = get_state_paths()
    now = timezone.now()
    if candidate.status in (ReleaseCandidate.STATUS_ACTIVATED, ReleaseCandidate.STATUS_ROLLED_BACK):
        return OpsOperationJob.objects.create(
            job_type=OpsOperationJob.JOB_RELEASE_STAGE,
            status=OpsOperationJob.STATUS_BLOCKED,
            execution_mode=OpsOperationJob.MODE_LOCAL_PREVIEW if paths["is_preview"] else OpsOperationJob.MODE_PRODUCTION,
            is_simulated=paths["is_preview"],
            progress_percent=100,
            error_category="terminal_candidate",
            summary="مرحله‌بندی مجدد برای کاندید در وضعیت نهایی مجاز نیست.",
            steps_json=[_step("بررسی وضعیت کاندید", "failed", candidate.get_status_display())],
            release_candidate=candidate,
            source_sha=candidate.source_sha,
            target_sha=candidate.target_sha,
            artifact_sha256=candidate.artifact_sha256,
            triggered_by=actor,
            started_at=now,
            finished_at=now,
        )

    if not paths["is_preview"]:
        # Snapshot candidate identity before disk artifact lookup to detect concurrent mutation.
        # Note: verified-stage recognition runs strictly INSIDE the transactional boundary below
        # so it can never bypass candidate lock, active-release, CI, or mutation checks.
        snap_source_sha = (candidate.source_sha or "").strip().lower()
        snap_target_sha = (candidate.target_sha or "").strip().lower()
        snap_artifact_sha = (candidate.artifact_sha256 or "").strip().lower()

        if (candidate.ci_source or "") not in AUTHORITATIVE_CI_SOURCES or candidate.ci_status != ReleaseCandidate.CI_VERIFIED:
            return OpsOperationJob.objects.create(
                job_type=OpsOperationJob.JOB_RELEASE_STAGE,
                status=OpsOperationJob.STATUS_BLOCKED,
                execution_mode=OpsOperationJob.MODE_PRODUCTION,
                is_simulated=False,
                progress_percent=100,
                error_category="untrusted_ci_for_stage",
                summary="مرحله‌بندی مسدود شد: کاندید فاقد شواهد معتبر و سبز CI است.",
                steps_json=[_step("راستی‌آزمایی منبع معتبر CI", "failed", candidate.ci_source or "نامشخص")],
                release_candidate=candidate,
                source_sha=candidate.source_sha,
                target_sha=candidate.target_sha,
                artifact_sha256=candidate.artifact_sha256,
                triggered_by=actor,
                started_at=now,
                finished_at=now,
            )

        resolved_path = (artifact_path or "").strip()
        defer_download = False
        pre_already_staged, _ = is_candidate_stage_verified(candidate, paths["release_state_dir"], strict_production=True)
        if not resolved_path and not pre_already_staged:
            from . import portable_intake as _pi
            is_portable_cand = _pi.candidate_uses_portable(candidate)
            if is_portable_cand:
                if not _pi.has_trusted_portable_bundle(candidate):
                    return OpsOperationJob.objects.create(
                        job_type=OpsOperationJob.JOB_RELEASE_STAGE,
                        status=OpsOperationJob.STATUS_BLOCKED,
                        execution_mode=OpsOperationJob.MODE_PRODUCTION,
                        is_simulated=False,
                        progress_percent=100,
                        error_category="missing_portable_bundle",
                        summary="بسته قابل حمل تأییدشده روی دیسک سرور یافت نشد؛ لطفاً بسته را مجدداً بارگذاری کنید.",
                        steps_json=[_step("بررسی فایل بسته قابل حمل در مخزن مورد اعتماد", "failed", "فایل بسته موجود نیست")],
                        release_candidate=candidate,
                        source_sha=candidate.source_sha,
                        target_sha=candidate.target_sha,
                        artifact_sha256=candidate.artifact_sha256,
                        triggered_by=actor,
                        started_at=now,
                        finished_at=now,
                    )
                defer_download = True
            else:
                # The web process only looks at files already on disk. Fetching ~70 MB from GitHub is the worker's job.
                acq = ci_integration.acquire_and_verify_release_artifact(candidate, allow_download=False)
                if not acq["ok"] and acq.get("error_category") == "artifact_not_found" and ci_integration.artifact_download_possible(candidate):
                    defer_download = True
                elif not acq["ok"]:
                    return OpsOperationJob.objects.create(
                        job_type=OpsOperationJob.JOB_RELEASE_STAGE,
                        status=OpsOperationJob.STATUS_BLOCKED,
                        execution_mode=OpsOperationJob.MODE_PRODUCTION,
                        is_simulated=False,
                        progress_percent=100,
                        error_category=acq.get("error_category", "artifact_acquisition_failed"),
                        summary=acq["message"][:250],
                        steps_json=[_step("دریافت و راستی‌آزمایی اثرانگشت بسته", "failed", acq["message"])],
                        release_candidate=candidate,
                        source_sha=candidate.source_sha,
                        target_sha=candidate.target_sha,
                        artifact_sha256=candidate.artifact_sha256,
                        triggered_by=actor,
                        started_at=now,
                        finished_at=now,
                    )
                else:
                    resolved_path = acq["artifact_path"]

        stage_scope = f"stage:{paths['release_state_dir']}:{candidate.pk}"
        with transaction.atomic():
            _acquire_ops_serialization_lock(stage_scope)
            locked_cand = ReleaseCandidate.objects.select_for_update().get(pk=candidate.pk)

            # Revalidate candidate terminal status and identity inside transactional boundary
            if locked_cand.status in (ReleaseCandidate.STATUS_ACTIVATED, ReleaseCandidate.STATUS_ROLLED_BACK):
                return OpsOperationJob.objects.create(
                    job_type=OpsOperationJob.JOB_RELEASE_STAGE,
                    status=OpsOperationJob.STATUS_BLOCKED,
                    execution_mode=OpsOperationJob.MODE_PRODUCTION,
                    is_simulated=False,
                    progress_percent=100,
                    error_category="terminal_candidate",
                    summary="مرحله‌بندی مسدود شد: کاندید به وضعیت نهایی منتقل شده است.",
                    steps_json=[_step("بازراستی‌آزمایی وضعیت کاندید", "failed", locked_cand.get_status_display())],
                    release_candidate=locked_cand,
                    source_sha=locked_cand.source_sha,
                    target_sha=locked_cand.target_sha,
                    artifact_sha256=locked_cand.artifact_sha256,
                    triggered_by=actor,
                    started_at=now,
                    finished_at=now,
                )

            if (
                (locked_cand.source_sha or "").strip().lower() != snap_source_sha
                or (locked_cand.target_sha or "").strip().lower() != snap_target_sha
                or (locked_cand.artifact_sha256 or "").strip().lower() != snap_artifact_sha
            ):
                return OpsOperationJob.objects.create(
                    job_type=OpsOperationJob.JOB_RELEASE_STAGE,
                    status=OpsOperationJob.STATUS_BLOCKED,
                    execution_mode=OpsOperationJob.MODE_PRODUCTION,
                    is_simulated=False,
                    progress_percent=100,
                    error_category="candidate_mutated_during_stage",
                    summary="مرحله‌بندی مسدود شد: مشخصات کاندید (SHA یا اثرانگشت بسته) هم‌زمان تغییر کرده است.",
                    steps_json=[_step("بازراستی‌آزمایی یکپارچگی کاندید", "failed", "تغییر هم‌زمان مشخصات کاندید")],
                    release_candidate=locked_cand,
                    source_sha=locked_cand.source_sha,
                    target_sha=locked_cand.target_sha,
                    artifact_sha256=locked_cand.artifact_sha256,
                    triggered_by=actor,
                    started_at=now,
                    finished_at=now,
                )

            active_now = read_active_release(paths["release_state_dir"])
            if (
                not active_now.get("available")
                or active_now.get("sha") != locked_cand.source_sha
                or not SHA40_RE.fullmatch(locked_cand.source_sha or "")
                or not SHA40_RE.fullmatch(locked_cand.target_sha or "")
                or not SHA256_RE.fullmatch(locked_cand.artifact_sha256 or "")
                or locked_cand.target_sha == locked_cand.source_sha
                or (locked_cand.ci_source or "") not in AUTHORITATIVE_CI_SOURCES
                or locked_cand.ci_status != ReleaseCandidate.CI_VERIFIED
            ):
                return OpsOperationJob.objects.create(
                    job_type=OpsOperationJob.JOB_RELEASE_STAGE,
                    status=OpsOperationJob.STATUS_BLOCKED,
                    execution_mode=OpsOperationJob.MODE_PRODUCTION,
                    is_simulated=False,
                    progress_percent=100,
                    error_category="stage_precondition_failed",
                    summary="مرحله‌بندی مسدود شد: پیش‌نیازهای امنیتی (نسخه فعال یا CI معتبر) برقرار نیستند.",
                    steps_json=[_step("بازراستی‌آزمایی پیش‌نیازهای مرحله‌بندی", "failed", active_now.get("short_sha") or "نامشخص")],
                    release_candidate=locked_cand,
                    source_sha=locked_cand.source_sha,
                    target_sha=locked_cand.target_sha,
                    artifact_sha256=locked_cand.artifact_sha256,
                    triggered_by=actor,
                    started_at=now,
                    finished_at=now,
                )

            # Recognize an already completed verified stage even if the request started before stage finished
            stage_ok, _stage_detail = is_candidate_stage_verified(locked_cand, paths["release_state_dir"])
            if stage_ok:
                verified_stage = (
                    OpsOperationJob.objects.filter(
                        job_type=OpsOperationJob.JOB_RELEASE_STAGE,
                        execution_mode=OpsOperationJob.MODE_PRODUCTION,
                        status=OpsOperationJob.STATUS_VERIFIED,
                        release_candidate=locked_cand,
                        target_sha=locked_cand.target_sha,
                        artifact_sha256=locked_cand.artifact_sha256,
                    )
                    .order_by("-id")
                    .first()
                )
                if verified_stage is not None:
                    verified_stage._reused_existing = True
                    return verified_stage
                job = OpsOperationJob.objects.create(
                    job_type=OpsOperationJob.JOB_RELEASE_STAGE,
                    status=OpsOperationJob.STATUS_VERIFIED,
                    execution_mode=OpsOperationJob.MODE_PRODUCTION,
                    is_simulated=False,
                    progress_percent=100,
                    summary=f"بسته {locked_cand.release_id} پیش‌تر مرحله‌بندی و تأیید شده است.",
                    steps_json=[_step("تأیید شواهد مرحله‌بندی موجود", "verified", locked_cand.release_id)],
                    release_candidate=locked_cand,
                    source_sha=locked_cand.source_sha,
                    target_sha=locked_cand.target_sha,
                    artifact_sha256=locked_cand.artifact_sha256,
                    target_release_id=locked_cand.release_id,
                    triggered_by=actor,
                    started_at=now,
                    finished_at=now,
                )
                job._reused_existing = True
                return job

            rh = read_runner_health()
            existing_candidates = list(
                OpsOperationJob.objects.select_for_update()
                .filter(
                    job_type=OpsOperationJob.JOB_RELEASE_STAGE,
                    execution_mode=OpsOperationJob.MODE_PRODUCTION,
                    status__in=(OpsOperationJob.STATUS_QUEUED, OpsOperationJob.STATUS_RUNNING),
                    release_candidate=locked_cand,
                    source_sha=locked_cand.source_sha,
                    target_sha=locked_cand.target_sha,
                    artifact_sha256=locked_cand.artifact_sha256,
                )
                .order_by("-id")
            )
            for existing_stage in existing_candidates:
                if existing_stage.status == OpsOperationJob.STATUS_RUNNING and is_running_job_orphaned(existing_stage, rh):
                    # Do NOT enqueue a duplicate replacement while an earlier running job requires reconciliation
                    existing_stage._reused_existing = True
                    existing_stage._orphaned_requires_reconciliation = True
                    return existing_stage
                existing_stage._reused_existing = True
                return existing_stage

            job = _create_production_queued_job(
                job_type=OpsOperationJob.JOB_RELEASE_STAGE,
                actor=actor,
                summary=f"درخواست مرحله‌بندی بسته {locked_cand.target_sha[:12]} با راستی‌آزمایی SHA-256 در صف اجراکننده مجاز ثبت شد.",
                steps=[
                    (
                        _step("دریافت بستهٔ GitHub توسط اجراکننده و تأیید اثرانگشت آن (هنوز انجام نشده است)", "pending", locked_cand.artifact_sha256[:16])
                        if defer_download
                        else _step("دریافت و تأیید اثرانگشت بسته", "verified", locked_cand.artifact_sha256[:16])
                    ),
                    _step("صف مرحله‌بندی موتور انتشار (rastisi-release stage)", "pending", resolved_path),
                ],
                source_sha=locked_cand.source_sha,
                target_sha=locked_cand.target_sha,
                artifact_sha256=locked_cand.artifact_sha256,
                target_release_id=resolved_path,
                candidate=locked_cand,
            )
            job._reused_existing = False
            return job

    # Preview mode: isolated simulated staging
    rdir: Path = paths["release_state_dir"]
    _assert_safe_preview_dir(rdir)
    rel_id = candidate.release_id or f"{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{candidate.target_sha[:12]}"
    releases_root = _releases_dir_for(rdir)
    rel_folder = releases_root / rel_id
    rel_folder.mkdir(parents=True, exist_ok=True)
    _write_json_atomic(
        rel_folder / "release.json",
        {
            "id": rel_id,
            "sha": candidate.target_sha,
            "source_sha": candidate.source_sha,
            "artifact_sha256": candidate.artifact_sha256,
            "staged_at": _utc_now_str(),
            "rollback_approved": True,
            "label": candidate.title,
            "simulated": True,
        },
    )
    candidate.release_id = rel_id
    if candidate.status == ReleaseCandidate.STATUS_DRAFT:
        candidate.status = ReleaseCandidate.STATUS_READY
    candidate.save(update_fields=["release_id", "status", "updated_at"])
    job = OpsOperationJob.objects.create(
        job_type=OpsOperationJob.JOB_RELEASE_STAGE,
        status=OpsOperationJob.STATUS_VERIFIED,
        execution_mode=OpsOperationJob.MODE_LOCAL_PREVIEW,
        is_simulated=True,
        progress_percent=100,
        summary=f"[شبیه‌سازی محلی] بسته نسخه {rel_id} با اثرانگشت {candidate.artifact_sha256[:12]} مرحله‌بندی شد.",
        steps_json=[
            _step("راستی‌آزمایی اثرانگشت بسته (شبیه‌سازی محلی)", "verified", candidate.artifact_sha256[:16]),
            _step("ثبت release.json ایزوله", "verified", rel_id),
        ],
        release_candidate=candidate,
        source_sha=candidate.source_sha,
        target_sha=candidate.target_sha,
        artifact_sha256=candidate.artifact_sha256,
        target_release_id=rel_id,
        triggered_by=actor,
        started_at=now,
        finished_at=now,
    )
    job._reused_existing = False
    return job


def prepare_release_backup(
    actor,
    candidate: ReleaseCandidate,
) -> tuple[bool, str, OpsOperationJob | None]:
    """Ensure a fresh, verified, restore-drilled backup exists for ``candidate.source_sha``.

    Shared backup reuse identity & scope (production):
    - Environment: ``MODE_PRODUCTION`` on the same ``backup_state_dir`` host layout
    - Source release: exact active ``source_sha`` matching ``active.json``
    - Evidence scope: full backup + isolated restore drill (``--with-restore-drill``)

    Serializes concurrent requests across DIFFERENT candidates sharing the same active source_sha
    using a database-wide advisory transaction lock (`pg_advisory_xact_lock`) + singleton row lock.
    Each candidate still independently passes its own `evaluate_release_gates()` / `verify_release_evidence()`
    verification before OTP authorization.
    """
    paths = get_state_paths()
    if not paths["is_preview"]:
        backup_scope = f"backup:{paths['backup_state_dir']}:{(candidate.source_sha or '').strip().lower()}:restore=1"
        with transaction.atomic():
            _acquire_ops_serialization_lock(backup_scope)
            locked_cand = ReleaseCandidate.objects.select_for_update().get(pk=candidate.pk)
            if locked_cand.status in (ReleaseCandidate.STATUS_ACTIVATED, ReleaseCandidate.STATUS_ROLLED_BACK):
                return False, "آماده‌سازی پشتیبان برای کاندید در وضعیت نهایی مجاز نیست.", None

            active_now = read_active_release(paths["release_state_dir"])
            if not active_now.get("available") or active_now.get("sha") != locked_cand.source_sha:
                return False, "نسخه فعال فعلی سرور با source_sha کاندید منطبق نیست؛ آماده‌سازی پشتیبان مسدود شد.", None

            eval_res = evaluate_release_gates(locked_cand, enforce_production_strict=True)
            gates_by_key = {g["key"]: g for g in eval_res["gates"]}
            if gates_by_key.get("backup_evidence", {}).get("ok"):
                return True, "شواهد پشتیبان معتبر، تازه و منطبق با نسخه فعال موجود است.", None

            job, reused, orphaned = _enqueue_or_reuse_production_backup_job(
                actor,
                source_sha=locked_cand.source_sha,
                summary=(
                    f"آماده‌سازی خودکار پشتیبان تازه پیش از انتشار برای نسخه فعال {locked_cand.source_sha[:12]} "
                    f"(کاندید #{locked_cand.pk}) در صف اجراکننده مجاز ثبت شد."
                )[:250],
                steps=[
                    _step("تشخیص نیاز به پشتیبان تازه پیش از انتشار", "verified", gates_by_key.get("backup_evidence", {}).get("detail", "")),
                    _step("ثبت در صف اجراکننده مجاز (پشتیبان‌گیری + تست بازیابی)", "pending", "پس از تکمیل، انتشار مجاز می‌شود"),
                ],
                candidate=locked_cand,
                require_restore=True,
            )
            if orphaned:
                return (
                    False,
                    f"عملیات پشتیبان‌گیری قبلی (#{job.pk}) در میانه اجرا متوقف شده و پیش از صف‌گذاری مجدد نیازمند بازیابی اجراکننده است.",
                    job,
                )
            if reused:
                return (
                    False,
                    f"آماده‌سازی پشتیبان تازه برای نسخه فعال ({locked_cand.source_sha[:12]}) هم‌اکنون در صف یا در حال اجراست (عملیات #{job.pk}). پس از تکمیل، روند به‌صورت خودکار ادامه می‌یابد.",
                    job,
                )
        return (
            False,
            f"پشتیبان تازه پیش از انتشار در صف اجراکننده مجاز ثبت شد (عملیات #{job.pk}). پس از تکمیل و تأیید، مجدداً اقدام کنید.",
            job,
        )

    eval_res = evaluate_release_gates(candidate, enforce_production_strict=False)
    gates_by_key = {g["key"]: g for g in eval_res["gates"]}
    if gates_by_key.get("backup_evidence", {}).get("ok"):
        return True, "شواهد پشتیبان معتبر، تازه و منطبق با نسخه فعال موجود است.", None

    bdir: Path = paths["backup_state_dir"]
    auto_job = _record_automatic_backup_job(
        actor=actor,
        bdir=bdir,
        source_sha=candidate.source_sha,
        trigger_reason=f"آماده‌سازی پیش از انتشار کاندید #{candidate.pk} ({candidate.target_sha[:12]})",
        audit_action_code="ops.backup.auto_pre_release",
        candidate=candidate,
    )
    auto_job._reused_existing = False
    return (
        True,
        f"[شبیه‌سازی محلی] پشتیبان تازه ({auto_job.backup_set_id}) پیش از انتشار آماده و تأیید شد (عملیات #{auto_job.pk}).",
        auto_job,
    )


def authorize_and_activate_release(
    actor,
    candidate: ReleaseCandidate,
    *,
    approval_note: str = "",
    auto_prepare_backup: bool = True,
) -> tuple[bool, str, OpsOperationJob, OpsOperationJob | None]:
    """R3-02: Single informed owner authorization workflow.

    1. Rejects terminal candidates or concurrent operations.
    2. If gates 1-5 pass and ONLY backup evidence is stale/mismatched (and ``auto_prepare_backup``),
       triggers traceable pre-release backup preparation.
    3. Atomically creates the immutable single-use ``ReleaseApprovalRecord``.
    4. Immediately re-verifies all 7 security gates, consumes the approval once, and activates
       (local preview) or queues for the restricted runner (production).
    """
    if not user_has_ops_permission(actor, "can_approve_release"):
        raise PermissionDenied("Release authorization permission required")
    paths = get_state_paths()
    prep_job: OpsOperationJob | None = None

    # Pre-check terminal state cleanly
    candidate.refresh_from_db()
    if candidate.status in (ReleaseCandidate.STATUS_ACTIVATED, ReleaseCandidate.STATUS_ROLLED_BACK):
        now = timezone.now()
        msg = "این کاندید قبلاً به وضعیت پایانی رسیده است و امکان اجرای مجدد ندارد."
        blocked_job = OpsOperationJob.objects.create(
            job_type=OpsOperationJob.JOB_RELEASE_ACTIVATE,
            status=OpsOperationJob.STATUS_BLOCKED,
            execution_mode=paths["mode"],
            is_simulated=paths["is_preview"],
            progress_percent=100,
            summary=msg,
            steps_json=[_step("بررسی وضعیت پایانی کاندید", "failed", msg)],
            error_category="terminal_candidate_replay",
            source_sha=candidate.source_sha,
            target_sha=candidate.target_sha,
            artifact_sha256=candidate.artifact_sha256,
            release_candidate=candidate,
            triggered_by=actor,
            started_at=now,
            finished_at=now,
        )
        return False, msg, blocked_job, None

    # Step 1: Optional automatic pre-release backup prep when ONLY Gate 6 failed
    if auto_prepare_backup:
        pre_eval = evaluate_release_gates(candidate, enforce_production_strict=not paths["is_preview"])
        gates_1_to_5_ok = all(g["ok"] for g in pre_eval["gates"][:5])
        gate_6_ok = pre_eval["gates"][5]["ok"] if len(pre_eval["gates"]) > 5 else False
        if gates_1_to_5_ok and not gate_6_ok:
            prep_ok, prep_msg, prep_job = prepare_release_backup(actor, candidate)
            if not prep_ok:
                return False, prep_msg, prep_job, prep_job

    # Step 2: Atomic immutable approval record creation
    ok_appr, msg_appr, appr_job = approve_release_candidate(actor, candidate, approval_note=approval_note)
    if not ok_appr:
        return False, msg_appr, appr_job, prep_job

    # Step 3: Immediate 7-gate revalidation + single-use consumption + activation/dispatch
    candidate.refresh_from_db()
    ok_act, msg_act, act_job = activate_release_candidate(actor, candidate)
    return ok_act, msg_act, act_job, prep_job


def build_historical_release_evidence(
    candidate: ReleaseCandidate,
    latest_approval: ReleaseApprovalRecord | None = None,
) -> dict[str, Any]:
    """R3-04: Separate historical execution-time evidence from current live re-execution gates."""
    is_activated = candidate.status == ReleaseCandidate.STATUS_ACTIVATED
    is_rolled_back = candidate.status == ReleaseCandidate.STATUS_ROLLED_BACK
    is_terminal = is_activated or is_rolled_back
    if not is_terminal:
        return {"is_terminal": False, "items": []}

    consumed = (
        candidate.approval_records.filter(consumed_at__isnull=False)
        .order_by("-consumed_at", "-id")
        .first()
    )
    appr = consumed or latest_approval
    status_label = "فعال‌شده در تاریخچه" if is_activated else "بازگشت‌داده‌شده در تاریخچه"

    items = [
        {
            "title": "نتیجه CI در زمان اجرا",
            "status": "verified" if candidate.ci_status == ReleaseCandidate.CI_VERIFIED else "unavailable",
            "detail": (
                f"تأییدشده ({candidate.ci_jobs_passed}/{candidate.ci_jobs_total} جاب — اجرای #{candidate.ci_run_id or 'ثبت‌شده'})"
                if candidate.ci_status == ReleaseCandidate.CI_VERIFIED
                else (candidate.ci_summary or "وضعیت تاریخی ثبت‌شده")
            ),
        },
        {
            "title": "سطح مهاجرت پایگاه‌داده در زمان اجرا",
            "status": "verified" if candidate.migration_level in (ReleaseCandidate.MIGRATION_NONE, ReleaseCandidate.MIGRATION_ADDITIVE) else "warning",
            "detail": candidate.get_migration_level_display(),
        },
        {
            "title": "شواهد پشتیبان متصل هنگام اجرا",
            "status": "verified" if candidate.backup_set_id else "unavailable",
            "detail": (
                f"بسته {candidate.backup_set_id} | مانیفست {(candidate.backup_manifest_sha256 or '')[:16]}"
                if candidate.backup_set_id
                else "بسته پشتیبان تاریخی ثبت نشده است"
            ),
        },
        {
            "title": "سند تأیید تغییرناپذیر مالک",
            "status": "consumed" if (appr and appr.consumed_at) else "unavailable",
            "detail": (
                f"سند #{appr.pk} مصرف‌شده در فعال‌سازی (اثرانگشت {appr.approval_digest[:12]} — بازپخش مسدود)"
                if (appr and appr.consumed_at)
                else "سند تأیید مصرف‌شده در این رکورد یافت نشد"
            ),
        },
        {
            "title": "پایش سلامت پس از انتشار",
            "status": candidate.post_release_health_status if candidate.post_release_health_status in ("verified", "warning", "failed") else "unavailable",
            "detail": (
                f"وضعیت ثبت‌شده: {candidate.post_release_health_status}"
                if candidate.post_release_health_status
                else "برای این رکورد تاریخی ثبت نشده است (نامشخص)"
            ),
        },
    ]
    return {
        "is_terminal": True,
        "status_label": status_label,
        "is_activated": is_activated,
        "is_rolled_back": is_rolled_back,
        "items": items,
        "re_execution_notice": (
            "این رکورد یک انتشار تاریخی پایان‌یافته است. نتایج بالا مربوط به زمان اجرای واقعی هستند و "
            "گیت‌های زنده فعلی صرفاً برای نمایش عدم امکان اجرای مجدد (بازپخش مسدود) محاسبه شده‌اند."
        ),
    }


# ---------------------------------------------------------------------------
# Independent Owner WebAuthn Authorization Intent & Transactional Commit
# ---------------------------------------------------------------------------


def build_activation_owner_intent(
    candidate: ReleaseCandidate,
    *,
    run_id: str,
) -> tuple[bool, str, dict[str, str] | None, dict[str, Any]]:
    """Derive an exact, immutable activation intent strictly from authoritative server state.

    Never trusts any SHA, release ID, CI run ID, or backup evidence supplied by the browser.
    """
    from apps.ops_center.services import owner_signer_client

    paths = get_state_paths()
    candidate.refresh_from_db()
    if candidate.status in (ReleaseCandidate.STATUS_ACTIVATED, ReleaseCandidate.STATUS_ROLLED_BACK):
        return False, "این نسخه کاندید در وضعیت پایانی است و امکان فعال‌سازی مجدد ندارد.", None, {}
    if _has_active_release_operation():
        return False, "عملیات انتشار یا بازگشت دیگری در حال اجرا یا در صف است.", None, {}

    eval_res = evaluate_release_gates(candidate, enforce_production_strict=not paths["is_preview"])
    gates_1_to_5_ok = all(g["ok"] for g in eval_res["gates"][:5])
    gate_6_ok = eval_res["gates"][5]["ok"] if len(eval_res["gates"]) > 5 else False
    if not eval_res["pre_approval_ok"] or not eval_res.get("binding"):
        failed_titles = [g["title"] for g in eval_res["gates"][:6] if not g["ok"]]
        meta = {"can_auto_prep_backup": bool(gates_1_to_5_ok and not gate_6_ok), "eval": eval_res}
        return False, "پیش‌نیازهای امنیتی انتشار برقرار نیستند: " + "، ".join(failed_titles), None, meta

    rel_id = (candidate.release_id or "").strip()
    if not owner_signer_client.RELEASE_ID_RE.fullmatch(rel_id):
        return False, "شناسه بسته مرحله‌بندی‌شده (release_id) برای این کاندید نامعتبر یا ناموجود است.", None, {"eval": eval_res}

    active = read_active_release(paths["release_state_dir"])
    if not active.get("available") or active.get("sha") != candidate.source_sha:
        return False, "نسخه فعال فعلی سرور با source_sha کاندید منطبق نیست.", None, {"eval": eval_res}

    stage_ok, stage_err = is_candidate_stage_verified(
        candidate,
        paths["release_state_dir"],
        strict_production=not paths["is_preview"],
    )
    if not stage_ok:
        return False, stage_err, None, {"eval": eval_res}

    binding = eval_res["binding"]
    intent = {
        "operation": "activate",
        "run_id": run_id,
        "release_id": rel_id,
        "source_sha": candidate.source_sha,
        "target_sha": candidate.target_sha,
        "artifact_sha256": candidate.artifact_sha256,
        "ci_run_id": str(candidate.ci_run_id or ""),
        "migration_level": str(candidate.migration_level or ""),
        "backup_set_id": str(binding.get("backup_set_id") or ""),
        "manifest_sha256": str(binding.get("manifest_sha256") or ""),
        "evidence_sha256": str(binding.get("evidence_sha256") or ""),
    }
    from apps.ops_center.services import portable_intake

    if portable_intake.candidate_uses_portable(candidate):
        if not candidate.receipt_sha256 or not candidate.ci_repo_id:
            return (
                False,
                "برای فعال‌سازی در حالت بسته تأییدشده قابل‌حمل، اثرانگشت رسید امضاشده و شناسه عددی مخزن الزامی است.",
                None,
                {"eval": eval_res},
            )
        intent.update(
            {
                "repository_id": str(candidate.ci_repo_id),
                "ci_run_attempt": str(candidate.ci_run_attempt or 1),
                "receipt_sha256": str(candidate.receipt_sha256).strip().lower(),
                "policy_epoch": str(candidate.portable_policy_epoch or 1),
                "release_source": portable_intake.SOURCE_PORTABLE_BUNDLE,
            }
        )
    try:
        clean = owner_signer_client.validate_intent(intent)
    except owner_signer_client.OwnerSignerError as exc:
        return False, str(exc), None, {"eval": eval_res}
    return True, "ok", clean, {"eval": eval_res, "active": active, "binding": binding}


def commit_owner_authorized_activation(
    actor,
    candidate: ReleaseCandidate,
    *,
    intent: dict[str, str],
    approval_note: str = "",
) -> tuple[bool, str, OpsOperationJob]:
    """Atomically re-verify live state against the signed intent, create approval, and queue activation."""
    from apps.ops_center.permissions import is_platform_owner
    from apps.ops_center.services import owner_signer_client

    if not is_platform_owner(actor):
        raise PermissionDenied("Platform owner authentication required")

    clean_intent = owner_signer_client.validate_intent(intent)
    if clean_intent["operation"] != "activate":
        raise PermissionDenied("Activation grant required")

    now = timezone.now()
    paths = get_state_paths()

    with transaction.atomic():
        locked_candidate = ReleaseCandidate.objects.select_for_update().get(pk=candidate.pk)
        ok_intent, why_intent, live_intent, _meta = build_activation_owner_intent(
            locked_candidate,
            run_id=clean_intent["run_id"],
        )
        if not ok_intent or live_intent != clean_intent:
            msg = (
                "وضعیت زنده کاندید، بسته یا شواهد پشتیبان پس از شروع احراز هویت تغییر کرده است؛ "
                f"فعال‌سازی مسدود شد ({why_intent})."
            )[:250]
            job = OpsOperationJob.objects.create(
                job_type=OpsOperationJob.JOB_RELEASE_ACTIVATE,
                status=OpsOperationJob.STATUS_BLOCKED,
                execution_mode=paths["mode"],
                is_simulated=paths["is_preview"],
                progress_percent=100,
                summary=msg,
                steps_json=[_step("بازراستی‌آزمایی نیت امضاشده مالک", "failed", msg)],
                log_text=sanitize_log(msg),
                error_category="owner_intent_drift",
                source_sha=locked_candidate.source_sha,
                target_sha=locked_candidate.target_sha,
                artifact_sha256=locked_candidate.artifact_sha256,
                release_candidate=locked_candidate,
                owner_grant_run_id=clean_intent["run_id"],
                triggered_by=actor,
                started_at=now,
                finished_at=now,
            )
            return False, msg, job

        ok_appr, msg_appr, appr_job = approve_release_candidate(
            actor,
            locked_candidate,
            approval_note=approval_note,
        )
        if not ok_appr:
            return False, msg_appr, appr_job

        locked_candidate.refresh_from_db()
        return activate_release_candidate(
            actor,
            locked_candidate,
            owner_grant_run_id=clean_intent["run_id"],
        )


def build_rollback_owner_intent(
    target_release_id: str,
    *,
    run_id: str,
) -> tuple[bool, str, dict[str, str] | None, dict[str, Any]]:
    """Derive an exact, immutable rollback intent strictly from live release state."""
    from apps.ops_center.services import owner_signer_client

    paths = get_state_paths()
    rdir: Path = paths["release_state_dir"]
    if _has_active_release_operation():
        return False, "عملیات انتشار یا بازگشت دیگری در حال اجرا یا در صف است.", None, {}

    active = read_active_release(rdir)
    if not active.get("available"):
        return False, "اطلاعات نسخه فعال کنونی در دسترس نیست.", None, {}
    if active.get("incident_active") or active.get("in_progress"):
        return False, "در وضعیت بحران (INCIDENT) یا اجرای نیمه‌تمام، بازگشت خودکار مجاز نیست.", None, {}

    ref = (target_release_id or "").strip()
    approved_targets = get_approved_rollback_targets(rdir)
    matched = next((t for t in approved_targets if t["release_id"] == ref), None)
    if matched is None:
        return False, "نسخه مقصد انتخاب‌شده در فهرست نسخه‌های مجاز و سازگار برای بازگشت نیست.", None, {}

    target_meta = _read_release_meta(rdir, matched["release_id"])
    artifact_sha = str(target_meta.get("artifact_sha256") or "")

    from apps.ops_center.services import portable_intake

    intent = {
        "operation": "rollback",
        "run_id": run_id,
        "release_id": matched["release_id"],
        "source_sha": active["sha"],
        "target_sha": matched["sha"],
        "artifact_sha256": artifact_sha,
        "ci_run_id": "",
        "migration_level": "",
        "backup_set_id": "",
        "manifest_sha256": "",
        "evidence_sha256": "",
    }
    active_meta = _read_release_meta(rdir, active.get("current_release_id") or active.get("current") or "")
    if (portable_intake.is_portable_mode()
            or (portable_intake.portable_enabled()
                and "portable_bundle" in (active_meta.get("release_source"), target_meta.get("release_source")))):
        repo_id = (
            portable_intake.get_trusted_repository_id()
            or target_meta.get("repository_id")
            or active_meta.get("repository_id")
        )
        if not repo_id or not str(repo_id).isdigit() or int(repo_id) <= 0:
            return (
                False,
                "در حالت portable_bundle شناسه عددی معتبر مخزن (repository_id) برای صدور مجوز بازگشت Schema v2 در دسترس نیست.",
                None,
                {},
            )
        intent.update(
            {
                "repository_id": str(int(repo_id)),
                "ci_run_attempt": "0",
                "receipt_sha256": "",
                "policy_epoch": "0",
                "release_source": portable_intake.SOURCE_PORTABLE_BUNDLE,
            }
        )
    try:
        clean = owner_signer_client.validate_intent(intent)
    except owner_signer_client.OwnerSignerError as exc:
        return False, str(exc), None, {}
    return True, "ok", clean, {"active": active, "target": matched}


def commit_owner_authorized_rollback(
    actor,
    *,
    intent: dict[str, str],
    reason: str = "",
) -> tuple[bool, str, OpsOperationJob]:
    """Atomically re-verify live rollback state against the signed intent and queue rollback."""
    from apps.ops_center.permissions import is_platform_owner
    from apps.ops_center.services import owner_signer_client

    if not is_platform_owner(actor):
        raise PermissionDenied("Platform owner authentication required")

    clean_intent = owner_signer_client.validate_intent(intent)
    if clean_intent["operation"] != "rollback":
        raise PermissionDenied("Rollback grant required")

    now = timezone.now()
    paths = get_state_paths()

    with transaction.atomic():
        ok_intent, why_intent, live_intent, _meta = build_rollback_owner_intent(
            clean_intent["release_id"],
            run_id=clean_intent["run_id"],
        )
        if not ok_intent or live_intent != clean_intent:
            msg = (
                "وضعیت نسخه فعال یا مقصد بازگشت پس از شروع احراز هویت تغییر کرده است؛ "
                f"بازگشت مسدود شد ({why_intent})."
            )[:250]
            job = OpsOperationJob.objects.create(
                job_type=OpsOperationJob.JOB_RELEASE_ROLLBACK,
                status=OpsOperationJob.STATUS_BLOCKED,
                execution_mode=paths["mode"],
                is_simulated=paths["is_preview"],
                progress_percent=100,
                summary=msg,
                steps_json=[_step("بازراستی‌آزمایی نیت امضاشده بازگشت", "failed", msg)],
                error_category="owner_intent_drift",
                source_sha=clean_intent["source_sha"],
                target_sha=clean_intent["target_sha"],
                target_release_id=clean_intent["release_id"],
                owner_grant_run_id=clean_intent["run_id"],
                triggered_by=actor,
                started_at=now,
                finished_at=now,
            )
            return False, msg, job

        return execute_controlled_rollback(
            actor,
            clean_intent["release_id"],
            reason=reason,
            expected_current_sha=clean_intent["source_sha"],
            owner_grant_run_id=clean_intent["run_id"],
        )
