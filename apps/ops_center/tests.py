"""Comprehensive integration, RBAC, Package B evidence, and workflow tests for apps.ops_center."""

from __future__ import annotations

import hashlib
import json
import re
import tempfile
import time
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.ops_center.models import (
    OpsAlert,
    OpsAutomationConfig,
    OpsBugReport,
    OpsOperationJob,
    OpsOperatorPermission,
    ReleaseCandidate,
)
from apps.ops_center.services import engine_adapter as engine
from apps.portal.models import PlatformAuditLogEntry

User = get_user_model()
ADMIN_HOST = "platformadmins.rastisi.localhost"

SHA_PREV = "97080999e5924f80e7bc0f1d8a15a7b959c9202b"
SHA_ACTIVE = "a2e1b5f9aec23a534de2338c20cfa2931693a035"
SHA_TARGET = "b4f2c901d8e74a532190c8e7a1b2c3d4e5f60718"
ART_SHA256 = hashlib.sha256(b"test-release-artifact").hexdigest()


class OpsCenterBaseTestCase(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.preview_root = Path(self.tmp.name) / "ops_preview"
        self.addCleanup(self.tmp.cleanup)

        self.owner = User.objects.create_superuser(
            username="owner_test",
            email="owner@rastisi.localhost",
            password="".join(["own", "er-test-123"]),
        )
        self.observer = User.objects.create_user(
            username="observer_test",
            email="observer@rastisi.localhost",
            password="".join(["obs", "erver-test-123"]),
            is_staff=True,
            is_superuser=False,
        )
        OpsOperatorPermission.objects.create(
            user=self.observer,
            role_label="ناظر",
            can_view_ops=True,
            can_manage_bugs=True,
            can_manage_alerts=True,
            can_run_backup_ops=False,
            can_approve_release=False,
            can_execute_rollback=False,
            can_manage_automation=False,
            can_manage_permissions=False,
        )
        self.unprivileged_staff = User.objects.create_user(
            username="plain_staff",
            email="plain@rastisi.localhost",
            password="".join(["pla", "in-test-123"]),
            is_staff=True,
            is_superuser=False,
        )
        self.regular_user = User.objects.create_user(
            username="customer_user",
            email="cust@rastisi.localhost",
            password="".join(["cus", "t-test-123"]),
            is_staff=False,
            is_superuser=False,
        )

    def _seed_valid_preview_files(self, *, verify_ok=True, restore_ok=True, age_seconds=120):
        bdir = self.preview_root / "backup_state"
        rdir = self.preview_root / "release_state"
        bdir.mkdir(parents=True, exist_ok=True)
        rdir.mkdir(parents=True, exist_ok=True)
        engine._write_json_atomic(
            rdir / "active.json",
            {
                "sha": SHA_ACTIVE,
                "previous_sha": SHA_PREV,
                "artifact_sha256": ART_SHA256,
                "label": "Active Test Release",
                "activated_at": engine._utc_now_str(),
            },
        )
        (rdir / "history.jsonl").write_text(
            json.dumps({"action": "activate", "from_sha": SHA_PREV, "to_sha": SHA_ACTIVE, "at": engine._utc_now_str()}) + "\n",
            encoding="utf-8",
        )
        return engine.build_manifest_and_evidence(
            bdir,
            source_sha=SHA_ACTIVE,
            verify_ok=verify_ok,
            restore_drill_ok=restore_ok,
            finished_ts=time.time() - age_seconds,
            write_release_evidence=verify_ok and restore_ok,
        )

    def _make_candidate(self, **overrides):
        defaults = {
            "title": "کاندید تست ۱.۵.۰",
            "branch_name": "gemini/package-b-verified-backup-sets",
            "pr_number": 50,
            "source_sha": SHA_ACTIVE,
            "target_sha": SHA_TARGET,
            "artifact_sha256": ART_SHA256,
            "migration_level": ReleaseCandidate.MIGRATION_ADDITIVE,
            "ci_status": ReleaseCandidate.CI_VERIFIED,
            "ci_jobs_passed": 10,
            "ci_jobs_total": 10,
            "status": ReleaseCandidate.STATUS_READY,
            "created_by": self.owner,
        }
        defaults.update(overrides)
        return ReleaseCandidate.objects.create(**defaults)


class OpsCenterSecurityAndViewsTests(OpsCenterBaseTestCase):
    def test_all_12_modules_render_persian_rtl_for_owner(self):
        with override_settings(
            RASTISI_OPS_MODE="local_preview",
            RASTISI_OPS_PREVIEW_DIR=str(self.preview_root),
            ROOT_URLCONF="shop_core.urls_platform_admin",
        ):
            self._seed_valid_preview_files()
            cand = self._make_candidate()
            bug = OpsBugReport.objects.create(
                code="BUG-0001",
                title="خطای تست",
                description="شرح تست",
                reported_by=self.owner,
            )
            job = engine.trigger_health_probe(self.owner)
            self.client.force_login(self.owner)

            urls = [
                reverse("portal_platform_admin:ops-overview"),
                reverse("portal_platform_admin:ops-backups"),
                reverse("portal_platform_admin:ops-backup-sets"),
                reverse("portal_platform_admin:ops-ci"),
                reverse("portal_platform_admin:ops-releases"),
                reverse("portal_platform_admin:ops-release-detail", args=[cand.pk]),
                reverse("portal_platform_admin:ops-release-history"),
                reverse("portal_platform_admin:ops-bugs"),
                reverse("portal_platform_admin:ops-bug-detail", args=[bug.pk]),
                reverse("portal_platform_admin:ops-alerts"),
                reverse("portal_platform_admin:ops-automation"),
                reverse("portal_platform_admin:ops-jobs"),
                reverse("portal_platform_admin:ops-job-detail", args=[job.pk]),
                reverse("portal_platform_admin:ops-permissions"),
            ]
            for url in urls:
                resp = self.client.get(url, HTTP_HOST=ADMIN_HOST)
                self.assertEqual(resp.status_code, 200, f"GET {url} failed")
                html = resp.content.decode("utf-8")
                self.assertIn('dir="rtl"', html)
                self.assertIn('lang="fa"', html)

    def test_template_contract_no_inline_styles_and_csrf_present(self):
        tpl_dir = Path(__file__).resolve().parent / "templates" / "ops_center"
        files = list(tpl_dir.glob("*.html"))
        self.assertGreaterEqual(len(files), 14)
        for p in files:
            text = p.read_text(encoding="utf-8")
            for pat in (r'\sstyle="', r"<style\b", r"\sonclick=", r"\sonsubmit=", r"\sonchange="):
                self.assertNotRegex(text, pat, f"{p.name} violated template contract ({pat})")
            for m in re.finditer(r'<form\b[^>]*method="post"[^>]*>(.*?)</form>', text, re.S | re.I):
                self.assertIn("csrf_token", m.group(0), f"{p.name} missing csrf_token")

    def test_fail_closed_rbac(self):
        with override_settings(
            RASTISI_OPS_MODE="local_preview",
            RASTISI_OPS_PREVIEW_DIR=str(self.preview_root),
            ROOT_URLCONF="shop_core.urls_platform_admin",
        ):
            overview_url = reverse("portal_platform_admin:ops-overview")
            backup_action_url = reverse("portal_platform_admin:ops-backup-action")

            # Anonymous -> redirect to login
            resp = self.client.get(overview_url, HTTP_HOST=ADMIN_HOST)
            self.assertEqual(resp.status_code, 302)
            self.assertIn("/login/", resp["Location"])

            # Non-staff -> 403
            self.client.force_login(self.regular_user)
            self.assertEqual(self.client.get(overview_url, HTTP_HOST=ADMIN_HOST).status_code, 403)

            # Staff without OpsOperatorPermission -> 403
            self.client.force_login(self.unprivileged_staff)
            self.assertEqual(self.client.get(overview_url, HTTP_HOST=ADMIN_HOST).status_code, 403)

            # Observer with view only -> 200 GET, 403 POST backup action
            self.client.force_login(self.observer)
            self.assertEqual(self.client.get(overview_url, HTTP_HOST=ADMIN_HOST).status_code, 200)
            self.assertEqual(
                self.client.post(backup_action_url, {"action": "backup_run"}, HTTP_HOST=ADMIN_HOST).status_code,
                403,
            )

    def test_unsafe_preview_path_rejected_and_log_sanitized(self):
        with self.assertRaises(ValueError):
            engine._assert_safe_preview_dir(Path("/srv/rastisi/state"))
        with self.assertRaises(ValueError):
            engine._assert_safe_preview_dir(Path("/var/lib/rastisi-backup/state"))
        scrubbed = engine.sanitize_log("RESTIC_PASSWORD=supersecret token:abc12345 ok")
        self.assertNotIn("supersecret", scrubbed)
        self.assertNotIn("abc12345", scrubbed)
        self.assertIn("[REDACTED]", scrubbed)


class OpsCenterReleaseAndBackupGateTests(OpsCenterBaseTestCase):
    def test_release_gates_block_unrestored_stale_destructive_and_failed_ci(self):
        with override_settings(
            RASTISI_OPS_MODE="local_preview",
            RASTISI_OPS_PREVIEW_DIR=str(self.preview_root),
        ):
            # 1. Unrestored backup blocks
            self._seed_valid_preview_files(verify_ok=True, restore_ok=False)
            cand = self._make_candidate()
            res = engine.evaluate_release_gates(cand)
            self.assertFalse(res["pre_approval_ok"])
            ok, _msg, job = engine.approve_release_candidate(self.owner, cand)
            self.assertFalse(ok)
            self.assertEqual(job.status, OpsOperationJob.STATUS_BLOCKED)

            # 2. Stale backup (> 90 minutes) blocks
            self._seed_valid_preview_files(verify_ok=True, restore_ok=True, age_seconds=95 * 60)
            res_stale = engine.evaluate_release_gates(cand)
            self.assertFalse(res_stale["pre_approval_ok"])

            # 3. Fresh valid backup but DESTRUCTIVE migration blocks
            self._seed_valid_preview_files(verify_ok=True, restore_ok=True, age_seconds=120)
            cand_dest = self._make_candidate(migration_level=ReleaseCandidate.MIGRATION_DESTRUCTIVE)
            self.assertFalse(engine.evaluate_release_gates(cand_dest)["pre_approval_ok"])

            # 4. Failed CI blocks
            cand_ci = self._make_candidate(ci_status=ReleaseCandidate.CI_FAILED, ci_jobs_passed=8)
            self.assertFalse(engine.evaluate_release_gates(cand_ci)["pre_approval_ok"])

    def test_full_approve_activate_and_rollback_in_local_preview(self):
        with override_settings(
            RASTISI_OPS_MODE="local_preview",
            RASTISI_OPS_PREVIEW_DIR=str(self.preview_root),
            ROOT_URLCONF="shop_core.urls_platform_admin",
        ):
            self._seed_valid_preview_files(verify_ok=True, restore_ok=True, age_seconds=120)
            cand = self._make_candidate()
            self.client.force_login(self.owner)

            # Approve via POST with exact target short SHA
            resp_app = self.client.post(
                reverse("portal_platform_admin:ops-release-approve", args=[cand.pk]),
                {"confirm_target_sha": SHA_TARGET[:12], "approval_note": "تأیید مالک"},
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(resp_app.status_code, 302)
            cand.refresh_from_db()
            self.assertEqual(cand.status, ReleaseCandidate.STATUS_APPROVED)
            self.assertTrue(cand.backup_evidence_verified)
            self.assertTrue(cand.backup_set_id)

            # Activate via POST with exact target short SHA
            resp_act = self.client.post(
                reverse("portal_platform_admin:ops-release-activate", args=[cand.pk]),
                {"confirm_activate": SHA_TARGET[:12]},
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(resp_act.status_code, 302)
            cand.refresh_from_db()
            self.assertEqual(cand.status, ReleaseCandidate.STATUS_ACTIVATED)
            self.assertEqual(engine.read_active_release()["sha"], SHA_TARGET)

            # Controlled rollback back to SHA_ACTIVE
            resp_rb = self.client.post(
                reverse("portal_platform_admin:ops-release-rollback"),
                {"target_sha": SHA_ACTIVE, "confirm_short_sha": SHA_ACTIVE[:12], "reason": "تست بازگشت"},
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(resp_rb.status_code, 302)
            self.assertEqual(engine.read_active_release()["sha"], SHA_ACTIVE)
            self.assertTrue(PlatformAuditLogEntry.objects.filter(action_code="ops.release.rollback").exists())

    def test_production_mode_queues_jobs_without_touching_filesystem(self):
        prod_bdir = self.preview_root / "prod_b"
        prod_rdir = self.preview_root / "prod_r"
        with override_settings(
            RASTISI_OPS_MODE="production",
            RASTISI_BACKUP_STATE_DIR=str(prod_bdir),
            RASTISI_RELEASE_STATE_DIR=str(prod_rdir),
        ):
            job = engine.trigger_backup_run(self.owner)
            self.assertEqual(job.status, OpsOperationJob.STATUS_QUEUED)
            self.assertEqual(job.execution_mode, OpsOperationJob.MODE_PRODUCTION)
            self.assertFalse(prod_bdir.exists())
            self.assertFalse(prod_rdir.exists())

            health = engine.read_system_health()
            self.assertEqual(health["evidence_status"], "unavailable")
            self.assertEqual(health["active_release"]["status"], "unavailable")

    def test_seed_ops_preview_idempotent_and_passes_package_b_verifier(self):
        with override_settings(
            RASTISI_OPS_MODE="local_preview",
            RASTISI_OPS_PREVIEW_DIR=str(self.preview_root),
        ):
            call_command("seed_ops_preview", verbosity=0)
            call_command("seed_ops_preview", verbosity=0)

            health = engine.read_system_health()
            self.assertTrue(health["evidence_ok"], health["evidence_msg"])
            self.assertEqual(health["overall_status"], "verified")
            self.assertGreaterEqual(ReleaseCandidate.objects.count(), 3)
            self.assertGreaterEqual(OpsBugReport.objects.count(), 2)
            self.assertGreaterEqual(OpsAlert.objects.count(), 2)
            self.assertEqual(OpsAutomationConfig.get_solo().retention_mode, OpsAutomationConfig.RETENTION_PLAN_ONLY)
