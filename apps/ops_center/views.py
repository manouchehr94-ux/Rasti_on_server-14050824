"""Views for the RastiSi Complete Automated Operations & One-Click Release Center.

Covers all 12 required modules integrated inside Platform Admin (Persian RTL):
1. System health and service monitoring (`ops_overview`, `ops_health_probe`)
2. Backup management and scheduling (`ops_backups`, `ops_backup_action`, `ops_scheduler_apply`)
3. Verified backup sets, restore verification and retention (`ops_backup_sets`, `ops_backup_set_action`)
4. Automated testing and CI results (`ops_ci_results`, `ops_ci_sync`)
5. Active version and candidate release management (`ops_releases`, `ops_releases_discover`)
6. Secure one-click release approval and activation (`ops_release_detail`, `ops_release_approve`, `ops_release_activate`)
7. Release history and controlled rollback (`ops_release_history`, `ops_release_rollback`)
8. Bug reporting, tracking and correction workflow (`ops_bugs`, `ops_bug_detail`, `ops_bug_sync_ci`)
9. Alerts and notifications (`ops_alerts`, `ops_alert_action`)
10. Automation settings (`ops_automation`)
11. Operation progress, logs and audit history (`ops_jobs`, `ops_job_detail`)
12. User permissions and security controls (`ops_permissions`)
"""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth import get_user_model
import json
import time

from django.http import HttpResponse, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.ops_center.models import (
    OpsAlert,
    OpsAutomationConfig,
    OpsBugReport,
    OpsOperationJob,
    OpsOperatorPermission,
    ReleaseCandidate,
)
from apps.ops_center.permissions import (
    PERMISSION_FLAGS,
    get_user_ops_capabilities,
    is_platform_owner,
    ops_owner_required,
    ops_permission_required,
)
from apps.ops_center.services import ci_integration, notifications, owner_signer_client
from apps.ops_center.services import engine_adapter as engine
from apps.portal.models import PlatformAuditLogEntry
from apps.portal.services.platform_config_service import record_platform_audit_event

User = get_user_model()

STATUS_LABELS = {
    "verified": ("تأییدشده", "pa-ok"),
    "pending": ("در انتظار", "pa-warn"),
    "running": ("در حال اجرا", "pa-info"),
    "queued_for_runner": ("در صف اجراکننده مجاز", "pa-info"),
    "warning": ("هشدار", "pa-warn"),
    "failed": ("ناموفق", "pa-err"),
    "blocked": ("مسدودشده", "pa-err"),
    "unavailable": ("ناموجود", "pa-info"),
}


def _audit(actor, action_code: str, object_type: str, object_id: str, object_label: str, result: str = "success"):
    record_platform_audit_event(
        actor=actor,
        action_code=action_code,
        object_type=object_type,
        object_id=str(object_id),
        object_label=str(object_label)[:200],
        result=("queued" if result == "queued_for_runner" else str(result or "")[:10]),
    )


def _base_ctx(request, page_title: str, active_nav: str) -> dict:
    paths = engine.get_state_paths()
    rt_sha = engine.get_runtime_code_sha()
    return {
        "page_title": page_title,
        "active_nav": active_nav,
        "ops_mode": paths["mode"],
        "ops_is_preview": paths["is_preview"],
        "ops_runtime_code_sha": rt_sha,
        "ops_runtime_short_sha": rt_sha[:12] if rt_sha else "",
        "ops_caps": get_user_ops_capabilities(request.user),
        "ops_is_platform_owner": is_platform_owner(request.user),
        "ops_status_labels": STATUS_LABELS,
    }


def ops_favicon(request):
    """Serve lightweight inline SVG favicon (HTTP 200) to avoid 404 noise in browser preview."""
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
        '<rect width="32" height="32" rx="7" fill="#1e3a5f"/>'
        '<text x="16" y="22" text-anchor="middle" font-size="18" font-family="sans-serif" fill="#ffffff">R</text>'
        '</svg>'
    )
    return HttpResponse(svg, content_type="image/svg+xml")


def _build_release_workflow_steps(cand: ReleaseCandidate, eval_res: dict, latest_approval) -> list[dict]:
    """UX-07: Unified step-by-step release pipeline with honest statuses (never fake progress)."""
    gates_by_key = {g["key"]: g for g in eval_res.get("gates", [])}
    is_activated = cand.status == ReleaseCandidate.STATUS_ACTIVATED
    is_rolled_back = cand.status == ReleaseCandidate.STATUS_ROLLED_BACK
    is_terminal = is_activated or is_rolled_back

    ci_gate = gates_by_key.get("ci_green", {})
    mig_gate = gates_by_key.get("migration_safety", {})
    bk_gate = gates_by_key.get("backup_evidence", {})

    ci_ok = bool(ci_gate.get("ok")) or (is_terminal and cand.ci_status == ReleaseCandidate.CI_VERIFIED)
    mig_ok = bool(mig_gate.get("ok")) or (
        is_terminal and cand.migration_level in (ReleaseCandidate.MIGRATION_NONE, ReleaseCandidate.MIGRATION_ADDITIVE)
    )
    bk_historical_ok = bool(is_terminal and cand.backup_set_id)
    bk_ok = bool(bk_gate.get("ok")) or bk_historical_ok
    bk_detail = (
        f"بسته پشتیبان {cand.backup_set_id} هنگام فعال‌سازی متصل و تأیید شده بود (تاریخی)."
        if (is_terminal and cand.backup_set_id and not bk_gate.get("ok"))
        else (bk_gate.get("detail") or "در انتظار شواهد پشتیبان")
    )

    if latest_approval and latest_approval.consumed_at:
        appr_step_status = "consumed"
        appr_step_detail = f"سند تأیید #{latest_approval.pk} ثبت و در فعال‌سازی مصرف شده است (بازپخش مسدود)."
    elif latest_approval and not latest_approval.revoked_at:
        appr_step_status = "verified"
        appr_step_detail = f"سند تأیید تغییرناپذیر #{latest_approval.pk} ثبت و معتبر است."
    elif is_terminal:
        appr_step_status = "unknown"
        appr_step_detail = "وضعیت تاریخی تأیید برای این رکورد بسته شده است."
    elif eval_res.get("pre_approval_ok"):
        appr_step_status = "pending"
        appr_step_detail = "همه ۶ گیت پیش‌نیاز سبز هستند؛ آماده ثبت تأیید رسمی مالک."
    else:
        appr_step_status = "blocked"
        appr_step_detail = "پس از سبز شدن ۶ گیت پیش‌نیاز فعال می‌شود."

    if cand.post_release_health_status in ("verified", "warning", "failed", "unavailable"):
        post_health_status = cand.post_release_health_status
        post_health_detail = f"وضعیت ثبت‌شده: {cand.post_release_health_status}"
    elif is_terminal:
        post_health_status = "unknown"
        post_health_detail = "پایش سلامت پس از انتشار برای این رکورد تاریخی ثبت نشده است (نامشخص — به معنای خطا نیست)."
    else:
        post_health_status = "pending"
        post_health_detail = "پس از اجرای فعال‌سازی به‌صورت خودکار ثبت می‌شود."

    # Step 1..8: Unified release pipeline separating historical outcomes from live eligibility (R2-04/R2-05)
    steps = [
        {
            "num": 1,
            "title": "شناسایی کاندید انتشار",
            "status": "verified",
            "detail": f"کاندید #{cand.pk} برای {cand.target_sha[:12]} ثبت شده است.",
        },
        {
            "num": 2,
            "title": "مرحله‌بندی و اثرانگشت بسته",
            "status": "verified" if cand.release_id else "pending",
            "detail": f"شناسه بسته: {cand.release_id}" if cand.release_id else "هنوز بسته مرحله‌بندی (stage) نشده است.",
        },
        {
            "num": 3,
            "title": "تأیید خودکار CI",
            "status": "verified" if ci_ok else (
                "unavailable" if cand.ci_status == ReleaseCandidate.CI_UNAVAILABLE else "failed"
            ),
            "detail": ci_gate.get("detail") or cand.ci_summary or "در انتظار بررسی CI",
        },
        {
            "num": 4,
            "title": "ارزیابی مهاجرت پایگاه‌داده",
            "status": "verified" if mig_ok else "failed",
            "detail": mig_gate.get("detail") or cand.get_migration_level_display(),
        },
        {
            "num": 5,
            "title": "پشتیبان تأییدشده و تست بازیابی",
            "status": "verified" if bk_ok else "failed",
            "detail": bk_detail,
        },
        {
            "num": 6,
            "title": "تأیید رسمی مالک",
            "status": appr_step_status,
            "detail": appr_step_detail,
        },
        {
            "num": 7,
            "title": "اجرای فعال‌سازی انتشار",
            "status": "verified" if is_activated else (
                "warning" if is_rolled_back else (
                    "failed" if cand.status == ReleaseCandidate.STATUS_FAILED else (
                        "pending" if (latest_approval and eval_res.get("all_passed")) else "blocked"
                    )
                )
            ),
            "detail": (
                "نسخه با موفقیت فعال شده است."
                if is_activated
                else (
                    "این نسخه قبلاً فعال شده بود و اکنون بازگشت داده شده است."
                    if is_rolled_back
                    else ("آماده اجرای فعال‌سازی" if (latest_approval and eval_res.get("all_passed")) else "نیازمند تأیید رسمی مالک")
                )
            ),
        },
        {
            "num": 8,
            "title": "پایش سلامت پس از انتشار",
            "status": post_health_status,
            "detail": post_health_detail,
        },
    ]
    return steps


# ---------------------------------------------------------------------------
# Module 1: System health and service monitoring
# ---------------------------------------------------------------------------

@ops_permission_required("can_view_ops")
def ops_overview(request):
    health = engine.read_system_health()
    config = OpsAutomationConfig.get_solo()
    backup_sets = engine.list_backup_sets()
    scheduler_status = engine.read_scheduler_status()
    runner_health = engine.read_runner_health()
    recent_jobs = OpsOperationJob.objects.select_related("triggered_by")[:8]
    active_alerts = OpsAlert.objects.exclude(status=OpsAlert.STATUS_RESOLVED)[:6]
    open_bugs_count = OpsBugReport.objects.exclude(status=OpsBugReport.STATUS_CLOSED).count()
    candidates = ReleaseCandidate.objects.all()[:5]

    ctx = _base_ctx(request, "مرکز عملیات و پایش سلامت", "ops-overview")
    ctx.update(
        {
            "health": health,
            "config": config,
            "scheduler_status": scheduler_status,
            "runner_health": runner_health,
            "backup_sets_count": len(backup_sets),
            "verified_sets_count": sum(1 for s in backup_sets if s["release_eligible"]),
            "recent_jobs": recent_jobs,
            "active_alerts": active_alerts,
            "active_alerts_count": OpsAlert.objects.filter(status=OpsAlert.STATUS_ACTIVE).count(),
            "open_bugs_count": open_bugs_count,
            "candidates": candidates,
        }
    )
    return render(request, "ops_center/overview.html", ctx)


@require_POST
@ops_permission_required("can_view_ops")
def ops_health_probe(request):
    job = engine.trigger_health_probe(request.user)
    _audit(request.user, "ops.health.probe", "OpsOperationJob", job.pk, job.summary, result=job.status)
    messages.info(request, f"پایش سلامت ثبت شد: {job.summary}")
    return redirect("portal_platform_admin:ops-overview")


# ---------------------------------------------------------------------------
# Module 2: Backup management and scheduling
# ---------------------------------------------------------------------------

@ops_permission_required("can_view_ops")
def ops_backups(request):
    health = engine.read_system_health()
    config = OpsAutomationConfig.get_solo()
    backup_sets = engine.list_backup_sets()
    scheduler_status = engine.read_scheduler_status()
    runner_health = engine.read_runner_health()
    backup_jobs = OpsOperationJob.objects.filter(
        job_type__in=[
            OpsOperationJob.JOB_BACKUP_RUN,
            OpsOperationJob.JOB_BACKUP_VERIFY,
            OpsOperationJob.JOB_RESTORE_DRILL,
            OpsOperationJob.JOB_RETENTION_PLAN,
            OpsOperationJob.JOB_SCHEDULER_APPLY,
        ]
    ).select_related("triggered_by")[:12]

    ctx = _base_ctx(request, "مدیریت و زمان‌بندی پشتیبان‌گیری", "ops-backups")
    ctx.update(
        {
            "health": health,
            "config": config,
            "scheduler_status": scheduler_status,
            "runner_health": runner_health,
            "latest_set": backup_sets[0] if backup_sets else None,
            "backup_sets_count": len(backup_sets),
            "backup_jobs": backup_jobs,
        }
    )
    return render(request, "ops_center/backups.html", ctx)


