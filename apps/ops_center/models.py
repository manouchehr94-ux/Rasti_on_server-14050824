from __future__ import annotations

from django.conf import settings
from django.db import models
import hashlib
import hmac
import json
import uuid
from datetime import timedelta, timezone as utc_timezone

from django.utils.crypto import salted_hmac

from django.utils import timezone


class OpsAutomationConfig(models.Model):
    """Singleton operational policy and automation settings for the release center."""

    RETENTION_PLAN_ONLY = "plan_only"
    RETENTION_MANUAL_ONLY = "manual_only"
    RETENTION_MODE_CHOICES = [
        (RETENTION_PLAN_ONLY, "فقط برنامه‌ریزی و پیش‌نمایش (بدون حذف خودکار)"),
        (RETENTION_MANUAL_ONLY, "فقط دستی با تأیید مالک (حذف خودکار غیرفعال)"),
    ]

    singleton_key = models.CharField(max_length=32, unique=True, default="default")
    backup_cadence_hours = models.PositiveSmallIntegerField(default=6)
    release_freshness_minutes = models.PositiveSmallIntegerField(default=90)
    backup_freshness_minutes = models.PositiveSmallIntegerField(default=480)
    disk_warn_percent = models.PositiveSmallIntegerField(default=25)
    disk_fail_percent = models.PositiveSmallIntegerField(default=15)
    auto_verify_after_backup = models.BooleanField(default=True)
    auto_restore_drill_enabled = models.BooleanField(default=True)
    retention_mode = models.CharField(
        max_length=24,
        choices=RETENTION_MODE_CHOICES,
        default=RETENTION_PLAN_ONLY,
    )
    retention_keep_sets = models.PositiveSmallIntegerField(default=3)
    require_ci_green_for_release = models.BooleanField(default=True)
    require_restore_verified_for_release = models.BooleanField(default=True)
    ci_repo_slug = models.CharField(
        max_length=160,
        default="manouchehr94-ux/Rasti_on_server-14050824",
    )
    ci_repo_id = models.BigIntegerField(null=True, blank=True, db_index=True)
    ci_repo_url = models.CharField(max_length=255, blank=True, default="", db_default="")
    ci_default_branch = models.CharField(max_length=80, blank=True, default="main", db_default="main")
    ci_repo_verified_at = models.DateTimeField(null=True, blank=True)
    alert_email = models.EmailField(blank=True, default="")
    alert_webhook_url = models.URLField(null=True, blank=True)
    alert_on_backup_fail = models.BooleanField(default=True)
    alert_on_restore_fail = models.BooleanField(default=True)
    alert_on_ci_fail = models.BooleanField(default=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="ops_config_updates",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "تنظیمات اتوماسیون عملیات"
        verbose_name_plural = "تنظیمات اتوماسیون عملیات"

    @classmethod
    def get_solo(cls) -> "OpsAutomationConfig":
        obj, _ = cls.objects.get_or_create(singleton_key="default")
        return obj

    def __str__(self) -> str:
        return f"OpsAutomationConfig({self.singleton_key})"


class ReleaseCandidate(models.Model):
    """Candidate release bound to exact source SHA, target SHA, artifact SHA-256 and backup evidence."""

    MIGRATION_NONE = "NONE"
    MIGRATION_ADDITIVE = "ADDITIVE"
    MIGRATION_REVIEW = "REVIEW"
    MIGRATION_DESTRUCTIVE = "DESTRUCTIVE"
    MIGRATION_LEVEL_CHOICES = [
        (MIGRATION_NONE, "بدون مهاجرت پایگاه‌داده (NONE)"),
        (MIGRATION_ADDITIVE, "افزودنی و ایمن آنلاین (ADDITIVE)"),
        (MIGRATION_REVIEW, "نیازمند بررسی دستی (REVIEW)"),
        (MIGRATION_DESTRUCTIVE, "مخرب و مسدود برای انتشار خودکار (DESTRUCTIVE)"),
    ]

    CI_VERIFIED = "verified"
    CI_PENDING = "pending"
    CI_RUNNING = "running"
    CI_FAILED = "failed"
    CI_UNAVAILABLE = "unavailable"
    CI_STATUS_CHOICES = [
        (CI_VERIFIED, "تأییدشده"),
        (CI_PENDING, "در انتظار اجرا"),
        (CI_RUNNING, "در حال اجرا"),
        (CI_FAILED, "ناموفق"),
        (CI_UNAVAILABLE, "ناموجود"),
    ]

    STATUS_DRAFT = "draft"
    STATUS_READY = "ready"
    STATUS_APPROVED = "approved"
    STATUS_QUEUED = "queued"
    STATUS_ACTIVATED = "activated"
    STATUS_ROLLED_BACK = "rolled_back"
    RISK_LOW = "low"
    RISK_MEDIUM = "medium"
    RISK_HIGH = "high"
    RISK_CHOICES = (
        (RISK_LOW, "کم"),
        (RISK_MEDIUM, "متوسط"),
        (RISK_HIGH, "بالا"),
    )
    TRACK_FAST = "fast"
    TRACK_STANDARD = "standard"
    TRACK_OFFLINE = "offline"
    RELEASE_TRACK_CHOICES = (
        (TRACK_FAST, "انتشار سریع (کم‌ریسک)"),
        (TRACK_STANDARD, "انتشار استاندارد"),
        (TRACK_OFFLINE, "انتشار آفلاین (نیازمند نگهداری)"),
    )
    STATUS_BLOCKED = "blocked"
    STATUS_FAILED = "failed"
    STATUS_CHOICES = [
        (STATUS_DRAFT, "پیش‌نویس"),
        (STATUS_READY, "آماده بررسی"),
        (STATUS_APPROVED, "تأییدشده توسط مالک"),
        (STATUS_QUEUED, "در صف اجرا"),
        (STATUS_ACTIVATED, "فعال‌شده"),
        (STATUS_ROLLED_BACK, "بازگشت‌داده شده"),
        (STATUS_BLOCKED, "مسدود توسط گیت امنیتی"),
        (STATUS_FAILED, "ناموفق"),
    ]

    title = models.CharField(max_length=180)
    branch_name = models.CharField(max_length=120, blank=True, default="")
    pr_number = models.PositiveIntegerField(null=True, blank=True)
    source_sha = models.CharField(max_length=40, db_index=True)
    target_sha = models.CharField(max_length=40, db_index=True)
    artifact_sha256 = models.CharField(max_length=64)
    migration_level = models.CharField(
        max_length=16,
        choices=MIGRATION_LEVEL_CHOICES,
        default=MIGRATION_NONE,
    )
    new_migrations_json = models.JSONField(default=list, blank=True)
    ci_status = models.CharField(
        max_length=16,
        choices=CI_STATUS_CHOICES,
        default=CI_UNAVAILABLE,
    )
    ci_repo_id = models.BigIntegerField(null=True, blank=True, db_index=True)
    ci_repo_slug = models.CharField(max_length=160, blank=True, default="", db_default="")
    ci_run_id = models.CharField(max_length=64, blank=True, default="")
    ci_run_attempt = models.PositiveSmallIntegerField(default=1, db_default=1)
    artifact_name = models.CharField(max_length=160, blank=True, default="", db_default="")
    release_track = models.CharField(
        max_length=16,
        choices=RELEASE_TRACK_CHOICES,
        blank=True,
        default=TRACK_STANDARD,
        db_default=TRACK_STANDARD,
    )
    risk_reasons_json = models.JSONField(default=list, blank=True, null=True)
    is_superseded_by_repo_change = models.BooleanField(default=False, db_default=False, db_index=True)
    ci_run_url = models.URLField(blank=True, default="")
    ci_jobs_passed = models.PositiveSmallIntegerField(default=0)
    ci_jobs_total = models.PositiveSmallIntegerField(default=0)
    ci_summary = models.TextField(blank=True, default="")
    backup_set_id = models.CharField(max_length=48, blank=True, default="")
    backup_manifest_sha256 = models.CharField(max_length=64, blank=True, default="")
    backup_evidence_sha256 = models.CharField(max_length=64, blank=True, default="")
    backup_evidence_verified = models.BooleanField(default=False)
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default=STATUS_DRAFT,
        db_index=True,
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="approved_release_candidates",
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    approval_note = models.TextField(blank=True, default="")
    activated_at = models.DateTimeField(null=True, blank=True)
    ci_verified_at = models.DateTimeField(null=True, blank=True)
    ci_source = models.CharField(max_length=40, null=True, blank=True)
    receipt_sha256 = models.CharField(max_length=64, blank=True, default="", db_default="")
    portable_bundle_sha256 = models.CharField(max_length=64, blank=True, default="", db_default="")
    portable_policy_epoch = models.PositiveIntegerField(default=0, db_default=0)
    receipt_expires_at = models.DateTimeField(null=True, blank=True)
    main_observed_at = models.DateTimeField(null=True, blank=True)
    migration_report_sha256 = models.CharField(max_length=64, null=True, blank=True)
    release_id = models.CharField(max_length=80, null=True, blank=True)
    change_summary = models.TextField(null=True, blank=True)
    risk_level = models.CharField(max_length=16, null=True, blank=True)
    expected_downtime_text = models.CharField(max_length=120, null=True, blank=True)
    artifact_url = models.URLField(null=True, blank=True)
    post_release_health_status = models.CharField(max_length=24, null=True, blank=True)
    post_release_health_checked_at = models.DateTimeField(null=True, blank=True)
    rolled_back_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_release_candidates",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = "نسخه کاندید انتشار"
        verbose_name_plural = "نسخه‌های کاندید انتشار"

    def get_risk_level_display(self) -> str:
        return dict(self.RISK_CHOICES).get(self.risk_level or "", "نامشخص")

    def __str__(self) -> str:
        return f"{self.title} ({self.target_sha[:12]})"


class OpsOperationJob(models.Model):
    """Audited operational job record with progress, sanitized logs and SHA/backup binding."""

    JOB_BACKUP_RUN = "backup_run"
    JOB_BACKUP_VERIFY = "backup_verify"
    JOB_RESTORE_DRILL = "restore_drill"
    JOB_RETENTION_PLAN = "retention_plan"
    JOB_PIN_SET = "pin_set"
    JOB_UNPIN_SET = "unpin_set"
    JOB_CI_REFRESH = "ci_refresh"
    JOB_RELEASE_APPROVE = "release_approve"
    JOB_RELEASE_ACTIVATE = "release_activate"
    JOB_RELEASE_ROLLBACK = "release_rollback"
    JOB_HEALTH_PROBE = "health_probe"
    JOB_RELEASE_STAGE = "release_stage"
    JOB_SCHEDULER_APPLY = "scheduler_apply"
    JOB_CI_DISCOVER = "ci_discover"
    JOB_PORTABLE_IMPORT = "portable_import"
    JOB_TYPE_CHOICES = [
        (JOB_BACKUP_RUN, "اجرای پشتیبان‌گیری کامل"),
        (JOB_BACKUP_VERIFY, "راستی‌آزمایی بسته پشتیبان"),
        (JOB_RESTORE_DRILL, "تست بازیابی ایزوله"),
        (JOB_RETENTION_PLAN, "برنامه‌ریزی نگهداری (بدون حذف)"),
        (JOB_PIN_SET, "سنجاق‌کردن بسته پشتیبان"),
        (JOB_UNPIN_SET, "لغو سنجاق بسته پشتیبان"),
        (JOB_CI_REFRESH, "به‌روزرسانی وضعیت تست‌های CI"),
        (JOB_RELEASE_APPROVE, "تأیید رسمی نسخه کاندید"),
        (JOB_RELEASE_ACTIVATE, "فعال‌سازی یک‌کلیکی نسخه"),
        (JOB_RELEASE_ROLLBACK, "بازگشت کنترل‌شده به نسخه قبلی"),
        (JOB_HEALTH_PROBE, "پایش سلامت سرویس‌ها"),
        (JOB_RELEASE_STAGE, "مرحله‌بندی بسته انتشار (Stage)"),
        (JOB_SCHEDULER_APPLY, "اعمال زمان‌بندی روی زمان‌بند سرور"),
        (JOB_CI_DISCOVER, "کشف خودکار نسخه‌های آماده از گیت‌هاب"),
    ]

    STATUS_QUEUED = "queued_for_runner"
    STATUS_PENDING = "pending"
    STATUS_RUNNING = "running"
    STATUS_VERIFIED = "verified"
    STATUS_FAILED = "failed"
    STATUS_BLOCKED = "blocked"
    STATUS_UNAVAILABLE = "unavailable"
    STATUS_CHOICES = [
        (STATUS_QUEUED, "در صف اجراکننده مجاز"),
        (STATUS_PENDING, "در انتظار"),
        (STATUS_RUNNING, "در حال اجرا"),
        (STATUS_VERIFIED, "تأییدشده"),
        (STATUS_FAILED, "ناموفق"),
        (STATUS_BLOCKED, "مسدودشده"),
        (STATUS_UNAVAILABLE, "ناموجود"),
    ]

    MODE_PRODUCTION = "production"
    MODE_LOCAL_PREVIEW = "local_preview"
    MODE_CHOICES = [
        (MODE_PRODUCTION, "تولید (فقط صف‌گذاری امن)"),
        (MODE_LOCAL_PREVIEW, "پیش‌نمایش ایزوله محلی"),
    ]

    job_type = models.CharField(max_length=32, choices=JOB_TYPE_CHOICES, db_index=True)
    status = models.CharField(max_length=24, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True)
    execution_mode = models.CharField(max_length=20, choices=MODE_CHOICES, default=MODE_PRODUCTION)
    progress_percent = models.PositiveSmallIntegerField(default=0)
    summary = models.CharField(max_length=255, blank=True, default="")
    steps_json = models.JSONField(default=list, blank=True)
    log_text = models.TextField(blank=True, default="")
    error_category = models.CharField(max_length=64, blank=True, default="")
    source_sha = models.CharField(max_length=40, blank=True, default="")
    target_sha = models.CharField(max_length=40, blank=True, default="")
    artifact_sha256 = models.CharField(max_length=64, blank=True, default="")
    backup_set_id = models.CharField(max_length=48, blank=True, default="")
    release_candidate = models.ForeignKey(
        ReleaseCandidate,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="jobs",
    )
    triggered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="triggered_ops_jobs",
    )
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    idempotency_key = models.CharField(max_length=96, null=True, blank=True, unique=True)
    claim_token = models.CharField(max_length=64, null=True, blank=True)
    claimed_by = models.CharField(max_length=120, null=True, blank=True)
    claimed_at = models.DateTimeField(null=True, blank=True)
    target_release_id = models.CharField(max_length=80, null=True, blank=True)
    owner_grant_run_id = models.CharField(max_length=64, blank=True, default="", db_default="", db_index=True)
    is_simulated = models.BooleanField(null=True, blank=True)
    approval_record = models.ForeignKey(
        "ReleaseApprovalRecord",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="execution_jobs",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = "عملیات ثبت‌شده"
        verbose_name_plural = "عملیات و گزارش‌های اجرا"

    PORTABLE_JOB_TYPE_LABELS = {
        JOB_PORTABLE_IMPORT: "راستی‌آزمایی و ثبت بسته تأییدشده قابل حمل (Portable)",
    }

    def get_job_type_display(self) -> str:
        if self.job_type in self.PORTABLE_JOB_TYPE_LABELS:
            return self.PORTABLE_JOB_TYPE_LABELS[self.job_type]
        return dict(self.JOB_TYPE_CHOICES).get(self.job_type, self.job_type)

    def __str__(self) -> str:
        return f"#{self.pk} {self.get_job_type_display()} ({self.status})"


class OpsBugReport(models.Model):
    """Structured bug reporting, triage, and fix verification workflow."""

    SEVERITY_CRITICAL = "critical"
    SEVERITY_HIGH = "high"
    SEVERITY_MEDIUM = "medium"
    SEVERITY_LOW = "low"
    SEVERITY_CHOICES = [
        (SEVERITY_CRITICAL, "بحرانی"),
        (SEVERITY_HIGH, "بالا"),
        (SEVERITY_MEDIUM, "متوسط"),
        (SEVERITY_LOW, "پایین"),
    ]

    CATEGORY_RELEASE = "release"
    CATEGORY_BACKUP = "backup"
    CATEGORY_CI = "ci"
    CATEGORY_UI = "ui"
    CATEGORY_SECURITY = "security"
    CATEGORY_PERFORMANCE = "performance"
    CATEGORY_OTHER = "other"
    CATEGORY_CHOICES = [
        (CATEGORY_RELEASE, "انتشار و بازگشت"),
        (CATEGORY_BACKUP, "پشتیبان‌گیری و بازیابی"),
        (CATEGORY_CI, "تست‌های خودکار و CI"),
        (CATEGORY_UI, "رابط کاربری و RTL"),
        (CATEGORY_SECURITY, "امنیت و دسترسی"),
        (CATEGORY_PERFORMANCE, "کارایی"),
        (CATEGORY_OTHER, "سایر"),
    ]

    STATUS_OPEN = "open"
    STATUS_TRIAGED = "triaged"
    STATUS_IN_PROGRESS = "in_progress"
    STATUS_FIX_READY = "fix_ready"
    STATUS_VERIFIED = "verified"
    STATUS_CLOSED = "closed"
    STATUS_CHOICES = [
        (STATUS_OPEN, "باز"),
        (STATUS_TRIAGED, "اولویت‌بندی‌شده"),
        (STATUS_IN_PROGRESS, "در حال اصلاح"),
        (STATUS_FIX_READY, "اصلاح آماده بررسی"),
        (STATUS_VERIFIED, "تأییدشده با تست"),
        (STATUS_CLOSED, "بسته‌شده"),
    ]

    code = models.CharField(max_length=24, unique=True, db_index=True)
    title = models.CharField(max_length=200)
    description = models.TextField()
    reproduction_steps = models.TextField(blank=True, default="")
    severity = models.CharField(max_length=16, choices=SEVERITY_CHOICES, default=SEVERITY_MEDIUM)
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES, default=CATEGORY_OTHER)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_OPEN, db_index=True)
    affected_sha = models.CharField(max_length=40, blank=True, default="")
    fix_branch = models.CharField(max_length=120, blank=True, default="")
    fix_pr_number = models.PositiveIntegerField(null=True, blank=True)
    fix_commit_sha = models.CharField(max_length=40, blank=True, default="")
    resolution_notes = models.TextField(blank=True, default="")
    runtime_code_sha = models.CharField(max_length=40, null=True, blank=True)
    operational_source_sha = models.CharField(max_length=40, null=True, blank=True)
    environment_mode = models.CharField(max_length=24, null=True, blank=True)
    github_issue_url = models.URLField(null=True, blank=True)
    fix_ci_run_url = models.URLField(null=True, blank=True)
    fix_ci_verified = models.BooleanField(null=True, blank=True)
    reported_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="reported_ops_bugs",
    )
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="assigned_ops_bugs",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = "گزارش خطا"
        verbose_name_plural = "گزارش‌های خطا و اصلاح"

    @classmethod
    def next_code(cls) -> str:
        last = cls.objects.order_by("-id").first()
        seq = (last.id if last else 0) + 1
        candidate = f"BUG-{seq:04d}"
        while cls.objects.filter(code=candidate).exists():
            seq += 1
            candidate = f"BUG-{seq:04d}"
        return candidate

    def __str__(self) -> str:
        return f"{self.code}: {self.title}"


