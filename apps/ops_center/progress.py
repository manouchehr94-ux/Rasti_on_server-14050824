"""Observation-only progress. No phase report is authorization or success evidence."""
import threading

from django.utils import timezone
from django.db import DatabaseError, close_old_connections, connection, transaction

from apps.ops_center.models import OpsOperationJob

# Only fixed labels are persisted from the engine progress protocol. No raw child
# text, identifiers, credentials or filenames can cross this live-log boundary.
PHASES = {
    "backup.inventory": "بررسی فضای ذخیره‌سازی و موجودی رسانه",
    "backup.dump": "تهیه dump و بررسی ساختار پایگاه‌داده",
    "backup.config": "آماده‌سازی پشتیبان تنظیمات رمزگذاری‌شده",
    "backup.snapshots": "ذخیره پشتیبان پایگاه‌داده و رسانه در مخزن",
    "backup.verify": "راستی‌آزمایی داده‌های ذخیره‌شده و مخزن پشتیبان",
    "backup.restore": "آزمایش بازیابی پشتیبان در محیط ایزوله",
    "backup.evidence": "ثبت شواهد و نتیجه پشتیبان‌گیری",
    "stage.upload": "انتقال بسته به مخزن مرحله‌بندی",
    "stage.digest": "تطبیق اثرانگشت بسته",
    "stage.unpack": "بازکردن امن بسته و تطبیق manifest",
    "stage.venv": "بررسی محیط Python و وابستگی‌ها",
    "stage.venv_reuse": "استفاده مجدد از محیط Python معتبر",
    "stage.venv_build": "ساخت محیط Python از wheelhouse",
    "stage.finalize": "ثبت بسته مرحله‌بندی‌شده",
    "activate.preflight": "بررسی پیش‌نیازهای موتور انتشار",
    "activate.policy": "بررسی سیاست مهاجرت و شواهد پشتیبان",
    "activate.migrate": "اجرای مهاجرت‌های مجاز",
    "activate.switch": "سوئیچ نسخه و راه‌اندازی سرویس",
    "activate.verify": "بررسی سلامت نسخه فعال",
    "activate.recover": "بازیابی نسخه قبلی توسط موتور انتشار",
    "rollback.switch": "بازگشت به نسخه مجاز قبلی",
    "rollback.verify": "بررسی سلامت نسخه بازگشتی",
    "worker.prepare": "بررسی پیش‌نیازهای عملیات توسط اجراکننده",
    "worker.download": "دریافت و راستی‌آزمایی بسته GitHub",
    "worker.backup": "اجرای موتور پشتیبان‌گیری (مرحله داخلی هنوز گزارش نشده)",
    "worker.stage": "اجرای موتور مرحله‌بندی (مرحله داخلی هنوز گزارش نشده)",
    "worker.activate": "اجرای موتور انتشار یا پیگیری همان اجرای جداشده",
    "worker.rollback": "اجرای موتور بازگشت یا پیگیری همان اجرای جداشده",
    "worker.evidence": "بررسی نتیجه و شواهد نهایی عملیات",
}
PREFIXES = {
    OpsOperationJob.JOB_BACKUP_RUN: "backup.",
    OpsOperationJob.JOB_BACKUP_VERIFY: "backup.",
    OpsOperationJob.JOB_RESTORE_DRILL: "backup.",
    OpsOperationJob.JOB_RELEASE_STAGE: "stage.",
    OpsOperationJob.JOB_RELEASE_ACTIVATE: "activate.",
    OpsOperationJob.JOB_RELEASE_ROLLBACK: "rollback.",
}
MARKER = "RASTISI_PROGRESS_V1 "


def phase_code(line):
    if line.startswith(MARKER):
        code = line[len(MARKER):]
        if code in PHASES and not code.startswith("worker."):
            return code
    return None


class JobProgress:
    def __init__(self, job, steps, *, nonblocking=False):
        self.job_id = job.pk
        self.claim_token = job.claim_token
        self.job_type = job.job_type
        self.steps = steps
        self.nonblocking = nonblocking
        self._condition = threading.Condition()
        self._pending = None
        self._closed = False
        self._thread = None
        # A detached follow can replay the whole log after restart. Never treat
        # the same phase report as new evidence or replace its original time.
        self.seen = {s.get("phase_code") for s in steps if isinstance(s, dict) and isinstance(s.get("phase_code"), str)}

    @classmethod
    def for_runner(cls, job, steps):
        # SQLite's shared in-memory database uses connection-scoped table
        # locks (SQLITE_LOCKED, without a busy wait). A second connection
        # can conflict with the runner's own authorization/audit/final save.
        # This backend has no disk/network I/O: observe on the same connection.
        # File-backed SQLite and PostgreSQL keep the independent writer so
        # storage/connection delays cannot stop the engine deadline.
        shared_memory = connection.vendor == "sqlite" and connection.is_in_memory_db()
        return cls(job, steps, nonblocking=not shared_memory)

    def report(self, code):
        prefix = PREFIXES.get(self.job_type)
        if code not in PHASES or (not code.startswith("worker.") and (not prefix or not code.startswith(prefix))):
            return
        if code in self.seen:
            return
        event = {"phase_code": code, "title": PHASES[code], "status": "observed", "detail": "", "at": timezone.now().isoformat()}
        proposed = self.steps + [event]
        if not self.claim_token:
            return
        if not self.nonblocking:
            # Same-connection path for in-memory SQLite and fixture callers.
            # Persistence errors are isolated by _persist's savepoint.
            if self._persist(proposed):
                self.steps.append(event)
                self.seen.add(code)
            return
        with self._condition:
            if self._closed:
                return
            self.steps.append(event)
            self.seen.add(code)
            # Coalesce observations into one bounded cumulative snapshot. Never
            # wait for database I/O in the engine's pipe-draining/timeout loop.
            self._pending = list(self.steps)
            if self._thread is None:
                self._thread = threading.Thread(target=self._writer, name="ops-progress", daemon=True)
                try:
                    self._thread.start()
                except RuntimeError:
                    self._thread = None
                    self._pending = None
                    return
            self._condition.notify()

    def _persist(self, proposed):
        # Preserve any newer audit step (in particular the detached engine run
        # id). A delayed observation must not overwrite a newer DB snapshot.
        try:
            with transaction.atomic():
                if connection.vendor == "postgresql":
                    with connection.cursor() as cursor:
                        cursor.execute("SET LOCAL lock_timeout = '250ms'")
                        cursor.execute("SET LOCAL statement_timeout = '750ms'")
                owned = OpsOperationJob.objects.filter(
                    pk=self.job_id, status=OpsOperationJob.STATUS_RUNNING, claim_token=self.claim_token,
                )
                current = owned.values_list("steps_json", flat=True).first()
                if not isinstance(current, list) or current != proposed[:len(current)]:
                    return False
                return bool(owned.filter(steps_json=current).update(steps_json=proposed))
        except DatabaseError:
            # Telemetry is best effort, not a reason to interrupt the engine.
            return False

    def _writer(self):
        try:
            close_old_connections()
            while True:
                with self._condition:
                    while self._pending is None and not self._closed:
                        self._condition.wait()
                    if self._closed:
                        return
                    proposed, self._pending = self._pending, None
                self._persist(proposed)
        finally:
            connection.close()

    def close(self):
        # Final job save contains all local observations. Drop queued writes,
        # and don't wait for an in-flight database operation. Its claim/status
        # and exact-snapshot compare-and-set cannot overwrite terminal data.
        with self._condition:
            self._closed = True
            self._pending = None
            self._condition.notify_all()
