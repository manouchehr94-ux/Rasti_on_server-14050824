"""Least-privilege, authenticated, allowlisted external Operations Runner.

Security & Engine Alignment guarantees:
- Runs out-of-band from the Django web process (via ``manage.py run_ops_worker``).
- Requires explicit runner token authentication (constant-time ``secrets.compare_digest``).
- Uses durable DB claim (``transaction.atomic`` + ``select_for_update``) plus optional
  OS-level exclusive file lock (``fcntl.flock``) to prevent concurrent/duplicate execution.
- Writes periodic ``runner_heartbeat.json`` and reconciles crashed/stale ``running`` jobs.
- Strictly allowlisted operation dispatch (NO ``shell=True``, NO ``sudo``, NO arbitrary commands)
  matching the exact real CLI parsers of ``deploy/backup/rastisi_backup.py`` and
  ``deploy/release/rastisi_release.py``:
    * backup run:       ``run --with-restore-drill``
    * backup verify:    ``verify [--set-id <id>]``
    * restore drill:    ``restore-drill [--set-id <id>]``
    * retention plan:   ``retention`` (default plan-only; NEVER passes ``--apply``)
    * pin / unpin:      ``pin <set_id>`` / ``unpin <set_id>`` (positional)
    * release stage:    ``stage --artifact <path> --sha <target> --sha256 <digest>``
    * release activate: ``activate --id <staged_id> --expect-sha <target> --from-sha <source>``
    * release rollback: ``rollback --to <release_id>``
- Verifies staged release metadata (``releases/<id>/release.json`` SHA + artifact SHA-256),
  re-verifies ALL 7 security gates and immutable single-use ``ReleaseApprovalRecord``
  immediately before activation, and re-verifies post-operation ``active.json`` SHA,
  post-release health, and incident state.
- Automatically creates an ``OpsAlert`` and delivers audited notifications on any failed
  or blocked execution.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import selectors
import time
import shlex
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from apps.ops_center.models import (
    OpsAlert,
    OpsAutomationConfig,
    OpsOperationJob,
    ReleaseBuildRequest,
    ReleaseCandidate,
)
from apps.ops_center.progress import JobProgress, phase_code
from apps.ops_center.services import ci_integration, notifications, portable_intake
from apps.ops_center.services import engine_adapter as engine

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None  # type: ignore

ALLOWLISTED_JOB_TYPES = frozenset(
    {
        OpsOperationJob.JOB_HEALTH_PROBE,
        OpsOperationJob.JOB_BACKUP_RUN,
        OpsOperationJob.JOB_BACKUP_VERIFY,
        OpsOperationJob.JOB_RESTORE_DRILL,
        OpsOperationJob.JOB_RETENTION_PLAN,
        OpsOperationJob.JOB_PIN_SET,
        OpsOperationJob.JOB_UNPIN_SET,
        OpsOperationJob.JOB_CI_REFRESH,
        OpsOperationJob.JOB_CI_DISCOVER,
    OpsOperationJob.JOB_PORTABLE_IMPORT,
        OpsOperationJob.JOB_RELEASE_STAGE,
        OpsOperationJob.JOB_RELEASE_ACTIVATE,
        OpsOperationJob.JOB_RELEASE_ROLLBACK,
        OpsOperationJob.JOB_SCHEDULER_APPLY,
    }
)


# Real engine operations are long-running: a full backup with isolated restore reads and restores the whole repository
# (rastisi_backup.py allows its own restic steps up to 4-6 hours) and an activation includes migrations and health waits.
# A flat 300 s limit killed every genuine run, so each job type gets a limit above its engine's own timeouts and the
# stale-job reconciler waits for that limit plus a grace period before declaring a worker dead.
DEFAULT_JOB_TIMEOUT_SECONDS = 300
JOB_TIMEOUT_SECONDS = {
    OpsOperationJob.JOB_HEALTH_PROBE: 120,
    OpsOperationJob.JOB_BACKUP_RUN: 8 * 3600,
    OpsOperationJob.JOB_BACKUP_VERIFY: 8 * 3600,
    OpsOperationJob.JOB_RESTORE_DRILL: 8 * 3600,
    OpsOperationJob.JOB_RETENTION_PLAN: 2 * 3600,
    OpsOperationJob.JOB_PIN_SET: 300,
    OpsOperationJob.JOB_UNPIN_SET: 300,
    OpsOperationJob.JOB_CI_REFRESH: 600,
    OpsOperationJob.JOB_CI_DISCOVER: 900,
    OpsOperationJob.JOB_RELEASE_STAGE: 3600,
    OpsOperationJob.JOB_RELEASE_ACTIVATE: 2 * 3600,
    OpsOperationJob.JOB_RELEASE_ROLLBACK: 3600,
    OpsOperationJob.JOB_SCHEDULER_APPLY: 300,
}
STALE_GRACE_SECONDS = 15 * 60
HEARTBEAT_PULSE_SECONDS = 20
RUN_ID_RE = re.compile(r"^\d{8}T\d{6}Z-(?:[0-9a-f]{8}|[0-9a-f]{32})$")
RESUME_CATEGORY = "resume_after_restart"


def job_timeout_seconds(job_type: str) -> int:
    return JOB_TIMEOUT_SECONDS.get(job_type, DEFAULT_JOB_TIMEOUT_SECONDS)


def _get_configured_runner_token() -> str:
    return str(
        getattr(settings, "RASTISI_OPS_RUNNER_TOKEN", None)
        or os.environ.get("RASTISI_OPS_RUNNER_TOKEN", "")
    ).strip()


def _parse_simple_env_file(path: Path) -> dict[str, str] | None:
    values: dict[str, str] = {}
    try:
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            values[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        return None
    return values


def check_independent_authorization_available(
    *,
    allowed_signers_path: Path | None = None,
    signer_socket_path: Path | None = None,
    owner_signer_env_path: Path | None = None,
    admin_socket_path: Path | None = None,
    force_check: bool = False,
) -> tuple[bool, str]:
    """Fail-closed worker startup check verifying an independent authorization path is available.

    In local preview or non-gate transport mode (unit tests), returns (True, "skipped").
    In production gate transport mode, verifies:
    - Owner-signer configuration file exists, is not a symlink, and is readable.
    - Root-controlled owner_release_allowed_signers trust file and its parent directories have
      safe ownership and permissions (root-owned, not group/world writable, no symlinks),
      and contain a single rastisi-owner entry.
    - RASTISI_OWNER_AUTH_METHODS is explicitly configured and RASTISI_OWNER_AUTH_DEFAULT_METHOD
      (if set) is one of the enabled methods.
    - Independent owner signer web socket exists, is responsive to a live status RPC, and
      reports at least one configured authentication method genuinely ready.
    - Never touches or traverses the root-only admin socket directory (/run/rastisi-owner-signer-admin,
      mode 0700), which is intentionally inaccessible to the rastisi-ops worker account.
    """
    import stat as _stat
    from apps.ops_center.services import owner_signer_client

    paths = engine.get_state_paths()
    if not force_check and (paths.get("is_preview") or not engine.is_gate_transport()):
        return True, "preview_or_non_gate"

    env_path = owner_signer_env_path or Path(os.environ.get("RASTISI_OWNER_SIGNER_ENV_FILE", "/etc/rastisi/owner-signer.env"))
    if env_path.is_symlink() or not env_path.is_file():
        return False, f"فایل پیکربندی سرویس امضای مالک یافت نشد یا ناامن است: {env_path}"
    env_vals = _parse_simple_env_file(env_path)
    if env_vals is None or not env_vals:
        return False, f"خواندن فایل پیکربندی سرویس امضای مالک ناموفق بود یا خالی است: {env_path}"

    raw_methods = (
        env_vals.get("RASTISI_OWNER_AUTH_METHODS")
        or os.environ.get("RASTISI_OWNER_AUTH_METHODS")
        or ""
    ).strip()
    if not raw_methods:
        return False, "سیاست روش‌های مجاز تأیید مالک (RASTISI_OWNER_AUTH_METHODS) پیکربندی نشده است."
    methods: list[str] = []
    for tok in raw_methods.split(","):
        name = tok.strip().lower()
        if name not in ("ssh", "webauthn") or name in methods:
            return False, "سیاست روش‌های مجاز تأیید مالک (RASTISI_OWNER_AUTH_METHODS) نامعتبر است."
        methods.append(name)
    if not methods:
        return False, "هیچ روش مستقل تأیید مالکی در سیاست سرور فعال نیست."

    default_method = (
        env_vals.get("RASTISI_OWNER_AUTH_DEFAULT_METHOD")
        or os.environ.get("RASTISI_OWNER_AUTH_DEFAULT_METHOD")
        or ""
    ).strip().lower()
    if default_method and default_method not in methods:
        return False, f"روش پیش‌فرض تأیید مالک ({default_method}) در لیست روش‌های مجاز نیست."

    signers_path = allowed_signers_path or Path(
        env_vals.get("RASTISI_OWNER_ALLOWED_SIGNERS")
        or os.environ.get("RASTISI_OWNER_ALLOWED_SIGNERS")
        or "/etc/rastisi/owner_release_allowed_signers"
    )
    if signers_path.is_symlink() or not signers_path.is_file():
        return False, f"فایل اعتماد امضاکننده مستقل مالک یافت نشد یا ناامن است: {signers_path}"
    try:
        if signers_path.resolve() != signers_path:
            return False, f"مسیر فایل اعتماد امضاکننده مستقل دارای پیوند نمادین است: {signers_path}"
        test_sandbox_mode = (
            os.environ.get("RASTISI_OWNER_GRANT_TEST") == "1"
            and os.environ.get("RASTISI_ALLOW_ROOT_FOR_TESTS") == "1"
        )
        if test_sandbox_mode:
            expected_uid = os.geteuid()
            paths_to_check = (signers_path, signers_path.parent)
        else:
            expected_uid = 0
            paths_to_check = (signers_path, *signers_path.parents)
        for p in paths_to_check:
            p_info = p.stat()
            if p_info.st_uid != expected_uid or (p_info.st_mode & 0o022):
                return False, f"مالکیت یا مجوز دسترسی مسیر اعتماد امضاکننده مستقل ناامن است: {p}"
        entries = [
            ln.strip().split()
            for ln in signers_path.read_text(encoding="utf-8").splitlines()
            if ln.strip() and not ln.lstrip().startswith("#")
        ]
        principals = [parts for parts in entries if parts[0] == "rastisi-owner" and len(parts) >= 3]
        if len(principals) != 1:
            return False, "ورودی کلید عمومی rastisi-owner در فایل اعتماد معتبر نیست."
    except OSError as exc:
        return False, f"خواندن فایل اعتماد امضاکننده مستقل ناموفق بود: {exc}"

    sock_path = signer_socket_path or Path(
        env_vals.get("RASTISI_OWNER_SIGNER_SOCKET")
        or os.environ.get("RASTISI_OWNER_SIGNER_SOCKET")
        or "/run/rastisi-owner-signer/control.sock"
    )
    try:
        st_sock = sock_path.lstat()
    except OSError:
        return False, f"سوکت سرویس مستقل امضای مالک در دسترس نیست: {sock_path}"
    if _stat.S_ISLNK(st_sock.st_mode) or not _stat.S_ISSOCK(st_sock.st_mode):
        return False, f"مسیر سوکت سرویس امضای مالک نامعتبر است: {sock_path}"

    try:
        signer_status = owner_signer_client.get_signer_status(socket_path=sock_path)
    except owner_signer_client.OwnerSignerError as exc:
        return False, f"سرویس مستقل امضای مالک پاسخگو نیست: {exc}"

    ssh_ready = ("ssh" in methods) and bool(signer_status.get("ssh_enabled")) and bool(signer_status.get("ssh_ready"))
    webauthn_ready = ("webauthn" in methods) and bool(signer_status.get("webauthn_enabled")) and bool(signer_status.get("webauthn_ready"))
    if not signer_status.get("any_method_ready") or not (ssh_ready or webauthn_ready):
        if methods == ["ssh"]:
            return False, "روش تأیید SSH تنها روش مجاز است اما در سرویس امضای مالک آماده به کار نیست."
        return False, "هیچ روش مستقل تأیید مالکی (SSH یا WebAuthn) در سرویس امضا آماده به کار نیست."

    # Intentionally do NOT inspect or traverse admin_socket_path / /run/rastisi-owner-signer-admin:
    # the worker runs as rastisi-ops and must never require access to the 0700 root-only admin socket directory.
    _ = admin_socket_path
    return True, f"methods={','.join(methods)}"


def authenticate_runner(provided_token: str) -> bool:
    expected = _get_configured_runner_token()
    if not expected or not provided_token:
        return False
    return secrets.compare_digest(expected, provided_token)


def write_runner_heartbeat(
    worker_id: str,
    *,
    status: str = "idle",
    current_job_id: int | None = None,
) -> Path | None:
    """Persist runner liveness metadata so the UI can distinguish live vs stale workers.

    The file lives in the worker's own writable runtime directory (``engine.get_runtime_dir``). The release state
    directory is read-only for the application user in production, so the previous location could never be written.
    """
    hb_path = engine.get_runtime_dir() / "runner_heartbeat.json"
    payload = {
        "worker_id": worker_id[:120],
        "status": status,
        "current_job_id": current_job_id,
        "pid": os.getpid(),
        "updated_at": timezone.now().isoformat(),
    }
    tmp_name = ""
    try:
        hb_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".hb-", suffix=".tmp", dir=str(hb_path.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            if os.name == "posix":
                os.fchmod(fh.fileno(), 0o640)
            json.dump(payload, fh, indent=2, ensure_ascii=False)
        os.replace(tmp_name, hb_path)
        return hb_path
    except OSError:
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        return None


class _HeartbeatPulse:
    """Refresh the heartbeat while a long engine command runs, so a healthy worker never looks dead."""

    def __init__(self, worker_id: str, job_id: int | None):
        self._worker_id = worker_id or "worker"
        self._job_id = job_id
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="ops-heartbeat", daemon=True)

    def _run(self) -> None:
        while not self._stop.wait(HEARTBEAT_PULSE_SECONDS):
            write_runner_heartbeat(self._worker_id, status="running", current_job_id=self._job_id)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join(timeout=5)
        return False


def _fail_orphaned_job(job: OpsOperationJob, category: str, summary: str) -> OpsOperationJob:
    job.status = OpsOperationJob.STATUS_FAILED
    job.error_category = category
    job.summary = summary[:250]
    steps = list(job.steps_json or [])
    steps.append(engine._step("بازیابی عملیات متوقف\u200cشده", "failed", job.summary))
    job.steps_json = steps
    job.progress_percent = 0
    job.finished_at = timezone.now()
    job.save(update_fields=["status", "error_category", "summary", "steps_json", "progress_percent", "finished_at"])
    _record_failure_alert(job, job.summary)
    return job


def reconcile_stale_jobs(*, max_age_minutes: int | None = None) -> list[OpsOperationJob]:
    """Recover crashed/interrupted ``running`` jobs.

    ``max_age_minutes`` forces one cutoff for every job (used by tests and manual recovery). By default each job type
    gets its own limit: the engine timeout for that type plus ``STALE_GRACE_SECONDS``. A long but healthy backup must
    never be declared dead after 30 minutes.
    """
    now = timezone.now()
    recovered: list[OpsOperationJob] = []
    with transaction.atomic():
        for job in OpsOperationJob.objects.select_for_update().filter(
            status=OpsOperationJob.STATUS_RUNNING, claimed_at__isnull=False
        ):
            if max_age_minutes is not None:
                limit_minutes = int(max_age_minutes)
            else:
                limit_minutes = (job_timeout_seconds(job.job_type) + STALE_GRACE_SECONDS) // 60
            if job.claimed_at >= now - timedelta(minutes=limit_minutes):
                continue
            _fail_orphaned_job(
                job,
                "runner_crash_timeout",
                f"عملیات به دلیل قطع یا توقف غیرمنتظره اجراکننده (بیش از {limit_minutes} دقیقه بدون پاسخ) "
                "به عنوان ناموفق بازیابی شد.",
            )
            recovered.append(job)
    return recovered


def _claimed_by_dead_local_process(job: OpsOperationJob) -> bool:
    """True only when the claiming worker ran on THIS host and its process no longer exists."""
    host, _, pid_text = (job.claimed_by or "").rpartition(":")
    if host != socket.gethostname() or not pid_text.isdigit() or int(pid_text) == os.getpid():
        return False
    try:
        os.kill(int(pid_text), 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


def recover_orphaned_jobs() -> list[OpsOperationJob]:
    """Called once when a worker starts, before it claims anything.

    A ``running`` job whose worker process is gone can never finish by itself. Waiting hours for the stale-job timeout
    would block the whole queue. A release activation whose approval was already consumed is re-attached (the gate run
    id is deterministic, so the same detached engine run is resumed, never started twice). Everything else is failed
    with an alert and must be re-queued by an operator.
    """
    handled: list[OpsOperationJob] = []
    with transaction.atomic():
        for job in OpsOperationJob.objects.select_for_update().filter(status=OpsOperationJob.STATUS_RUNNING):
            if not _claimed_by_dead_local_process(job):
                continue
            appr = job.approval_record
            recorded_run = _engine_run_recorded(job)
            can_resume_activate = (
                job.job_type == OpsOperationJob.JOB_RELEASE_ACTIVATE
                and _release_transport() == "gate"
                and appr is not None
                and appr.consumed_at is not None
                and bool(recorded_run)
            )
            can_resume_rollback = (
                job.job_type == OpsOperationJob.JOB_RELEASE_ROLLBACK
                and _release_transport() == "gate"
                and bool(recorded_run)
                and bool(job.owner_grant_run_id)
                and recorded_run == job.owner_grant_run_id
            )
            if can_resume_activate or can_resume_rollback:
                job.status = OpsOperationJob.STATUS_QUEUED
                job.error_category = RESUME_CATEGORY
                steps = list(job.steps_json or [])
                steps.append(engine._step("اتصال دوباره به اجرای جداشدهٔ موتور انتشار", "pending", "resume_after_restart"))
                job.steps_json = steps
                job.claim_token = None
                job.save(update_fields=["status", "error_category", "steps_json", "claim_token"])
            else:
                _fail_orphaned_job(
                    job,
                    "runner_restart",
                    "اجراکننده در میانهٔ عملیات متوقف شد؛ عملیات ناموفق ثبت شد و باید دستی دوباره در صف قرار گیرد.",
                )
            handled.append(job)
    return handled


def _acquire_file_lock(lock_path: Path):
    if fcntl is None:
        return None
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(str(lock_path), "a+", encoding="utf-8")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return False
    return fh


def _release_file_lock(fh) -> None:
    if fh is None or fh is False:
        return
    try:
        if fcntl is not None:
            fcntl.flock(fh, fcntl.LOCK_UN)
    finally:
        fh.close()


def claim_next_queued_job(*, worker_id: str, runner_token: str) -> OpsOperationJob | None:
    """Atomically claim the oldest ``queued_for_runner`` job with durable locking."""
    if not authenticate_runner(runner_token):
        raise PermissionError("Invalid or missing runner authentication token.")

    write_runner_heartbeat(worker_id, status="polling")

    with transaction.atomic():
        if OpsOperationJob.objects.select_for_update().filter(
            status=OpsOperationJob.STATUS_RUNNING
        ).exists():
            return None

        job = (
            OpsOperationJob.objects.select_for_update()
            .filter(
                status=OpsOperationJob.STATUS_QUEUED,
                job_type__in=ALLOWLISTED_JOB_TYPES,
            )
            .order_by("created_at", "id")
            .first()
        )
        if job is None:
            write_runner_heartbeat(worker_id, status="idle")
            return None

        job.status = OpsOperationJob.STATUS_RUNNING
        job.claim_token = uuid.uuid4().hex
        job.claimed_by = worker_id[:120]
        job.claimed_at = timezone.now()
        job.started_at = job.started_at or timezone.now()
        job.progress_percent = 0
        steps = list(job.steps_json or [])
        steps.append(engine._step("دریافت و قفل‌گذاری عملیات توسط اجراکننده مجاز", "running", worker_id))
        job.steps_json = steps
        job.save(
            update_fields=[
                "status",
                "claim_token",
                "claimed_by",
                "claimed_at",
                "started_at",
                "progress_percent",
                "steps_json",
            ]
        )
        write_runner_heartbeat(worker_id, status="running", current_job_id=job.pk)
        return job


def _run_allowlisted_command(
    argv: list[str], *, timeout: int = DEFAULT_JOB_TIMEOUT_SECONDS, extra_env: dict[str, str] | None = None,
    input_data: str | None = None, on_phase=None
) -> tuple[int, str, str]:
    """Run an explicit allowlisted argv list with shell=False and scrubbed output.

    The child gets its own session so that, on timeout, the whole process group (restic, pg_dump, ...) is killed and not just
    the Python wrapper. Exit code 124 is returned for a timeout, as in coreutils ``timeout``.
    """
    env = os.environ.copy()
    for key in ("RASTISI_BACKUP_CONF", "RASTISI_DEPLOY_CONF", "RASTISI_ALLOW_ROOT_FOR_TESTS"):
        val = getattr(settings, key, None)
        if val:
            env[key] = str(val)
    if extra_env:
        env.update(extra_env)
    proc = subprocess.Popen(
        argv,
        shell=False,
        stdin=subprocess.PIPE if input_data is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=False,
        env=env,
        start_new_session=True,
    )
    # Pipes are drained concurrently. Keep only a bounded, complete-line tail;
    # never persist partial lines (which might split a credential across reads).
    # Windows has no selectable anonymous pipes; the isolated Windows preview
    # retains the old communicate path, without claiming live engine telemetry.
    raw_input = input_data.encode("utf-8") if input_data is not None else None
    if os.name == "nt" or on_phase is None:
        try:
            out, err = proc.communicate(input=raw_input, timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_command_group(proc)
            out, err = proc.communicate()
            err += f"\nتوقف اجباری: زمان اجرا از {timeout} ثانیه فراتر رفت.".encode()
            return 124, engine.sanitize_log(out.decode("utf-8", "replace")), engine.sanitize_log(err.decode("utf-8", "replace"))
        return proc.returncode, engine.sanitize_log(out.decode("utf-8", "replace")), engine.sanitize_log(err.decode("utf-8", "replace"))

    tails = {"out": _CommandTail(on_phase), "err": _CommandTail(on_phase)}
    deadline = time.monotonic() + timeout
    timed_out = False
    try:
        with selectors.DefaultSelector() as selector:
            for pipe, name in ((proc.stdout, "out"), (proc.stderr, "err")):
                selector.register(pipe, selectors.EVENT_READ, name)
            if proc.stdin is not None:
                # The only stdin contract here is the bounded backup bridge JSON.
                # Use nonblocking writes as well so stdin cannot stall the deadline.
                os.set_blocking(proc.stdin.fileno(), False)
                if raw_input:
                    selector.register(proc.stdin, selectors.EVENT_WRITE, "in")
                else:
                    proc.stdin.close()
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    timed_out = True
                    break
                for key, _ in selector.select(min(remaining, 0.25)):
                    if key.data == "in":
                        try:
                            n = os.write(key.fd, raw_input[:4096])
                            raw_input = raw_input[n:]
                        except BrokenPipeError:
                            raw_input = b""
                        except BlockingIOError:
                            continue
                        if not raw_input:
                            selector.unregister(key.fileobj)
                            key.fileobj.close()
                    else:
                        chunk = os.read(key.fd, 8192)
                        if chunk:
                            tails[key.data].feed(chunk)
                        else:
                            selector.unregister(key.fileobj)
            if not timed_out:
                try:
                    proc.wait(timeout=max(0, deadline - time.monotonic()))
                except subprocess.TimeoutExpired:
                    timed_out = True
    finally:
        if timed_out or proc.poll() is None:
            _kill_command_group(proc)
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            if pipe is not None:
                pipe.close()
        proc.wait()
    out, err = tails["out"].text(), tails["err"].text()
    if timed_out:
        err += f"\nتوقف اجباری: زمان اجرا از {timeout} ثانیه فراتر رفت."
    return 124 if timed_out else proc.returncode, out, err


def _kill_command_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (AttributeError, ProcessLookupError, PermissionError):
        proc.kill()


class _CommandTail:
    MAX_LINE = 16384
    MAX_TAIL = 131072

    def __init__(self, on_phase):
        self.on_phase = on_phase
        self.pending = b""
        self.discard = False
        self.tail = ""
        self.truncated = False

    def feed(self, chunk):
        parts = chunk.split(b"\n")
        for i, part in enumerate(parts):
            if not self.discard:
                if len(self.pending) + len(part) > self.MAX_LINE:
                    self.pending = b""
                    self.discard = True
                else:
                    self.pending += part
            if i < len(parts) - 1:
                if self.discard:
                    self._append("[oversized output line omitted]")
                else:
                    line = self.pending.decode("utf-8", "replace").rstrip("\r")
                    code = phase_code(line)
                    if code:
                        self.on_phase(code)
                    self._append(engine.sanitize_log(line))
                self.pending = b""
                self.discard = False

    def _append(self, line):
        self.tail += line + "\n"
        if len(self.tail) > self.MAX_TAIL:
            self.truncated = True
            self.tail = self.tail[len(self.tail) - self.MAX_TAIL:].partition("\n")[2]

    def text(self):
        # An unterminated tail is not a trusted complete event. Preserve no
        # partial credential or oversized line in the audit tail.
        if self.pending or self.discard:
            self._append("[incomplete output line omitted]")
        if self.truncated:
            marker = "[earlier output truncated]\n"
            return marker + self.tail[-(self.MAX_TAIL - len(marker)):].partition("\n")[2]
        return self.tail


def _resolve_engine_bin(setting_name: str, env_name: str, default_path: str) -> Path:
    raw = getattr(settings, setting_name, None) or os.environ.get(env_name) or default_path
    return Path(str(raw))


def _record_failure_alert(job: OpsOperationJob, detail: str) -> OpsAlert:
    alert = OpsAlert.objects.create(
        code=f"runner-job-{job.pk}",
        severity=OpsAlert.SEVERITY_CRITICAL
        if job.job_type in (OpsOperationJob.JOB_RELEASE_ACTIVATE, OpsOperationJob.JOB_RELEASE_ROLLBACK)
        else OpsAlert.SEVERITY_WARNING,
        source=OpsAlert.SOURCE_RELEASE
        if "release" in job.job_type
        else OpsAlert.SOURCE_BACKUP,
        title=f"عملیات #{job.pk} ({job.get_job_type_display()}) ناموفق یا مسدود شد",
        detail=engine.sanitize_log(detail)[:500],
        status=OpsAlert.STATUS_ACTIVE,
        related_job=job,
        fault_key=f"job:{job.job_type}:{job.pk}",
    )
    notifications.deliver_alert_notification(alert)
    return alert


def _verify_live_github_release(cand: ReleaseCandidate) -> None:
    """For the isolated production gate, do not trust candidate fields in the writable application DB alone."""
    cfg = OpsAutomationConfig.get_solo()
    if cand.is_superseded_by_repo_change:
        raise PermissionError("Candidate was superseded by a repository identity change")
    try:
        trusted_anchor = ci_integration._trusted_server_repo_id(required_in_production=True)
    except ci_integration.TrustedRepoAnchorError as exc:
        raise PermissionError(str(exc)) from None
    if trusted_anchor is not None and (cand.ci_repo_id != trusted_anchor or (cfg.ci_repo_id and cfg.ci_repo_id != trusted_anchor)):
        raise PermissionError("Repository ID does not match trusted server anchor (RASTISI_TRUSTED_GITHUB_REPO_ID)")
    if cfg.ci_repo_id and cand.ci_repo_id and cand.ci_repo_id != cfg.ci_repo_id:
        raise PermissionError("Candidate GitHub repository ID does not match active automation config")
    effective_repo_id = trusted_anchor or cand.ci_repo_id or cfg.ci_repo_id
    repo = (cfg.ci_repo_slug or "").strip()
    if not repo:
        raise PermissionError("Repository slug is not configured in OpsAutomationConfig")
    payload, reason = ci_integration.fetch_release_candidate_evidence(
        repo,
        cand.target_sha,
        expected_source_sha=cand.source_sha,
        expected_repo_id=effective_repo_id,
        expected_artifact_sha256=cand.artifact_sha256,
        expected_run_id=cand.ci_run_id,
        expected_run_attempt=cand.ci_run_attempt,
        expected_artifact_name=cand.artifact_name,
    )
    if not payload:
        raise PermissionError("Live GitHub candidate evidence unavailable: " + reason[:180])
    result = ci_integration.verify_ci_evidence_payload(
        payload,
        expected_source_sha=cand.source_sha,
        expected_target_sha=cand.target_sha,
        expected_artifact_sha256=cand.artifact_sha256,
        expected_repo_slug=repo,
        expected_repo_id=effective_repo_id,
        expected_run_id=cand.ci_run_id,
        expected_run_attempt=cand.ci_run_attempt,
        expected_artifact_name=cand.artifact_name,
    )
    if (
        not result["ok"]
        or result["run_id"] != cand.ci_run_id
        or (cand.ci_run_attempt and result.get("run_attempt") and result["run_attempt"] != cand.ci_run_attempt)
        or result["migration_level"] != cand.migration_level
        or result["migration_report_sha256"] != cand.migration_report_sha256
    ):
        raise PermissionError("Live GitHub run, artifact or migration evidence differs from the queued candidate")


def _verify_release_source(cand: ReleaseCandidate) -> None:
    """Verify candidate authenticity via the active host-controlled release source profile."""
    if portable_intake.candidate_uses_portable(cand):
        portable_intake.verify_candidate_portable_bundle_authoritative(cand)
        return
    if portable_intake.is_portable_mode():
        raise PermissionError("Direct GitHub release disabled by host policy")
    _verify_live_github_release(cand)


def _verify_staged_release_metadata(cand: ReleaseCandidate) -> tuple[bool, str, str]:
    """Verify staged ``releases/<release_id>/release.json`` matches exact SHA and artifact SHA-256."""
    rel_id = (cand.release_id or "").strip()
    if not rel_id:
        return False, "شناسه انتشار مرحله‌بندی‌شده (release_id) روی کاندید مشخص نشده است.", ""
    paths = engine.get_state_paths()
    meta = engine._read_release_meta(paths["release_state_dir"], rel_id)
    if not meta:
        return False, f"فایل release.json برای نسخه مرحله‌بندی‌شده {rel_id} یافت نشد.", rel_id
    staged_sha = str(meta.get("sha") or "")
    staged_artifact = str(meta.get("artifact_sha256") or meta.get("sha256") or "")
    if staged_sha != cand.target_sha:
        return False, f"SHA موجود در release.json ({staged_sha[:12]}) با target_sha کاندید منطبق نیست.", rel_id
    if not staged_artifact or staged_artifact != cand.artifact_sha256:
        return False, "اثرانگشت artifact_sha256 در release.json با کاندید انتشار منطبق نیست.", rel_id
    staged_portable = meta.get("release_source") == "portable_bundle"
    if staged_portable != portable_intake.candidate_uses_portable(cand):
        return False, "staged release proof source differs from candidate", rel_id
    if staged_portable and (meta.get("receipt_sha256") != cand.receipt_sha256
            or meta.get("portable_bundle_sha256") != cand.portable_bundle_sha256
            or meta.get("repository_id") != cand.ci_repo_id
            or meta.get("ci_run_attempt") != cand.ci_run_attempt):
        return False, "staged portable proof binding differs from candidate", rel_id
    return True, "ok", rel_id


def _release_transport() -> str:
    """``direct``: run ``rastisi_release.py`` itself (isolated tests, preview, a deploy-user worker).
    ``gate``: production. The worker is the unprivileged application user and reaches the release engine ONLY through the
    existing forced-command gate (``rastisi_gate.py``) via a root-owned sudo bridge, exactly like the GitHub deploy key.
    The gate's verb allowlist keeps flags such as ``--skip-backup-check-ack`` unreachable and its run ids make a restarted
    worker resume the same detached engine run instead of starting a second one."""
    raw = getattr(settings, "RASTISI_RELEASE_TRANSPORT", None) or os.environ.get("RASTISI_RELEASE_TRANSPORT", "direct")
    return "gate" if str(raw).strip().lower() == "gate" else "direct"


def _release_engine_paths() -> tuple[Path, dict[str, str]]:
    """Return (executable the argv starts with, extra env) for the configured transport."""
    if _release_transport() == "gate":
        client = _resolve_engine_bin("RASTISI_GATE_CLIENT", "RASTISI_GATE_CLIENT", "/usr/local/lib/rastisi/remote_client.py")
        shim = _resolve_engine_bin("RASTISI_GATE_SHIM", "RASTISI_GATE_SHIM", "/usr/local/lib/rastisi/local_gate_ssh.py")
        env = {"RASTISI_SSH": shlex.join([sys.executable, str(shim)])}
        return (client if shim.is_file() else shim), env
    return _resolve_engine_bin("RASTISI_RELEASE_BIN", "RASTISI_RELEASE_BIN", "/usr/local/lib/rastisi/rastisi_release.py"), {}


def _activation_run_id(job: OpsOperationJob, approval) -> str:
    """Exact signed owner-grant run id (or deterministic fallback for legacy unit tests)."""
    explicit = (getattr(job, "owner_grant_run_id", "") or "").strip()
    if explicit and RUN_ID_RE.fullmatch(explicit):
        return explicit
    digest = hashlib.sha256(f"rastisi-ops-activate:{job.pk}:{approval.approval_nonce}".encode("utf-8")).hexdigest()[:32]
    return f"19700101T000000Z-{digest}"


def _rollback_run_id(job: OpsOperationJob) -> str:
    """Exact signed owner-grant run id required for production gate rollbacks."""
    explicit = (getattr(job, "owner_grant_run_id", "") or "").strip()
    if explicit and RUN_ID_RE.fullmatch(explicit):
        return explicit
    return ""


ENGINE_RUN_STEP = "ENGINE_RUN"


def _engine_run_recorded(job: OpsOperationJob) -> str:
    for step in job.steps_json or []:
        if isinstance(step, dict) and step.get("title") == ENGINE_RUN_STEP and RUN_ID_RE.fullmatch(str(step.get("detail") or "")):
            return str(step["detail"])
    return ""


RELEASE_ID_LINE_RE = re.compile(r"^(?:\d{8}T\d{6}Z-[0-9a-f]{12}|legacy-[0-9a-f]{12})$")


def build_backup_argv(backup_bin: Path, job: OpsOperationJob) -> list[str]:
    """Build exact allowlisted argv matching ``deploy/backup/rastisi_backup.py`` CLI parser."""
    argv = [sys.executable, str(backup_bin)]
    if job.job_type == OpsOperationJob.JOB_BACKUP_RUN:
        argv += ["run", "--with-restore-drill"]
    elif job.job_type == OpsOperationJob.JOB_BACKUP_VERIFY:
        argv += ["verify"]
        if job.backup_set_id:
            argv += ["--set-id", job.backup_set_id]
    elif job.job_type == OpsOperationJob.JOB_RESTORE_DRILL:
        argv += ["restore-drill"]
        if job.backup_set_id:
            argv += ["--set-id", job.backup_set_id]
    elif job.job_type == OpsOperationJob.JOB_RETENTION_PLAN:
        # ``retention`` defaults to plan-only; NEVER pass --apply
        argv += ["retention"]
    elif job.job_type == OpsOperationJob.JOB_PIN_SET:
        if not job.backup_set_id:
            raise ValueError("backup_set_id برای سنجاق الزامی است.")
        argv += ["pin", job.backup_set_id]
    elif job.job_type == OpsOperationJob.JOB_UNPIN_SET:
        if not job.backup_set_id:
            raise ValueError("backup_set_id برای لغو سنجاق الزامی است.")
        argv += ["unpin", job.backup_set_id]
    else:
        raise ValueError(f"Unsupported backup job_type: {job.job_type}")
    return argv


def execute_claimed_job(
    job: OpsOperationJob,
    *,
    runner_token: str,
    lock_file: Path | None = None,
) -> OpsOperationJob:
    """Execute a claimed job using allowlisted real engine invocations with live gate re-verification."""
    if not authenticate_runner(runner_token):
        raise PermissionError("Invalid or missing runner authentication token.")
    if not job.claim_token or not OpsOperationJob.objects.filter(
        pk=job.pk, status=OpsOperationJob.STATUS_RUNNING, claim_token=job.claim_token,
    ).exists():
        raise PermissionError("Job is not owned by this current running claim.")
    if job.job_type not in ALLOWLISTED_JOB_TYPES:
        job.status = OpsOperationJob.STATUS_BLOCKED
        job.error_category = "disallowed_job_type"
        job.summary = f"نوع عملیات غیرمجاز رد شد: {job.job_type}"
        job.finished_at = timezone.now()
        job.progress_percent = 0
        job.save()
        _record_failure_alert(job, job.summary)
        return job

    fh = None
    if lock_file is not None:
        fh = _acquire_file_lock(lock_file)
        if fh is False:
            job.status = OpsOperationJob.STATUS_QUEUED
            OpsOperationJob.objects.filter(pk=job.pk, status=OpsOperationJob.STATUS_RUNNING, claim_token=job.claim_token).update(status=job.status)
            return job

    steps = list(job.steps_json or [])
    logs = [job.log_text] if job.log_text else []
    progress = JobProgress.for_runner(job, steps)
    progress.report("worker.prepare")
    timeout = job_timeout_seconds(job.job_type)
    pulse = _HeartbeatPulse(job.claimed_by or "worker", job.pk)
    pulse.__enter__()

    try:
        if job.job_type == OpsOperationJob.JOB_HEALTH_PROBE:
            health = engine.read_system_health()
            ok = health["overall_status"] == "verified"
            steps.append(engine._step("پایش سلامت واقعی", health["overall_status"], health["evidence_msg"]))
            job.status = OpsOperationJob.STATUS_VERIFIED if ok else OpsOperationJob.STATUS_FAILED
            job.summary = f"پایش سلامت اجراکننده: {health['overall_status']}"

        elif job.job_type == OpsOperationJob.JOB_CI_REFRESH:
            if portable_intake.is_portable_mode():
                job.status = OpsOperationJob.STATUS_BLOCKED
                job.error_category = "github_disabled_in_portable_mode"
                job.summary = "در حالت بسته قابل حمل (portable_bundle)، همگام‌سازی مستقیم با GitHub غیرفعال است."
                steps.append(engine._step("بررسی پروفایل منبع انتشار", "failed", "portable_bundle"))
                job.steps_json = steps
                job.finished_at = timezone.now()
                job.save(update_fields=["status", "error_category", "summary", "steps_json", "finished_at"])
                return job
            cand = job.release_candidate
            if cand is None:
                raise ValueError("کاندید انتشار برای همگام‌سازی CI مشخص نشده است.")
            res = ci_integration.sync_candidate_ci(cand)
            steps.append(engine._step("همگام‌سازی شواهد معتبر CI", res["ci_status"], res["summary"]))
            job.status = OpsOperationJob.STATUS_VERIFIED if res["ok"] else OpsOperationJob.STATUS_FAILED
            job.summary = res["summary"][:250]

        elif job.job_type == OpsOperationJob.JOB_CI_DISCOVER:
            if portable_intake.is_portable_mode():
                job.status = OpsOperationJob.STATUS_BLOCKED
                job.error_category = "github_disabled_in_portable_mode"
                job.summary = "در حالت بسته قابل حمل (portable_bundle)، کشف خودکار از GitHub غیرفعال است؛ بسته را از لپ‌تاپ مالک ارسال کنید."
                steps.append(engine._step("بررسی پروفایل منبع انتشار", "failed", "portable_bundle"))
                job.steps_json = steps
                job.finished_at = timezone.now()
                job.save(update_fields=["status", "error_category", "summary", "steps_json", "finished_at"])
                return job
            res = ci_integration.discover_github_candidates(actor=job.triggered_by)
            steps.append(engine._step("کشف خودکار کاندیدهای انتشار", "verified" if res["ok"] else "failed", res["message"]))
            job.status = OpsOperationJob.STATUS_VERIFIED if res["ok"] else OpsOperationJob.STATUS_FAILED
            job.summary = res["message"][:250]

        elif job.job_type == OpsOperationJob.JOB_PORTABLE_IMPORT:
            progress.report("worker.verify")
            res = portable_intake.process_portable_bundle_import(job)
            steps.append(engine._step("راستی‌آزمایی رمزنگاری بسته قابل حمل", "verified" if res["ok"] else "failed", res["message"]))
            job.status = OpsOperationJob.STATUS_VERIFIED if res["ok"] else OpsOperationJob.STATUS_BLOCKED
            if not res["ok"]:
                job.error_category = "portable_bundle_rejected"
                _record_failure_alert(job, res["message"])
            job.summary = res["message"][:250]

        elif job.job_type == OpsOperationJob.JOB_SCHEDULER_APPLY:
            res = engine.apply_scheduler_state(actor=job.triggered_by)
            steps.append(engine._step("اعمال و بازخوانی وضعیت زمان‌بند", "verified" if res["ok"] else "failed", res["message"]))
            job.status = OpsOperationJob.STATUS_VERIFIED if res["ok"] else OpsOperationJob.STATUS_FAILED
            job.summary = res["message"][:250]

        elif job.job_type in (
            OpsOperationJob.JOB_BACKUP_RUN,
            OpsOperationJob.JOB_BACKUP_VERIFY,
            OpsOperationJob.JOB_RESTORE_DRILL,
            OpsOperationJob.JOB_RETENTION_PLAN,
            OpsOperationJob.JOB_PIN_SET,
            OpsOperationJob.JOB_UNPIN_SET,
        ):
            backup_bin = _resolve_engine_bin(
                "RASTISI_BACKUP_BIN",
                "RASTISI_BACKUP_BIN",
                "/usr/local/lib/rastisi-backup/rastisi_backup.py",
            )
            if not backup_bin.is_file():
                job.status = OpsOperationJob.STATUS_UNAVAILABLE
                job.error_category = "backup_engine_unavailable"
                job.summary = f"موتور پشتیبان‌گیری در مسیر {backup_bin} یافت نشد."
                steps.append(engine._step("بررسی موتور پشتیبان‌گیری", "unavailable", job.summary))
                _record_failure_alert(job, job.summary)
            else:
                progress.report("worker.backup")
                argv = build_backup_argv(backup_bin, job)
                if _release_transport() == "gate":
                    request = json.dumps(argv[2:])
                    argv = ["/usr/bin/sudo", "-n", "-u", "rastisi", "/usr/bin/python3", "-I",
                            "/usr/local/lib/rastisi/ops_backup_bridge.py"]
                    rc, out, err = _run_allowlisted_command(argv, timeout=timeout, input_data=request, on_phase=progress.report)
                else:
                    rc, out, err = _run_allowlisted_command(argv, timeout=timeout, on_phase=progress.report)
                logs.append(out)
                if err:
                    logs.append(f"STDERR:\n{err}")
                progress.report("worker.evidence")
                if rc == 0:
                    job.status = OpsOperationJob.STATUS_VERIFIED
                    steps.append(engine._step("اجرای موتور واقعی پشتیبان‌گیری", "verified", "exit=0 (عملیات موفق)"))
                    if job.job_type in (
                        OpsOperationJob.JOB_BACKUP_RUN,
                        OpsOperationJob.JOB_BACKUP_VERIFY,
                        OpsOperationJob.JOB_RESTORE_DRILL,
                    ):
                        paths = engine.get_state_paths()
                        be = engine._load_backup_evidence_module()
                        ev_ok, ev_msg, ev_binding = be.verify_release_evidence(
                            paths["backup_state_dir"],
                            max_age_minutes=90,
                            require_restore=True,
                            require_source_sha=False,
                        )
                        elig_label = (
                            f"واجد شرایط انتشار (بسته {ev_binding.get('backup_set_id')})"
                            if (ev_ok and isinstance(ev_binding, dict))
                            else f"عملیات موفق بود اما آماده انتشار نیست: {ev_msg}"
                        )
                        steps.append(
                            engine._step(
                                "ارزیابی آمادگی انتشار شواهد (Package B)",
                                "verified" if ev_ok else "warning",
                                elig_label,
                            )
                        )
                        job.summary = (
                            f"اجرای واقعی {job.get_job_type_display()} موفق بود"
                            + (f" — شواهد انتشار معتبر است ({ev_binding.get('backup_set_id')})." if (ev_ok and isinstance(ev_binding, dict)) else " — اما برای انتشار نیازمند تکمیل تست بازیابی ایزوله روی آخرین بسته است.")
                        )[:250]
                    else:
                        job.summary = f"اجرای واقعی {job.get_job_type_display()} با موفقیت انجام شد."
                else:
                    job.status = OpsOperationJob.STATUS_FAILED
                    job.error_category = f"backup_exit_{rc}"
                    job.summary = f"موتور پشتیبان‌گیری با کد خطا {rc} متوقف شد."
                    steps.append(engine._step("اجرای موتور واقعی پشتیبان‌گیری", "failed", f"exit={rc}"))
                    _record_failure_alert(job, f"{job.summary}\n{err or out}")

        elif job.job_type == OpsOperationJob.JOB_RELEASE_STAGE:
            cand = job.release_candidate
            artifact_path = (job.target_release_id or "").strip()
            portable_bundle_path = ""
            if cand is not None and portable_intake.candidate_uses_portable(cand):
                progress.report("worker.verify")
                trusted_dir = ci_integration._trusted_artifacts_dir() or portable_intake.get_trusted_bundles_dir()
                extracted_tar = Path(trusted_dir) / f"portable-verified-{cand.target_sha[:12]}-{cand.artifact_sha256[:12]}.tar.gz"
                verified_portable = portable_intake.verify_candidate_portable_bundle_authoritative(cand, extract_tar_to=extracted_tar)
                portable_bundle_path = str(verified_portable.get("trusted_bundle_path") or "")
                steps.append(engine._step("بازراستی‌آزمایی آفلاین بسته قابل حمل (بدون GitHub)", "verified", f"رسید {cand.receipt_sha256[:12]} تأیید شد"))
                artifact_path = str(extracted_tar)
            elif cand is not None and portable_intake.is_portable_mode():
                raise PermissionError("Direct GitHub staging disabled by host policy")
            elif cand is not None and _release_transport() == "gate":
                progress.report("worker.download")
                _verify_live_github_release(cand)
                # Ignore paths in the web-writable job record. Only download the authenticated Actions artifact.
                trusted_dir = ci_integration._trusted_artifacts_dir()
                if trusted_dir is None:
                    raise PermissionError("Trusted worker artifact directory is missing")
                cfg_repo = (OpsAutomationConfig.get_solo().ci_repo_slug or "").strip()
                acq = ci_integration._download_release_artifact_from_actions(
                    cand, trusted_dir, cand.artifact_sha256, repo_override=cfg_repo or None)
                if not acq["ok"]:
                    raise PermissionError(acq["message"])
                artifact_path = acq["artifact_path"]
            elif cand is not None and not artifact_path:
                progress.report("worker.download")
                acq = ci_integration.acquire_and_verify_release_artifact(cand, allow_download=True)
                steps.append(engine._step("دریافت و راستی‌آزمایی بستهٔ GitHub", "verified" if acq["ok"] else "failed", acq["message"]))
                if acq["ok"]:
                    artifact_path = acq["artifact_path"]
                    if len(artifact_path) <= 80:  # column is max_length=80; the command below uses the local variable
                        job.target_release_id = artifact_path
            if cand is None or not artifact_path:
                job.status = OpsOperationJob.STATUS_BLOCKED
                job.error_category = "missing_stage_artifact"
                job.summary = "کاندید انتشار یا مسیر فایل بسته (artifact) برای مرحله‌بندی مشخص نشده است."
                steps.append(engine._step("بررسی پیش‌نیازهای مرحله‌بندی", "failed", job.summary))
                _record_failure_alert(job, job.summary)
            else:
                release_bin, engine_env = _release_engine_paths()
                if not release_bin.is_file():
                    job.status = OpsOperationJob.STATUS_UNAVAILABLE
                    job.error_category = "release_engine_unavailable"
                    job.summary = f"موتور انتشار در مسیر {release_bin} یافت نشد."
                    steps.append(engine._step("بررسی موتور انتشار", "unavailable", job.summary))
                    _record_failure_alert(job, job.summary)
                else:
                    if portable_bundle_path and _release_transport() == "gate":
                        argv = [
                            sys.executable,
                            str(release_bin),
                            "stage",
                            "--sha",
                            cand.target_sha,
                            "--sha256",
                            cand.artifact_sha256,
                            "--portable-bundle",
                            portable_bundle_path,
                        ]
                    else:
                        argv = [
                            sys.executable,
                            str(release_bin),
                            "stage",
                            "--artifact",
                            artifact_path,
                            "--sha",
                            cand.target_sha,
                            "--sha256",
                            cand.artifact_sha256,
                        ]
                        if portable_bundle_path:
                            argv += ["--portable-bundle", portable_bundle_path]
                    progress.report("worker.stage")
                    rc, out, err = _run_allowlisted_command(argv, timeout=timeout, extra_env=engine_env, on_phase=progress.report)
                    logs.append(out)
                    if err:
                        logs.append(f"STDERR:\n{err}")
                    progress.report("worker.evidence")
                    if rc == 0:
                        # Discover newly staged release_id from JSON output ({"ok": true, "release": "..."}) or key=val
                        staged_id = cand.release_id
                        for line in out.splitlines():
                            sline = line.strip()
                            if RELEASE_ID_LINE_RE.fullmatch(sline):
                                staged_id = sline
                            elif sline.startswith("{") and sline.endswith("}"):
                                try:
                                    parsed = json.loads(sline)
                                    if isinstance(parsed, dict) and parsed.get("release"):
                                        staged_id = str(parsed["release"]).strip()
                                except Exception:
                                    pass
                            elif "release_id=" in sline:
                                staged_id = sline.split("release_id=", 1)[1].strip().split()[0]
                        if staged_id:
                            cand.release_id = staged_id
                        cand.status = ReleaseCandidate.STATUS_READY
                        cand.save(update_fields=["release_id", "status", "updated_at"])
                        job.status = OpsOperationJob.STATUS_VERIFIED
                        job.summary = f"مرحله‌بندی و راستی‌آزمایی اثرانگشت بسته برای {cand.target_sha[:12]} انجام شد."
                        steps.append(engine._step("اجرای مرحله‌بندی واقعی بسته", "verified", staged_id or "exit=0"))
                    else:
                        job.status = OpsOperationJob.STATUS_FAILED
                        job.error_category = f"stage_exit_{rc}"
                        job.summary = f"مرحله‌بندی بسته با کد خطا {rc} متوقف شد."
                        steps.append(engine._step("اجرای مرحله‌بندی واقعی بسته", "failed", f"exit={rc}"))
                        _record_failure_alert(job, f"{job.summary}\n{err or out}")

        elif job.job_type == OpsOperationJob.JOB_RELEASE_ACTIVATE:
            cand = job.release_candidate
            approval = job.approval_record
            if cand is None or approval is None:
                job.status = OpsOperationJob.STATUS_BLOCKED
                job.error_category = "missing_approval_record"
                job.summary = "سند تأیید تغییرناپذیر یا کاندید انتشار یافت نشد؛ فعال‌سازی مسدود است."
                steps.append(engine._step("راستی‌آزمایی سند تأیید", "failed", job.summary))
                _record_failure_alert(job, job.summary)
            else:
                resume_run_id = ""
                if (
                    job.error_category == RESUME_CATEGORY
                    and _release_transport() == "gate"
                    and approval.consumed_at is not None
                ):
                    # The worker restarted after the single-use approval was consumed and the engine run id was recorded.
                    resume_run_id = _engine_run_recorded(job)
                if _release_transport() == "gate" and not resume_run_id and not RUN_ID_RE.fullmatch((job.owner_grant_run_id or "").strip()):
                    job.status = OpsOperationJob.STATUS_BLOCKED
                    job.error_category = "missing_owner_grant_run_id"
                    job.summary = "فعال‌سازی در حالت گیت بدون شناسه مجوز مستقل امضاشده مالک (owner_grant_run_id) مسدود است."
                    steps.append(engine._step("بررسی شناسه مجوز مستقل مالک", "failed", job.summary))
                    _record_failure_alert(job, job.summary)
                elif _release_transport() == "gate" and not resume_run_id and not check_independent_authorization_available()[0]:
                    _auth_ok, _auth_reason = check_independent_authorization_available()
                    job.status = OpsOperationJob.STATUS_BLOCKED
                    job.error_category = "owner_signer_unavailable"
                    job.summary = f"فعال‌سازی انتشار به دلیل در دسترس نبودن امضاکننده مستقل مالک مسدود شد: {_auth_reason}"[:250]
                    steps.append(engine._step("بررسی در دسترس بودن امضاکننده مستقل مالک", "failed", job.summary))
                    _record_failure_alert(job, job.summary)
                else:
                    staged_ok, staged_why, rel_id = _verify_staged_release_metadata(cand)
                    if resume_run_id:
                        # Recovery is observation only. A missing detached run must not
                        # be created using a consumed or expired approval.
                        eval_res = {"all_passed": True, "binding": None}
                        ok_appr, why_appr = approval.verify_signature(check_age=False)
                        if resume_run_id != _activation_run_id(job, approval):
                            ok_appr, why_appr = False, "شناسه اجرای بازیابی‌شده با سند تأیید منطبق نیست."
                    else:
                        if _release_transport() == "gate" or portable_intake.is_portable_mode() or portable_intake.candidate_uses_portable(cand):
                            _verify_release_source(cand)
                        eval_res = engine.evaluate_release_gates(cand, enforce_production_strict=True)
                        ok_appr, why_appr = approval.verify_integrity(cand, eval_res.get("binding"))
                    if not staged_ok or not eval_res["all_passed"] or not ok_appr:
                        reason = staged_why if not staged_ok else (why_appr if not ok_appr else "یک یا چند گیت امنیتی ناموفق بود")
                        job.status = OpsOperationJob.STATUS_BLOCKED
                        job.error_category = "staged_metadata_mismatch" if not staged_ok else "execution_time_gate_blocked"
                        job.summary = f"فعال‌سازی در لحظه اجرا مسدود شد: {reason}"[:250]
                        steps.append(engine._step("بازراستی‌آزمایی ۷ گیت و بسته مرحله‌بندی‌شده", "failed", job.summary))
                        _record_failure_alert(job, job.summary)
                    else:
                        release_bin, engine_env = _release_engine_paths()
                        if not release_bin.is_file():
                            job.status = OpsOperationJob.STATUS_UNAVAILABLE
                            job.error_category = "release_engine_unavailable"
                            job.summary = f"موتور انتشار در مسیر {release_bin} یافت نشد."
                            steps.append(engine._step("بررسی موتور انتشار", "unavailable", job.summary))
                            _record_failure_alert(job, job.summary)
                        elif _release_transport() == "gate" and not resume_run_id and not RUN_ID_RE.fullmatch((job.owner_grant_run_id or "").strip()):
                            job.status = OpsOperationJob.STATUS_BLOCKED
                            job.error_category = "missing_owner_grant_run_id"
                            job.summary = "فعال‌سازی در حالت گیت بدون شناسه مجوز مستقل امضاشده مالک (owner_grant_run_id) مسدود است."
                            steps.append(engine._step("بررسی شناسه مجوز مستقل مالک", "failed", job.summary))
                            _record_failure_alert(job, job.summary)
                        else:
                            gate = _release_transport() == "gate"
                            run_id = resume_run_id or (_activation_run_id(job, approval) if gate else "")
                            if not resume_run_id:
                                # Re-verify candidate, repo identity and gates under DB lock right before consuming approval
                                with transaction.atomic():
                                    locked_cand = ReleaseCandidate.objects.select_for_update().get(pk=cand.pk)
                                    OpsAutomationConfig.objects.select_for_update().filter(pk=1).first()
                                    locked_appr = type(approval).objects.select_for_update().get(pk=approval.pk)
                                    locked_eval = engine.evaluate_release_gates(locked_cand, enforce_production_strict=True)
                                    if not locked_eval["all_passed"]:
                                        failed_gates = [g["key"] for g in locked_eval["gates"] if g["status"] != "verified"]
                                        raise RuntimeError("گیت‌های انتشار پیش از مصرف تأیید تغییر کرده‌اند: " + ", ".join(failed_gates))
                                    valid, why = locked_appr.verify_integrity(locked_cand, locked_eval.get("binding"))
                                    if not valid:
                                        raise RuntimeError(why)
                                    locked_appr.consumed_at = timezone.now()
                                    locked_appr.save(update_fields=["consumed_at"])
                                if run_id:
                                    # Persist the engine run id BEFORE launching, so a crash can resume this exact run.
                                    steps.append(engine._step(ENGINE_RUN_STEP, "running", run_id))
                                    if not OpsOperationJob.objects.filter(pk=job.pk, status=OpsOperationJob.STATUS_RUNNING, claim_token=job.claim_token).update(steps_json=steps):
                                        raise RuntimeError("Claim lost before engine launch")
                                    job.steps_json = steps
                            else:
                                steps.append(engine._step("ادامهٔ اجرای جداشدهٔ موتور انتشار پس از راه‌اندازی دوباره", "running", run_id))

                            if resume_run_id:
                                argv = [sys.executable, str(release_bin), "follow", "--run", resume_run_id]
                            elif gate:
                                argv = [
                                    sys.executable,
                                    str(release_bin),
                                    "activate",
                                    "--release",
                                    rel_id,
                                    "--sha",
                                    cand.target_sha,
                                    "--from-sha",
                                    cand.source_sha,
                                    "--owner-ci-run",
                                    cand.ci_run_id,
                                    "--run",
                                    run_id,
                                ]
                            else:
                                argv = [
                                    sys.executable,
                                    str(release_bin),
                                    "activate",
                                    "--id",
                                    rel_id,
                                    "--expect-sha",
                                    cand.target_sha,
                                    "--from-sha",
                                    cand.source_sha,
                                ]
                            if not resume_run_id and cand.migration_level == ReleaseCandidate.MIGRATION_ADDITIVE:
                                argv.append("--allow-migrations")
                            progress.report("worker.activate")
                            rc, out, err = _run_allowlisted_command(argv, timeout=timeout, extra_env=engine_env, on_phase=progress.report)
                            logs.append(out)
                            if err:
                                logs.append(f"STDERR:\n{err}")
                            progress.report("worker.evidence")
                            post_active = engine.read_active_release()
                            if (
                                rc == 0
                                and post_active["available"]
                                and post_active["sha"] == cand.target_sha
                                and not post_active["incident_active"]
                            ):
                                post_health = engine.read_system_health()
                                cand.status = ReleaseCandidate.STATUS_ACTIVATED
                                cand.activated_at = timezone.now()
                                cand.post_release_health_status = post_health["overall_status"]
                                cand.post_release_health_checked_at = timezone.now()
                                cand.save(
                                    update_fields=[
                                        "status",
                                        "activated_at",
                                        "post_release_health_status",
                                        "post_release_health_checked_at",
                                        "updated_at",
                                    ]
                                )
                                job.status = OpsOperationJob.STATUS_VERIFIED
                                job.error_category = ""
                                job.summary = f"فعال‌سازی نسخه {rel_id} ({cand.target_sha[:12]}) توسط موتور واقعی انتشار و active.json تأیید شد."
                                steps.append(
                                    engine._step(
                                        "اجرای موتور واقعی انتشار و پایش سلامت پس از انتشار",
                                        "verified",
                                        f"active={post_active['short_sha']} health={post_health['overall_status']}",
                                    )
                                )
                            else:
                                cand.status = ReleaseCandidate.STATUS_FAILED
                                cand.save(update_fields=["status", "updated_at"])
                                job.status = OpsOperationJob.STATUS_FAILED
                                job.error_category = f"release_exit_{rc}" if rc != 0 else "post_activate_sha_mismatch"
                                job.summary = (
                                    f"موتور انتشار با کد خطا {rc} متوقف شد."
                                    if rc != 0
                                    else f"پس از اجرا، active.json ({post_active['short_sha']}) با نسخه هدف ({cand.target_sha[:12]}) منطبق نیست."
                                )
                                steps.append(engine._step("اجرای موتور واقعی انتشار", "failed", job.summary))
                                _record_failure_alert(job, f"{job.summary}\n{err or out}")

        elif job.job_type == OpsOperationJob.JOB_RELEASE_ROLLBACK:
            gate = _release_transport() == "gate"
            resume_run_id = ""
            if job.error_category == RESUME_CATEGORY and gate:
                rec_run = _engine_run_recorded(job)
                if rec_run and rec_run == _rollback_run_id(job):
                    resume_run_id = rec_run
            pre_active = engine.read_active_release()
            approved_targets = engine.get_approved_rollback_targets()
            target_id = job.target_release_id or ""
            matched = next(
                (t for t in approved_targets if t["release_id"] == target_id or t["sha"] == job.target_sha),
                None,
            )
            if not matched and not resume_run_id:
                job.status = OpsOperationJob.STATUS_BLOCKED
                job.error_category = "unapproved_rollback_target"
                job.summary = "نسخه مقصد بازگشت در لحظه اجرا مورد تأیید موتور انتشار نیست."
                steps.append(engine._step("بررسی مقصد مجاز بازگشت", "failed", job.summary))
                _record_failure_alert(job, job.summary)
            elif gate and not resume_run_id and not _rollback_run_id(job):
                job.status = OpsOperationJob.STATUS_BLOCKED
                job.error_category = "missing_owner_grant_run_id"
                job.summary = "بازگشت کنترل‌شده در حالت گیت بدون شناسه مجوز مستقل امضاشده مالک (owner_grant_run_id) مسدود است."
                steps.append(engine._step("بررسی شناسه مجوز مستقل مالک", "failed", job.summary))
                _record_failure_alert(job, job.summary)
            elif gate and not resume_run_id and not check_independent_authorization_available()[0]:
                _auth_ok, _auth_reason = check_independent_authorization_available()
                job.status = OpsOperationJob.STATUS_BLOCKED
                job.error_category = "owner_signer_unavailable"
                job.summary = f"بازگشت کنترل‌شده به دلیل در دسترس نبودن امضاکننده مستقل مالک مسدود شد: {_auth_reason}"[:250]
                steps.append(engine._step("بررسی در دسترس بودن امضاکننده مستقل مالک", "failed", job.summary))
                _record_failure_alert(job, job.summary)
            else:
                release_bin, engine_env = _release_engine_paths()
                if not release_bin.is_file():
                    job.status = OpsOperationJob.STATUS_UNAVAILABLE
                    job.error_category = "release_engine_unavailable"
                    job.summary = f"موتور انتشار در مسیر {release_bin} یافت نشد."
                    steps.append(engine._step("بررسی موتور انتشار", "unavailable", job.summary))
                    _record_failure_alert(job, job.summary)
                else:
                    if resume_run_id:
                        steps.append(engine._step("ادامهٔ اجرای جداشدهٔ بازگشت پس از راه‌اندازی دوباره", "running", resume_run_id))
                        argv = [sys.executable, str(release_bin), "follow", "--run", resume_run_id]
                        expected_sha = job.target_sha
                        expected_rel_id = job.target_release_id or target_id
                    else:
                        argv = [sys.executable, str(release_bin), "rollback", "--to", matched["release_id"]]
                        if gate:
                            rb_run_id = _rollback_run_id(job)
                            steps.append(engine._step(ENGINE_RUN_STEP, "running", rb_run_id))
                            if not OpsOperationJob.objects.filter(pk=job.pk, status=OpsOperationJob.STATUS_RUNNING, claim_token=job.claim_token).update(steps_json=steps):
                                raise RuntimeError("Claim lost before engine launch")
                            job.steps_json = steps
                            argv += ["--run", rb_run_id]
                        expected_sha = matched["sha"]
                        expected_rel_id = matched["release_id"]
                    progress.report("worker.rollback")
                    rc, out, err = _run_allowlisted_command(argv, timeout=timeout, extra_env=engine_env, on_phase=progress.report)
                    logs.append(out)
                    if err:
                        logs.append(f"STDERR:\n{err}")
                    progress.report("worker.evidence")
                    post_active = engine.read_active_release()
                    if (
                        rc == 0
                        and post_active["available"]
                        and post_active["sha"] == expected_sha
                        and not post_active["incident_active"]
                    ):
                        # SEC-01: mark rolled-back candidate so it is never offered again as a rollback target
                        if pre_active.get("sha") and pre_active["sha"] != expected_sha:
                            ReleaseCandidate.objects.filter(target_sha=pre_active["sha"]).update(
                                status=ReleaseCandidate.STATUS_ROLLED_BACK,
                                rolled_back_at=timezone.now(),
                            )
                        job.status = OpsOperationJob.STATUS_VERIFIED
                        job.error_category = ""
                        job.summary = f"بازگشت کنترل‌شده به نسخه {expected_rel_id} ({expected_sha[:12]}) توسط active.json تأیید شد."
                        steps.append(engine._step("اجرای بازگشت و بازراستی‌آزمایی active.json", "verified", f"active={post_active['short_sha']}"))
                    else:
                        job.status = OpsOperationJob.STATUS_FAILED
                        job.error_category = f"rollback_exit_{rc}" if rc != 0 else "post_rollback_sha_mismatch"
                        job.summary = (
                            f"بازگشت با کد خطا {rc} متوقف شد."
                            if rc != 0
                            else f"پس از بازگشت، active.json ({post_active['short_sha']}) با نسخه مقصد ({expected_sha[:12]}) منطبق نیست."
                        )
                        steps.append(engine._step("اجرای بازگشت توسط موتور انتشار", "failed", job.summary))
                        _record_failure_alert(job, f"{job.summary}\n{err or out}")

    except Exception as exc:  # noqa: BLE001
        job.status = OpsOperationJob.STATUS_FAILED
        job.error_category = exc.__class__.__name__
        job.summary = engine.sanitize_log(f"خطای اجراکننده: {exc}")[:250]
        steps.append(engine._step("اجرای عملیات", "failed", job.summary))
        logs.append(job.summary)
        _record_failure_alert(job, job.summary)
    finally:
        progress.close()
        pulse.__exit__(None, None, None)
        job.progress_percent = 100 if job.status == OpsOperationJob.STATUS_VERIFIED else 0
        job.steps_json = steps
        job.log_text = engine.sanitize_log("\n".join(x for x in logs if x))
        job.finished_at = timezone.now()
        final_fields = ("status", "error_category", "summary", "progress_percent", "steps_json", "log_text", "finished_at")
        try:
            changed = OpsOperationJob.objects.filter(
                pk=job.pk, status=OpsOperationJob.STATUS_RUNNING, claim_token=job.claim_token,
            ).update(**{field: getattr(job, field) for field in final_fields})
            if changed:
                write_runner_heartbeat(job.claimed_by or "worker", status="idle", current_job_id=None)
            else:
                job.refresh_from_db()
        finally:
            _release_file_lock(fh)

    return job


def process_one_job(*, worker_id: str, runner_token: str, lock_file: Path | None = None) -> OpsOperationJob | None:
    reconcile_stale_jobs()
    job = claim_next_queued_job(worker_id=worker_id, runner_token=runner_token)
    if job is None:
        return None
    return execute_claimed_job(job, runner_token=runner_token, lock_file=lock_file)


def process_pending_build_requests(*, worker_id: str, min_poll_interval_seconds: int = 8) -> list[ReleaseBuildRequest]:
    """Worker-side isolated GitHub build dispatch & reconciliation (B03, B04, B06).

    - Dispatches queued ReleaseBuildRequest(status='requested') using worker-only dispatch token.
    - Reconciles active ('dispatched', 'queued', 'in_progress') build requests via read-only GitHub API.
    - Never runs inside the web request/GET lifecycle.
    """
    if portable_intake.is_portable_mode():
        return []
    processed: list[ReleaseBuildRequest] = []
    just_dispatched_ids: set[int] = set()
    pending_dispatch = list(
        ReleaseBuildRequest.objects.filter(status=ReleaseBuildRequest.STATUS_REQUESTED).order_by("id")[:5]
    )
    for br in pending_dispatch:
        res = ci_integration.execute_pending_build_dispatch(br.pk)
        if res.get("build_request") is not None:
            processed.append(res["build_request"])
            just_dispatched_ids.add(res["build_request"].pk)

    now = timezone.now()
    active_reconcile = list(
        ReleaseBuildRequest.objects.filter(
            status__in=(
                ReleaseBuildRequest.STATUS_DISPATCHED,
                ReleaseBuildRequest.STATUS_QUEUED,
                ReleaseBuildRequest.STATUS_IN_PROGRESS,
                ReleaseBuildRequest.STATUS_AMBIGUOUS,
                ReleaseBuildRequest.STATUS_SUCCEEDED_UNVERIFIED,
            )
        )
        .exclude(pk__in=just_dispatched_ids)
        .order_by(F("last_polled_at").asc(nulls_first=True), "id")[:10]
    )
    for br in active_reconcile:
        if br.last_polled_at is not None and (now - br.last_polled_at).total_seconds() < min_poll_interval_seconds:
            continue
        res = ci_integration.reconcile_build_request(br)
        if res.get("build_request") is not None:
            processed.append(res["build_request"])
    return processed
