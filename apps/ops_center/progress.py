"""Observation-only progress. No phase report is authorization or success evidence."""
from django.utils import timezone
from django.db import DatabaseError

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
    def __init__(self, job, steps):
        self.job = job
        self.steps = steps
        # A detached follow can replay the whole log after restart. Never treat
        # the same phase report as new evidence or replace its original time.
        self.seen = {s.get("phase_code") for s in steps if isinstance(s, dict) and isinstance(s.get("phase_code"), str)}

    def report(self, code):
        prefix = PREFIXES.get(self.job.job_type)
        if code not in PHASES or (not code.startswith("worker.") and (not prefix or not code.startswith(prefix))):
            return
        if code in self.seen:
            return
        event = {"phase_code": code, "title": PHASES[code], "status": "observed", "detail": "", "at": timezone.now().isoformat()}
        proposed = self.steps + [event]
        # Atomic compare-and-set: a recovered/terminal/differently claimed job
        # cannot have its snapshot overwritten by a late reader.
        if not self.job.claim_token:
            return
        try:
            changed = OpsOperationJob.objects.filter(
                pk=self.job.pk, status=OpsOperationJob.STATUS_RUNNING, claim_token=self.job.claim_token,
            ).update(steps_json=proposed)
        except DatabaseError:
            # Telemetry is best effort, not a reason to interrupt the engine.
            return
        if changed:
            self.steps.append(event)
            self.seen.add(code)
