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

import json
import os
import secrets
import subprocess
import sys
import uuid
from datetime import timedelta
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
from apps.ops_center.services import ci_integration, notifications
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
        OpsOperationJob.JOB_RELEASE_STAGE,
        OpsOperationJob.JOB_RELEASE_ACTIVATE,
        OpsOperationJob.JOB_RELEASE_ROLLBACK,
        OpsOperationJob.JOB_SCHEDULER_APPLY,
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


def write_runner_heartbeat(
    worker_id: str,
    *,
    status: str = "idle",
    current_job_id: int | None = None,
) -> Path | None:
    """Persist runner liveness metadata so the UI can distinguish live vs stale workers."""
    paths = engine.get_state_paths()
    hb_path = paths["release_state_dir"] / "runner_heartbeat.json"
    payload = {
        "worker_id": worker_id[:120],
        "status": status,
        "current_job_id": current_job_id,
        "pid": os.getpid(),
        "updated_at": timezone.now().isoformat(),
    }
    try:
        hb_path.parent.mkdir(parents=True, exist_ok=True)
        hb_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        return hb_path
    except OSError:
        return None


def reconcile_stale_jobs(*, max_age_minutes: int = 30) -> list[OpsOperationJob]:
    """Recover crashed/interrupted ``running`` jobs older than ``max_age_minutes``."""
    cutoff = timezone.now() - timedelta(minutes=max_age_minutes)
    recovered: list[OpsOperationJob] = []
    with transaction.atomic():
        stale_qs = OpsOperationJob.objects.select_for_update().filter(
            status=OpsOperationJob.STATUS_RUNNING,
            claimed_at__lt=cutoff,
        )
        for job in stale_qs:
            job.status = OpsOperationJob.STATUS_FAILED
            job.error_category = "runner_crash_timeout"
            job.summary = (
                f"عملیات به دلیل قطع یا توقف غیرمنتظره اجراکننده (بیش از {max_age_minutes} دقیقه بدون پاسخ) "
                "به عنوان ناموفق بازیابی شد."
            )[:250]
            steps = list(job.steps_json or [])
            steps.append(engine._step("بازیابی عملیات متوقف‌شده", "failed", job.summary))
            job.steps_json = steps
            job.progress_percent = 100
            job.finished_at = timezone.now()
            job.save(
                update_fields=[
                    "status",
                    "error_category",
                    "summary",
                    "steps_json",
                    "progress_percent",
                    "finished_at",
                ]
            )
            _record_failure_alert(job, job.summary)
            recovered.append(job)
    return recovered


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
        write_runner_heartbeat(worker_id, status="running", current_job_id=job.pk)
        return job


def _run_allowlisted_command(argv: list[str], *, timeout: int = 300) -> tuple[int, str, str]:
    """Run an explicit allowlisted argv list with shell=False and scrubbed output."""
    env = os.environ.copy()
    for key in ("RASTISI_BACKUP_CONF", "RASTISI_DEPLOY_CONF", "RASTISI_ALLOW_ROOT_FOR_TESTS"):
        val = getattr(settings, key, None)
        if val:
            env[key] = str(val)
    proc = subprocess.run(
        argv,
        shell=False,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        env=env,
    )
    return proc.returncode, engine.sanitize_log(proc.stdout), engine.sanitize_log(proc.stderr)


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
    return True, "ok", rel_id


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
            job.summary = res["summary"][:250]

        elif job.job_type == OpsOperationJob.JOB_CI_DISCOVER:
            res = ci_integration.discover_github_candidates(actor=job.triggered_by)
            steps.append(engine._step("کشف خودکار کاندیدهای انتشار", "verified" if res["ok"] else "failed", res["message"]))
            job.status = OpsOperationJob.STATUS_VERIFIED if res["ok"] else OpsOperationJob.STATUS_FAILED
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
                argv = build_backup_argv(backup_bin, job)
                rc, out, err = _run_allowlisted_command(argv)
                logs.append(out)
                if err:
                    logs.append(f"STDERR:\n{err}")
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
            if cand is None or not artifact_path:
                job.status = OpsOperationJob.STATUS_BLOCKED
                job.error_category = "missing_stage_artifact"
                job.summary = "کاندید انتشار یا مسیر فایل بسته (artifact) برای مرحله‌بندی مشخص نشده است."
                steps.append(engine._step("بررسی پیش‌نیازهای مرحله‌بندی", "failed", job.summary))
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
                    rc, out, err = _run_allowlisted_command(argv)
                    logs.append(out)
                    if err:
                        logs.append(f"STDERR:\n{err}")
                    if rc == 0:
                        # Discover newly staged release_id from JSON output ({"ok": true, "release": "..."}) or key=val
                        staged_id = cand.release_id
                        for line in out.splitlines():
                            sline = line.strip()
                            if sline.startswith("{") and sline.endswith("}"):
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
                staged_ok, staged_why, rel_id = _verify_staged_release_metadata(cand)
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
                        if cand.migration_level == ReleaseCandidate.MIGRATION_ADDITIVE:
                            argv.append("--allow-migrations")
                        rc, out, err = _run_allowlisted_command(argv)
                        logs.append(out)
                        if err:
                            logs.append(f"STDERR:\n{err}")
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
            pre_active = engine.read_active_release()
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
                    post_active = engine.read_active_release()
                    if (
                        rc == 0
                        and post_active["available"]
                        and post_active["sha"] == matched["sha"]
                        and not post_active["incident_active"]
                    ):
                        # SEC-01: mark rolled-back candidate so it is never offered again as a rollback target
                        if pre_active.get("sha"):
                            ReleaseCandidate.objects.filter(target_sha=pre_active["sha"]).update(
                                status=ReleaseCandidate.STATUS_ROLLED_BACK,
                                rolled_back_at=timezone.now(),
                            )
                        job.status = OpsOperationJob.STATUS_VERIFIED
                        job.summary = f"بازگشت کنترل‌شده به نسخه {matched['release_id']} ({matched['short_sha']}) توسط active.json تأیید شد."
                        steps.append(engine._step("اجرای بازگشت و بازراستی‌آزمایی active.json", "verified", f"active={post_active['short_sha']}"))
                    else:
                        job.status = OpsOperationJob.STATUS_FAILED
                        job.error_category = f"rollback_exit_{rc}" if rc != 0 else "post_rollback_sha_mismatch"
                        job.summary = (
                            f"بازگشت با کد خطا {rc} متوقف شد."
                            if rc != 0
                            else f"پس از بازگشت، active.json ({post_active['short_sha']}) با نسخه مقصد ({matched['short_sha']}) منطبق نیست."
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
        write_runner_heartbeat(job.claimed_by or "worker", status="idle", current_job_id=None)
        _release_file_lock(fh)

    return job


def process_one_job(*, worker_id: str, runner_token: str, lock_file: Path | None = None) -> OpsOperationJob | None:
    reconcile_stale_jobs()
    job = claim_next_queued_job(worker_id=worker_id, runner_token=runner_token)
    if job is None:
        return None
    return execute_claimed_job(job, runner_token=runner_token, lock_file=lock_file)
