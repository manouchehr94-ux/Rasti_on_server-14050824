"""Management command to run the least-privilege authenticated Operations Runner."""

from __future__ import annotations

import os
import socket
import time
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from apps.ops_center import runner


class Command(BaseCommand):
    help = "اجرای سرویس اجراکننده مجاز و کم‌دسترسی عملیات‌های صف‌گذاری‌شده (Allowlisted Ops Runner)"

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="فقط یک عملیات صف‌گذاری‌شده را پردازش و خارج شود.")
        parser.add_argument("--interval", type=float, default=5.0, help="فاصله پایش صف (ثانیه).")
        parser.add_argument("--worker-id", default=f"{socket.gethostname()}:{os.getpid()}")
        parser.add_argument("--token", default=os.environ.get("RASTISI_OPS_RUNNER_TOKEN", ""))
        parser.add_argument("--lock-file", default="")

    def handle(self, *args, **options):
        token = options["token"]
        if not runner.authenticate_runner(token):
            raise CommandError("احراز هویت اجراکننده ناموفق بود؛ مقدار RASTISI_OPS_RUNNER_TOKEN معتبر نیست.")

        lock_path = Path(options["lock_file"]) if options["lock_file"] else None
        worker_id = options["worker_id"]

        if options["once"]:
            job = runner.process_one_job(worker_id=worker_id, runner_token=token, lock_file=lock_path)
            if job is None:
                self.stdout.write("هیچ عملیات صف‌گذاری‌شده‌ای وجود نداشت.")
            else:
                self.stdout.write(f"Job #{job.pk} -> {job.status}: {job.summary}")
            return

        self.stdout.write(f"Ops Runner started ({worker_id}); polling every {options['interval']}s...")
        while True:
            job = runner.process_one_job(worker_id=worker_id, runner_token=token, lock_file=lock_path)
            if job is not None:
                self.stdout.write(f"Job #{job.pk} -> {job.status}: {job.summary}")
            time.sleep(max(0.5, float(options["interval"])))
