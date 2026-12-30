"""Management command to run the least-privilege authenticated Operations Runner."""

from __future__ import annotations

import os
import socket
import time
import threading
import logging
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections, connections

from apps.ops_center import runner
from apps.ops_center.models import OpsOperationJob


class Command(BaseCommand):
    help = "اجرای سرویس اجراکننده مجاز و کم‌دسترسی عملیات‌های صف‌گذاری‌شده (Allowlisted Ops Runner)"

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="فقط یک عملیات صف‌گذاری‌شده را پردازش و خارج شود.")
        parser.add_argument("--interval", type=float, default=5.0, help="فاصله پایش صف (ثانیه).")
        parser.add_argument("--worker-id", default=f"{socket.gethostname()}:{os.getpid()}")
        parser.add_argument("--token", default=os.environ.get("RASTISI_OPS_RUNNER_TOKEN", ""))
        parser.add_argument("--lock-file", default="")
        parser.add_argument(
            "--exit-after-release",
            action="store_true",
            help="پس از پایان فعال‌سازی یا بازگشت نسخه با موفقیت خارج شو تا systemd اجراکننده را با کد نسخهٔ جدید دوباره راه‌اندازی کند.",
        )

    def handle(self, *args, **options):
        token = options["token"]
        if not runner.authenticate_runner(token):
            raise CommandError("احراز هویت اجراکننده ناموفق بود؛ مقدار RASTISI_OPS_RUNNER_TOKEN معتبر نیست.")

        auth_ok, auth_reason = runner.check_independent_authorization_available()
        if not auth_ok:
            self.stderr.write(
                f"هشدار: سرویس مستقل امضای مالک در دسترس نیست؛ عملیات انتشار و بازگشت مسدود می‌ماند، اما سایر عملیات مجاز ادامه می‌یابند: {auth_reason}"
            )

        lock_path = Path(options["lock_file"]) if options["lock_file"] else None
        worker_id = options["worker_id"]

        # A previous worker process that died mid-job can never finish that job. Settle it now instead of letting the
        # whole queue wait for the stale-job timeout (a consumed release activation is re-attached to its engine run).
        for orphan in runner.recover_orphaned_jobs():
            self.stdout.write(f"Job #{orphan.pk} recovered after worker restart -> {orphan.status}")

        if options["once"]:
            for br in runner.process_pending_build_requests(worker_id=worker_id):
                self.stdout.write(f"BuildRequest #{br.pk} -> {br.status}: {br.status_message}")
            job = runner.process_one_job(worker_id=worker_id, runner_token=token, lock_file=lock_path)
            if job is None:
                self.stdout.write("هیچ عملیات صف‌گذاری‌شده‌ای وجود نداشت.")
            else:
                self.stdout.write(f"Job #{job.pk} -> {job.status}: {job.summary}")
            return

        self.stdout.write(f"Ops Runner started ({worker_id}); polling every {options['interval']}s...")
        release_types = (OpsOperationJob.JOB_RELEASE_ACTIVATE, OpsOperationJob.JOB_RELEASE_ROLLBACK)
        # GitHub I/O must never hold up the authoritative release/backup queue
        # or its heartbeat. This thread owns its own Django DB connections.
        stop_builds = threading.Event()
        def poll_builds():
            try:
                while not stop_builds.is_set():
                    close_old_connections()
                    try:
                        runner.process_pending_build_requests(worker_id=worker_id)
                    except Exception:
                        # Do not log request/credential payloads or exception text.
                        logging.getLogger(__name__).warning("GitHub build polling failed; will retry")
                    finally:
                        close_old_connections()
                    stop_builds.wait(max(5.0, float(options["interval"])))
            finally:
                connections.close_all()

        build_thread = threading.Thread(target=poll_builds, name="ops-github-builds", daemon=True)
        build_thread.start()
        try:
            self._run_jobs(worker_id, token, lock_path, options, release_types)
        finally:
            # A process restart may abandon an in-flight network request. The
            # durable dispatch claim + UUID allow reconciliation, never blind retry.
            stop_builds.set()
            build_thread.join(timeout=1)

    def _run_jobs(self, worker_id, token, lock_path, options, release_types):
        while True:
            job = runner.process_one_job(worker_id=worker_id, runner_token=token, lock_file=lock_path)
            if job is not None:
                self.stdout.write(f"Job #{job.pk} -> {job.status}: {job.summary}")
                if (
                    options["exit_after_release"]
                    and job.job_type in release_types
                    and job.status == OpsOperationJob.STATUS_VERIFIED
                ):
                    # The active release changed: leave cleanly so the next job runs the code that is now live.
                    runner.write_runner_heartbeat(worker_id, status="restarting")
                    self.stdout.write("Release changed; exiting so systemd restarts the worker on the new code.")
                    return
            time.sleep(max(0.5, float(options["interval"])))
