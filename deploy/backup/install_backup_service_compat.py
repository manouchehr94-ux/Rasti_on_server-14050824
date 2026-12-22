#!/usr/bin/env python3
"""Narrowly scoped, transactional installer for the Ubuntu 24.04 systemd
compatibility fix on /etc/systemd/system/rastisi-backup.service.

Trust boundary & scope (strictly bounded):
- Modifies ONLY:
  1. <destdir>/etc/systemd/system/rastisi-backup.service
  2. <destdir>/var/lib/rastisi-ops-maintenance/backup-service-compat/{install.lock,rastisi-backup.service.orig,orig_meta.json,tx.json}
- Transaction state lives in a dedicated root-owned directory chain
  (/var/lib/rastisi-ops-maintenance/backup-service-compat) completely separate
  from /var/lib/rastisi-backup-v5 (which is owned by the application user).
- Rejects symlinked or untrusted directories, lock files, snapshot files,
  and metadata files before privileged reads or writes.
- Binds rollback snapshots to the reviewed original unit SHA-256 and exact
  authorized target path; refuses rollback over unexpected subsequently
  modified installed units.
- NEVER modifies rastisi_backup.py, any other systemd unit or timer,
  /etc/rastisi/backup-v5.conf, restic credentials, repository data, or Tooling v11.
- NEVER enables, starts, or restarts any systemd unit or timer.
"""

from __future__ import annotations

import argparse
import errno
import fcntl
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

UNIT_NAME = "rastisi-backup.service"
DEFAULT_TARGET_PATH = Path("/etc/systemd/system") / UNIT_NAME
DEFAULT_STATE_DIR = Path("/var/lib/rastisi-ops-maintenance/backup-service-compat")
DEFAULT_SOURCE_PATH = Path(__file__).resolve().parent / "examples" / UNIT_NAME

TRUSTED_SYSTEMD_ANALYZE_BINS = ("/usr/bin/systemd-analyze", "/bin/systemd-analyze")
TRUSTED_SYSTEMCTL_BINS = ("/usr/bin/systemctl", "/bin/systemctl")

# Reviewed SHA-256 of the pre-fix production unit (commit 2ede9a431f63fa438f83cb16dcc4e97fb212f2c3)
REVIEWED_PRECONDITION_SHA256S = (
    "a20930e8515167579303e4b3c21c94383c9269f9e733b53efbeaab3a0006fcc3",
)
# Reviewed SHA-256 of the fixed Ubuntu 24.04 compatible unit
REVIEWED_TARGET_SHA256 = (
    "74464405498c2013942b44bc62ec9f46f4789b5ac51dbc815c85f30139b8c078"
)


class InstallError(RuntimeError):
    """Fail-closed installation or rollback error."""

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.details: dict[str, Any] = dict(details or {})


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _default_trusted_uid() -> int:
    return 0 if os.geteuid() == 0 else os.geteuid()


def _resolve_trusted_binary(configured: str, allowed_prod: tuple[str, ...], *, is_isolated: bool) -> str:
    if is_isolated:
        if os.path.isabs(configured):
            if os.path.isfile(configured) and os.access(configured, os.X_OK):
                return configured
            raise InstallError(f"Configured binary is not executable: {configured}")
        for cand in allowed_prod:
            if os.path.isfile(cand) and os.access(cand, os.X_OK):
                return cand
        raise InstallError(f"Required binary not found: {configured}")

    # Production mode: restrict to exact declared absolute system binaries
    if configured in allowed_prod:
        if os.path.isfile(configured) and os.access(configured, os.X_OK):
            return configured
        raise InstallError(f"Trusted production binary missing or not executable: {configured}")
    if configured in ("systemd-analyze", "systemctl"):
        for cand in allowed_prod:
            if os.path.isfile(cand) and os.access(cand, os.X_OK):
                return cand
    raise InstallError(
        f"Refusing untrusted binary path in production mode: {configured!r} "
        f"(allowed: {list(allowed_prod)})"
    )


def _ensure_within_boundary(path: Path, boundary: Path) -> None:
    """Ensure `path` does not contain '..' and resides strictly inside `boundary`."""
    if ".." in path.parts:
        raise InstallError(f"Refusing path with parent traversal: {path}")
    b_parts = boundary.parts
    p_parts = path.parts
    if len(p_parts) < len(b_parts) or p_parts[: len(b_parts)] != b_parts:
        raise InstallError(f"Path {path} escapes allowed boundary {boundary}")


