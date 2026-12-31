from django.contrib import admin

from apps.ops_center.models import (
    OpsAlert,
    OpsAutomationConfig,
    OpsBugReport,
    OpsOperationJob,
    OpsOperatorPermission,
    ReleaseApprovalRecord,
    ReleaseBuildRequest,
    PortableBundleUpload,
    ReleaseCandidate,
)


@admin.register(OpsAutomationConfig)
class OpsAutomationConfigAdmin(admin.ModelAdmin):
    list_display = ("singleton_key", "backup_cadence_hours", "release_freshness_minutes", "retention_mode", "updated_at")


@admin.register(ReleaseCandidate)
class ReleaseCandidateAdmin(admin.ModelAdmin):
    list_display = ("title", "status", "ci_status", "ci_source", "migration_level", "backup_evidence_verified", "created_at")
    list_filter = ("status", "ci_status", "ci_source", "migration_level", "backup_evidence_verified")


@admin.register(ReleaseApprovalRecord)
class ReleaseApprovalRecordAdmin(admin.ModelAdmin):
    list_display = ("id", "candidate", "backup_set_id", "approved_by", "approved_at", "consumed_at", "revoked_at")
    readonly_fields = (
        "candidate",
        "source_sha",
        "target_sha",
        "artifact_sha256",
        "backup_set_id",
        "backup_manifest_sha256",
        "backup_evidence_sha256",
        "ci_run_id",
        "migration_level",
        "approval_nonce",
        "approval_digest",
        "approved_by",
        "approved_at",
    )


@admin.register(OpsOperationJob)
class OpsOperationJobAdmin(admin.ModelAdmin):
    list_display = ("id", "job_type", "status", "execution_mode", "is_simulated", "progress_percent", "created_at")
    list_filter = ("job_type", "status", "execution_mode", "is_simulated")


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


@admin.register(ReleaseBuildRequest)
class ReleaseBuildRequestAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "repo_slug",
        "status",
        "github_run_id",
        "source_sha",
        "target_sha",
        "release_candidate",
        "created_at",
    )
    list_filter = ("status", "git_ref")
    readonly_fields = (
        "request_uuid",
        "idempotency_key",
        "repo_id",
        "repo_slug",
        "workflow_path",
        "git_ref",
        "source_sha",
        "target_sha",
        "github_run_id",
        "github_run_attempt",
        "github_run_url",
        "github_workflow_url",
        "requested_by",
        "created_at",
        "updated_at",
    )


@admin.register(PortableBundleUpload)
class PortableBundleUploadAdmin(admin.ModelAdmin):
    list_display = (
        "session_id",
        "original_filename",
        "status",
        "received_bytes",
        "total_size",
        "release_candidate",
        "uploaded_by",
        "created_at",
    )
    list_filter = ("status",)
    readonly_fields = (
        "session_id",
        "original_filename",
        "bundle_sha256",
        "total_size",
        "received_bytes",
        "quarantine_relpath",
        "status",
        "rejection_reason",
        "receipt_sha256",
        "uploaded_by",
        "release_candidate",
        "import_job",
        "created_at",
        "updated_at",
    )