@require_POST
@ops_permission_required("can_run_backup_ops")
def ops_backup_action(request):
    action = (request.POST.get("action") or "").strip()
    if action == "backup_run":
        job = engine.trigger_backup_run(request.user)
        _audit(request.user, "ops.backup.run", "OpsOperationJob", job.pk, job.summary, result=job.status)
        if job.status == OpsOperationJob.STATUS_FAILED:
            messages.error(request, job.summary)
        else:
            messages.success(request, job.summary)
    elif action == "backup_verify":
        job = engine.trigger_backup_verify(request.user)
        _audit(request.user, "ops.backup.verify", "OpsOperationJob", job.pk, job.summary, result=job.status)
        if job.status == OpsOperationJob.STATUS_FAILED:
            messages.error(request, job.summary)
        else:
            messages.info(request, job.summary)
    elif action == "restore_drill":
        job = engine.trigger_restore_drill(request.user)
        _audit(request.user, "ops.backup.restore_drill", "OpsOperationJob", job.pk, job.summary, result=job.status)
        if job.status == OpsOperationJob.STATUS_FAILED:
            messages.error(request, job.summary)
        else:
            messages.success(request, job.summary)
    elif action == "retention_plan":
        job = engine.trigger_retention_plan(request.user)
        _audit(request.user, "ops.backup.retention_plan", "OpsOperationJob", job.pk, job.summary, result=job.status)
        messages.info(request, job.summary)
    else:
        messages.error(request, "عملیات انتخاب‌شده معتبر نیست.")
    return redirect("portal_platform_admin:ops-backups")


@require_POST
@ops_permission_required("can_manage_automation")
def ops_scheduler_apply(request):
    """UX-13: Safely apply & read back backup schedule state (never activates prod timers)."""
    job = engine.trigger_scheduler_apply(request.user)
    _audit(request.user, "ops.scheduler.apply", "OpsOperationJob", job.pk, job.summary, result=job.status)
    if job.status == OpsOperationJob.STATUS_FAILED:
        messages.error(request, job.summary)
    else:
        messages.success(request, job.summary)
    next_name = (request.POST.get("next") or "ops-backups").strip()
    if next_name not in ("ops-backups", "ops-automation"):
        next_name = "ops-backups"
    return redirect(f"portal_platform_admin:{next_name}")


# ---------------------------------------------------------------------------
# Module 3: Verified backup sets, restore verification and retention management
# ---------------------------------------------------------------------------

@ops_permission_required("can_view_ops")
def ops_backup_sets(request):
    health = engine.read_system_health()
    config = OpsAutomationConfig.get_solo()
    sets = engine.list_backup_sets()

    ctx = _base_ctx(request, "بسته‌های پشتیبان، تست بازیابی و نگهداری", "ops-backup-sets")
    ctx.update(
        {
            "health": health,
            "config": config,
            "backup_sets": sets,
            "retention_plan": health["retention_plan"],
        }
    )
    return render(request, "ops_center/backup_sets.html", ctx)


@require_POST
@ops_permission_required("can_run_backup_ops")
def ops_backup_set_action(request):
    action = (request.POST.get("action") or "").strip()
    set_id = (request.POST.get("backup_set_id") or "").strip()
    reason = (request.POST.get("reason") or "").strip()

    if action == "pin" and set_id:
        job = engine.toggle_backup_pin(request.user, set_id, pin=True, reason=reason)
        _audit(request.user, "ops.backup.pin", "OpsOperationJob", job.pk, job.summary, result=job.status)
        messages.success(request, job.summary)
    elif action == "unpin" and set_id:
        job = engine.toggle_backup_pin(request.user, set_id, pin=False)
        _audit(request.user, "ops.backup.unpin", "OpsOperationJob", job.pk, job.summary, result=job.status)
        messages.info(request, job.summary)
    elif action == "verify" and set_id:
        job = engine.trigger_backup_verify(request.user, backup_set_id=set_id)
        _audit(request.user, "ops.backup.verify", "OpsOperationJob", job.pk, job.summary, result=job.status)
        if job.status == OpsOperationJob.STATUS_FAILED:
            messages.error(request, job.summary)
        else:
            messages.info(request, job.summary)
    elif action == "restore_drill" and set_id:
        job = engine.trigger_restore_drill(request.user, backup_set_id=set_id)
        _audit(request.user, "ops.backup.restore_drill", "OpsOperationJob", job.pk, job.summary, result=job.status)
        if job.status == OpsOperationJob.STATUS_FAILED:
            messages.error(request, job.summary)
        else:
            messages.success(request, job.summary)
    elif action == "retention_plan":
        job = engine.trigger_retention_plan(request.user)
        _audit(request.user, "ops.backup.retention_plan", "OpsOperationJob", job.pk, job.summary, result=job.status)
        messages.info(request, job.summary)
    else:
        messages.error(request, "پارامتر عملیات بسته پشتیبان نامعتبر است.")
    return redirect("portal_platform_admin:ops-backup-sets")


# ---------------------------------------------------------------------------
# Module 4: Automated testing and CI results
# ---------------------------------------------------------------------------

@ops_permission_required("can_view_ops")
def ops_ci_results(request):
    config = OpsAutomationConfig.get_solo()
    candidates = ReleaseCandidate.objects.all()
    verified_ci = candidates.filter(ci_status=ReleaseCandidate.CI_VERIFIED).count()
    failed_ci = candidates.filter(ci_status=ReleaseCandidate.CI_FAILED).count()
    pending_ci = candidates.filter(
        ci_status__in=[ReleaseCandidate.CI_PENDING, ReleaseCandidate.CI_RUNNING, ReleaseCandidate.CI_UNAVAILABLE]
    ).count()

    ctx = _base_ctx(request, "تست‌های خودکار و نتایج CI", "ops-ci")
    ctx.update(
        {
            "config": config,
            "candidates": candidates,
            "verified_ci": verified_ci,
            "failed_ci": failed_ci,
            "pending_ci": pending_ci,
        }
    )
    return render(request, "ops_center/ci_results.html", ctx)


@require_POST
@ops_permission_required("can_approve_release")
def ops_ci_sync(request, pk: int):
    """Synchronize authoritative CI & migration evidence for a candidate (never manual spoofing)."""
    cand = get_object_or_404(ReleaseCandidate, pk=pk)
    paths = engine.get_state_paths()
    now = timezone.now()
    res = ci_integration.sync_candidate_ci(cand)
    status = OpsOperationJob.STATUS_VERIFIED if res["ok"] else (
        OpsOperationJob.STATUS_UNAVAILABLE if res["ci_status"] == ReleaseCandidate.CI_UNAVAILABLE else OpsOperationJob.STATUS_FAILED
    )
    job = OpsOperationJob.objects.create(
        job_type=OpsOperationJob.JOB_CI_REFRESH,
        status=status,
        execution_mode=paths["mode"],
        is_simulated=False,
        progress_percent=100,
        summary=res["summary"][:250],
        steps_json=[engine._step("همگام‌سازی شواهد معتبر CI و گزارش مهاجرت", res["ci_status"], res["summary"])],
        log_text=engine.sanitize_log(
            f"source={res['ci_source']}\nci_status={res['ci_status']}\n"
            f"jobs={res['jobs_passed']}/{res['jobs_total']}\nmigration={res['migration_level']}"
        ),
        source_sha=cand.source_sha,
        target_sha=cand.target_sha,
        release_candidate=cand,
        triggered_by=request.user,
        started_at=now,
        finished_at=now,
    )
    _audit(request.user, "ops.ci.sync", "ReleaseCandidate", cand.pk, f"{cand.title} ({res['ci_status']})", result=job.status)
    if res["ok"]:
        messages.success(request, res["summary"])
    else:
        messages.warning(request, res["summary"])
    return redirect("portal_platform_admin:ops-release-detail", pk=cand.pk)


# ---------------------------------------------------------------------------
# Module 5: Active version and candidate release management
# ---------------------------------------------------------------------------

@ops_permission_required("can_view_ops")
def ops_releases(request):
    health = engine.read_system_health()
    config = OpsAutomationConfig.get_solo()

    if request.method == "POST":
        if not get_user_ops_capabilities(request.user)["can_approve_release"]:
            messages.error(request, "شما مجوز ثبت نسخه کاندید جدید را ندارید.")
            return redirect("portal_platform_admin:ops-releases")

        title = (request.POST.get("title") or "").strip()
        branch_name = (request.POST.get("branch_name") or "").strip()
        source_sha = (request.POST.get("source_sha") or "").strip().lower()
        target_sha = (request.POST.get("target_sha") or "").strip().lower()
        artifact_sha256 = (request.POST.get("artifact_sha256") or "").strip().lower()
        release_id = (request.POST.get("release_id") or "").strip()[:80]
        change_summary = (request.POST.get("change_summary") or "").strip()[:2000]
        risk_level = (request.POST.get("risk_level") or ReleaseCandidate.RISK_MEDIUM).strip()
        if risk_level not in dict(ReleaseCandidate.RISK_CHOICES):
            risk_level = ReleaseCandidate.RISK_MEDIUM
        expected_downtime_text = (request.POST.get("expected_downtime_text") or "").strip()[:160]
        pr_raw = (request.POST.get("pr_number") or "").strip()
        pr_number = int(pr_raw) if pr_raw.isdigit() else None

        if not title or not engine.SHA40_RE.fullmatch(source_sha) or not engine.SHA40_RE.fullmatch(target_sha) or not engine.SHA256_RE.fullmatch(artifact_sha256):
            messages.error(request, "عنوان، source SHA (۴۰ کاراکتر)، target SHA (۴۰ کاراکتر) و SHA-256 بسته (۶۴ کاراکتر) الزامی و باید معتبر باشند.")
            return redirect("portal_platform_admin:ops-releases")

        # SECURITY: NEVER trust manual POST for ci_status or migration_level!
        # Candidates start fail-closed (CI_UNAVAILABLE + MIGRATION_REVIEW) until authoritative CI sync.
        cand = ReleaseCandidate.objects.create(
            title=title,
            branch_name=branch_name,
            pr_number=pr_number,
            source_sha=source_sha,
            target_sha=target_sha,
            artifact_sha256=artifact_sha256,
            release_id=release_id or None,
            change_summary=change_summary,
            risk_level=risk_level,
            expected_downtime_text=expected_downtime_text or "نامشخص — برآورد زمان توقف ثبت نشده است",
            migration_level=ReleaseCandidate.MIGRATION_REVIEW,
            ci_status=ReleaseCandidate.CI_UNAVAILABLE,
            ci_source=None,
            ci_jobs_passed=0,
            ci_jobs_total=0,
            ci_summary="در انتظار همگام‌سازی خودکار از منبع معتبر CI (ثبت دستی پذیرفته نمی‌شود).",
            status=ReleaseCandidate.STATUS_READY,
            created_by=request.user,
        )
        _audit(request.user, "ops.release.candidate_created", "ReleaseCandidate", cand.pk, cand.title)
        messages.success(
            request,
            f"نسخه کاندید «{cand.title}» ثبت شد. برای ارزیابی گیت‌ها، همگام‌سازی معتبر CI را اجرا کنید.",
        )
        return redirect("portal_platform_admin:ops-release-detail", pk=cand.pk)

    candidates = []
    for cand in ReleaseCandidate.objects.select_related("approved_by", "created_by"):
        eval_res = engine.evaluate_release_gates(cand, config=config)
        is_terminal = cand.status in (ReleaseCandidate.STATUS_ACTIVATED, ReleaseCandidate.STATUS_ROLLED_BACK)
        gates_1_to_5_ok = all(g["ok"] for g in eval_res["gates"][:5])
        gate_6_ok = eval_res["gates"][5]["ok"] if len(eval_res["gates"]) > 5 else False
        can_auto_prep = (not is_terminal) and gates_1_to_5_ok and (not gate_6_ok)
        is_eligible = (not is_terminal) and (eval_res["pre_approval_ok"] or can_auto_prep)
        is_simulated_ci = (cand.ci_source == "preview_synthetic") or (
            health.get("is_preview") and cand.ci_source not in ("github_api",)
        )
        candidates.append(
            {
                "obj": cand,
                "eval": eval_res,
                "is_terminal": is_terminal,
                "can_auto_prep_backup": can_auto_prep,
                "is_eligible": is_eligible,
                "is_simulated_ci": is_simulated_ci,
            }
        )

    ctx = _base_ctx(request, "نسخه فعال و مدیریت کاندیدهای انتشار", "ops-releases")
    ctx.update(
        {
            "health": health,
            "candidates": candidates,
            "risk_choices": ReleaseCandidate.RISK_CHOICES,
        }
    )
    return render(request, "ops_center/releases.html", ctx)


