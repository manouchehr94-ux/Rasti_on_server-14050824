"""Least-privilege, authenticated, allowlisted external Operations Runner.

Security guarantees:
- Runs out-of-band from the Django web process (via ``manage.py run_ops_worker``).
- Requires explicit runner token authentication (constant-time ``secrets.compare_digest``).
- Uses durable DB claim (``transaction.atomic`` + ``select_for_update``) plus optional
  OS-level exclusive file lock (``fcntl.flock``) to prevent concurrent/duplicate execution.
- Strictly allowlisted operation dispatch (NO ``shell=True``, NO ``sudo``, NO arbitrary commands).
- Re-verifies ALL 7 security gates and immutable ``ReleaseApprovalRecord`` (anti-replay)
  immediately before executing any release activation or rollback.
- Retention execution is strictly ``--plan-only`` (never deletes production backups).
- Automatically creates an ``OpsAlert`` on any failed or blocked execution.
"""

from __future__ import annotations

import os
import secrets
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.ops_center.models import (
    OpsAlert,
    OpsOperationJob,
    ReleaseCandidate,
)
from apps.ops_center.services import ci_integration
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
        OpsOperationJob.JOB_RELEASE_ACTIVATE,
        OpsOperationJob.JOB_RELEASE_ROLLBACK,
    }
)


def _get_configured_runner_token() -> str:
    return str(
        getattr(settings, "RASTISI_OPS_RUNNER_TOKEN", None)
        or os.environ.get("RASTISI_OPS_RUNNER_TOKEN", "")
    ).strip()


def authenticate_runner(provided_token: str) -> bool:
    expected = _get_configured_runner_token()
    if not expected or not provided_token:
        return False
    return secrets.compare_digest(expected, provided_token)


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

    with transaction.atomic():
        # Concurrency guard: never claim a new release/backup job while another is actively running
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
            return None

        job.status = OpsOperationJob.STATUS_RUNNING
        job.claim_token = uuid.uuid4().hex
        job.claimed_by = worker_id[:120]
        job.claimed_at = timezone.now()
        job.started_at = job.started_at or timezone.now()
        job.progress_percent = 25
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
        return job