class OpsAlert(models.Model):
    """Operational alert with explicit acknowledge and resolve lifecycle."""

    SEVERITY_CRITICAL = "critical"
    SEVERITY_WARNING = "warning"
    SEVERITY_INFO = "info"
    SEVERITY_CHOICES = [
        (SEVERITY_CRITICAL, "بحرانی"),
        (SEVERITY_WARNING, "هشدار"),
        (SEVERITY_INFO, "اطلاع‌رسانی"),
    ]

    SOURCE_HEALTH = "health"
    SOURCE_BACKUP = "backup"
    SOURCE_RESTORE = "restore"
    SOURCE_RETENTION = "retention"
    SOURCE_CI = "ci"
    SOURCE_RELEASE = "release"
    SOURCE_SECURITY = "security"
    SOURCE_SYSTEM = "system"
    SOURCE_CHOICES = [
        (SOURCE_HEALTH, "سلامت سرویس"),
        (SOURCE_BACKUP, "پشتیبان‌گیری"),
        (SOURCE_RESTORE, "تست بازیابی"),
        (SOURCE_RETENTION, "نگهداری پشتیبان"),
        (SOURCE_CI, "تست‌های خودکار"),
        (SOURCE_RELEASE, "انتشار نسخه"),
        (SOURCE_SECURITY, "امنیت"),
        (SOURCE_SYSTEM, "سیستم"),
    ]

    STATUS_ACTIVE = "active"
    STATUS_ACKNOWLEDGED = "acknowledged"
    STATUS_RESOLVED = "resolved"
    STATUS_CHOICES = [
        (STATUS_ACTIVE, "فعال"),
        (STATUS_ACKNOWLEDGED, "تأیید مشاهده"),
        (STATUS_RESOLVED, "برطرف‌شده"),
    ]

    code = models.CharField(max_length=64, blank=True, default="", db_index=True)
    severity = models.CharField(max_length=16, choices=SEVERITY_CHOICES, default=SEVERITY_WARNING)
    source = models.CharField(max_length=20, choices=SOURCE_CHOICES, default=SOURCE_SYSTEM)
    title = models.CharField(max_length=200)
    detail = models.TextField(blank=True, default="")
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_ACTIVE, db_index=True)
    acknowledged_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="acknowledged_ops_alerts",
    )
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="resolved_ops_alerts",
    )
    resolved_at = models.DateTimeField(null=True, blank=True)
    related_job = models.ForeignKey(
        OpsOperationJob,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="alerts",
    )
    related_bug = models.ForeignKey(
        OpsBugReport,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="alerts",
    )
    resolution_evidence = models.TextField(null=True, blank=True)
    fault_key = models.CharField(max_length=64, null=True, blank=True)
    notification_status = models.CharField(max_length=24, null=True, blank=True)
    notification_detail = models.CharField(max_length=255, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = "هشدار عملیاتی"
        verbose_name_plural = "هشدارها و اعلان‌های عملیاتی"

    def mark_acknowledged(self, actor) -> None:
        self.status = self.STATUS_ACKNOWLEDGED
        self.acknowledged_by = actor
        self.acknowledged_at = timezone.now()
        self.save(update_fields=["status", "acknowledged_by", "acknowledged_at"])

    def mark_resolved(self, actor) -> None:
        self.status = self.STATUS_RESOLVED
        self.resolved_by = actor
        self.resolved_at = timezone.now()
        self.save(update_fields=["status", "resolved_by", "resolved_at"])

    def __str__(self) -> str:
        return f"[{self.severity}] {self.title}"


class OpsOperatorPermission(models.Model):
    """Granular operational role matrix for platform administrators."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="ops_permission",
    )
    role_label = models.CharField(max_length=80, default="اپراتور مشاهده‌گر")
    can_view_ops = models.BooleanField(default=True)
    can_run_backup_ops = models.BooleanField(default=False)
    can_manage_bugs = models.BooleanField(default=False)
    can_manage_alerts = models.BooleanField(default=False)
    can_approve_release = models.BooleanField(default=False)
    can_execute_rollback = models.BooleanField(default=False)
    can_manage_automation = models.BooleanField(default=False)
    can_manage_permissions = models.BooleanField(default=False)
    notes = models.CharField(max_length=255, blank=True, default="")
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="ops_permission_updates",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["user_id"]
        verbose_name = "دسترسی اپراتور عملیات"
        verbose_name_plural = "دسترسی‌های اپراتورهای عملیات"

    def __str__(self) -> str:
        return f"{self.user} ({self.role_label})"


class ReleaseApprovalRecord(models.Model):
    """Immutable, single-use owner approval binding exact SHAs, artifact, CI run, and Package B evidence."""

    candidate = models.ForeignKey(
        ReleaseCandidate,
        on_delete=models.CASCADE,
        related_name="approval_records",
    )
    source_sha = models.CharField(max_length=40)
    target_sha = models.CharField(max_length=40)
    artifact_sha256 = models.CharField(max_length=64)
    backup_set_id = models.CharField(max_length=48)
    backup_manifest_sha256 = models.CharField(max_length=64)
    backup_evidence_sha256 = models.CharField(max_length=64)
    ci_run_id = models.CharField(max_length=64, blank=True, default="")
    migration_level = models.CharField(max_length=16)
    approval_nonce = models.CharField(max_length=64, unique=True, editable=False)
    approval_digest = models.CharField(max_length=64, unique=True)
    approval_note = models.TextField(blank=True, default="")
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="ops_release_approvals",
    )
    approved_at = models.DateTimeField(default=timezone.now)
    consumed_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-approved_at", "-id"]
        verbose_name = "سند تأیید تغییرناپذیر انتشار"
        verbose_name_plural = "اسناد تأیید تغییرناپذیر انتشار"

    MAX_APPROVAL_AGE = timedelta(minutes=15)

    def compute_digest(self) -> str:
        payload = {
            "candidate_id": self.candidate_id,
            "source_sha": self.source_sha,
            "target_sha": self.target_sha,
            "artifact_sha256": self.artifact_sha256,
            "backup_set_id": self.backup_set_id,
            "backup_manifest_sha256": self.backup_manifest_sha256,
            "backup_evidence_sha256": self.backup_evidence_sha256,
            "ci_run_id": self.ci_run_id,
            "migration_level": self.migration_level,
            "approval_nonce": str(self.approval_nonce),
            "approved_by_id": self.approved_by_id,
            "approved_at": self.approved_at.astimezone(utc_timezone.utc).isoformat(timespec="microseconds"),
        }
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        # Domain-separated MAC: a database writer alone cannot mint a new approval.
        # Old unkeyed digests are intentionally invalidated; reapproval is required.
        return salted_hmac("rastisi.ops.release-approval.v2", raw, algorithm="sha256").hexdigest()

    def verify_signature(self, *, check_age=True) -> tuple[bool, str]:
        if not self.approved_at or timezone.is_naive(self.approved_at):
            return False, "زمان تأیید معتبر نیست."
        if not hmac.compare_digest(self.compute_digest(), self.approval_digest or ""):
            return False, "امضای سند تأیید معتبر نیست؛ تأیید مجدد الزامی است."
        if check_age:
            age = timezone.now() - self.approved_at
            if age < timedelta(0) or age > self.MAX_APPROVAL_AGE:
                return False, "مهلت ۱۵ دقیقه‌ای تأیید پایان یافته یا زمان آن معتبر نیست."
        return True, "ok"

    def verify_integrity(self, candidate: ReleaseCandidate, binding: dict | None) -> tuple[bool, str]:
        if self.revoked_at is not None:
            return False, "سند تأیید ابطال شده است."
        if self.consumed_at is not None:
            return False, "سند تأیید قبلاً مصرف شده است (جلوگیری از تکرار / anti-replay)."
        valid, why = self.verify_signature()
        if not valid:
            return False, why
        from django.contrib.auth import get_user_model
        from apps.ops_center.permissions import user_has_ops_permission

        actor = get_user_model().objects.filter(pk=self.approved_by_id).first()
        if not user_has_ops_permission(actor, "can_approve_release"):
            return False, "مجوز تأییدکننده لغو شده یا حساب او معتبر نیست."
        if (
            self.source_sha != candidate.source_sha
            or self.target_sha != candidate.target_sha
            or self.artifact_sha256 != candidate.artifact_sha256
            or self.migration_level != candidate.migration_level
            or (self.ci_run_id or "") != (candidate.ci_run_id or "")
        ):
            return False, "مشخصات نسخه کاندید پس از تأیید تغییر کرده است؛ تأیید مجدد الزامی است."
        if not isinstance(binding, dict):
            return False, "شواهد پشتیبان‌گیری زنده در دسترس نیست."
        if (
            self.backup_set_id != binding.get("backup_set_id")
            or self.backup_manifest_sha256 != binding.get("manifest_sha256")
            or self.backup_evidence_sha256 != binding.get("evidence_sha256")
        ):
            return False, "شواهد پشتیبان‌گیری پس از تأیید تغییر کرده است؛ تأیید مجدد الزامی است."
        return True, "ok"

    def __str__(self) -> str:
        return f"Approval#{self.pk}({self.target_sha[:12]}:{self.backup_set_id})"


class ReleaseBuildRequest(models.Model):
    """Durable, idempotent request for building a Release Candidate via GitHub Actions workflow_dispatch."""

    STATUS_REQUESTED = "requested"
    STATUS_DISPATCHED = "dispatched"
    STATUS_QUEUED = "queued"
    STATUS_IN_PROGRESS = "in_progress"
    STATUS_SUCCEEDED_UNVERIFIED = "succeeded_unverified"
    STATUS_VERIFIED = "verified"
    STATUS_FAILED = "failed"
    STATUS_CANCELLED = "cancelled"
    STATUS_TIMED_OUT = "timed_out"
    STATUS_AMBIGUOUS = "ambiguous"
    STATUS_INVALID_EVIDENCE = "invalid_evidence"

    STATUS_CHOICES = [
        (STATUS_REQUESTED, "درخواست ثبت شد"),
        (STATUS_DISPATCHED, "ارسال‌شده — منتظر شناسه اجرا در گیت‌هاب"),
        (STATUS_QUEUED, "در صف اجراکننده گیت‌هاب"),
        (STATUS_IN_PROGRESS, "در حال ساخت بسته و اجرای تست‌های CI"),
        (STATUS_SUCCEEDED_UNVERIFIED, "اجرای گیت‌هاب سبز شد — در انتظار راستی‌آزمایی مستقل"),
        (STATUS_VERIFIED, "شواهد مستقل تأیید و کاندید آماده شد"),
        (STATUS_FAILED, "ناموفق در ساخت یا CI"),
        (STATUS_CANCELLED, "لغوشده"),
        (STATUS_TIMED_OUT, "پایان مهلت انتظار"),
        (STATUS_AMBIGUOUS, "وضعیت نامعلوم — نیازمند همگام‌سازی و بررسی"),
        (STATUS_INVALID_EVIDENCE, "شواهد نامعتبر یا منقضی"),
    ]

    ACTIVE_STATUSES = (
        STATUS_REQUESTED,
        STATUS_DISPATCHED,
        STATUS_QUEUED,
        STATUS_IN_PROGRESS,
        STATUS_SUCCEEDED_UNVERIFIED,
    )
    TERMINAL_STATUSES = (
        STATUS_VERIFIED,
        STATUS_FAILED,
        STATUS_CANCELLED,
        STATUS_TIMED_OUT,
        STATUS_INVALID_EVIDENCE,
    )

    request_uuid = models.CharField(max_length=36, unique=True, editable=False)
    idempotency_key = models.CharField(max_length=128, unique=True, db_index=True)
    repo_id = models.BigIntegerField(null=True, blank=True, db_index=True)
    repo_slug = models.CharField(max_length=160)
    workflow_path = models.CharField(max_length=160, default=".github/workflows/release-candidate.yml")
    git_ref = models.CharField(max_length=80, default="main")
    source_sha = models.CharField(max_length=40, db_index=True)
    target_sha = models.CharField(max_length=40, db_index=True)
    ahead_commits_count = models.PositiveIntegerField(null=True, blank=True)
    status = models.CharField(
        max_length=24,
        choices=STATUS_CHOICES,
        default=STATUS_REQUESTED,
        db_index=True,
    )
    github_run_id = models.CharField(max_length=64, blank=True, default="", db_index=True)
    github_run_attempt = models.PositiveSmallIntegerField(default=1)
    github_run_url = models.URLField(blank=True, default="")
    github_workflow_url = models.URLField(blank=True, default="")
    status_message = models.TextField(blank=True, default="")
    last_error_code = models.CharField(max_length=64, blank=True, default="")
    poll_attempts = models.PositiveIntegerField(default=0)
    last_polled_at = models.DateTimeField(null=True, blank=True)
    dispatched_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    release_candidate = models.ForeignKey(
        ReleaseCandidate,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="build_requests",
    )
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="ops_build_requests",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(fields=["repo_id", "github_run_id"],
                                    condition=~models.Q(github_run_id=""),
                                    name="ops_unique_build_repo_run"),
        ]
        verbose_name = "درخواست ساخت بسته انتشار"
        verbose_name_plural = "درخواست‌های ساخت بسته انتشار"

    @property
    def is_active(self) -> bool:
        return self.status in self.ACTIVE_STATUSES

    @property
    def is_terminal(self) -> bool:
        return self.status in self.TERMINAL_STATUSES

    def save(self, *args, **kwargs):
        if not self.request_uuid:
            self.request_uuid = str(uuid.uuid4())
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"BuildRequest#{self.pk}({self.source_sha[:8]}..{self.target_sha[:8]}:{self.status})"


class PortableBundleUpload(models.Model):
    """Quarantined resumable upload session for Portable Verified Release Bundles."""

    STATUS_UPLOADING = "uploading"
    STATUS_UPLOADED = "uploaded"
    STATUS_VERIFYING = "verifying"
    STATUS_VERIFIED = "verified"
    STATUS_REJECTED = "rejected"
    STATUS_CHOICES = [
        (STATUS_UPLOADING, "در حال بارگذاری"),
        (STATUS_UPLOADED, "در صف راستی‌آزمایی اجراکننده"),
        (STATUS_VERIFYING, "در حال راستی‌آزمایی رمزنگاری"),
        (STATUS_VERIFIED, "تأییدشده و ثبت‌شده"),
        (STATUS_REJECTED, "ردشده توسط گیت امنیتی"),
    ]

    session_id = models.UUIDField(editable=False, unique=True, db_index=True)
    owner_principal = models.CharField(max_length=96, db_index=True, blank=True, default="", db_default="")
    expires_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="portable_bundle_uploads",
    )
    original_filename = models.CharField(max_length=180, blank=True, default="")
    bundle_sha256 = models.CharField(max_length=64, db_index=True)
    total_size = models.BigIntegerField()
    received_bytes = models.BigIntegerField(default=0)
    quarantine_relpath = models.CharField(max_length=180, blank=True, default="")
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default=STATUS_UPLOADING,
        db_index=True,
    )
    rejection_reason = models.TextField(blank=True, default="")
    receipt_sha256 = models.CharField(max_length=64, blank=True, default="")
    release_candidate = models.ForeignKey(
        ReleaseCandidate,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="portable_uploads",
    )
    import_job = models.ForeignKey(
        OpsOperationJob,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="portable_uploads",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    verified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = "بارگذاری بسته انتشار قابل حمل"
        verbose_name_plural = "بارگذاری‌های بسته انتشار قابل حمل"

    def save(self, *args, **kwargs):
        if not self.session_id:
            self.session_id = uuid.uuid4()
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"PortableUpload#{self.pk}({self.bundle_sha256[:12]}:{self.status})"
