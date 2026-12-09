from django.contrib import admin

from apps.ops_center.models import (
    OpsAlert,
    OpsAutomationConfig,
    OpsBugReport,
    OpsOperationJob,
    OpsOperatorPermission,
    ReleaseCandidate,
)


@admin.register(OpsAutomationConfig)
class OpsAutomationConfigAdmin(admin.ModelAdmin):
    list_display = ("singleton_key", "backup_cadence_hours", "retention_mode", "updated_at")


@admin.register(ReleaseCandidate)
class ReleaseCandidateAdmin(admin.ModelAdmin):
    list_display = ("title", "status", "ci_status", "migration_level", "backup_evidence_verified", "created_at")
    list_filter = ("status", "ci_status", "migration_level", "backup_evidence_verified")


@admin.register(OpsOperationJob)
class OpsOperationJobAdmin(admin.ModelAdmin):
    list_display = ("id", "job_type", "status", "execution_mode", "progress_percent", "created_at")
    list_filter = ("job_type", "status", "execution_mode")


@admin.register(OpsBugReport)
class OpsBugReportAdmin(admin.ModelAdmin):
    list_display = ("code", "title", "severity", "category", "status", "created_at")
    list_filter = ("severity", "category", "status")


@admin.register(OpsAlert)
class OpsAlertAdmin(admin.ModelAdmin):
    list_display = ("severity", "source", "title", "status", "created_at")
    list_filter = ("severity", "source", "status")


@admin.register(OpsOperatorPermission)
class OpsOperatorPermissionAdmin(admin.ModelAdmin):
    list_display = (
        "user",
        "role_label",
        "can_view_ops",
        "can_run_backup_ops",
        "can_approve_release",
        "can_execute_rollback",
        "can_manage_permissions",
    )