@require_POST
@ops_permission_required("can_approve_release")
def ops_releases_discover(request):
    """UX-05: Automatically discover eligible release candidates from authoritative CI evidence."""
    paths = engine.get_state_paths()
    now = timezone.now()
    res = ci_integration.discover_github_candidates(actor=request.user)
    job = OpsOperationJob.objects.create(
        job_type=OpsOperationJob.JOB_CI_DISCOVER,
        status=OpsOperationJob.STATUS_VERIFIED if res["ok"] else OpsOperationJob.STATUS_UNAVAILABLE,
        execution_mode=paths["mode"],
        is_simulated=False,
        progress_percent=100,
        summary=res["message"][:250],
        steps_json=[engine._step("کشف خودکار کاندیدهای انتشار", "verified" if res["ok"] else "unavailable", res["message"])],
        log_text=engine.sanitize_log(
            f"discovered={res['discovered']} updated={res['updated']} skipped={res['skipped']}"
        ),
        triggered_by=request.user,
        started_at=now,
        finished_at=now,
    )
    _audit(request.user, "ops.release.discover", "OpsOperationJob", job.pk, res["message"], result=job.status)
    if res["ok"]:
        messages.success(request, res["message"])
    else:
        messages.warning(request, res["message"])
    return redirect("portal_platform_admin:ops-releases")


# ---------------------------------------------------------------------------
# Module 6: Secure one-click release approval and activation
# ---------------------------------------------------------------------------

@ops_permission_required("can_view_ops")
def ops_release_detail(request, pk: int):
    cand = get_object_or_404(ReleaseCandidate.objects.select_related("approved_by", "created_by"), pk=pk)
    eval_res = engine.evaluate_release_gates(cand)
    jobs = cand.jobs.select_related("triggered_by")[:10]
    latest_approval = cand.approval_records.select_related("approved_by").order_by("-approved_at").first()
    is_terminal = cand.status in (ReleaseCandidate.STATUS_ACTIVATED, ReleaseCandidate.STATUS_ROLLED_BACK)
    workflow_steps = _build_release_workflow_steps(cand, eval_res, latest_approval)
    historical_evidence = engine.build_historical_release_evidence(cand, latest_approval)
    gates_1_to_5_ok = all(g["ok"] for g in eval_res["gates"][:5])
    gate_6_ok = eval_res["gates"][5]["ok"] if len(eval_res["gates"]) > 5 else False
    can_auto_prep_backup = (not is_terminal) and gates_1_to_5_ok and (not gate_6_ok)
    can_one_click_release = (not is_terminal) and (eval_res["pre_approval_ok"] or can_auto_prep_backup)

    active_release = engine.read_active_release()
    owner_signer_status = (
        owner_signer_client.get_signer_status_safe()
        if (not engine.get_state_paths()["is_preview"] and is_platform_owner(request.user))
        else None
    )
    ctx = _base_ctx(request, f"بررسی و فعال‌سازی انتشار: {cand.title}", "ops-releases")
    ctx.update(
        {
            "candidate": cand,
            "active_release": active_release,
            "owner_signer_status": owner_signer_status,
            "eval": eval_res,
            "jobs": jobs,
            "latest_approval": latest_approval,
            "is_terminal": is_terminal,
            "workflow_steps": workflow_steps,
            "historical_evidence": historical_evidence,
            "can_auto_prep_backup": can_auto_prep_backup,
            "can_one_click_release": can_one_click_release,
            "is_simulated_ci": (cand.ci_source == "preview_synthetic"),
        }
    )
    return render(request, "ops_center/release_detail.html", ctx)


@require_POST
@ops_permission_required("can_approve_release")
def ops_release_stage(request, pk: int):
    cand = get_object_or_404(ReleaseCandidate, pk=pk)
    artifact_path = request.POST.get("artifact_path", "").strip()
    job = engine.trigger_release_stage(request.user, cand, artifact_path=artifact_path)
    if job.status in (OpsOperationJob.STATUS_BLOCKED, OpsOperationJob.STATUS_FAILED):
        messages.error(request, job.summary)
    elif job.status == OpsOperationJob.STATUS_QUEUED:
        messages.info(request, job.summary)
    else:
        messages.success(request, job.summary)
    return redirect("portal_platform_admin:ops-release-detail", pk=cand.pk)


@require_POST
@ops_permission_required("can_approve_release")
def ops_release_approve(request, pk: int):
    """UX-08: Local preview approval; disabled in production in favor of independent WebAuthn owner auth."""
    cand = get_object_or_404(ReleaseCandidate, pk=pk)
    if not engine.get_state_paths()["is_preview"]:
        _audit(request.user, "ops.release.approve.blocked_legacy", "ReleaseCandidate", cand.pk, cand.title, result="blocked")
        return HttpResponseForbidden(
            "در حالت تولید، تأیید چک‌باکسی غیرفعال است؛ فعال‌سازی منحصراً از طریق احراز هویت مستقل WebAuthn مالک انجام می‌شود."
        )
    consent_checked = request.POST.get("confirm_owner_consent") == "on"
    confirm_sha = (request.POST.get("confirm_target_sha") or "").strip().lower()
    approval_note = (request.POST.get("approval_note") or "").strip()

    if not consent_checked and confirm_sha != cand.target_sha[:12]:
        messages.error(
            request,
            "برای ثبت تأیید رسمی، تیک تأیید صریح مالک برای انتشار این نسخه را فعال کنید.",
        )
        return redirect("portal_platform_admin:ops-release-detail", pk=cand.pk)

    ok, msg, job = engine.approve_release_candidate(request.user, cand, approval_note=approval_note)
    _audit(request.user, "ops.release.approve", "ReleaseCandidate", cand.pk, f"{cand.title} ({cand.target_sha[:12]})", result="success" if ok else "blocked")
    if ok:
        messages.success(request, msg)
    else:
        messages.error(request, msg)
    return redirect("portal_platform_admin:ops-release-detail", pk=cand.pk)


@require_POST
@ops_permission_required("can_approve_release")
def ops_release_activate(request, pk: int):
    """UX-08: Local preview activation; disabled in production in favor of independent WebAuthn owner auth."""
    cand = get_object_or_404(ReleaseCandidate, pk=pk)
    if not engine.get_state_paths()["is_preview"]:
        _audit(request.user, "ops.release.activate.blocked_legacy", "ReleaseCandidate", cand.pk, cand.title, result="blocked")
        return HttpResponseForbidden(
            "در حالت تولید، فعال‌سازی چک‌باکسی غیرفعال است؛ فعال‌سازی منحصراً از طریق احراز هویت مستقل WebAuthn مالک انجام می‌شود."
        )
    consent_checked = request.POST.get("confirm_activate_consent") == "on"
    confirm_phrase = (request.POST.get("confirm_activate") or "").strip().lower()

    if not consent_checked and confirm_phrase != cand.target_sha[:12]:
        messages.error(
            request,
            "برای اجرای فعال‌سازی یک‌کلیکی، تیک تأیید صریح اجرا را فعال کنید.",
        )
        return redirect("portal_platform_admin:ops-release-detail", pk=cand.pk)

    ok, msg, job = engine.activate_release_candidate(request.user, cand)
    _audit(request.user, "ops.release.activate", "ReleaseCandidate", cand.pk, f"{cand.title} ({cand.target_sha[:12]})", result="success" if ok else "blocked")
    if ok:
        messages.success(request, msg)
    else:
        messages.error(request, msg)
    return redirect("portal_platform_admin:ops-release-detail", pk=cand.pk)


@require_POST
@ops_permission_required("can_approve_release")
def ops_release_authorize_activate(request, pk: int):
    """R3-02: Local preview single-consent activation; production requires independent WebAuthn owner auth."""
    cand = get_object_or_404(ReleaseCandidate, pk=pk)
    if not engine.get_state_paths()["is_preview"]:
        _audit(request.user, "ops.release.authorize_activate.blocked_legacy", "ReleaseCandidate", cand.pk, cand.title, result="blocked")
        return HttpResponseForbidden(
            "در حالت تولید، فعال‌سازی چک‌باکسی غیرفعال است؛ فعال‌سازی منحصراً از طریق احراز هویت مستقل WebAuthn مالک انجام می‌شود."
        )
    consent_checked = request.POST.get("confirm_release_consent") == "on"
    approval_note = (request.POST.get("approval_note") or "").strip()

    if not consent_checked:
        messages.error(
            request,
            "برای تأیید و فعال‌سازی نسخه، تیک تأیید صریح مالک سامانه را فعال کنید.",
        )
        return redirect("portal_platform_admin:ops-release-detail", pk=cand.pk)

    ok, msg, job, prep_job = engine.authorize_and_activate_release(
        request.user,
        cand,
        approval_note=approval_note,
        auto_prepare_backup=True,
    )
    _audit(
        request.user,
        "ops.release.authorize_activate",
        "ReleaseCandidate",
        cand.pk,
        f"{cand.title} ({cand.target_sha[:12]})",
        result="success" if ok else "blocked",
    )
    if ok:
        messages.success(request, msg)
    elif prep_job is not None and prep_job.status == OpsOperationJob.STATUS_QUEUED:
        messages.info(request, msg)
    else:
        messages.error(request, msg)
    return redirect("portal_platform_admin:ops-release-detail", pk=cand.pk)


@require_POST
@ops_permission_required("can_run_backup_ops")
def ops_release_prepare_backup(request, pk: int):
    """WP2: Explicitly prepare a fresh verified+restored backup bound to candidate.source_sha."""
    cand = get_object_or_404(ReleaseCandidate, pk=pk)
    ok, msg, job = engine.prepare_release_backup(request.user, cand)
    _audit(
        request.user,
        "ops.release.prepare_backup",
        "ReleaseCandidate",
        cand.pk,
        f"{cand.title} ({cand.source_sha[:12]})",
        result="success" if ok else "queued",
    )
    if ok:
        messages.success(request, msg)
    else:
        messages.info(request, msg)
    return redirect("portal_platform_admin:ops-release-detail", pk=cand.pk)


# ---------------------------------------------------------------------------
# Module 7: Release history and controlled rollback
# ---------------------------------------------------------------------------

@ops_permission_required("can_view_ops")
def ops_release_history(request):
    health = engine.read_system_health()
    history = engine.read_release_history(limit=50)
    rollback_targets = engine.get_approved_rollback_targets()

    owner_signer_status = (
        owner_signer_client.get_signer_status_safe()
        if (not engine.get_state_paths()["is_preview"] and is_platform_owner(request.user))
        else None
    )
    ctx = _base_ctx(request, "تاریخچه انتشار و بازگشت کنترل‌شده", "ops-release-history")
    ctx.update(
        {
            "health": health,
            "history": history,
            "rollback_targets": rollback_targets,
            "owner_signer_status": owner_signer_status,
        }
    )
    return render(request, "ops_center/release_history.html", ctx)


