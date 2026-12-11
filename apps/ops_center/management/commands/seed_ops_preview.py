"""Idempotent seeder for the isolated local Windows owner acceptance preview.

Creates clearly labeled simulated preview data and canonical Package B + Release state
files inside the isolated preview root (strictly outside ``/srv`` and ``/var/lib``) so the
owner can inspect and operate all 12 Ops & One-Click Release Center modules in Chrome
without touching production or their development database.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.ops_center.models import (
    OpsAlert,
    OpsAutomationConfig,
    OpsBugReport,
    OpsOperationJob,
    OpsOperatorPermission,
    ReleaseCandidate,
)
from apps.ops_center.services import engine_adapter as engine

PREVIOUS_SHA = "97080999e5924f80e7bc0f1d8a15a7b959c9202b"
PREVIOUS_RELEASE_ID = "20261206-090000-97080999"
ACTIVE_SHA = "a2e1b5f9aec23a534de2338c20cfa2931693a035"
ACTIVE_RELEASE_ID = "20261209-070000-a2e1b5f9"
CANDIDATE_READY_SHA = "b4f2c901d8e74a532190c8e7a1b2c3d4e5f60718"
CANDIDATE_BLOCKED_MIG_SHA = "c9e1a302f4b56d789012a3b4c5d6e7f8091a2b3c"
CANDIDATE_FAILED_CI_SHA = "d7a8b9c0e1f234567890abcdef1234567890abcd"


class Command(BaseCommand):
    help = "آماده‌سازی محیط پیش‌نمایش ایزوله محلی برای آزمون پذیرش مالک سامانه"

    def add_arguments(self, parser):
        parser.add_argument("--username", default="ops_owner")
        parser.add_argument(
            "--password",
            default=os.environ.get("RASTISI_PREVIEW_OWNER_PASSWORD", "RastiSiPreview!2026"),
        )
        parser.add_argument("--reset-state", action="store_true")

    def handle(self, *args, **options):
        # This command creates a superuser with a published default password and synthetic release data. It exists only
        # for the isolated local preview and must be impossible to run against a real server database.
        from django.core.management.base import CommandError
        from django.db import connection

        from apps.ops_center.services import engine_adapter

        if engine_adapter.get_ops_mode() != "local_preview" or connection.vendor != "sqlite":
            raise CommandError(
                "seed_ops_preview refused: it only runs in the isolated local preview "
                "(RASTISI_OPS_MODE=local_preview on SQLite). It never touches a production database."
            )
        User = get_user_model()
        username = options["username"]
        password = options["password"]

        owner, created = User.objects.get_or_create(
            username=username,
            defaults={
                "email": "owner@rastisi.localhost",
                "is_staff": True,
                "is_superuser": True,
                "is_active": True,
            },
        )
        if created or not owner.is_superuser or not owner.is_staff:
            owner.is_staff = True
            owner.is_superuser = True
            owner.is_active = True
            owner.set_password(password)
            owner.save()

        observer, obs_created = User.objects.get_or_create(
            username="ops_observer",
            defaults={
                "email": "observer@rastisi.localhost",
                "is_staff": True,
                "is_superuser": False,
                "is_active": True,
            },
        )
        if obs_created:
            observer.set_password(password)
            observer.save()

        obs_perm, obs_perm_created = OpsOperatorPermission.objects.get_or_create(
            user=observer,
            defaults={
                "role_label": "ناظر فنی (فقط مشاهده و ثبت خطا)",
                "can_view_ops": True,
                "can_run_backup_ops": False,
                "can_manage_bugs": True,
                "can_manage_alerts": False,
                "can_approve_release": False,
                "can_execute_rollback": False,
                "can_manage_automation": False,
                "can_manage_permissions": False,
                "updated_by": owner,
            },
        )
        # R3-05: Reconcile previously seeded observer row that mistakenly had can_manage_alerts=True
        if (
            not obs_perm_created
            and obs_perm.role_label == "ناظر فنی (فقط مشاهده و ثبت خطا)"
            and obs_perm.can_manage_alerts
        ):
            obs_perm.can_manage_alerts = False
            obs_perm.save(update_fields=["can_manage_alerts", "updated_at"])

        # Ensure isolated preview state directory exists outside system paths
        raw_root = (
            getattr(settings, "RASTISI_OPS_PREVIEW_DIR", None)
            or os.environ.get("RASTISI_OPS_PREVIEW_DIR")
            or str(Path(settings.BASE_DIR) / ".local_ops_preview")
        )
        root = engine._assert_safe_preview_dir(Path(raw_root))
        bdir = root / "backup_state"
        rdir = root / "release_state"
        rel_meta_root = root / "releases"
        bdir.mkdir(parents=True, exist_ok=True)
        rdir.mkdir(parents=True, exist_ok=True)
        rel_meta_root.mkdir(parents=True, exist_ok=True)

        # Seed canonical rastisi_release.py release_state + releases/<id>/release.json
        active_file = rdir / "active.json"
        if options["reset_state"] or not active_file.exists():
            now_str = engine._utc_now_str()
            prev_ts = engine._utc_now_str(time.time() - 86400 * 3)
            engine._write_json_atomic(
                rel_meta_root / PREVIOUS_RELEASE_ID / "release.json",
                {
                    "id": PREVIOUS_RELEASE_ID,
                    "sha": PREVIOUS_SHA,
                    "artifact_sha256": hashlib.sha256(PREVIOUS_SHA.encode()).hexdigest(),
                    "label": "نسخه پایه main تأییدشده (شبیه‌سازی پیش‌نمایش)",
                    "activated_at": prev_ts,
                    "rollback_approved": True,
                },
            )
            engine._write_json_atomic(
                rel_meta_root / ACTIVE_RELEASE_ID / "release.json",
                {
                    "id": ACTIVE_RELEASE_ID,
                    "sha": ACTIVE_SHA,
                    "artifact_sha256": hashlib.sha256(ACTIVE_SHA.encode()).hexdigest(),
                    "label": "بسته B تأییدشده — CI #268 (شبیه‌سازی پیش‌نمایش)",
                    "activated_at": now_str,
                    "rollback_approved": True,
                },
            )
            engine._write_json_atomic(
                active_file,
                {
                    "current": ACTIVE_RELEASE_ID,
                    "previous": PREVIOUS_RELEASE_ID,
                    "sha": ACTIVE_SHA,
                    "previous_sha": PREVIOUS_SHA,
                    "artifact_sha256": hashlib.sha256(ACTIVE_SHA.encode()).hexdigest(),
                    "label": "بسته B تأییدشده (CI #268 — شبیه‌سازی محلی)",
                    "activated_at": now_str,
                    "activated_by": username,
                    "migrations_applied": [],
                    "rollback_safe_to_previous": True,
                    "mode": "local_preview",
                },
            )
            engine._write_json_atomic(
                rdir / "status.json",
                {
                    "state": "healthy",
                    "current": ACTIVE_RELEASE_ID,
                    "active_sha": ACTIVE_SHA,
                    "updated_at": now_str,
                    "last_action": "seed_preview",
                },
            )
            hist_entries = [
                {
                    "ts": prev_ts,
                    "event": "activate",
                    "release": PREVIOUS_RELEASE_ID,
                    "sha": PREVIOUS_SHA,
                    "from_sha": "0000000000000000000000000000000000000000",
                    "to_sha": PREVIOUS_SHA,
                    "title": "نسخه پایه main تأییدشده",
                    "actor": username,
                    "result": "verified",
                    "simulated": True,
                },
                {
                    "ts": engine._utc_now_str(time.time() - 3600 * 2),
                    "event": "activate",
                    "release": ACTIVE_RELEASE_ID,
                    "sha": ACTIVE_SHA,
                    "from_sha": PREVIOUS_SHA,
                    "to_sha": ACTIVE_SHA,
                    "title": "بسته B — بسته‌های پشتیبان و بازیابی تأییدشده",
                    "actor": username,
                    "result": "verified",
                    "simulated": True,
                },
            ]
            (rdir / "history.jsonl").write_text(
                "\n".join(json.dumps(e, ensure_ascii=False) for e in hist_entries) + "\n",
                encoding="utf-8",
            )

        # Seed Package B manifests & valid fresh release_evidence.json
        if options["reset_state"] or not (bdir / "release_evidence.json").exists():
            now_ts = time.time()
            m1, _ = engine.build_manifest_and_evidence(
                bdir,
                source_sha=PREVIOUS_SHA,
                verify_ok=True,
                restore_drill_ok=True,
                finished_ts=now_ts - 86400 * 2,
                write_release_evidence=False,
            )
            m2, _ = engine.build_manifest_and_evidence(
                bdir,
                source_sha=ACTIVE_SHA,
                verify_ok=True,
                restore_drill_ok=True,
                finished_ts=now_ts - 3600 * 8,
                write_release_evidence=False,
            )
            m3, _ev3 = engine.build_manifest_and_evidence(
                bdir,
                source_sha=ACTIVE_SHA,
                verify_ok=True,
                restore_drill_ok=True,
                finished_ts=now_ts - 600,  # 10 minutes old -> fresh within 90m window
                write_release_evidence=True,
            )
            engine._write_json_atomic(
                bdir / "pins.json",
                {
                    "pins": {
                        m2["backup_set_id"]: {
                            "pinned_at": engine._utc_now_str(now_ts - 3600 * 7),
                            "pinned_by": username,
                            "reason": "نقطه امن پیش از آزمون پذیرش مالک",
                        }
                    }
                },
            )
            engine._write_json_atomic(
                bdir / "retention_plan.json",
                {
                    "mode": "plan_only",
                    "status": "planned",
                    "generated_at": engine._utc_now_str(),
                    "keep_sets_policy": 3,
                    "kept_backup_sets": [m3["backup_set_id"], m2["backup_set_id"], m1["backup_set_id"]],
                    "prune_candidates_preview": [],
                    "deleted_count": 0,
                    "note": "حذف خودکار غیرفعال است؛ هیچ بسته‌ای حذف نشده است.",
                },
            )

        # Seed scheduler_state.json if missing (never overwrites applied state unless --reset-state)
        if options["reset_state"] or not (bdir / "scheduler_state.json").exists():
            now_dt = timezone.now()
            engine._write_json_atomic(
                bdir / "scheduler_state.json",
                {
                    "timer_state": "verified",
                    "cadence_hours": 6,
                    "applied_at": engine._utc_now_str(),
                    "applied_by": username,
                    "last_run_at": engine._utc_now_str(time.time() - 600),
                    "next_run_at": engine._utc_now_str(time.time() + 6 * 3600),
                    "mode": "local_preview",
                    "detail": "زمان‌بند پیش‌نمایش محلی همگام‌سازی شده است (تایمر تولید تغییر نکرد).",
                },
            )

        # Singleton automation config
        config = OpsAutomationConfig.get_solo()
        if not config.alert_email:
            config.alert_email = "ops@rastisi.ir"
            config.updated_by = owner
            config.save()

        # Seed realistic preview release candidates (honestly tagged ci_source='preview_synthetic')
        if not ReleaseCandidate.objects.exists():
            now = timezone.now()
            ReleaseCandidate.objects.create(
                title="نسخه ۱.۵.۰ — مرکز عملیات و انتشار یک‌کلیکی (پیش‌نمایش)",
                change_summary="تکمیل مرکز عملیات، اصلاح چرخه شواهد پشتیبان، بازگشت کنترل‌شده امن و بهبود تجربه مالک.",
                risk_level=ReleaseCandidate.RISK_LOW,
                expected_downtime_text="بدون توقف برنامه‌ریزی‌شده (مهاجرت افزایشی سازگار)",
                branch_name="gemini/package-b-verified-backup-sets",
                pr_number=50,
                source_sha=ACTIVE_SHA,
                target_sha=CANDIDATE_READY_SHA,
                artifact_sha256=hashlib.sha256(b"rastisi-release-1.5.0-artifact").hexdigest(),
                release_id="20261209-120000-b4f2c901",
                migration_level=ReleaseCandidate.MIGRATION_ADDITIVE,
                new_migrations_json=[
                    "apps/ops_center/migrations/0001_initial.py",
                    "apps/ops_center/migrations/0002_release_approval_and_runner.py",
                ],
                ci_status=ReleaseCandidate.CI_VERIFIED,
                ci_source="preview_synthetic",
                ci_verified_at=now,
                ci_run_id="268",
                ci_run_url="https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/50",
                ci_jobs_passed=10,
                ci_jobs_total=10,
                ci_summary="[داده شبیه‌سازی پیش‌نمایش] همه ۱۰ جاب CI سبز نشان داده شده‌اند.",
                status=ReleaseCandidate.STATUS_READY,
                created_by=owner,
            )
            ReleaseCandidate.objects.create(
                title="نسخه آزمایشی — تغییر مخرب جدول (مسدود توسط گیت)",
                branch_name="exp/destructive-migration-demo",
                pr_number=51,
                source_sha=ACTIVE_SHA,
                target_sha=CANDIDATE_BLOCKED_MIG_SHA,
                artifact_sha256=hashlib.sha256(b"rastisi-release-destructive-demo").hexdigest(),
                migration_level=ReleaseCandidate.MIGRATION_DESTRUCTIVE,
                new_migrations_json=["apps/example/migrations/0099_drop_legacy_col.py"],
                ci_status=ReleaseCandidate.CI_VERIFIED,
                ci_source="preview_synthetic",
                ci_verified_at=now,
                ci_run_id="269",
                ci_jobs_passed=10,
                ci_jobs_total=10,
                ci_summary="مهاجرت DESTRUCTIVE شناسایی شد؛ انتشار آنلاین خودکار مجاز نیست.",
                status=ReleaseCandidate.STATUS_BLOCKED,
                created_by=owner,
            )
            ReleaseCandidate.objects.create(
                title="نسخه در حال بررسی — خطا در تست خودکار CI",
                branch_name="fix/pending-ci-demo",
                pr_number=52,
                source_sha=ACTIVE_SHA,
                target_sha=CANDIDATE_FAILED_CI_SHA,
                artifact_sha256=hashlib.sha256(b"rastisi-release-failed-ci-demo").hexdigest(),
                migration_level=ReleaseCandidate.MIGRATION_NONE,
                ci_status=ReleaseCandidate.CI_FAILED,
                ci_source="preview_synthetic",
                ci_verified_at=now,
                ci_run_id="270",
                ci_jobs_passed=8,
                ci_jobs_total=10,
                ci_summary="۲ جاب تست یکپارچگی ناموفق بوده‌اند؛ تأیید انتشار مسدود است.",
                status=ReleaseCandidate.STATUS_BLOCKED,
                created_by=owner,
            )

        # Seed bug reports
        if not OpsBugReport.objects.exists():
            OpsBugReport.objects.create(
                code="BUG-0001",
                title="کندی بارگذاری گزارش تراکنش‌ها در بازه‌های زمانی طولانی",
                description="در فروشگاه‌های پرتراکنش، فیلتر ۹۰ روزه با تأخیر محسوس باز می‌شود.",
                reproduction_steps="ورود به گزارش تراکنش‌ها ← انتخاب بازه ۹۰ روزه ← ثبت فیلتر",
                severity=OpsBugReport.SEVERITY_MEDIUM,
                category=OpsBugReport.CATEGORY_PERFORMANCE,
                status=OpsBugReport.STATUS_TRIAGED,
                affected_sha=ACTIVE_SHA,
                reported_by=owner,
            )
            OpsBugReport.objects.create(
                code="BUG-0002",
                title="تطبیق کامل متن‌های فارسی هشدار منقضی‌شدن پشتیبان",
                description="پیام هشدار عبور از سقف ۹۰ دقیقه باید زمان دقیق آخرین تست بازیابی را نیز نمایش دهد.",
                reproduction_steps="باز کردن صفحه بسته‌های پشتیبان پس از ۹۵ دقیقه از آخرین بازیابی",
                severity=OpsBugReport.SEVERITY_LOW,
                category=OpsBugReport.CATEGORY_UI,
                status=OpsBugReport.STATUS_IN_PROGRESS,
                affected_sha=ACTIVE_SHA,
                fix_branch="gemini/package-b-verified-backup-sets",
                fix_pr_number=50,
                reported_by=observer,
                assigned_to=owner,
            )

        # Seed operational alerts
        if not OpsAlert.objects.exists():
            OpsAlert.objects.create(
                code="preview-mode-notice",
                severity=OpsAlert.SEVERITY_INFO,
                source=OpsAlert.SOURCE_SYSTEM,
                title="محیط شبیه‌سازی پیش‌نمایش ایزوله فعال است",
                detail="تمامی عملیات‌ها در پوشه ایزوله پیش‌نمایش شبیه‌سازی می‌شوند و هیچ تماسی با سرور تولید یا پایگاه‌داده اصلی ندارند.",
                status=OpsAlert.STATUS_ACTIVE,
            )
            OpsAlert.objects.create(
                code="retention-plan-only",
                severity=OpsAlert.SEVERITY_WARNING,
                source=OpsAlert.SOURCE_RETENTION,
                title="سیاست نگهداری روی حالت فقط پیش‌نمایش (plan-only) قرار دارد",
                detail="هیچ بسته پشتیبانی به‌صورت خودکار حذف نمی‌شود؛ پس از پذیرش مالک می‌توان برنامه نگهداری را بررسی کرد.",
                status=OpsAlert.STATUS_ACKNOWLEDGED,
                acknowledged_by=owner,
                acknowledged_at=timezone.now(),
            )

        # Seed initial operation job history
        if not OpsOperationJob.objects.exists():
            now = timezone.now()
            OpsOperationJob.objects.create(
                job_type=OpsOperationJob.JOB_RESTORE_DRILL,
                status=OpsOperationJob.STATUS_VERIFIED,
                execution_mode=OpsOperationJob.MODE_LOCAL_PREVIEW,
                is_simulated=True,
                progress_percent=100,
                summary="[شبیه‌سازی محلی] تست بازیابی ایزوله پیش‌نمایش با یکپارچگی ۱۰۰٪ شبیه‌سازی شد.",
                steps_json=[
                    engine._step("اعتبارسنجی مانیفست Package B", "verified", "هش SHA-256 منطبق است"),
                    engine._step("تست بازیابی شبیه‌سازی‌شده (محیط پیش‌نمایش)", "verified", "داده ساختگی پیش‌نمایش"),
                    engine._step("صدور release_evidence.json پیش‌نمایش", "verified", "آماده بررسی مالک"),
                ],
                log_text="simulated=true\nrestore_drill=OK\nintegrity=100%\nmode=local_preview",
                source_sha=ACTIVE_SHA,
                triggered_by=owner,
                started_at=now,
                finished_at=now,
            )

        # Round 2 (R2-02 / AUTO-01): Idempotently provision isolated synthetic CI discovery fixtures
        # without resetting or modifying existing preview DB records (BUG-0003, candidate #1, audit logs).
        ev_dir = root / "ci_evidence"
        art_dir = root / "ci_artifacts"
        ev_dir.mkdir(parents=True, exist_ok=True)
        art_dir.mkdir(parents=True, exist_ok=True)

        live_active = engine.read_active_release(rdir)
        live_source_sha = live_active["sha"] if live_active.get("available") and live_active.get("sha") else ACTIVE_SHA
        r2_eligible_sha = "c2e4b8a19d3f5072684e1c9a0b7d5f3e2a1c8b44"
        r2_blocked_sha = "f9d3a7c51b8e2046913d7a5c8e2f4b6a1d9c3e77"

        import io as _io, tarfile as _tarfile, hashlib as _hl
        from apps.ops_center.services import ci_integration as _ci

        def _ensure_synthetic_tarball(fpath: Path, sha: str) -> str:
            if not fpath.is_file():
                manifest_bytes = json.dumps(
                    {"schema": 1, "sha": sha, "simulated": True}, sort_keys=True
                ).encode("utf-8")
                with _tarfile.open(fpath, "w:gz") as tf:
                    ti = _tarfile.TarInfo("release-manifest.json")
                    ti.size = len(manifest_bytes)
                    tf.addfile(ti, _io.BytesIO(manifest_bytes))
            return _hl.sha256(fpath.read_bytes()).hexdigest()

        elig_tar = art_dir / f"{r2_eligible_sha}.tar.gz"
        elig_art_sha = _ensure_synthetic_tarball(elig_tar, r2_eligible_sha)
        blk_tar = art_dir / f"{r2_blocked_sha}.tar.gz"
        blk_art_sha = _ensure_synthetic_tarball(blk_tar, r2_blocked_sha)

        req_jobs = list(_ci.REQUIRED_CI_JOBS)
        cfg_repo = OpsAutomationConfig.get_solo().ci_repo_slug or "manouchehr94-ux/Rasti_on_server-14050824"

        def _sign_ev(payload: dict) -> dict:
            clean = {k: v for k, v in payload.items() if k != "evidence_sha256"}
            payload["evidence_sha256"] = _hl.sha256(
                json.dumps(clean, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            ).hexdigest()
            return payload

        elig_payload = _sign_ev(
            {
                "schema_version": 1,
                "source": "preview_synthetic",
                "simulated": True,
                "repository": cfg_repo,
                "workflow": "CI",
                "workflow_name": "CI",
                "run_id": 272001,
                "run_attempt": 1,
                "run_url": f"https://github.com/{cfg_repo}/actions/runs/272001",
                "branch_name": "main",
                "pr_number": 52,
                "title": "کاندید آماده پذیرش راند ۲ — بهینه‌سازی پایداری و پایش",
                "change_summary": "به‌روزرسانی ایمن با مهاجرت افزایشی (ADDITIVE) برای آزمون جریان تک‌تأییدیه مالک.",
                "risk_level": ReleaseCandidate.RISK_LOW,
                "expected_downtime_text": "کوتاه‌مدت در حد راه‌اندازی مجدد سرویس (بدون ادعای صفر توقف بدون اندازه‌گیری)",
                "source_sha": live_source_sha,
                "target_sha": r2_eligible_sha,
                "head_sha": r2_eligible_sha,
                "release_id": f"20261210T050000Z-{r2_eligible_sha[:12]}",
                "artifact_path": str(elig_tar),
                "artifact_sha256": elig_art_sha,
                "jobs": [{"name": j, "status": "completed", "conclusion": "success"} for j in req_jobs],
                "conclusion": "success",
                "migration_report": {
                    "from_sha": live_source_sha,
                    "to_sha": r2_eligible_sha,
                    "level": ReleaseCandidate.MIGRATION_ADDITIVE,
                    "requires_allow_migrations": True,
                    "requires_destructive_ack": False,
                    "rollback_safe": True,
                    "new_migrations": ["ops_center.0003_round1_acceptance_and_ops_completion"],
                },
            }
        )
        (ev_dir / "round2_eligible_candidate.json").write_text(
            json.dumps(elig_payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

        # Ensure isolated staged release.json exists for the fresh Round 2 eligible candidate
        elig_rel_dir = rdir.parent / "releases" / elig_payload["release_id"]
        elig_rel_dir.mkdir(parents=True, exist_ok=True)
        if not (elig_rel_dir / "release.json").is_file():
            (elig_rel_dir / "release.json").write_text(
                json.dumps(
                    {
                        "id": elig_payload["release_id"],
                        "sha": r2_eligible_sha,
                        "source_sha": live_source_sha,
                        "artifact_sha256": elig_art_sha,
                        "staged_at": "2026-12-10T05:00:00Z",
                        "rollback_approved": True,
                        "label": elig_payload["title"],
                        "simulated": True,
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )

        blk_payload = _sign_ev(
            {
                "schema_version": 1,
                "source": "preview_synthetic",
                "simulated": True,
                "repository": cfg_repo,
                "workflow": "CI",
                "workflow_name": "CI",
                "run_id": 272002,
                "run_attempt": 1,
                "run_url": f"https://github.com/{cfg_repo}/actions/runs/272002",
                "branch_name": "feature/destructive-schema-demo",
                "pr_number": 53,
                "title": "کاندید مسدود نمونه — مهاجرت مخرب و خطای CI",
                "change_summary": "کاندید نمونه مسدودشده برای راستی‌آزمایی گیت مهاجرت مخرب و شکست CI.",
                "risk_level": ReleaseCandidate.RISK_HIGH,
                "expected_downtime_text": "نیازمند پنجره نگهداری (مسدود برای انتشار آنلاین)",
                "source_sha": live_source_sha,
                "target_sha": r2_blocked_sha,
                "head_sha": r2_blocked_sha,
                "artifact_path": str(blk_tar),
                "artifact_sha256": blk_art_sha,
                "jobs": [
                    {"name": j, "status": "completed", "conclusion": "failure" if i == 0 else "success"}
                    for i, j in enumerate(req_jobs)
                ],
                "conclusion": "failure",
                "migration_report": {
                    "from_sha": live_source_sha,
                    "to_sha": r2_blocked_sha,
                    "level": ReleaseCandidate.MIGRATION_DESTRUCTIVE,
                    "requires_allow_migrations": True,
                    "requires_destructive_ack": True,
                    "rollback_safe": False,
                    "new_migrations": ["orders.0099_drop_legacy_column"],
                },
            }
        )
        (ev_dir / "round2_blocked_candidate.json").write_text(
            json.dumps(blk_payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

        # Final Acceptance Closure: Idempotently provision a brand-new, uniquely identified,
        # eligible preview candidate bound to the current active release SHA, without touching
        # any existing candidates, preview DB records, BUG-0003, approvals, or audit history.
        r3_final_sha = "e6a1d9c47b2085f3e19c4d7a6b802f1e3d5c9a12"
        r3_final_tar = art_dir / f"{r3_final_sha}.tar.gz"
        r3_final_art_sha = _ensure_synthetic_tarball(r3_final_tar, r3_final_sha)
        r3_final_payload = _sign_ev(
            {
                "schema_version": 1,
                "source": "preview_synthetic",
                "simulated": True,
                "repository": cfg_repo,
                "workflow": "CI",
                "workflow_name": "CI",
                "run_id": 278001,
                "run_attempt": 1,
                "run_url": f"https://github.com/{cfg_repo}/actions/runs/278001",
                "branch_name": "main",
                "pr_number": 54,
                "title": "کاندید پذیرش نهایی — انتشار یک‌کلیکی با تک‌تأییدیه مالک",
                "change_summary": "نسخه کاندید تازه و واجد شرایط برای آزمون کامل چرخه انتشار تک‌تأییدیه، پشتیبان‌گیری خودکار پیش و پس از انتشار و بازگشت کنترل‌شده.",
                "risk_level": ReleaseCandidate.RISK_LOW,
                "expected_downtime_text": "کوتاه‌مدت در حد راه‌اندازی مجدد سرویس (قابل بازگشت ایمن)",
                "source_sha": live_source_sha,
                "target_sha": r3_final_sha,
                "head_sha": r3_final_sha,
                "release_id": f"20261210T100000Z-{r3_final_sha[:12]}",
                "artifact_path": str(r3_final_tar),
                "artifact_sha256": r3_final_art_sha,
                "jobs": [{"name": j, "status": "completed", "conclusion": "success"} for j in req_jobs],
                "conclusion": "success",
                "migration_report": {
                    "from_sha": live_source_sha,
                    "to_sha": r3_final_sha,
                    "level": ReleaseCandidate.MIGRATION_ADDITIVE,
                    "requires_allow_migrations": True,
                    "requires_destructive_ack": False,
                    "rollback_safe": True,
                    "new_migrations": ["ops_center.0004_round3_final_closure_index"],
                },
            }
        )
        (ev_dir / "round3_final_acceptance_candidate.json").write_text(
            json.dumps(r3_final_payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        r3_rel_dir = rdir.parent / "releases" / r3_final_payload["release_id"]
        r3_rel_dir.mkdir(parents=True, exist_ok=True)
        if not (r3_rel_dir / "release.json").is_file():
            (r3_rel_dir / "release.json").write_text(
                json.dumps(
                    {
                        "id": r3_final_payload["release_id"],
                        "sha": r3_final_sha,
                        "source_sha": live_source_sha,
                        "artifact_sha256": r3_final_art_sha,
                        "staged_at": "2026-12-10T10:00:00Z",
                        "rollback_approved": True,
                        "label": r3_final_payload["title"],
                        "simulated": True,
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )

        self.stdout.write(
            self.style.SUCCESS(
                f"محیط پیش‌نمایش ایزوله آماده شد | کاربر مالک: {username} | مسیر داده: {root}"
            )
        )