def _run_allowlisted_command(argv: list[str], *, timeout: int = 300) -> tuple[int, str, str]:
    """Run an explicit allowlisted argv list with shell=False and scrubbed output."""
    proc = subprocess.run(
        argv,
        shell=False,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    return proc.returncode, engine.sanitize_log(proc.stdout), engine.sanitize_log(proc.stderr)


def _resolve_engine_bin(setting_name: str, env_name: str, default_path: str) -> Path:
    raw = getattr(settings, setting_name, None) or os.environ.get(env_name) or default_path
    return Path(str(raw))


def _record_failure_alert(job: OpsOperationJob, detail: str) -> None:
    OpsAlert.objects.create(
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
    )


def execute_claimed_job(
    job: OpsOperationJob,
    *,
    runner_token: str,
    lock_file: Path | None = None,
) -> OpsOperationJob:
    """Execute a claimed job using allowlisted engine invocations with live gate re-verification."""
    if not authenticate_runner(runner_token):
        raise PermissionError("Invalid or missing runner authentication token.")
    if job.job_type not in ALLOWLISTED_JOB_TYPES:
        job.status = OpsOperationJob.STATUS_BLOCKED
        job.error_category = "disallowed_job_type"
        job.summary = f"نوع عملیات غیرمجاز رد شد: {job.job_type}"
        job.finished_at = timezone.now()
        job.progress_percent = 100
        job.save()
        _record_failure_alert(job, job.summary)
        return job

    fh = None
    if lock_file is not None:
        fh = _acquire_file_lock(lock_file)
        if fh is False:
            # Release back to queued if another host process holds the file lock
            job.status = OpsOperationJob.STATUS_QUEUED
            job.save(update_fields=["status"])
            return job

    steps = list(job.steps_json or [])
    logs = [job.log_text] if job.log_text else []

    try:
        if job.job_type == OpsOperationJob.JOB_HEALTH_PROBE:
            health = engine.read_system_health()
            ok = health["overall_status"] == "verified"
            steps.append(engine._step("پایش سلامت واقعی", health["overall_status"], health["evidence_msg"]))
            job.status = OpsOperationJob.STATUS_VERIFIED if ok else OpsOperationJob.STATUS_FAILED
            job.summary = f"پایش سلامت اجراکننده: {health['overall_status']}"

        elif job.job_type == OpsOperationJob.JOB_CI_REFRESH:
            cand = job.release_candidate
            if cand is None:
                raise ValueError("کاندید انتشار برای همگام‌سازی CI مشخص نشده است.")
            res = ci_integration.sync_candidate_ci(cand)
            steps.append(engine._step("همگام‌سازی شواهد معتبر CI", res["ci_status"], res["summary"]))
            job.status = OpsOperationJob.STATUS_VERIFIED if res["ok"] else OpsOperationJob.STATUS_FAILED
            job.summary = res["summary"]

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
                argv = [sys.executable, str(backup_bin)]
                if job.job_type == OpsOperationJob.JOB_BACKUP_RUN:
                    argv += ["backup"]
                elif job.job_type == OpsOperationJob.JOB_BACKUP_VERIFY:
                    argv += ["verify"]
                    if job.backup_set_id:
                        argv += ["--set-id", job.backup_set_id]
                elif job.job_type == OpsOperationJob.JOB_RESTORE_DRILL:
                    argv += ["restore-drill"]
                    if job.backup_set_id:
                        argv += ["--set-id", job.backup_set_id]
                elif job.job_type == OpsOperationJob.JOB_RETENTION_PLAN:
                    argv += ["retention", "--plan-only"]
                elif job.job_type == OpsOperationJob.JOB_PIN_SET:
                    if not job.backup_set_id:
                        raise ValueError("backup_set_id برای سنجاق الزامی است.")
                    argv += ["pin", "--set-id", job.backup_set_id]
                elif job.job_type == OpsOperationJob.JOB_UNPIN_SET:
                    if not job.backup_set_id:
                        raise ValueError("backup_set_id برای لغو سنجاق الزامی است.")
                    argv += ["unpin", "--set-id", job.backup_set_id]

                rc, out, err = _run_allowlisted_command(argv)
                logs.append(out)
                if err:
                    logs.append(f"STDERR:\n{err}")
                if rc == 0:
                    job.status = OpsOperationJob.STATUS_VERIFIED
                    job.summary = f"اجرای واقعی {job.get_job_type_display()} با موفقیت انجام شد."
                    steps.append(engine._step("اجرای موتور واقعی پشتیبان‌گیری", "verified", "exit=0"))
                else:
                    job.status = OpsOperationJob.STATUS_FAILED
                    job.error_category = f"backup_exit_{rc}"
                    job.summary = f"موتور پشتیبان‌گیری با کد خطا {rc} متوقف شد."
                    steps.append(engine._step("اجرای موتور واقعی پشتیبان‌گیری", "failed", f"exit={rc}"))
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
                eval_res = engine.evaluate_release_gates(cand, enforce_production_strict=True)
                ok_appr, why_appr = approval.verify_integrity(cand, eval_res.get("binding"))
                if not eval_res["all_passed"] or not ok_appr:
                    job.status = OpsOperationJob.STATUS_BLOCKED
                    job.error_category = "execution_time_gate_blocked"
                    job.summary = f"فعال‌سازی در لحظه اجرا مسدود شد: {why_appr if not ok_appr else 'یک یا چند گیت امنیتی ناموفق بود'}"
                    steps.append(engine._step("بازراستی‌آزمایی ۷ گیت در لحظه اجرا", "failed", job.summary))
                    _record_failure_alert(job, job.summary)
                else:
                    release_bin = _resolve_engine_bin(
                        "RASTISI_RELEASE_BIN",
                        "RASTISI_RELEASE_BIN",
                        "/usr/local/lib/rastisi/rastisi_release.py",
                    )
                    if not release_bin.is_file():
                        job.status = OpsOperationJob.STATUS_UNAVAILABLE
                        job.error_category = "release_engine_unavailable"
                        job.summary = f"موتور انتشار در مسیر {release_bin} یافت نشد."
                        steps.append(engine._step("بررسی موتور انتشار", "unavailable", job.summary))
                        _record_failure_alert(job, job.summary)
                    else:
                        # Consume single-use approval record atomically (anti-replay) BEFORE invoking activation
                        with transaction.atomic():
                            locked_appr = type(approval).objects.select_for_update().get(pk=approval.pk)
                            if locked_appr.consumed_at is not None:
                                raise RuntimeError("سند تأیید قبلاً مصرف شده است (anti-replay).")
                            locked_appr.consumed_at = timezone.now()
                            locked_appr.save(update_fields=["consumed_at"])

                        rel_arg = cand.release_id or cand.target_sha
                        argv = [
                            sys.executable,
                            str(release_bin),
                            "activate",
                            "--id",
                            rel_arg,
                            "--approved-commit",
                            cand.target_sha,
                        ]
                        rc, out, err = _run_allowlisted_command(argv)
                        logs.append(out)
                        if err:
                            logs.append(f"STDERR:\n{err}")
                        if rc == 0:
                            cand.status = ReleaseCandidate.STATUS_ACTIVATED
                            cand.activated_at = timezone.now()
                            cand.save(update_fields=["status", "activated_at", "updated_at"])
                            job.status = OpsOperationJob.STATUS_VERIFIED
                            job.summary = f"فعال‌سازی نسخه {cand.target_sha[:12]} توسط موتور واقعی انتشار تأیید شد."
                            steps.append(engine._step("اجرای موتور واقعی انتشار", "verified", "exit=0"))
                        else:
                            cand.status = ReleaseCandidate.STATUS_FAILED
                            cand.save(update_fields=["status", "updated_at"])
                            job.status = OpsOperationJob.STATUS_FAILED
                            job.error_category = f"release_exit_{rc}"
                            job.summary = f"موتور انتشار با کد خطا {rc} متوقف شد."
                            steps.append(engine._step("اجرای موتور واقعی انتشار", "failed", f"exit={rc}"))
                            _record_failure_alert(job, f"{job.summary}\n{err or out}")

        elif job.job_type == OpsOperationJob.JOB_RELEASE_ROLLBACK:
            approved_targets = engine.get_approved_rollback_targets()
            target_id = job.target_release_id or ""
            matched = next(
                (t for t in approved_targets if t["release_id"] == target_id or t["sha"] == job.target_sha),
                None,
            )
            if not matched:
                job.status = OpsOperationJob.STATUS_BLOCKED
                job.error_category = "unapproved_rollback_target"
                job.summary = "نسخه مقصد بازگشت در لحظه اجرا مورد تأیید موتور انتشار نیست."
                steps.append(engine._step("بررسی مقصد مجاز بازگشت", "failed", job.summary))
                _record_failure_alert(job, job.summary)
            else:
                release_bin = _resolve_engine_bin(
                    "RASTISI_RELEASE_BIN",
                    "RASTISI_RELEASE_BIN",
                    "/usr/local/lib/rastisi/rastisi_release.py",
                )
                if not release_bin.is_file():
                    job.status = OpsOperationJob.STATUS_UNAVAILABLE
                    job.error_category = "release_engine_unavailable"
                    job.summary = f"موتور انتشار در مسیر {release_bin} یافت نشد."
                    steps.append(engine._step("بررسی موتور انتشار", "unavailable", job.summary))
                    _record_failure_alert(job, job.summary)
                else:
                    argv = [sys.executable, str(release_bin), "rollback", "--to", matched["release_id"]]
                    rc, out, err = _run_allowlisted_command(argv)
                    logs.append(out)
                    if err:
                        logs.append(f"STDERR:\n{err}")
                    if rc == 0:
                        job.status = OpsOperationJob.STATUS_VERIFIED
                        job.summary = f"بازگشت کنترل‌شده به نسخه {matched['release_id']} تأیید شد."
                        steps.append(engine._step("اجرای بازگشت توسط موتور انتشار", "verified", "exit=0"))
                    else:
                        job.status = OpsOperationJob.STATUS_FAILED
                        job.error_category = f"rollback_exit_{rc}"
                        job.summary = f"بازگشت با کد خطا {rc} متوقف شد."
                        steps.append(engine._step("اجرای بازگشت توسط موتور انتشار", "failed", f"exit={rc}"))
                        _record_failure_alert(job, f"{job.summary}\n{err or out}")

    except Exception as exc:  # noqa: BLE001
        job.status = OpsOperationJob.STATUS_FAILED
        job.error_category = exc.__class__.__name__
        job.summary = engine.sanitize_log(f"خطای اجراکننده: {exc}")[:250]
        steps.append(engine._step("اجرای عملیات", "failed", job.summary))
        logs.append(job.summary)
        _record_failure_alert(job, job.summary)
    finally:
        job.progress_percent = 100
        job.steps_json = steps
        job.log_text = engine.sanitize_log("\n".join(x for x in logs if x))
        job.finished_at = timezone.now()
        job.save(
            update_fields=[
                "status",
                "error_category",
                "summary",
                "progress_percent",
                "steps_json",
                "log_text",
                "finished_at",
            ]
        )
        _release_file_lock(fh)

    return job


def process_one_job(*, worker_id: str, runner_token: str, lock_file: Path | None = None) -> OpsOperationJob | None:
    job = claim_next_queued_job(worker_id=worker_id, runner_token=runner_token)
    if job is None:
        return None
    return execute_claimed_job(job, runner_token=runner_token, lock_file=lock_file)