@require_POST
@ops_permission_required("can_execute_rollback")
def ops_release_rollback(request):
    """UX-06/10/11 & SEC-01: Local preview rollback; production requires independent WebAuthn owner auth."""
    if not engine.get_state_paths()["is_preview"]:
        _audit(request.user, "ops.release.rollback.blocked_legacy", "OpsOperationJob", "rollback", "checkbox_blocked", result="blocked")
        return HttpResponseForbidden(
            "در حالت تولید، بازگشت چک‌باکسی غیرفعال است؛ بازگشت کنترل‌شده منحصراً از طریق احراز هویت مستقل WebAuthn مالک انجام می‌شود."
        )
    target_release_id = (request.POST.get("target_release_id") or "").strip()
    target_sha = (request.POST.get("target_sha") or "").strip().lower()
    expected_current_sha = (request.POST.get("expected_current_sha") or "").strip().lower()
    consent_checked = request.POST.get("confirm_rollback_consent") == "on"
    confirm_short = (request.POST.get("confirm_short_sha") or "").strip().lower()
    reason = (request.POST.get("reason") or "").strip()

    target_ref = target_release_id or target_sha
    expected_confirm = target_sha[:12] if target_sha else target_release_id[:12].lower()

    if not target_ref:
        messages.error(request, "ابتدا یک نسخه مقصد مجاز را برای بازگشت انتخاب کنید.")
        return redirect("portal_platform_admin:ops-release-history")

    if not consent_checked and confirm_short != expected_confirm:
        messages.error(request, "برای اجرای بازگشت کنترل‌شده، تیک تأیید صریح بازگشت کد به نسخه انتخاب‌شده را فعال کنید.")
        return redirect("portal_platform_admin:ops-release-history")

    ok, msg, job = engine.execute_controlled_rollback(
        request.user,
        target_ref,
        reason=reason,
        expected_current_sha=expected_current_sha or None,
    )
    _audit(request.user, "ops.release.rollback", "OpsOperationJob", job.pk, msg, result="success" if ok else "blocked")
    if ok:
        messages.success(request, msg)
    else:
        messages.error(request, msg)
    return redirect("portal_platform_admin:ops-release-history")


# ---------------------------------------------------------------------------
# Module 8: Bug reporting, tracking and correction workflow
# ---------------------------------------------------------------------------

@ops_permission_required("can_view_ops")
def ops_bugs(request):
    active_sha = engine.read_active_release()["sha"]
    runtime_sha = engine.get_runtime_code_sha()
    env_mode = engine.get_state_paths()["mode"]

    if request.method == "POST":
        if not get_user_ops_capabilities(request.user)["can_manage_bugs"]:
            messages.error(request, "شما مجوز ثبت گزارش خطا را ندارید.")
            return redirect("portal_platform_admin:ops-bugs")

        title = (request.POST.get("title") or "").strip()
        description = (request.POST.get("description") or "").strip()
        if not title or not description:
            messages.error(request, "عنوان و شرح خطا الزامی است.")
            return redirect("portal_platform_admin:ops-bugs")

        bug = OpsBugReport.objects.create(
            code=OpsBugReport.next_code(),
            title=title,
            description=description,
            reproduction_steps=(request.POST.get("reproduction_steps") or "").strip(),
            severity=request.POST.get("severity") or OpsBugReport.SEVERITY_MEDIUM,
            category=request.POST.get("category") or OpsBugReport.CATEGORY_OTHER,
            affected_sha=(request.POST.get("affected_sha") or active_sha or "").strip()[:40],
            runtime_code_sha=(request.POST.get("runtime_code_sha") or runtime_sha or "").strip()[:40],
            operational_source_sha=(request.POST.get("operational_source_sha") or active_sha or "").strip()[:40],
            environment_mode=env_mode,
            github_issue_url=(request.POST.get("github_issue_url") or "").strip()[:500] or None,
            reported_by=request.user,
        )
        _audit(request.user, "ops.bug.created", "OpsBugReport", bug.pk, f"{bug.code}: {bug.title}")
        messages.success(request, f"گزارش خطا با کد {bug.code} ثبت شد.")
        return redirect("portal_platform_admin:ops-bug-detail", pk=bug.pk)

    status_filter = (request.GET.get("status") or "").strip()
    qs = OpsBugReport.objects.select_related("reported_by", "assigned_to")
    if status_filter:
        qs = qs.filter(status=status_filter)

    ctx = _base_ctx(request, "گزارش، پیگیری و اصلاح خطاها", "ops-bugs")
    ctx.update(
        {
            "bugs": qs,
            "status_filter": status_filter,
            "severity_choices": OpsBugReport.SEVERITY_CHOICES,
            "category_choices": OpsBugReport.CATEGORY_CHOICES,
            "status_choices": OpsBugReport.STATUS_CHOICES,
            "active_sha": active_sha,
            "runtime_code_sha": runtime_sha,
            "environment_mode": env_mode,
        }
    )
    return render(request, "ops_center/bugs.html", ctx)


@ops_permission_required("can_view_ops")
def ops_bug_detail(request, pk: int):
    bug = get_object_or_404(OpsBugReport.objects.select_related("reported_by", "assigned_to"), pk=pk)

    if request.method == "POST":
        if not get_user_ops_capabilities(request.user)["can_manage_bugs"]:
            messages.error(request, "شما مجوز ویرایش وضعیت خطا را ندارید.")
            return redirect("portal_platform_admin:ops-bug-detail", pk=bug.pk)

        new_status = (request.POST.get("status") or bug.status).strip()
        if new_status in dict(OpsBugReport.STATUS_CHOICES):
            bug.status = new_status
        new_sev = (request.POST.get("severity") or bug.severity).strip()
        if new_sev in dict(OpsBugReport.SEVERITY_CHOICES):
            bug.severity = new_sev
        bug.fix_branch = (request.POST.get("fix_branch") or "").strip()[:120]
        pr_raw = (request.POST.get("fix_pr_number") or "").strip()
        bug.fix_pr_number = int(pr_raw) if pr_raw.isdigit() else None
        bug.fix_commit_sha = (request.POST.get("fix_commit_sha") or "").strip()[:40]
        bug.github_issue_url = (request.POST.get("github_issue_url") or "").strip()[:500] or None
        bug.resolution_notes = (request.POST.get("resolution_notes") or "").strip()
        bug.save()

        _audit(request.user, "ops.bug.updated", "OpsBugReport", bug.pk, f"{bug.code} → {bug.status}")
        messages.success(request, f"وضعیت گزارش {bug.code} به‌روزرسانی شد.")
        return redirect("portal_platform_admin:ops-bug-detail", pk=bug.pk)

    ctx = _base_ctx(request, f"پرونده خطا: {bug.code}", "ops-bugs")
    ctx.update(
        {
            "bug": bug,
            "status_choices": OpsBugReport.STATUS_CHOICES,
            "severity_choices": OpsBugReport.SEVERITY_CHOICES,
        }
    )
    return render(request, "ops_center/bug_detail.html", ctx)


@require_POST
@ops_permission_required("can_manage_bugs")
def ops_bug_sync_ci(request, pk: int):
    """UX-16: Verify CI status of bug's fix_commit_sha without auto-closing the bug."""
    bug = get_object_or_404(OpsBugReport, pk=pk)
    res = ci_integration.sync_bug_fix_ci(bug)
    _audit(
        request.user,
        "ops.bug.ci_sync",
        "OpsBugReport",
        bug.pk,
        f"{bug.code} ({'verified' if res['verified'] else 'unverified'})",
        result="success" if res["verified"] else "warning",
    )
    if res["verified"]:
        messages.success(request, res["message"])
    else:
        messages.warning(request, res["message"])
    return redirect("portal_platform_admin:ops-bug-detail", pk=bug.pk)


# ---------------------------------------------------------------------------
# Module 9: Alerts and notifications
# ---------------------------------------------------------------------------

@ops_permission_required("can_view_ops")
def ops_alerts(request):
    status_filter = (request.GET.get("status") or "").strip()
    qs = OpsAlert.objects.select_related("acknowledged_by", "resolved_by", "related_job", "related_bug")
    if status_filter:
        qs = qs.filter(status=status_filter)

    alert_rows = []
    for a in qs:
        fault_active, fault_reason = engine.check_live_fault_active(a)
        alert_rows.append(
            {
                "obj": a,
                "live_fault_active": fault_active,
                "live_fault_reason": fault_reason,
            }
        )

    ctx = _base_ctx(request, "هشدارها و اعلان‌های عملیاتی", "ops-alerts")
    ctx.update(
        {
            "alerts": qs,
            "alert_rows": alert_rows,
            "status_filter": status_filter,
            "active_count": OpsAlert.objects.filter(status=OpsAlert.STATUS_ACTIVE).count(),
            "ack_count": OpsAlert.objects.filter(status=OpsAlert.STATUS_ACKNOWLEDGED).count(),
            "resolved_count": OpsAlert.objects.filter(status=OpsAlert.STATUS_RESOLVED).count(),
            "severity_choices": OpsAlert.SEVERITY_CHOICES,
            "source_choices": OpsAlert.SOURCE_CHOICES,
        }
    )
    return render(request, "ops_center/alerts.html", ctx)


@require_POST
@ops_permission_required("can_manage_alerts")
def ops_alert_action(request):
    """BUG-02: Acknowledge/resolve alerts with live fault recheck and preserved audit history."""
    action = (request.POST.get("action") or "").strip()
    alert_id = request.POST.get("alert_id")

    if action == "create":
        title = (request.POST.get("title") or "").strip()
        detail = (request.POST.get("detail") or "").strip()
        if title:
            alert = OpsAlert.objects.create(
                title=title,
                detail=detail,
                severity=request.POST.get("severity") or OpsAlert.SEVERITY_WARNING,
                source=request.POST.get("source") or OpsAlert.SOURCE_SYSTEM,
            )
            notifications.deliver_alert_notification(alert)
            _audit(request.user, "ops.alert.created", "OpsAlert", alert.pk, alert.title)
            messages.success(request, "هشدار عملیاتی ثبت شد.")
        return redirect("portal_platform_admin:ops-alerts")

    alert = get_object_or_404(OpsAlert, pk=alert_id)
    if action == "ack":
        ok, msg = engine.acknowledge_alert(request.user, alert)
        _audit(request.user, "ops.alert.acknowledged", "OpsAlert", alert.pk, alert.title)
        messages.info(request, msg)
    elif action == "resolve":
        evidence = (request.POST.get("resolution_evidence") or "").strip()
        ok, msg = engine.resolve_alert(request.user, alert, evidence_text=evidence)
        _audit(
            request.user,
            "ops.alert.resolved" if ok else "ops.alert.resolve_blocked",
            "OpsAlert",
            alert.pk,
            alert.title,
            result="success" if ok else "blocked",
        )
        if ok:
            messages.success(request, msg)
        else:
            messages.error(request, msg)
    return redirect("portal_platform_admin:ops-alerts")


# ---------------------------------------------------------------------------
# Module 10: Automation settings
# ---------------------------------------------------------------------------