def validate_trusted_dir_chain(
    directory: Path,
    *,
    boundary: Path,
    trusted_uid: int,
    strict_state_perms: bool = True,
    create_missing: bool = False,
) -> None:
    """Validate every component from `boundary` down to `directory`:
    - No symlinks anywhere in the chain
    - Existing directories owned by `trusted_uid` (or root)
    - Reject group/world-writable directories on privileged transaction state
    - Optionally create missing subdirectories safely with mode 0700 (no symlink following)
    """
    _ensure_within_boundary(directory, boundary)
    rel_parts = directory.parts[len(boundary.parts) :]
    cur = boundary
    if not cur.exists() or cur.is_symlink() or not cur.is_dir():
        raise InstallError(f"Boundary directory is invalid or symlinked: {cur}")

    # Check boundary itself when checking production root/state
    b_st = os.lstat(cur)
    if stat.S_ISLNK(b_st.st_mode) or not stat.S_ISDIR(b_st.st_mode):
        raise InstallError(f"Boundary is not a real directory: {cur}")

    # For state chain under /var/lib/rastisi-ops-maintenance/... check ownership & mode
    for idx, part in enumerate(rel_parts):
        cur = cur / part
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            if not create_missing:
                raise InstallError(f"Required trusted directory does not exist: {cur}")
            # Create missing directory with restrictive 0700 permissions
            os.mkdir(cur, 0o700)
            st = os.lstat(cur)
            if os.geteuid() == 0 and st.st_uid != trusted_uid:
                os.chown(cur, trusted_uid, 0)
                st = os.lstat(cur)
        if stat.S_ISLNK(st.st_mode):
            raise InstallError(f"Refusing symlinked directory component in trusted chain: {cur}")
        if not stat.S_ISDIR(st.st_mode):
            raise InstallError(f"Expected directory but found non-directory: {cur}")
        # Ownership check on the maintenance directory chain (and on all components when strict)
        is_system_prefix = boundary == Path("/") and cur in (Path("/var"), Path("/var/lib"), Path("/etc"), Path("/etc/systemd"), Path("/etc/systemd/system"))
        if is_system_prefix:
            if st.st_uid != 0:
                raise InstallError(f"System directory {cur} is not owned by root (uid={st.st_uid})")
            if st.st_mode & 0o022:
                raise InstallError(f"System directory {cur} is group/world-writable ({oct(stat.S_IMODE(st.st_mode))})")
        else:
            if st.st_uid != trusted_uid:
                raise InstallError(
                    f"Untrusted directory owner on {cur}: uid={st.st_uid}, expected uid={trusted_uid}"
                )
            if strict_state_perms and (st.st_mode & 0o022):
                raise InstallError(
                    f"Insecure permissions on privileged directory {cur}: {oct(stat.S_IMODE(st.st_mode))}"
                )
            # The leaf transaction directory itself must have no group/world access when strict
            if strict_state_perms and idx == len(rel_parts) - 1 and (st.st_mode & 0o077):
                raise InstallError(
                    f"Transaction directory {cur} must be mode 0700, got {oct(stat.S_IMODE(st.st_mode))}"
                )