@ops_permission_required("can_view_ops")
def ops_automation(request):
    config = OpsAutomationConfig.get_solo()
    is_preview = engine.get_state_paths()["is_preview"]
    scheduler_status = engine.read_scheduler_status()

    if request.method == "POST":
        if not get_user_ops_capabilities(request.user)["can_manage_automation"]:
            messages.error(request, "شما مجوز تغییر تنظیمات اتوماسیون را ندارید.")
            return redirect("portal_platform_admin:ops-automation")

        def _int_field(name: str, default: int, lo: int, hi: int) -> int:
            raw = (request.POST.get(name) or "").strip()
            try:
                val = int(raw)
            except ValueError:
                return default
            return max(lo, min(hi, val))

        config.backup_cadence_hours = _int_field("backup_cadence_hours", config.backup_cadence_hours, 1, 24)
        # Hard freshness cap: NEVER exceed 90 minutes
        config.release_freshness_minutes = _int_field(
            "release_freshness_minutes",
            config.release_freshness_minutes,
            15,
            engine.HARD_MAX_RELEASE_FRESHNESS_MINUTES,
        )
        config.backup_freshness_minutes = _int_field("backup_freshness_minutes", config.backup_freshness_minutes, 60, 1440)
        config.disk_warn_percent = _int_field("disk_warn_percent", config.disk_warn_percent, 10, 60)
        config.disk_fail_percent = _int_field("disk_fail_percent", config.disk_fail_percent, 5, 40)
        config.retention_keep_sets = _int_field("retention_keep_sets", config.retention_keep_sets, 2, 30)
        ret_mode = (request.POST.get("retention_mode") or OpsAutomationConfig.RETENTION_PLAN_ONLY).strip()
        if ret_mode in dict(OpsAutomationConfig.RETENTION_MODE_CHOICES):
            config.retention_mode = ret_mode
        config.auto_verify_after_backup = request.POST.get("auto_verify_after_backup") == "on"
        config.auto_restore_drill_enabled = request.POST.get("auto_restore_drill_enabled") == "on"

        req_ci = request.POST.get("require_ci_green_for_release") == "on"
        req_restore = request.POST.get("require_restore_verified_for_release") == "on"
        if not is_preview:
            # Production security gates are NON-DISABLEABLE
            if not req_ci or not req_restore:
                messages.warning(
                    request,
                    "در حالت تولید، گیت‌های امنیتی CI سبز و تست بازیابی ایزوله قابل غیرفعال‌سازی نیستند و فعال باقی ماندند.",
                )
            config.require_ci_green_for_release = True
            config.require_restore_verified_for_release = True
        else:
            config.require_ci_green_for_release = req_ci
            config.require_restore_verified_for_release = req_restore

        config.alert_on_backup_fail = request.POST.get("alert_on_backup_fail") == "on"
        config.alert_on_restore_fail = request.POST.get("alert_on_restore_fail") == "on"
        config.alert_on_ci_fail = request.POST.get("alert_on_ci_fail") == "on"
        config.alert_email = (request.POST.get("alert_email") or "").strip()[:254]
        config.alert_webhook_url = (request.POST.get("alert_webhook_url") or "").strip()[:500] or None
        config.ci_repo_slug = (request.POST.get("ci_repo_slug") or config.ci_repo_slug).strip()[:160]
        config.updated_by = request.user
        config.save()

        _audit(request.user, "ops.automation.updated", "OpsAutomationConfig", config.pk, "تنظیمات اتوماسیون و زمان‌بندی")
        if request.POST.get("save_and_apply") == "1":
            sched_job = engine.trigger_scheduler_apply(request.user)
            _audit(
                request.user,
                "ops.scheduler.apply",
                "OpsOperationJob",
                sched_job.pk,
                sched_job.summary,
                result=sched_job.status,
            )
            messages.success(request, f"تنظیمات ذخیره شد و زمان‌بندی اعمال گردید: {sched_job.summary}")
        else:
            messages.success(request, "تنظیمات اتوماسیون ذخیره شد. برای اعمال زمان‌بندی جدید، دکمه «ذخیره و اعمال زمان‌بندی» را بزنید.")
        return redirect("portal_platform_admin:ops-automation")

    ctx = _base_ctx(request, "تنظیمات اتوماسیون و زمان‌بندی", "ops-automation")
    ctx.update(
        {
            "config": config,
            "scheduler_status": scheduler_status,
            "retention_choices": OpsAutomationConfig.RETENTION_MODE_CHOICES,
            "hard_max_freshness": engine.HARD_MAX_RELEASE_FRESHNESS_MINUTES,
        }
    )
    return render(request, "ops_center/automation.html", ctx)


# ---------------------------------------------------------------------------
# Module 11: Operation progress, logs and audit history
# ---------------------------------------------------------------------------

@ops_permission_required("can_view_ops")
def ops_jobs(request):
    jobs = OpsOperationJob.objects.select_related("triggered_by", "release_candidate")[:40]
    audit_entries = PlatformAuditLogEntry.objects.filter(action_code__startswith="ops.").select_related("actor")[:30]

    ctx = _base_ctx(request, "پیشرفت عملیات، لاگ‌ها و تاریخچه ممیزی", "ops-jobs")
    ctx.update(
        {
            "jobs": jobs,
            "audit_entries": audit_entries,
        }
    )
    return render(request, "ops_center/jobs.html", ctx)


@ops_permission_required("can_view_ops")
def ops_job_detail(request, pk: int):
    job = get_object_or_404(OpsOperationJob.objects.select_related("triggered_by", "release_candidate"), pk=pk)
    ctx = _base_ctx(request, f"جزئیات عملیات #{job.pk}", "ops-jobs")
    ctx.update({"job": job})
    return render(request, "ops_center/job_detail.html", ctx)


# ---------------------------------------------------------------------------
# Module 12: User permissions and security controls
# ---------------------------------------------------------------------------

@ops_permission_required("can_view_ops")
def ops_permissions(request):
    if request.method == "POST":
        if not get_user_ops_capabilities(request.user)["can_manage_permissions"]:
            messages.error(request, "شما مجوز مدیریت دسترسی اپراتورها را ندارید.")
            return redirect("portal_platform_admin:ops-permissions")

        user_id = request.POST.get("user_id")
        target_user = get_object_or_404(User, pk=user_id, is_staff=True)
        perm, _ = OpsOperatorPermission.objects.get_or_create(user=target_user)
        perm.role_label = (request.POST.get("role_label") or perm.role_label).strip()[:80]
        for flag, _label in PERMISSION_FLAGS:
            setattr(perm, flag, request.POST.get(flag) == "on")
        perm.updated_by = request.user
        perm.save()

        _audit(request.user, "ops.permissions.updated", "OpsOperatorPermission", perm.pk, f"{target_user.username} ({perm.role_label})")
        messages.success(request, f"سطح دسترسی اپراتور «{target_user.username}» به‌روزرسانی شد.")
        return redirect("portal_platform_admin:ops-permissions")

    staff_users = User.objects.filter(is_staff=True).order_by("-is_superuser", "username")
    perm_map = {p.user_id: p for p in OpsOperatorPermission.objects.all()}
    rows = []
    for u in staff_users:
        rows.append({"user": u, "perm": perm_map.get(u.id)})

    ctx = _base_ctx(request, "دسترسی کاربران و کنترل‌های امنیتی", "ops-permissions")
    ctx.update(
        {
            "operator_rows": rows,
            "permission_flags": PERMISSION_FLAGS,
        }
    )
    return render(request, "ops_center/permissions.html", ctx)


# ---------------------------------------------------------------------------
# Independent Owner WebAuthn Authentication Endpoints (Owner-Only, CSRF-Protected)
# ---------------------------------------------------------------------------

_OWNER_AUTH_SESSION_KEY = "ops_owner_auth_pending"
_OWNER_AUTH_CHALLENGE_TTL = 300
_MAX_OWNER_AUTH_BODY_BYTES = 131072


def _parse_owner_json_body(request) -> dict:
    raw = request.body or b""
    if len(raw) > _MAX_OWNER_AUTH_BODY_BYTES:
        raise ValueError("حجم درخواست بیش از حد مجاز است.")
    if not raw.strip():
        return {}

    def _no_dups(pairs):
        out = {}
        for k, v in pairs:
            if k in out:
                raise ValueError("درخواست شامل کلید تکراری JSON است.")
            out[k] = v
        return out

    try:
        parsed = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_dups)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("قالب JSON درخواست معتبر نیست.") from exc
    if not isinstance(parsed, dict):
        raise ValueError("بدنه درخواست باید یک شیء JSON باشد.")
    return parsed


def _ensure_session_key(request) -> str:
    if not request.session.session_key:
        request.session.save()
    return str(request.session.session_key)


def _store_pending_owner_challenge(request, challenge_id: str, payload: dict) -> None:
    now = int(time.time())
    pending = dict(request.session.get(_OWNER_AUTH_SESSION_KEY) or {})
    # Prune expired challenges and cap stored entries per session
    pending = {k: v for k, v in pending.items() if isinstance(v, dict) and int(v.get("expires_at", 0)) >= now}
    if len(pending) >= 8:
        oldest = sorted(pending.items(), key=lambda kv: int(kv[1].get("expires_at", 0)))[0][0]
        pending.pop(oldest, None)
    pending[challenge_id] = {
        **payload,
        "user_id": request.user.pk,
        "session_key": _ensure_session_key(request),
        "expires_at": now + _OWNER_AUTH_CHALLENGE_TTL,
    }
    request.session[_OWNER_AUTH_SESSION_KEY] = pending
    request.session.modified = True


def _pop_pending_owner_challenge(request, challenge_id: str, *, expected_kind: str) -> dict | None:
    if not isinstance(challenge_id, str) or not owner_signer_client.CHALLENGE_ID_RE.fullmatch(challenge_id):
        return None
    pending = dict(request.session.get(_OWNER_AUTH_SESSION_KEY) or {})
    entry = pending.pop(challenge_id, None)
    request.session[_OWNER_AUTH_SESSION_KEY] = pending
    request.session.modified = True
    if not isinstance(entry, dict):
        return None
    if entry.get("kind") != expected_kind:
        return None
    if entry.get("user_id") != request.user.pk:
        return None
    if entry.get("session_key") != _ensure_session_key(request):
        return None
    if int(entry.get("expires_at", 0)) < int(time.time()):
        return None
    return entry


@ops_owner_required(json_response=True)
def ops_owner_auth_status(request):
    """Endpoint 1: Check independent owner signer readiness."""
    status = owner_signer_client.get_signer_status_safe()
    return JsonResponse({"ok": bool(status["available"]), "status": status}, status=200 if status["available"] else 503)


@require_POST
@ops_owner_required(json_response=True)
def ops_owner_enroll_begin(request):
    """Endpoint 2: Begin first-time owner WebAuthn enrollment using root-provisioned one-time code."""
    try:
        body = _parse_owner_json_body(request)
        code = str(body.get("code") or "").strip()
        options = owner_signer_client.enroll_begin(code)
    except ValueError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)
    except owner_signer_client.OwnerSignerUnavailable as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=503)
    except owner_signer_client.OwnerSignerError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)

    _store_pending_owner_challenge(request, options["challenge_id"], {"kind": "enroll"})
    return JsonResponse({"ok": True, "options": options})


@require_POST
@ops_owner_required(json_response=True)
def ops_owner_enroll_complete(request):
    """Endpoint 3: Complete owner WebAuthn enrollment; public key stored only by signer."""
    try:
        body = _parse_owner_json_body(request)
    except ValueError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)

    challenge_id = str(body.get("challenge_id") or "")
    credential = body.get("credential")
    entry = _pop_pending_owner_challenge(request, challenge_id, expected_kind="enroll")
    if entry is None:
        return JsonResponse(
            {"ok": False, "error": "چالش ثبت احراز هویت منقضی، نامعتبر یا قبلاً مصرف شده است. لطفاً دوباره شروع کنید."},
            status=400,
        )

    try:
        res = owner_signer_client.enroll_complete(challenge_id, credential)
    except owner_signer_client.OwnerSignerUnavailable as exc:
        _audit(request.user, "ops.owner_auth.enroll", "OwnerSigner", "enroll", "signer_unavailable", result="failed")
        return JsonResponse({"ok": False, "error": str(exc)}, status=503)
    except owner_signer_client.OwnerSignerError as exc:
        _audit(request.user, "ops.owner_auth.enroll", "OwnerSigner", "enroll", "enrollment_refused", result="blocked")
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)

    _audit(
        request.user,
        "ops.owner_auth.enroll",
        "OwnerSigner",
        "enroll",
        f"credentials={res['credential_count']}",
        result="success",
    )
    return JsonResponse(
        {
            "ok": True,
            "enrolled": True,
            "credential_count": res["credential_count"],
            "message": "کلید امنیتی / Windows Hello مالک با موفقیت در سرویس امضای مستقل ثبت شد.",
        }
    )


@require_POST
@ops_owner_required(json_response=True)
def ops_release_owner_auth_begin(request, pk: int):
    """Endpoint 4: Begin WebAuthn owner authorization for an exact release activation."""
    cand = get_object_or_404(ReleaseCandidate, pk=pk)
    try:
        body = _parse_owner_json_body(request)
    except ValueError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)

    approval_note = engine.sanitize_log(str(body.get("approval_note") or "").strip())[:500]
    auto_prepare_backup = bool(body.get("auto_prepare_backup", True))
    run_id = owner_signer_client.generate_owner_run_id()

    ok_intent, why_intent, intent, meta = engine.build_activation_owner_intent(cand, run_id=run_id)
    if not ok_intent or not intent:
        if meta.get("can_auto_prep_backup") and auto_prepare_backup:
            prep_ok, prep_msg, prep_job = engine.prepare_release_backup(request.user, cand)
            _audit(
                request.user,
                "ops.release.prepare_backup",
                "ReleaseCandidate",
                cand.pk,
                f"{cand.title} (auto before owner auth)",
                result="success" if prep_ok else "queued",
            )
            return JsonResponse(
                {
                    "ok": False,
                    "backup_prep_queued": True,
                    "job_id": prep_job.pk if prep_job else None,
                    "error": prep_msg,
                },
                status=409,
            )
        return JsonResponse({"ok": False, "error": why_intent}, status=409)

    try:
        options = owner_signer_client.authorize_begin(intent)
    except owner_signer_client.OwnerSignerUnavailable as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=503)
    except owner_signer_client.OwnerSignerError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)

    _store_pending_owner_challenge(
        request,
        options["challenge_id"],
        {
            "kind": "activate",
            "candidate_id": cand.pk,
            "run_id": run_id,
            "intent": intent,
            "approval_note": approval_note,
        },
    )
    return JsonResponse(
        {
            "ok": True,
            "options": options,
            "intent_summary": {
                "operation": "activate",
                "release_id": intent["release_id"],
                "source_sha": intent["source_sha"],
                "target_sha": intent["target_sha"],
                "artifact_sha256": intent["artifact_sha256"],
                "ci_run_id": intent["ci_run_id"],
                "migration_level": intent["migration_level"],
                "backup_set_id": intent["backup_set_id"],
            },
        }
    )


@require_POST
@ops_owner_required(json_response=True)
def ops_release_owner_auth_complete(request, pk: int):
    """Endpoint 5: Complete WebAuthn owner authorization and queue activation with exact run_id."""
    cand = get_object_or_404(ReleaseCandidate, pk=pk)
    try:
        body = _parse_owner_json_body(request)
    except ValueError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)

    challenge_id = str(body.get("challenge_id") or "")
    assertion = body.get("assertion")
    entry = _pop_pending_owner_challenge(request, challenge_id, expected_kind="activate")
    if entry is None or entry.get("candidate_id") != cand.pk:
        _audit(request.user, "ops.release.owner_webauthn_activate", "ReleaseCandidate", cand.pk, "invalid_or_replayed_challenge", result="blocked")
        return JsonResponse(
            {"ok": False, "error": "چالش احراز هویت برای این نسخه نامعتبر، منقضی یا قبلاً مصرف شده است."},
            status=400,
        )

    try:
        signed = owner_signer_client.authorize_complete(challenge_id, assertion)
    except owner_signer_client.OwnerSignerUnavailable as exc:
        _audit(request.user, "ops.release.owner_webauthn_activate", "ReleaseCandidate", cand.pk, "signer_unavailable", result="failed")
        return JsonResponse({"ok": False, "error": str(exc)}, status=503)
    except owner_signer_client.OwnerSignerError as exc:
        _audit(request.user, "ops.release.owner_webauthn_activate", "ReleaseCandidate", cand.pk, "assertion_refused", result="blocked")
        return JsonResponse({"ok": False, "error": str(exc)}, status=403)

    intent = entry["intent"]
    if (
        signed.get("operation") != "activate"
        or signed.get("run_id") != entry["run_id"]
        or signed.get("target_sha") != intent["target_sha"]
    ):
        _audit(request.user, "ops.release.owner_webauthn_activate", "ReleaseCandidate", cand.pk, "grant_mismatch", result="blocked")
        return JsonResponse(
            {"ok": False, "error": "پاسخ مجوز امضاشده با مشخصات دقیق این انتشار منطبق نیست."},
            status=403,
        )

    ok, msg, job = engine.commit_owner_authorized_activation(
        request.user,
        cand,
        intent=intent,
        approval_note=str(entry.get("approval_note") or ""),
    )
    _audit(
        request.user,
        "ops.release.owner_webauthn_activate",
        "ReleaseCandidate",
        cand.pk,
        f"{cand.title} ({cand.target_sha[:12]})",
        result="success" if ok else "blocked",
    )
    return JsonResponse(
        {
            "ok": ok,
            "message": msg,
            "error": "" if ok else msg,
            "job_id": job.pk if job else None,
            "job_url": reverse("portal_platform_admin:ops-job-detail", args=[job.pk]) if job else "",
            "run_id": entry["run_id"],
        },
        status=200 if ok else 409,
    )


@require_POST
@ops_owner_required(json_response=True)
def ops_rollback_owner_auth_begin(request):
    """Endpoint 6: Begin WebAuthn owner authorization for an exact controlled rollback."""
    try:
        body = _parse_owner_json_body(request)
    except ValueError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)

    target_release_id = str(body.get("target_release_id") or "").strip()
    reason = engine.sanitize_log(str(body.get("reason") or "").strip())[:500]
    run_id = owner_signer_client.generate_owner_run_id()

    ok_intent, why_intent, intent, _meta = engine.build_rollback_owner_intent(target_release_id, run_id=run_id)
    if not ok_intent or not intent:
        return JsonResponse({"ok": False, "error": why_intent}, status=409)

    try:
        options = owner_signer_client.authorize_begin(intent)
    except owner_signer_client.OwnerSignerUnavailable as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=503)
    except owner_signer_client.OwnerSignerError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)

    _store_pending_owner_challenge(
        request,
        options["challenge_id"],
        {
            "kind": "rollback",
            "target_release_id": intent["release_id"],
            "run_id": run_id,
            "intent": intent,
            "reason": reason,
        },
    )
    return JsonResponse(
        {
            "ok": True,
            "options": options,
            "intent_summary": {
                "operation": "rollback",
                "release_id": intent["release_id"],
                "source_sha": intent["source_sha"],
                "target_sha": intent["target_sha"],
                "artifact_sha256": intent["artifact_sha256"],
            },
        }
    )


@require_POST
@ops_owner_required(json_response=True)
def ops_rollback_owner_auth_complete(request):
    """Endpoint 7: Complete WebAuthn owner authorization and queue rollback with exact run_id."""
    try:
        body = _parse_owner_json_body(request)
    except ValueError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)

    challenge_id = str(body.get("challenge_id") or "")
    assertion = body.get("assertion")
    entry = _pop_pending_owner_challenge(request, challenge_id, expected_kind="rollback")
    if entry is None:
        _audit(request.user, "ops.release.owner_webauthn_rollback", "OpsOperationJob", "rollback", "invalid_or_replayed_challenge", result="blocked")
        return JsonResponse(
            {"ok": False, "error": "چالش احراز هویت بازگشت نامعتبر، منقضی یا قبلاً مصرف شده است."},
            status=400,
        )

    try:
        signed = owner_signer_client.authorize_complete(challenge_id, assertion)
    except owner_signer_client.OwnerSignerUnavailable as exc:
        _audit(request.user, "ops.release.owner_webauthn_rollback", "OpsOperationJob", "rollback", "signer_unavailable", result="failed")
        return JsonResponse({"ok": False, "error": str(exc)}, status=503)
    except owner_signer_client.OwnerSignerError as exc:
        _audit(request.user, "ops.release.owner_webauthn_rollback", "OpsOperationJob", "rollback", "assertion_refused", result="blocked")
        return JsonResponse({"ok": False, "error": str(exc)}, status=403)

    intent = entry["intent"]
    if (
        signed.get("operation") != "rollback"
        or signed.get("run_id") != entry["run_id"]
        or signed.get("target_sha") != intent["target_sha"]
    ):
        _audit(request.user, "ops.release.owner_webauthn_rollback", "OpsOperationJob", "rollback", "grant_mismatch", result="blocked")
        return JsonResponse(
            {"ok": False, "error": "پاسخ مجوز امضاشده با مشخصات دقیق این بازگشت منطبق نیست."},
            status=403,
        )

    ok, msg, job = engine.commit_owner_authorized_rollback(
        request.user,
        intent=intent,
        reason=str(entry.get("reason") or ""),
    )
    _audit(
        request.user,
        "ops.release.owner_webauthn_rollback",
        "OpsOperationJob",
        job.pk if job else "rollback",
        f"rollback -> {intent['release_id']}",
        result="success" if ok else "blocked",
    )
    return JsonResponse(
        {
            "ok": ok,
            "message": msg,
            "error": "" if ok else msg,
            "job_id": job.pk if job else None,
            "job_url": reverse("portal_platform_admin:ops-job-detail", args=[job.pk]) if job else "",
            "run_id": entry["run_id"],
        },
        status=200 if ok else 409,
    )


# ---------------------------------------------------------------------------
# Independent SSH Server-Administrator Owner Authorization Endpoints
# ---------------------------------------------------------------------------

_OWNER_SSH_SESSION_KEY = "ops_owner_ssh_pending"
_OWNER_SSH_COMPLETED_SESSION_KEY = "ops_owner_ssh_completed"
_OWNER_SSH_SESSION_TTL = 900


def _store_pending_ssh_request(request, request_id: str, payload: dict) -> None:
    now = int(time.time())
    pending = dict(request.session.get(_OWNER_SSH_SESSION_KEY) or {})
    pending = {k: v for k, v in pending.items() if isinstance(v, dict) and int(v.get("expires_at", 0)) >= now}
    if len(pending) >= 8:
        oldest = sorted(pending.items(), key=lambda kv: int(kv[1].get("expires_at", 0)))[0][0]
        pending.pop(oldest, None)
    pending[request_id] = {
        **payload,
        "user_id": request.user.pk,
        "session_key": _ensure_session_key(request),
        "expires_at": int(payload.get("expires_at") or (now + _OWNER_SSH_SESSION_TTL)),
    }
    request.session[_OWNER_SSH_SESSION_KEY] = pending
    request.session.modified = True


def _get_pending_ssh_request(
    request,
    request_id: str,
    *,
    expected_kind: str | None = None,
    check_expiry: bool = False,
) -> dict | None:
    if not isinstance(request_id, str) or not owner_signer_client.REQUEST_ID_RE.fullmatch(request_id):
        return None
    pending = dict(request.session.get(_OWNER_SSH_SESSION_KEY) or {})
    entry = pending.get(request_id)
    if not isinstance(entry, dict):
        return None
    if expected_kind is not None and entry.get("kind") != expected_kind:
        return None
    if entry.get("user_id") != request.user.pk:
        return None
    if entry.get("session_key") != _ensure_session_key(request):
        return None
    if check_expiry and int(entry.get("expires_at", 0)) < int(time.time()):
        return None
    return entry


def _remove_pending_ssh_request(request, request_id: str) -> dict | None:
    if not isinstance(request_id, str) or not owner_signer_client.REQUEST_ID_RE.fullmatch(request_id):
        return None
    pending = dict(request.session.get(_OWNER_SSH_SESSION_KEY) or {})
    entry = pending.pop(request_id, None)
    request.session[_OWNER_SSH_SESSION_KEY] = pending
    request.session.modified = True
    return entry if isinstance(entry, dict) else None


def _record_completed_ssh_request(
    request,
    request_id: str,
    *,
    kind: str,
    run_id: str,
    job_id: int,
    candidate_id: int | None = None,
) -> None:
    if not isinstance(request_id, str) or not owner_signer_client.REQUEST_ID_RE.fullmatch(request_id):
        return
    now = int(time.time())
    completed = dict(request.session.get(_OWNER_SSH_COMPLETED_SESSION_KEY) or {})
    completed = {k: v for k, v in completed.items() if isinstance(v, dict) and int(v.get("expires_at", 0)) >= now}
    if len(completed) >= 10:
        oldest = sorted(completed.items(), key=lambda kv: int(kv[1].get("expires_at", 0)))[0][0]
        completed.pop(oldest, None)
    completed[request_id] = {
        "kind": kind,
        "candidate_id": candidate_id,
        "run_id": run_id,
        "job_id": job_id,
        "user_id": request.user.pk,
        "session_key": _ensure_session_key(request),
        "expires_at": now + _OWNER_SSH_SESSION_TTL,
    }
    request.session[_OWNER_SSH_COMPLETED_SESSION_KEY] = completed
    request.session.modified = True