def read_trusted_regular_file(
    path: Path,
    *,
    trusted_uid: int | None = None,
    max_mode_mask: int | None = None,
) -> tuple[bytes, os.stat_result]:
    """Open a regular file with O_NOFOLLOW and verify type, ownership, and permissions."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(path), flags)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise InstallError(f"Refusing symlinked file: {path}") from exc
        raise InstallError(f"Unable to open required file {path}: {exc}") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise InstallError(f"Refusing non-regular file: {path}")
        if trusted_uid is not None and st.st_uid != trusted_uid:
            raise InstallError(f"Untrusted owner on {path}: uid={st.st_uid}, expected uid={trusted_uid}")
        if max_mode_mask is not None and (stat.S_IMODE(st.st_mode) & max_mode_mask):
            raise InstallError(
                f"Insecure permissions on {path}: {oct(stat.S_IMODE(st.st_mode))}"
            )
        with os.fdopen(fd, "rb") as fh:
            fd = -1
            return fh.read(), st
    finally:
        if fd >= 0:
            os.close(fd)


def fsync_dir(directory: Path) -> None:
    fd = os.open(str(directory), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write_bytes(
    target: Path,
    data: bytes,
    *,
    mode: int = 0o644,
    uid: int | None = None,
    gid: int | None = None,
) -> None:
    parent = target.parent
    if parent.is_symlink() or not parent.is_dir():
        raise InstallError(f"Target parent directory is missing or symlinked: {parent}")
    try:
        existing_st = os.lstat(target)
        if stat.S_ISLNK(existing_st.st_mode):
            raise InstallError(f"Refusing to replace symlinked file: {target}")
        if not stat.S_ISREG(existing_st.st_mode):
            raise InstallError(f"Refusing to replace non-regular file: {target}")
    except FileNotFoundError:
        pass

    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.tmp-", dir=str(parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_path, mode)
        if uid is not None and gid is not None and os.geteuid() == 0:
            os.chown(tmp_path, uid, gid)
        os.replace(tmp_path, target)
        fsync_dir(parent)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def validate_unit_with_systemd_analyze(
    candidate_bytes: bytes,
    *,
    systemd_analyze_bin: str,
) -> None:
    """Validate candidate unit file using `systemd-analyze verify` in an isolated temp dir."""
    with tempfile.TemporaryDirectory(prefix="rastisi-unit-verify-") as td:
        staged = Path(td) / UNIT_NAME
        staged.write_bytes(candidate_bytes)
        staged.chmod(0o644)
        proc = subprocess.run(
            [systemd_analyze_bin, "verify", str(staged)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()
            raise InstallError(f"systemd-analyze verify failed (rc={proc.returncode}): {detail}")


def inspect_installed_unit(target: Path, *, trusted_uid: int | None = None) -> dict[str, Any]:
    raw, st = read_trusted_regular_file(target, trusted_uid=trusted_uid, max_mode_mask=0o022)
    return {
        "path": str(target),
        "sha256": sha256_bytes(raw),
        "bytes": len(raw),
        "mode": stat.S_IMODE(st.st_mode),
        "mode_octal": oct(stat.S_IMODE(st.st_mode)),
        "uid": st.st_uid,
        "gid": st.st_gid,
        "raw": raw,
    }


def _resolve_paths(
    destdir: str,
    target_override: str,
    state_dir_override: str,
) -> tuple[Path, Path, Path, bool]:
    """Resolve and strictly scope target_path, state_dir, boundary, and is_isolated."""
    if destdir:
        boundary = Path(destdir).resolve()
        if not boundary.is_dir() or boundary.is_symlink():
            raise InstallError(f"Invalid --destdir directory: {destdir}")
        target = Path(target_override) if target_override else (boundary / "etc/systemd/system" / UNIT_NAME)
        state_dir = (
            Path(state_dir_override)
            if state_dir_override
            else (boundary / "var/lib/rastisi-ops-maintenance/backup-service-compat")
        )
        _ensure_within_boundary(target, boundary)
        _ensure_within_boundary(state_dir, boundary)
        if target.name != UNIT_NAME:
            raise InstallError(f"Refusing unauthorized target unit name: {target.name}")
        return target, state_dir, boundary, True

    # Production mode (no --destdir): strictly restrict paths to declared scope
    if target_override and Path(target_override) != DEFAULT_TARGET_PATH:
        raise InstallError(
            f"Refusing unauthorized target path in production mode: {target_override} "
            f"(only {DEFAULT_TARGET_PATH} is permitted without --destdir)"
        )
    if state_dir_override and Path(state_dir_override) != DEFAULT_STATE_DIR:
        raise InstallError(
            f"Refusing unauthorized state dir in production mode: {state_dir_override} "
            f"(only {DEFAULT_STATE_DIR} is permitted without --destdir)"
        )
    return DEFAULT_TARGET_PATH, DEFAULT_STATE_DIR, Path("/"), False


def _run_daemon_reload(systemctl_bin: str) -> None:
    proc = subprocess.run(
        [systemctl_bin, "daemon-reload"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise InstallError(f"systemctl daemon-reload failed (rc={proc.returncode}): {detail}")


def _acquire_lock(lock_path: Path, *, trusted_uid: int):
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(lock_path), flags, 0o600)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise InstallError(f"Refusing symlinked lock file: {lock_path}") from exc
        raise InstallError(f"Cannot open lock file {lock_path}: {exc}") from exc
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode):
        os.close(fd)
        raise InstallError(f"Lock path is not a regular file: {lock_path}")
    if st.st_uid != trusted_uid:
        os.close(fd)
        raise InstallError(f"Untrusted owner on lock file {lock_path}: uid={st.st_uid}, expected uid={trusted_uid}")
    if stat.S_IMODE(st.st_mode) & 0o077:
        os.close(fd)
        raise InstallError(f"Insecure permissions on lock file {lock_path}: {oct(stat.S_IMODE(st.st_mode))}")
    fh = os.fdopen(fd, "r+", encoding="utf-8")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        fh.close()
        raise InstallError(f"Another installation or rollback is currently holding lock: {lock_path}") from exc
    return fh


def _load_existing_snapshot(
    state_dir: Path,
    *,
    target_path: Path,
    allowed_precondition_sha256s: tuple[str, ...],
    trusted_uid: int,
) -> tuple[bytes, dict[str, Any]] | None:
    snap_path = state_dir / f"{UNIT_NAME}.orig"
    meta_path = state_dir / "orig_meta.json"
    snap_exists = snap_path.exists() or snap_path.is_symlink()
    meta_exists = meta_path.exists() or meta_path.is_symlink()
    if not snap_exists and not meta_exists:
        return None
    if snap_exists != meta_exists:
        raise InstallError(
            f"Incomplete rollback snapshot state in {state_dir}: "
            f"snapshot_exists={snap_exists}, meta_exists={meta_exists}"
        )
    meta_raw, _ = read_trusted_regular_file(meta_path, trusted_uid=trusted_uid, max_mode_mask=0o077)
    raw, _ = read_trusted_regular_file(snap_path, trusted_uid=trusted_uid, max_mode_mask=0o077)
    try:
        meta = json.loads(meta_raw.decode("utf-8"))
    except Exception as exc:
        raise InstallError(f"Corrupt rollback metadata JSON in {meta_path}: {exc}") from exc
    if not isinstance(meta, dict):
        raise InstallError(f"Rollback metadata in {meta_path} is not a JSON object")
    if meta.get("unit") != UNIT_NAME:
        raise InstallError(f"Rollback metadata unit mismatch: {meta.get('unit')!r}")
    if meta.get("target_path") != str(target_path):
        raise InstallError(
            f"Rollback metadata target_path mismatch: {meta.get('target_path')!r} != {str(target_path)!r}"
        )
    expected = str(meta.get("sha256") or "").strip().lower()
    actual = sha256_bytes(raw)
    if not expected or actual != expected:
        raise InstallError(f"Existing rollback snapshot integrity check failed in {state_dir}")
    # Bind rollback snapshot to the reviewed original unit SHA-256 (never trust adjacent metadata alone)
    if actual not in allowed_precondition_sha256s:
        raise InstallError(
            f"Rollback snapshot SHA-256 ({actual}) is not bound to any reviewed original unit SHA-256 "
            f"{list(allowed_precondition_sha256s)}; refusing untrusted snapshot."
        )
    return raw, meta


def _load_tx_record(state_dir: Path, *, trusted_uid: int) -> dict[str, Any] | None:
    tx_path = state_dir / "tx.json"
    if not tx_path.exists() and not tx_path.is_symlink():
        return None
    raw, _ = read_trusted_regular_file(tx_path, trusted_uid=trusted_uid, max_mode_mask=0o077)
    try:
        tx = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise InstallError(f"Corrupt transaction metadata in {tx_path}: {exc}") from exc
    if not isinstance(tx, dict):
        raise InstallError(f"Transaction metadata in {tx_path} is not a JSON object")
    return tx


def plan_or_apply(
    *,
    mode: str,
    source_path: Path,
    target_path: Path,
    state_dir: Path,
    expected_source_sha256: str,
    allowed_precondition_sha256s: tuple[str, ...],
    skip_daemon_reload: bool = False,
    systemd_analyze_bin: str = "/usr/bin/systemd-analyze",
    systemctl_bin: str = "/usr/bin/systemctl",
    boundary: Path | None = None,
    is_isolated: bool = False,
    trusted_uid: int | None = None,
) -> dict[str, Any]:
    if mode not in ("dry-run", "apply", "rollback"):
        raise InstallError(f"Unsupported mode: {mode}")

    eff_uid = _default_trusted_uid() if trusted_uid is None else trusted_uid
    eff_boundary = boundary if boundary is not None else (Path("/") if not is_isolated else target_path.parent.parent.parent.parent)
    eff_preconditions = tuple(s.strip().lower() for s in allowed_precondition_sha256s if s.strip())
    if not eff_preconditions:
        raise InstallError("At least one reviewed precondition SHA-256 is required.")

    eff_analyze = _resolve_trusted_binary(systemd_analyze_bin, TRUSTED_SYSTEMD_ANALYZE_BINS, is_isolated=is_isolated)
    eff_systemctl = (
        ""
        if skip_daemon_reload
        else _resolve_trusted_binary(systemctl_bin, TRUSTED_SYSTEMCTL_BINS, is_isolated=is_isolated)
    )

    if mode == "rollback":
        return _execute_rollback(
            target_path=target_path,
            state_dir=state_dir,
            boundary=eff_boundary,
            allowed_precondition_sha256s=eff_preconditions,
            skip_daemon_reload=skip_daemon_reload,
            systemctl_bin=eff_systemctl,
            trusted_uid=eff_uid,
        )

    # 1. Verify source file exists, is regular non-symlink, and matches expected SHA-256
    candidate_bytes, _ = read_trusted_regular_file(source_path)
    actual_source_sha = sha256_bytes(candidate_bytes)
    if actual_source_sha != expected_source_sha256:
        raise InstallError(
            f"Source checksum mismatch for {source_path}: expected {expected_source_sha256}, got {actual_source_sha}"
        )

    # 2. Validate target parent chain & inspect existing installed unit
    validate_trusted_dir_chain(
        target_path.parent,
        boundary=eff_boundary,
        trusted_uid=eff_uid,
        strict_state_perms=False,
        create_missing=False,
    )
    installed = inspect_installed_unit(target_path, trusted_uid=eff_uid)
    installed_sha = installed["sha256"]

    # 3. Validate existing state_dir chain if it already exists (never create on dry-run)
    if state_dir.exists() or state_dir.is_symlink():
        validate_trusted_dir_chain(
            state_dir,
            boundary=eff_boundary,
            trusted_uid=eff_uid,
            strict_state_perms=True,
            create_missing=False,
        )

    # 4. Validate candidate unit with systemd-analyze verify BEFORE any write
    validate_unit_with_systemd_analyze(candidate_bytes, systemd_analyze_bin=eff_analyze)

    # 5. Precondition check (fail-closed on unexpected installed unit)
    already_installed = installed_sha == actual_source_sha
    if not already_installed and installed_sha not in eff_preconditions:
        raise InstallError(
            f"Installed {target_path} SHA-256 ({installed_sha}) does not match reviewed precondition "
            f"{list(eff_preconditions)} or target ({actual_source_sha}). Refusing to overwrite."
        )

    plan = {
        "mode": mode,
        "unit": UNIT_NAME,
        "target_path": str(target_path),
        "state_dir": str(state_dir),
        "source_path": str(source_path),
        "source_sha256": actual_source_sha,
        "installed_sha256": installed_sha,
        "installed_mode": installed["mode_octal"],
        "installed_uid": installed["uid"],
        "installed_gid": installed["gid"],
        "already_installed": already_installed,
        "systemd_analyze_verified": True,
        "daemon_reload_planned": (not skip_daemon_reload) and (not already_installed),
        "services_started_or_enabled": [],
        "unrelated_files_modified": [],
    }

    if mode == "dry-run":
        plan["status"] = "dry_run_ok"
        plan["mutated"] = False
        return plan

    # Apply mode: validate/create dedicated trusted state directory chain & acquire exclusive lock
    validate_trusted_dir_chain(
        state_dir,
        boundary=eff_boundary,
        trusted_uid=eff_uid,
        strict_state_perms=True,
        create_missing=True,
    )
    lock_fh = _acquire_lock(state_dir / "install.lock", trusted_uid=eff_uid)
    try:
        # Re-inspect inside lock to prevent TOCTOU
        installed = inspect_installed_unit(target_path, trusted_uid=eff_uid)
        installed_sha = installed["sha256"]
        already_installed = installed_sha == actual_source_sha
        if not already_installed and installed_sha not in eff_preconditions:
            raise InstallError(
                f"Installed {target_path} changed concurrently to unexpected SHA-256 {installed_sha}."
            )

        existing_tx = _load_tx_record(state_dir, trusted_uid=eff_uid)
        if existing_tx is not None and existing_tx.get("state") in ("in_progress", "file_restored_reload_failed"):
            raise InstallError(
                f"Unresolved prior transaction detected in {state_dir / 'tx.json'} "
                f"(action={existing_tx.get('action')!r}, state={existing_tx.get('state')!r}); "
                f"complete recovery (--rollback) or reconcile before retrying.",
                details={
                    "status": str(existing_tx.get("state")),
                    "unit": UNIT_NAME,
                    "target_path": str(target_path),
                    "daemon_reload_executed": False,
                    "systemd_runtime_restored": False,
                    "services_started_or_enabled": [],
                },
            )

        existing_snap = _load_existing_snapshot(
            state_dir,
            target_path=target_path,
            allowed_precondition_sha256s=eff_preconditions,
            trusted_uid=eff_uid,
        )
        if already_installed:
            plan["already_installed"] = True
            plan["status"] = "already_up_to_date"
            plan["mutated"] = False
            plan["rollback_snapshot_preserved"] = existing_snap is not None
            return plan

        # Preserve earlier valid rollback snapshot across repeated installation attempts
        snap_path = state_dir / f"{UNIT_NAME}.orig"
        meta_path = state_dir / "orig_meta.json"
        if existing_snap is None:
            orig_meta = {
                "unit": UNIT_NAME,
                "target_path": str(target_path),
                "sha256": installed_sha,
                "bytes": installed["bytes"],
                "mode": installed["mode"],
                "mode_octal": installed["mode_octal"],
                "uid": installed["uid"],
                "gid": installed["gid"],
                "captured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
            atomic_write_bytes(snap_path, installed["raw"], mode=0o600, uid=eff_uid, gid=0 if eff_uid == 0 else None)
            atomic_write_bytes(
                meta_path,
                (json.dumps(orig_meta, indent=2, sort_keys=True) + "\n").encode("utf-8"),
                mode=0o600,
                uid=eff_uid,
                gid=0 if eff_uid == 0 else None,
            )
            snapshot_created = True
        else:
            snapshot_created = False

        # Record in_progress transaction marker BEFORE mutating target_path
        in_progress_tx = {
            "action": "apply",
            "state": "in_progress",
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "unit": UNIT_NAME,
            "target_path": str(target_path),
            "previous_sha256": installed_sha,
            "target_sha256": actual_source_sha,
            "snapshot_created": snapshot_created,
        }
        atomic_write_bytes(
            state_dir / "tx.json",
            (json.dumps(in_progress_tx, indent=2, sort_keys=True) + "\n").encode("utf-8"),
            mode=0o600,
            uid=eff_uid,
            gid=0 if eff_uid == 0 else None,
        )

        # Atomic replacement preserving original ownership and permissions
        target_mode = installed["mode"] or 0o644
        atomic_write_bytes(
            target_path,
            candidate_bytes,
            mode=target_mode,
            uid=installed["uid"],
            gid=installed["gid"],
        )

        # Reload systemd daemon if live host; auto-rollback bytes if daemon-reload fails
        if not skip_daemon_reload:
            try:
                _run_daemon_reload(eff_systemctl)
            except Exception as reload_exc:
                loaded_snap = _load_existing_snapshot(
                    state_dir,
                    target_path=target_path,
                    allowed_precondition_sha256s=eff_preconditions,
                    trusted_uid=eff_uid,
                )
                snap_raw, snap_meta = loaded_snap if loaded_snap is not None else (installed["raw"], installed)
                atomic_write_bytes(
                    target_path,
                    snap_raw,
                    mode=int(snap_meta.get("mode", 0o644)),
                    uid=int(snap_meta.get("uid", installed["uid"])),
                    gid=int(snap_meta.get("gid", installed["gid"])),
                )
                recovery_reload_ok = False
                recovery_reload_err = ""
                try:
                    _run_daemon_reload(eff_systemctl)
                    recovery_reload_ok = True
                except Exception as rec_exc:
                    recovery_reload_err = str(rec_exc)

                failed_tx = {
                    "action": "apply_auto_rollback",
                    "state": "rolled_back" if recovery_reload_ok else "file_restored_reload_failed",
                    "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "unit": UNIT_NAME,
                    "target_path": str(target_path),
                    "restored_sha256": snap_meta["sha256"],
                    "apply_reload_error": str(reload_exc),
                    "recovery_reload_ok": recovery_reload_ok,
                    "recovery_reload_error": recovery_reload_err,
                    "systemd_runtime_restored": recovery_reload_ok,
                }
                atomic_write_bytes(
                    state_dir / "tx.json",
                    (json.dumps(failed_tx, indent=2, sort_keys=True) + "\n").encode("utf-8"),
                    mode=0o600,
                    uid=eff_uid,
                    gid=0 if eff_uid == 0 else None,
                )
                if recovery_reload_ok:
                    raise InstallError(
                        f"daemon-reload failed during apply ({reload_exc}); previous unit file bytes "
                        f"were restored and recovery daemon-reload succeeded."
                    ) from reload_exc
                raise InstallError(
                    f"daemon-reload failed during apply ({reload_exc}); previous unit file bytes were "
                    f"restored on disk, BUT recovery daemon-reload ALSO FAILED ({recovery_reload_err}). "
                    f"systemd runtime state is NOT confirmed restored; re-run --rollback or 'sudo systemctl daemon-reload'.",
                    details={
                        "status": "file_restored_reload_failed",
                        "unit": UNIT_NAME,
                        "target_path": str(target_path),
                        "restored_sha256": snap_meta["sha256"],
                        "daemon_reload_executed": False,
                        "systemd_runtime_restored": False,
                        "services_started_or_enabled": [],
                    },
                ) from reload_exc

        tx_record = {
            "action": "apply",
            "state": "completed",
            "applied_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "unit": UNIT_NAME,
            "target_path": str(target_path),
            "previous_sha256": installed_sha,
            "installed_sha256": actual_source_sha,
            "snapshot_created": snapshot_created,
            "daemon_reload_executed": not skip_daemon_reload,
        }
        atomic_write_bytes(
            state_dir / "tx.json",
            (json.dumps(tx_record, indent=2, sort_keys=True) + "\n").encode("utf-8"),
            mode=0o600,
            uid=eff_uid,
            gid=0 if eff_uid == 0 else None,
        )

        plan["status"] = "applied"
        plan["mutated"] = True
        plan["snapshot_created"] = snapshot_created
        plan["rollback_snapshot_preserved"] = True
        plan["daemon_reload_executed"] = not skip_daemon_reload
        return plan
    finally:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
        lock_fh.close()


def _execute_rollback(
    *,
    target_path: Path,
    state_dir: Path,
    boundary: Path,
    allowed_precondition_sha256s: tuple[str, ...],
    skip_daemon_reload: bool,
    systemctl_bin: str,
    trusted_uid: int,
) -> dict[str, Any]:
    validate_trusted_dir_chain(
        state_dir,
        boundary=boundary,
        trusted_uid=trusted_uid,
        strict_state_perms=True,
        create_missing=False,
    )
    validate_trusted_dir_chain(
        target_path.parent,
        boundary=boundary,
        trusted_uid=trusted_uid,
        strict_state_perms=False,
        create_missing=False,
    )
    lock_fh = _acquire_lock(state_dir / "install.lock", trusted_uid=trusted_uid)
    try:
        loaded = _load_existing_snapshot(
            state_dir,
            target_path=target_path,
            allowed_precondition_sha256s=allowed_precondition_sha256s,
            trusted_uid=trusted_uid,
        )
        if loaded is None:
            raise InstallError(f"No valid rollback snapshot found in {state_dir}")
        snap_raw, snap_meta = loaded

        tx = _load_tx_record(state_dir, trusted_uid=trusted_uid)
        if tx is None:
            raise InstallError(f"Missing transaction metadata ({state_dir / 'tx.json'}); refusing unverified rollback.")
        if tx.get("state") == "in_progress":
            raise InstallError(
                f"Incomplete/interrupted transaction found in {state_dir / 'tx.json'}; "
                f"verify installed unit checksum manually before rolling back."
            )
        if tx.get("target_path") != str(target_path):
            raise InstallError(
                f"Transaction target_path mismatch: {tx.get('target_path')!r} != {str(target_path)!r}"
            )

        current = inspect_installed_unit(target_path, trusted_uid=trusted_uid)
        expected_applied_sha = str(tx.get("installed_sha256") or "").strip().lower()
        orig_sha = str(snap_meta["sha256"]).strip().lower()
        tx_state = str(tx.get("state") or "").strip()
        tx_action = str(tx.get("action") or "").strip()

        # Case A: Previous rollback (manual or automatic after failed apply) restored file bytes
        # on disk, but systemctl daemon-reload failed. NEVER treat on-disk SHA equality as recovered.
        if tx_state == "file_restored_reload_failed":
            if current["sha256"] != orig_sha:
                raise InstallError(
                    f"Refusing rollback recovery: installed {target_path} SHA-256 ({current['sha256']}) "
                    f"no longer matches restored snapshot SHA-256 ({orig_sha}); unit was modified externally.",
                    details={
                        "status": "external_modification_detected",
                        "unit": UNIT_NAME,
                        "target_path": str(target_path),
                        "daemon_reload_executed": False,
                        "systemd_runtime_restored": False,
                        "services_started_or_enabled": [],
                    },
                )
            if skip_daemon_reload:
                raise InstallError(
                    "Transaction state is file_restored_reload_failed and daemon-reload is skipped; "
                    "systemd runtime recovery cannot be confirmed without executing daemon-reload.",
                    details={
                        "status": "file_restored_reload_failed",
                        "unit": UNIT_NAME,
                        "target_path": str(target_path),
                        "previous_sha256": current["sha256"],
                        "restored_sha256": orig_sha,
                        "daemon_reload_executed": False,
                        "systemd_runtime_restored": False,
                        "services_started_or_enabled": [],
                    },
                )
            try:
                _run_daemon_reload(systemctl_bin)
            except Exception as reload_exc:
                retry_count = int(tx.get("retry_count") or 0) + 1
                tx_still_failed = {
                    "action": tx_action or "rollback",
                    "state": "file_restored_reload_failed",
                    "rolled_back_at": tx.get("rolled_back_at") or tx.get("finished_at") or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "last_retry_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "retry_count": retry_count,
                    "unit": UNIT_NAME,
                    "target_path": str(target_path),
                    "previous_sha256": tx.get("previous_sha256") or current["sha256"],
                    "restored_sha256": orig_sha,
                    "daemon_reload_executed": False,
                    "systemd_runtime_restored": False,
                    "reload_error": str(reload_exc),
                }
                atomic_write_bytes(
                    state_dir / "tx.json",
                    (json.dumps(tx_still_failed, indent=2, sort_keys=True) + "\n").encode("utf-8"),
                    mode=0o600,
                    uid=trusted_uid,
                    gid=0 if trusted_uid == 0 else None,
                )
                raise InstallError(
                    f"Retry of systemctl daemon-reload FAILED ({reload_exc}). "
                    f"Transaction remains in file_restored_reload_failed; systemd runtime state is NOT restored.",
                    details={
                        "status": "file_restored_reload_failed",
                        "unit": UNIT_NAME,
                        "target_path": str(target_path),
                        "previous_sha256": current["sha256"],
                        "restored_sha256": orig_sha,
                        "retry_count": retry_count,
                        "daemon_reload_executed": False,
                        "systemd_runtime_restored": False,
                        "services_started_or_enabled": [],
                    },
                ) from reload_exc

            tx_recovered = {
                "action": "rollback",
                "state": "completed",
                "recovered_from_state": "file_restored_reload_failed",
                "recovered_from_action": tx_action or "rollback",
                "rolled_back_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "unit": UNIT_NAME,
                "target_path": str(target_path),
                "previous_sha256": tx.get("previous_sha256") or current["sha256"],
                "restored_sha256": orig_sha,
                "daemon_reload_executed": True,
                "systemd_runtime_restored": True,
            }
            atomic_write_bytes(
                state_dir / "tx.json",
                (json.dumps(tx_recovered, indent=2, sort_keys=True) + "\n").encode("utf-8"),
                mode=0o600,
                uid=trusted_uid,
                gid=0 if trusted_uid == 0 else None,
            )
            return {
                "mode": "rollback",
                "status": "rolled_back",
                "recovered_from_reload_failure": True,
                "unit": UNIT_NAME,
                "target_path": str(target_path),
                "previous_sha256": current["sha256"],
                "restored_sha256": orig_sha,
                "restored_mode": oct(int(snap_meta.get("mode", 0o644))),
                "daemon_reload_executed": True,
                "systemd_runtime_restored": True,
                "services_started_or_enabled": [],
            }

        # Case B: On-disk bytes already match original snapshot SHA-256.
        # Only report already_rolled_back when authoritative transaction state confirms a prior rollback.
        if current["sha256"] == orig_sha:
            confirmed_prior_rollback = (
                tx_action in ("rollback", "apply_auto_rollback")
                and tx_state in ("completed", "rolled_back")
            )
            if not confirmed_prior_rollback:
                raise InstallError(
                    f"Refusing rollback: installed {target_path} SHA-256 ({current['sha256']}) matches original "
                    f"snapshot, but transaction state (action={tx_action!r}, state={tx_state!r}) does not confirm "
                    f"a completed rollback. Unit may have been modified externally.",
                    details={
                        "status": "unverified_rollback_state",
                        "unit": UNIT_NAME,
                        "target_path": str(target_path),
                        "daemon_reload_executed": False,
                        "systemd_runtime_restored": False,
                        "services_started_or_enabled": [],
                    },
                )
            persisted_runtime_restored = bool(tx.get("systemd_runtime_restored"))
            if persisted_runtime_restored:
                return {
                    "mode": "rollback",
                    "status": "already_rolled_back",
                    "unit": UNIT_NAME,
                    "target_path": str(target_path),
                    "previous_sha256": current["sha256"],
                    "restored_sha256": orig_sha,
                    "daemon_reload_executed": False,
                    "systemd_runtime_restored": True,
                    "services_started_or_enabled": [],
                }
            if skip_daemon_reload:
                return {
                    "mode": "rollback",
                    "status": "already_rolled_back",
                    "unit": UNIT_NAME,
                    "target_path": str(target_path),
                    "previous_sha256": current["sha256"],
                    "restored_sha256": orig_sha,
                    "daemon_reload_executed": False,
                    "systemd_runtime_restored": False,
                    "services_started_or_enabled": [],
                }
            # Prior rollback ran without daemon-reload (e.g., --skip-daemon-reload); confirm runtime now.
            try:
                _run_daemon_reload(systemctl_bin)
            except Exception as reload_exc:
                tx_failed = {
                    "action": "rollback",
                    "state": "file_restored_reload_failed",
                    "rolled_back_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "unit": UNIT_NAME,
                    "target_path": str(target_path),
                    "previous_sha256": current["sha256"],
                    "restored_sha256": orig_sha,
                    "daemon_reload_executed": False,
                    "systemd_runtime_restored": False,
                    "reload_error": str(reload_exc),
                }
                atomic_write_bytes(
                    state_dir / "tx.json",
                    (json.dumps(tx_failed, indent=2, sort_keys=True) + "\n").encode("utf-8"),
                    mode=0o600,
                    uid=trusted_uid,
                    gid=0 if trusted_uid == 0 else None,
                )
                raise InstallError(
                    f"systemctl daemon-reload FAILED ({reload_exc}); systemd runtime state is NOT confirmed restored.",
                    details={
                        "status": "file_restored_reload_failed",
                        "unit": UNIT_NAME,
                        "target_path": str(target_path),
                        "previous_sha256": current["sha256"],
                        "restored_sha256": orig_sha,
                        "daemon_reload_executed": False,
                        "systemd_runtime_restored": False,
                        "services_started_or_enabled": [],
                    },
                ) from reload_exc
            tx_confirmed = {
                "action": "rollback",
                "state": "completed",
                "rolled_back_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "unit": UNIT_NAME,
                "target_path": str(target_path),
                "previous_sha256": current["sha256"],
                "restored_sha256": orig_sha,
                "daemon_reload_executed": True,
                "systemd_runtime_restored": True,
            }
            atomic_write_bytes(
                state_dir / "tx.json",
                (json.dumps(tx_confirmed, indent=2, sort_keys=True) + "\n").encode("utf-8"),
                mode=0o600,
                uid=trusted_uid,
                gid=0 if trusted_uid == 0 else None,
            )
            return {
                "mode": "rollback",
                "status": "rolled_back",
                "unit": UNIT_NAME,
                "target_path": str(target_path),
                "previous_sha256": current["sha256"],
                "restored_sha256": orig_sha,
                "restored_mode": oct(int(snap_meta.get("mode", 0o644))),
                "daemon_reload_executed": True,
                "systemd_runtime_restored": True,
                "services_started_or_enabled": [],
            }

        # Refuse to overwrite an unexpected subsequently modified installed unit
        if not expected_applied_sha or current["sha256"] != expected_applied_sha:
            raise InstallError(
                f"Refusing rollback: installed {target_path} SHA-256 ({current['sha256']}) does not match "
                f"last applied transaction SHA-256 ({expected_applied_sha or 'none'}). "
                f"Unit appears to have been modified externally."
            )

        atomic_write_bytes(
            target_path,
            snap_raw,
            mode=int(snap_meta.get("mode", 0o644)),
            uid=int(snap_meta.get("uid", current["uid"])),
            gid=int(snap_meta.get("gid", current["gid"])),
        )

        if not skip_daemon_reload:
            try:
                _run_daemon_reload(systemctl_bin)
            except Exception as reload_exc:
                tx_failed = {
                    "action": "rollback",
                    "state": "file_restored_reload_failed",
                    "rolled_back_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "unit": UNIT_NAME,
                    "target_path": str(target_path),
                    "previous_sha256": current["sha256"],
                    "restored_sha256": orig_sha,
                    "daemon_reload_executed": False,
                    "systemd_runtime_restored": False,
                    "reload_error": str(reload_exc),
                }
                atomic_write_bytes(
                    state_dir / "tx.json",
                    (json.dumps(tx_failed, indent=2, sort_keys=True) + "\n").encode("utf-8"),
                    mode=0o600,
                    uid=trusted_uid,
                    gid=0 if trusted_uid == 0 else None,
                )
                raise InstallError(
                    f"Previous unit file bytes were restored on disk, BUT systemctl daemon-reload FAILED "
                    f"({reload_exc}). systemd runtime state was NOT reloaded; re-run --rollback or 'sudo systemctl daemon-reload'.",
                    details={
                        "status": "file_restored_reload_failed",
                        "unit": UNIT_NAME,
                        "target_path": str(target_path),
                        "previous_sha256": current["sha256"],
                        "restored_sha256": orig_sha,
                        "daemon_reload_executed": False,
                        "systemd_runtime_restored": False,
                        "services_started_or_enabled": [],
                    },
                ) from reload_exc

        tx_record = {
            "action": "rollback",
            "state": "completed",
            "rolled_back_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "unit": UNIT_NAME,
            "target_path": str(target_path),
            "previous_sha256": current["sha256"],
            "restored_sha256": orig_sha,
            "daemon_reload_executed": not skip_daemon_reload,
            "systemd_runtime_restored": not skip_daemon_reload,
        }
        atomic_write_bytes(
            state_dir / "tx.json",
            (json.dumps(tx_record, indent=2, sort_keys=True) + "\n").encode("utf-8"),
            mode=0o600,
            uid=trusted_uid,
            gid=0 if trusted_uid == 0 else None,
        )
        return {
            "mode": "rollback",
            "status": "rolled_back",
            "unit": UNIT_NAME,
            "target_path": str(target_path),
            "previous_sha256": current["sha256"],
            "restored_sha256": orig_sha,
            "restored_mode": oct(int(snap_meta.get("mode", 0o644))),
            "daemon_reload_executed": not skip_daemon_reload,
            "systemd_runtime_restored": not skip_daemon_reload,
            "services_started_or_enabled": [],
        }
    finally:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
        lock_fh.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Narrowly scoped transactional installer for rastisi-backup.service Ubuntu 24.04 compatibility fix."
    )
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--dry-run", action="store_true", help="Verify checksums, preconditions, and systemd-analyze without writing anything.")
    action.add_argument("--apply", action="store_true", help="Atomically install rastisi-backup.service and save rollback snapshot.")
    action.add_argument("--rollback", action="store_true", help="Deterministically restore the preserved original rastisi-backup.service.")

    parser.add_argument("--source", default=str(DEFAULT_SOURCE_PATH), help="Path to candidate rastisi-backup.service file.")
    parser.add_argument("--expected-sha256", default=REVIEWED_TARGET_SHA256, help="Expected SHA-256 of the candidate unit file.")
    parser.add_argument(
        "--allowed-precondition-sha256",
        action="append",
        default=[],
        help="Reviewed allowed SHA-256 of currently installed pre-fix unit (repeatable).",
    )
    parser.add_argument("--destdir", default="", help="Optional isolated root directory for staged testing (skips systemctl daemon-reload unless --systemctl is explicitly given).")
    parser.add_argument("--target-path", default="", help="Explicit path to installed rastisi-backup.service (restricted to --destdir in test mode).")
    parser.add_argument("--state-dir", default="", help="Explicit path to dedicated transaction/rollback metadata directory (restricted to --destdir in test mode).")
    parser.add_argument("--skip-daemon-reload", action="store_true", help="Skip systemctl daemon-reload (automatic when --destdir is set).")
    parser.add_argument("--systemd-analyze", default="/usr/bin/systemd-analyze", help="Path to systemd-analyze binary.")
    parser.add_argument("--systemctl", default="/usr/bin/systemctl", help="Path to systemctl binary.")

    args = parser.parse_args(argv)
    mode = "dry-run" if args.dry_run else ("apply" if args.apply else "rollback")
    preconditions = tuple(args.allowed_precondition_sha256) if args.allowed_precondition_sha256 else REVIEWED_PRECONDITION_SHA256S
    explicit_systemctl = args.systemctl != "/usr/bin/systemctl"
    skip_reload = bool(args.skip_daemon_reload or (args.destdir and not explicit_systemctl))

    try:
        target_path, state_dir, boundary, is_isolated = _resolve_paths(
            args.destdir, args.target_path, args.state_dir
        )
        result = plan_or_apply(
            mode=mode,
            source_path=Path(args.source),
            target_path=target_path,
            state_dir=state_dir,
            expected_source_sha256=args.expected_sha256.strip().lower(),
            allowed_precondition_sha256s=preconditions,
            skip_daemon_reload=skip_reload,
            systemd_analyze_bin=args.systemd_analyze,
            systemctl_bin=args.systemctl,
            boundary=boundary,
            is_isolated=is_isolated,
        )
    except InstallError as exc:
        err_payload: dict[str, Any] = {"ok": False, "mode": mode}
        if exc.details:
            err_payload.update(exc.details)
        err_payload["error"] = str(exc)
        print(json.dumps(err_payload, indent=2), file=sys.stderr)
        return 1

    print(json.dumps({"ok": True, **result}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