def _get_completed_ssh_request(
    request,
    request_id: str,
    *,
    expected_kind: str,
    candidate_id: int | None = None,
) -> dict | None:
    if not isinstance(request_id, str) or not owner_signer_client.REQUEST_ID_RE.fullmatch(request_id):
        return None
    completed = dict(request.session.get(_OWNER_SSH_COMPLETED_SESSION_KEY) or {})
    entry = completed.get(request_id)
    if not isinstance(entry, dict):
        return None
    if entry.get("kind") != expected_kind:
        return None
    if candidate_id is not None and entry.get("candidate_id") != candidate_id:
        return None
    if entry.get("user_id") != request.user.pk:
        return None
    if entry.get("session_key") != _ensure_session_key(request):
        return None
    if int(entry.get("expires_at", 0)) < int(time.time()):
        return None
    return entry


@require_POST
@ops_owner_required(json_response=True)
def ops_release_owner_ssh_begin(request, pk: int):
    """Begin independent SSH owner authorization for an exact release activation."""
    cand = get_object_or_404(ReleaseCandidate, pk=pk)
    try:
        body = _parse_owner_json_body(request)
    except ValueError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)

    approval_note = engine.sanitize_log(str(body.get("approval_note") or "").strip())[:500]
    auto_prepare_backup = bool(body.get("auto_prepare_backup", True))
    auto_stage = bool(body.get("auto_stage", True))
    run_id = owner_signer_client.generate_owner_run_id()

    if auto_stage and not (cand.release_id or "").strip() and cand.status not in (
        ReleaseCandidate.STATUS_ACTIVATED,
        ReleaseCandidate.STATUS_ROLLED_BACK,
    ):
        eval_pre = engine.evaluate_release_gates(cand, enforce_production_strict=not engine.get_state_paths()["is_preview"])
        # If CI / source / migration gates are ok and only staging is missing, queue staging automatically.
        if cand.ci_status == ReleaseCandidate.CI_PASSED and cand.artifact_sha256:
            st_ok, st_msg, st_job = engine.stage_release_candidate(request.user, cand)
            if st_job is not None:
                _audit(
                    request.user,
                    "ops.release.stage",
                    "ReleaseCandidate",
                    cand.pk,
                    f"{cand.title} (auto before SSH owner auth)",
                    result="success" if st_ok else "queued",
                )
                return JsonResponse(
                    {
                        "ok": False,
                        "stage_queued": True,
                        "job_id": st_job.pk,
                        "job_url": reverse("portal_platform_admin:ops-job-detail", args=[st_job.pk]),
                        "job_status_url": reverse("portal_platform_admin:ops-job-status-json", args=[st_job.pk]),
                        "error": st_msg,
                    },
                    status=409,
                )

    ok_intent, why_intent, intent, meta = engine.build_activation_owner_intent(cand, run_id=run_id)
    if not ok_intent or not intent:
        if meta.get("can_auto_prep_backup") and auto_prepare_backup:
            prep_ok, prep_msg, prep_job = engine.prepare_release_backup(request.user, cand)
            _audit(
                request.user,
                "ops.release.prepare_backup",
                "ReleaseCandidate",
                cand.pk,
                f"{cand.title} (auto before SSH owner auth)",
                result="success" if prep_ok else "queued",
            )
            return JsonResponse(
                {
                    "ok": False,
                    "backup_prep_queued": True,
                    "job_id": prep_job.pk if prep_job else None,
                    "job_url": reverse("portal_platform_admin:ops-job-detail", args=[prep_job.pk]) if prep_job else "",
                    "job_status_url": reverse("portal_platform_admin:ops-job-status-json", args=[prep_job.pk]) if prep_job else "",
                    "error": prep_msg,
                },
                status=409,
            )
        return JsonResponse({"ok": False, "error": why_intent}, status=409)

    try:
        ssh_req = owner_signer_client.ssh_authorize_begin(
            intent,
            actor=getattr(request.user, "username", ""),
            note=approval_note,
        )
    except owner_signer_client.OwnerSignerUnavailable as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=503)
    except owner_signer_client.OwnerSignerError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)

    req_id = ssh_req["request_id"]
    _store_pending_ssh_request(
        request,
        req_id,
        {
            "kind": "activate",
            "candidate_id": cand.pk,
            "run_id": run_id,
            "intent": intent,
            "approval_note": approval_note,
            "expires_at": int(ssh_req.get("grant_expires_at") or ssh_req["expires_at"]),
        },
    )
    _audit(
        request.user,
        "ops.release.owner_ssh_request",
        "ReleaseCandidate",
        cand.pk,
        f"ssh_request={req_id} target={intent['target_sha'][:12]}",
        result="pending",
    )
    return JsonResponse(
        {
            "ok": True,
            "approval_method": "ssh",
            "request_id": req_id,
            "command": ssh_req["command"],
            "expires_at": ssh_req["expires_at"],
            "ttl_seconds": ssh_req.get("ttl_seconds", 300),
            "status_url": reverse("portal_platform_admin:ops-owner-ssh-status", args=[req_id]),
            "cancel_url": reverse("portal_platform_admin:ops-owner-ssh-cancel", args=[req_id]),
            "submit_code_url": reverse("portal_platform_admin:ops-owner-ssh-submit-code", args=[req_id]),
            "complete_url": reverse("portal_platform_admin:ops-release-owner-ssh-complete", args=[cand.pk]),
            "intent_summary": {
                "operation": "activate",
                "release_id": intent["release_id"],
                "source_sha": intent["source_sha"],
                "target_sha": intent["target_sha"],
                "artifact_sha256": intent["artifact_sha256"],
                "ci_run_id": intent["ci_run_id"],
                "migration_level": intent["migration_level"],
                "backup_set_id": intent["backup_set_id"],
            },
        }
    )


@ops_owner_required(json_response=True)
def ops_owner_ssh_status(request, request_id: str):
    """Poll safe status of an active SSH owner approval request bound to this session."""
    entry = _get_pending_ssh_request(request, request_id)
    if entry is None:
        return JsonResponse(
            {"ok": False, "status": "expired", "error": "درخواست تأیید SSH در نشست فعلی یافت نشد یا منقضی شده است."},
            status=404,
        )
    try:
        st = owner_signer_client.ssh_authorize_status(request_id)
    except owner_signer_client.OwnerSignerUnavailable as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=503)
    except owner_signer_client.OwnerSignerError as exc:
        return JsonResponse({"ok": False, "status": "expired", "error": str(exc)}, status=404)
    return JsonResponse({"ok": True, **st})


@require_POST
@ops_owner_required(json_response=True)
def ops_owner_ssh_cancel(request, request_id: str):
    """Safely cancel a pending SSH owner approval request."""
    entry = _get_pending_ssh_request(request, request_id, check_expiry=True)
    if entry is None:
        return JsonResponse(
            {"ok": False, "error": "درخواست تأیید SSH برای لغو یافت نشد یا قبلاً پایان یافته است."},
            status=400,
        )
    try:
        owner_signer_client.ssh_authorize_cancel(request_id)
    except owner_signer_client.OwnerSignerUnavailable as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=503)
    except owner_signer_client.OwnerSignerError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)
    _remove_pending_ssh_request(request, request_id)
    _audit(
        request.user,
        "ops.release.owner_ssh_cancel",
        "OwnerSigner",
        request_id,
        f"kind={entry.get('kind')} run_id={entry.get('run_id', '')}",
        result="cancelled",
    )
    return JsonResponse({"ok": True, "status": "cancelled", "message": "درخواست تأیید SSH با موفقیت لغو شد."})


@require_POST
@ops_owner_required(json_response=True)
def ops_owner_ssh_submit_code(request, request_id: str):
    """Submit an 8-digit one-time approval code to the independent signer for verification."""
    entry = _get_pending_ssh_request(request, request_id, check_expiry=True)
    if entry is None:
        return JsonResponse(
            {"ok": False, "error": "درخواست تأیید SSH در نشست فعلی یافت نشد یا منقضی شده است."},
            status=400,
        )
    try:
        body = _parse_owner_json_body(request)
    except ValueError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)

    code = str(body.get("code") or "").strip()
    if not owner_signer_client.SSH_CODE_RE.fullmatch(code):
        return JsonResponse(
            {"ok": False, "error": "کد تأیید یک‌بارمصرف باید دقیقاً ۸ رقم عددی باشد."},
            status=400,
        )

    try:
        res = owner_signer_client.ssh_authorize_submit_code(request_id, code)
    except owner_signer_client.OwnerSignerUnavailable as exc:
        _audit(
            request.user,
            "ops.release.owner_ssh_code_submit",
            "OwnerSigner",
            request_id,
            f"kind={entry.get('kind')} run_id={entry.get('run_id', '')} signer_unavailable",
            result="failed",
        )
        return JsonResponse({"ok": False, "error": str(exc)}, status=503)
    except owner_signer_client.OwnerSignerError as exc:
        _audit(
            request.user,
            "ops.release.owner_ssh_code_rejected",
            "OwnerSigner",
            request_id,
            f"kind={entry.get('kind')} run_id={entry.get('run_id', '')}",
            result="blocked",
        )
        msg = str(exc)
        low = msg.lower()
        locked = "locked" in low or "maximum" in low
        expired = "expired" in low
        status_code = 410 if (locked or expired) else 403
        return JsonResponse(
            {"ok": False, "error": msg, "locked": locked, "status": "expired" if expired else ("rejected" if locked else "pending")},
            status=status_code,
        )

    _audit(
        request.user,
        "ops.release.owner_ssh_code_verified",
        "OwnerSigner",
        request_id,
        f"kind={entry.get('kind')} run_id={entry.get('run_id', '')}",
        result="success",
    )
    return JsonResponse(
        {
            "ok": True,
            "approved": True,
            "approval_method": "ssh",
            "request_id": request_id,
            "operation": res["operation"],
            "run_id": res["run_id"],
        }
    )


@require_POST
@ops_owner_required(json_response=True)
def ops_release_owner_ssh_complete(request, pk: int):
    """Consume an approved SSH request from the signer and queue activation with exact run_id."""
    cand = get_object_or_404(ReleaseCandidate, pk=pk)
    try:
        body = _parse_owner_json_body(request)
    except ValueError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)

    request_id = str(body.get("request_id") or "").strip()
    entry = _get_pending_ssh_request(request, request_id, expected_kind="activate", check_expiry=True)
    if entry is None or entry.get("candidate_id") != cand.pk:
        completed = _get_completed_ssh_request(request, request_id, expected_kind="activate", candidate_id=cand.pk)
        if completed is not None:
            existing_job = OpsOperationJob.objects.filter(
                pk=completed["job_id"],
                owner_grant_run_id=completed["run_id"],
                job_type=OpsOperationJob.JOB_RELEASE_ACTIVATE,
                release_candidate_id=cand.pk,
            ).first()
            if existing_job is not None:
                return JsonResponse(
                    {
                        "ok": True,
                        "already_queued": True,
                        "approval_method": "ssh",
                        "message": "عملیات با این مجوز امضاشده قبلاً در صف اجرا ثبت شده است.",
                        "error": "",
                        "job_id": existing_job.pk,
                        "job_url": reverse("portal_platform_admin:ops-job-detail", args=[existing_job.pk]),
                        "job_status_url": reverse("portal_platform_admin:ops-job-status-json", args=[existing_job.pk]),
                        "run_id": completed["run_id"],
                    }
                )
        _audit(request.user, "ops.release.owner_ssh_activate", "ReleaseCandidate", cand.pk, "invalid_or_replayed_request", result="blocked")
        return JsonResponse(
            {"ok": False, "error": "درخواست تأیید SSH نامعتبر، منقضی یا قبلاً مصرف شده است."},
            status=400,
        )

    existing_job = OpsOperationJob.objects.filter(owner_grant_run_id=entry["run_id"]).order_by("-id").first()
    if existing_job is not None:
        _remove_pending_ssh_request(request, request_id)
        return JsonResponse(
            {
                "ok": True,
                "already_queued": True,
                "approval_method": "ssh",
                "message": "عملیات با این مجوز امضاشده قبلاً در صف اجرا ثبت شده است.",
                "error": "",
                "job_id": existing_job.pk,
                "job_url": reverse("portal_platform_admin:ops-job-detail", args=[existing_job.pk]),
                "job_status_url": reverse("portal_platform_admin:ops-job-status-json", args=[existing_job.pk]),
                "run_id": entry["run_id"],
            }
        )

    try:
        signed = owner_signer_client.ssh_authorize_consume(request_id)
    except owner_signer_client.OwnerSignerUnavailable as exc:
        _audit(request.user, "ops.release.owner_ssh_activate", "ReleaseCandidate", cand.pk, "signer_unavailable", result="failed")
        return JsonResponse({"ok": False, "error": str(exc)}, status=503)
    except owner_signer_client.OwnerSignerError as exc:
        _audit(request.user, "ops.release.owner_ssh_activate", "ReleaseCandidate", cand.pk, "ssh_grant_refused", result="blocked")
        return JsonResponse({"ok": False, "error": str(exc)}, status=403)
    _remove_pending_ssh_request(request, request_id)

    intent = entry["intent"]
    if (
        signed.get("operation") != "activate"
        or signed.get("run_id") != entry["run_id"]
        or signed.get("target_sha") != intent["target_sha"]
    ):
        _audit(request.user, "ops.release.owner_ssh_activate", "ReleaseCandidate", cand.pk, "grant_mismatch", result="blocked")
        return JsonResponse(
            {"ok": False, "error": "پاسخ مجوز امضاشده SSH با مشخصات دقیق این انتشار منطبق نیست."},
            status=403,
        )

    raw_note = str(entry.get("approval_note") or "").strip()
    method_tag = "[روش تأیید: SSH سرور]"
    note_with_method = f"{method_tag} {raw_note}".strip() if method_tag not in raw_note else raw_note

    ok, msg, job = engine.commit_owner_authorized_activation(
        request.user,
        cand,
        intent=intent,
        approval_note=note_with_method[:500],
    )
    if ok and job is not None:
        _record_completed_ssh_request(
            request,
            request_id,
            kind="activate",
            run_id=entry["run_id"],
            job_id=job.pk,
            candidate_id=cand.pk,
        )
    _audit(
        request.user,
        "ops.release.owner_ssh_activate",
        "ReleaseCandidate",
        cand.pk,
        f"method=ssh request={request_id} target={cand.target_sha[:12]}",
        result="success" if ok else "blocked",
    )
    return JsonResponse(
        {
            "ok": ok,
            "approval_method": "ssh",
            "message": msg,
            "error": "" if ok else msg,
            "job_id": job.pk if job else None,
            "job_url": reverse("portal_platform_admin:ops-job-detail", args=[job.pk]) if job else "",
            "job_status_url": reverse("portal_platform_admin:ops-job-status-json", args=[job.pk]) if job else "",
            "run_id": entry["run_id"],
        },
        status=200 if ok else 409,
    )


@require_POST
@ops_owner_required(json_response=True)
def ops_rollback_owner_ssh_begin(request):
    """Begin independent SSH owner authorization for an exact controlled rollback."""
    try:
        body = _parse_owner_json_body(request)
    except ValueError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)

    target_release_id = str(body.get("target_release_id") or "").strip()
    reason = engine.sanitize_log(str(body.get("reason") or "").strip())[:500]
    run_id = owner_signer_client.generate_owner_run_id()

    ok_intent, why_intent, intent, _meta = engine.build_rollback_owner_intent(target_release_id, run_id=run_id)
    if not ok_intent or not intent:
        return JsonResponse({"ok": False, "error": why_intent}, status=409)

    try:
        ssh_req = owner_signer_client.ssh_authorize_begin(
            intent,
            actor=getattr(request.user, "username", ""),
            note=reason,
        )
    except owner_signer_client.OwnerSignerUnavailable as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=503)
    except owner_signer_client.OwnerSignerError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)

    req_id = ssh_req["request_id"]
    _store_pending_ssh_request(
        request,
        req_id,
        {
            "kind": "rollback",
            "target_release_id": intent["release_id"],
            "run_id": run_id,
            "intent": intent,
            "reason": reason,
            "expires_at": int(ssh_req.get("grant_expires_at") or ssh_req["expires_at"]),
        },
    )
    _audit(
        request.user,
        "ops.release.owner_ssh_rollback_request",
        "OpsOperationJob",
        "rollback",
        f"ssh_request={req_id} target={intent['release_id']}",
        result="pending",
    )
    return JsonResponse(
        {
            "ok": True,
            "approval_method": "ssh",
            "request_id": req_id,
            "command": ssh_req["command"],
            "expires_at": ssh_req["expires_at"],
            "ttl_seconds": ssh_req.get("ttl_seconds", 300),
            "status_url": reverse("portal_platform_admin:ops-owner-ssh-status", args=[req_id]),
            "cancel_url": reverse("portal_platform_admin:ops-owner-ssh-cancel", args=[req_id]),
            "submit_code_url": reverse("portal_platform_admin:ops-owner-ssh-submit-code", args=[req_id]),
            "complete_url": reverse("portal_platform_admin:ops-rollback-owner-ssh-complete"),
            "intent_summary": {
                "operation": "rollback",
                "release_id": intent["release_id"],
                "source_sha": intent["source_sha"],
                "target_sha": intent["target_sha"],
                "artifact_sha256": intent["artifact_sha256"],
            },
        }
    )


@require_POST
@ops_owner_required(json_response=True)
def ops_rollback_owner_ssh_complete(request):
    """Consume an approved SSH rollback request from the signer and queue controlled rollback."""
    try:
        body = _parse_owner_json_body(request)
    except ValueError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)

    request_id = str(body.get("request_id") or "").strip()
    entry = _get_pending_ssh_request(request, request_id, expected_kind="rollback", check_expiry=True)
    if entry is None:
        completed = _get_completed_ssh_request(request, request_id, expected_kind="rollback")
        if completed is not None:
            existing_job = OpsOperationJob.objects.filter(
                pk=completed["job_id"],
                owner_grant_run_id=completed["run_id"],
                job_type=OpsOperationJob.JOB_RELEASE_ROLLBACK,
            ).first()
            if existing_job is not None:
                return JsonResponse(
                    {
                        "ok": True,
                        "already_queued": True,
                        "approval_method": "ssh",
                        "message": "عملیات با این مجوز امضاشده قبلاً در صف اجرا ثبت شده است.",
                        "error": "",
                        "job_id": existing_job.pk,
                        "job_url": reverse("portal_platform_admin:ops-job-detail", args=[existing_job.pk]),
                        "job_status_url": reverse("portal_platform_admin:ops-job-status-json", args=[existing_job.pk]),
                        "run_id": completed["run_id"],
                    }
                )
        _audit(request.user, "ops.release.owner_ssh_rollback", "OpsOperationJob", "rollback", "invalid_or_replayed_request", result="blocked")
        return JsonResponse(
            {"ok": False, "error": "درخواست تأیید SSH بازگشت نامعتبر، منقضی یا قبلاً مصرف شده است."},
            status=400,
        )

    existing_job = OpsOperationJob.objects.filter(owner_grant_run_id=entry["run_id"]).order_by("-id").first()
    if existing_job is not None:
        _remove_pending_ssh_request(request, request_id)
        return JsonResponse(
            {
                "ok": True,
                "already_queued": True,
                "approval_method": "ssh",
                "message": "عملیات با این مجوز امضاشده قبلاً در صف اجرا ثبت شده است.",
                "error": "",
                "job_id": existing_job.pk,
                "job_url": reverse("portal_platform_admin:ops-job-detail", args=[existing_job.pk]),
                "job_status_url": reverse("portal_platform_admin:ops-job-status-json", args=[existing_job.pk]),
                "run_id": entry["run_id"],
            }
        )

    try:
        signed = owner_signer_client.ssh_authorize_consume(request_id)
    except owner_signer_client.OwnerSignerUnavailable as exc:
        _audit(request.user, "ops.release.owner_ssh_rollback", "OpsOperationJob", "rollback", "signer_unavailable", result="failed")
        return JsonResponse({"ok": False, "error": str(exc)}, status=503)
    except owner_signer_client.OwnerSignerError as exc:
        _audit(request.user, "ops.release.owner_ssh_rollback", "OpsOperationJob", "rollback", "ssh_grant_refused", result="blocked")
        return JsonResponse({"ok": False, "error": str(exc)}, status=403)
    _remove_pending_ssh_request(request, request_id)

    intent = entry["intent"]
    if (
        signed.get("operation") != "rollback"
        or signed.get("run_id") != entry["run_id"]
        or signed.get("target_sha") != intent["target_sha"]
    ):
        _audit(request.user, "ops.release.owner_ssh_rollback", "OpsOperationJob", "rollback", "grant_mismatch", result="blocked")
        return JsonResponse(
            {"ok": False, "error": "پاسخ مجوز امضاشده SSH با مشخصات دقیق این بازگشت منطبق نیست."},
            status=403,
        )

    raw_reason = str(entry.get("reason") or "").strip()
    method_tag = "[روش تأیید: SSH سرور]"
    reason_with_method = f"{method_tag} {raw_reason}".strip() if method_tag not in raw_reason else raw_reason

    ok, msg, job = engine.commit_owner_authorized_rollback(
        request.user,
        intent=intent,
        reason=reason_with_method[:500],
    )
    if ok and job is not None:
        _record_completed_ssh_request(
            request,
            request_id,
            kind="rollback",
            run_id=entry["run_id"],
            job_id=job.pk,
        )
    _audit(
        request.user,
        "ops.release.owner_ssh_rollback",
        "OpsOperationJob",
        job.pk if job else "rollback",
        f"method=ssh request={request_id} rollback -> {intent['release_id']}",
        result="success" if ok else "blocked",
    )
    return JsonResponse(
        {
            "ok": ok,
            "approval_method": "ssh",
            "message": msg,
            "error": "" if ok else msg,
            "job_id": job.pk if job else None,
            "job_url": reverse("portal_platform_admin:ops-job-detail", args=[job.pk]) if job else "",
            "job_status_url": reverse("portal_platform_admin:ops-job-status-json", args=[job.pk]) if job else "",
            "run_id": entry["run_id"],
        },
        status=200 if ok else 409,
    )


@ops_owner_required(json_response=True)
def ops_job_status_json(request, pk: int):
    """Safe JSON progress endpoint for inline release/backup/stage/rollback tracking."""
    job = get_object_or_404(OpsOperationJob, pk=pk)
    terminal = job.status in (
        OpsOperationJob.STATUS_VERIFIED,
        OpsOperationJob.STATUS_FAILED,
        OpsOperationJob.STATUS_BLOCKED,
        OpsOperationJob.STATUS_UNAVAILABLE,
    )
    steps = job.steps_json if isinstance(job.steps_json, list) else []
    phase = "در حال بررسی پیش‌نیازها"
    if job.job_type == OpsOperationJob.JOB_BACKUP_RUN:
        if any("بازیابی" in str(s.get("title") or "") and s.get("status") == "running" for s in steps if isinstance(s, dict)):
            phase = "در حال آزمایش بازیابی"
        else:
            phase = "در حال تهیه پشتیبان"
    elif job.job_type == OpsOperationJob.JOB_RESTORE_DRILL:
        phase = "در حال آزمایش بازیابی"
    elif job.job_type == OpsOperationJob.JOB_RELEASE_STAGE:
        phase = "در حال آماده‌سازی بسته"
    elif job.job_type in (OpsOperationJob.JOB_RELEASE_ACTIVATE, OpsOperationJob.JOB_RELEASE_ROLLBACK):
        if job.status == OpsOperationJob.STATUS_VERIFIED:
            phase = "انتشار موفق"
        elif terminal:
            phase = "انتشار ناموفق"
        elif job.progress_percent >= 75:
            phase = "در حال بررسی سلامت"
        else:
            phase = "در حال انتشار"
    log_lines = (job.log_text or "").splitlines()[-20:]
    return JsonResponse(
        {
            "ok": True,
            "id": job.pk,
            "job_type": job.job_type,
            "status": job.status,
            "status_display": job.get_status_display(),
            "progress_percent": job.progress_percent,
            "summary": job.summary,
            "steps": steps,
            "log_tail": "\n".join(log_lines),
            "is_terminal": terminal,
            "ui_phase": phase,
            "job_url": reverse("portal_platform_admin:ops-job-detail", args=[job.pk]),
        }
    )
