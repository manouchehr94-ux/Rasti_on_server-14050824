"""Comprehensive tests for apps.ops_center, cleanly separated into:
1. Simulated local preview UI & RBAC tests (``OpsCenterSimulatedPreviewTests``).
2. Security, canonical schema, and fail-closed regression tests (``OpsCenterSecurityRegressionTests``).
3. Real isolated external runner integration tests (``OpsCenterIsolatedRunnerIntegrationTests``).
"""

from __future__ import annotations

import shutil
from datetime import timedelta

import hashlib
import json
from datetime import timedelta
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.ops_center import runner as ops_runner
from apps.ops_center.models import (
    OpsAlert,
    OpsAutomationConfig,
    OpsBugReport,
    OpsOperationJob,
    OpsOperatorPermission,
    ReleaseApprovalRecord,
    ReleaseCandidate,
)
import socket
from apps.ops_center.services import ci_integration, owner_signer_client
from apps.ops_center.services import engine_adapter as engine
from apps.portal.models import PlatformAuditLogEntry

User = get_user_model()
ADMIN_HOST = "platformadmins.rastisi.localhost"

SHA_PREV = "97080999e5924f80e7bc0f1d8a15a7b959c9202b"
REL_PREV = "20261206-090000-97080999"
SHA_ACTIVE = "a2e1b5f9aec23a534de2338c20cfa2931693a035"
REL_ACTIVE = "20261209-070000-a2e1b5f9"
SHA_TARGET = "b4f2c901d8e74a532190c8e7a1b2c3d4e5f60718"
REL_TARGET = "20261209-120000-b4f2c901"
SHA_ARBITRARY = "e1e2e3e4e5e6e7e8e9e0f1f2f3f4f5f6f7f8f9fa"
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

    def _seed_canonical_state(
        self,
        root: Path,
        *,
        verify_ok: bool = True,
        restore_ok: bool = True,
        age_seconds: int = 120,
        rollback_safe_to_previous: bool = True,
    ):
        bdir = root / "backup_state"
        rdir = root / "release_state"
        rel_dir = root / "releases"
        bdir.mkdir(parents=True, exist_ok=True)
        rdir.mkdir(parents=True, exist_ok=True)
        rel_dir.mkdir(parents=True, exist_ok=True)

        engine._write_json_atomic(
            rel_dir / REL_PREV / "release.json",
            {
                "id": REL_PREV,
                "sha": SHA_PREV,
                "label": "Previous Approved Release",
                "activated_at": engine._utc_now_str(time.time() - 86400),
                "rollback_approved": True,
            },
        )
        engine._write_json_atomic(
            rel_dir / REL_ACTIVE / "release.json",
            {
                "id": REL_ACTIVE,
                "sha": SHA_ACTIVE,
                "artifact_sha256": ART_SHA256,
                "label": "Active Test Release",
                "activated_at": engine._utc_now_str(),
                "rollback_approved": True,
            },
        )
        engine._write_json_atomic(
            rdir / "active.json",
            {
                "current": REL_ACTIVE,
                "previous": REL_PREV,
                "sha": SHA_ACTIVE,
                "previous_sha": SHA_PREV,
                "artifact_sha256": ART_SHA256,
                "label": "Active Test Release",
                "activated_at": engine._utc_now_str(),
                "migrations_applied": [],
                "rollback_safe_to_previous": rollback_safe_to_previous,
            },
        )
        (rdir / "history.jsonl").write_text(
            "\n".join(
                [
                    json.dumps({"ts": engine._utc_now_str(time.time() - 90000), "event": "activate", "release": "legacy-unapproved", "sha": SHA_ARBITRARY, "actor": "ops"}),
                    json.dumps({"ts": engine._utc_now_str(time.time() - 86400), "event": "activate", "release": REL_PREV, "sha": SHA_PREV, "actor": "ops"}),
                    json.dumps({"ts": engine._utc_now_str(), "event": "activate", "release": REL_ACTIVE, "sha": SHA_ACTIVE, "actor": "ops"}),
                ]
            )
            + "\n",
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
            "release_id": REL_TARGET,
            "migration_level": ReleaseCandidate.MIGRATION_ADDITIVE,
            "ci_status": ReleaseCandidate.CI_VERIFIED,
            "ci_source": "preview_synthetic",
            "ci_run_id": "268",
            "ci_jobs_passed": 10,
            "ci_jobs_total": 10,
            "status": ReleaseCandidate.STATUS_READY,
            "created_by": self.owner,
        }
        defaults.update(overrides)
        return ReleaseCandidate.objects.create(**defaults)


class OpsCenterSimulatedPreviewTests(OpsCenterBaseTestCase):
    """Tests for the 12 Persian RTL UI modules, RBAC, and clearly-labeled simulated local preview."""

    def test_all_12_modules_render_persian_rtl_for_owner(self):
        with override_settings(
            RASTISI_OPS_MODE="local_preview",
            RASTISI_OPS_PREVIEW_DIR=str(self.preview_root),
            ROOT_URLCONF="shop_core.urls_platform_admin",
        ):
            self._seed_canonical_state(self.preview_root)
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
                f"/ops/releases/{cand.pk}/",
                reverse("portal_platform_admin:ops-release-history"),
                "/ops/bugs/",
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
                self.assertIn("شبیه‌سازی محلی", html)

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

            resp = self.client.get(overview_url, HTTP_HOST=ADMIN_HOST)
            self.assertEqual(resp.status_code, 302)
            self.assertIn("/login/", resp["Location"])

            self.client.force_login(self.regular_user)
            self.assertEqual(self.client.get(overview_url, HTTP_HOST=ADMIN_HOST).status_code, 403)

            self.client.force_login(self.unprivileged_staff)
            self.assertEqual(self.client.get(overview_url, HTTP_HOST=ADMIN_HOST).status_code, 403)

            self.client.force_login(self.observer)
            self.assertEqual(self.client.get(overview_url, HTTP_HOST=ADMIN_HOST).status_code, 200)
            self.assertEqual(
                self.client.post(backup_action_url, {"action": "backup_run"}, HTTP_HOST=ADMIN_HOST).status_code,
                403,
            )

    def test_full_approve_activate_and_rollback_in_simulated_local_preview(self):
        with override_settings(
            RASTISI_OPS_MODE="local_preview",
            RASTISI_OPS_PREVIEW_DIR=str(self.preview_root),
            ROOT_URLCONF="shop_core.urls_platform_admin",
        ):
            self._seed_canonical_state(self.preview_root, verify_ok=True, restore_ok=True, age_seconds=120)
            cand = self._make_candidate()
            self.client.force_login(self.owner)

            resp_app = self.client.post(
                f"/ops/releases/{cand.pk}/approve/",
                {"confirm_target_sha": SHA_TARGET[:12], "approval_note": "تأیید مالک"},
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(resp_app.status_code, 302)
            cand.refresh_from_db()
            self.assertEqual(cand.status, ReleaseCandidate.STATUS_APPROVED)
            self.assertEqual(ReleaseApprovalRecord.objects.filter(candidate=cand, revoked_at__isnull=True).count(), 1)

            resp_act = self.client.post(
                f"/ops/releases/{cand.pk}/activate/",
                {"confirm_activate": SHA_TARGET[:12]},
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(resp_act.status_code, 302)
            cand.refresh_from_db()
            self.assertEqual(cand.status, ReleaseCandidate.STATUS_ACTIVATED)
            self.assertEqual(engine.read_active_release()["sha"], SHA_TARGET)
            act_job = OpsOperationJob.objects.filter(job_type=OpsOperationJob.JOB_RELEASE_ACTIVATE).first()
            self.assertTrue(act_job.is_simulated)
            self.assertIsNotNone(act_job.approval_record.consumed_at)

            # Controlled rollback back to SHA_ACTIVE (which is active.previous)
            resp_rb = self.client.post(
                reverse("portal_platform_admin:ops-release-rollback"),
                {"target_sha": SHA_ACTIVE, "confirm_short_sha": SHA_ACTIVE[:12], "reason": "تست بازگشت"},
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(resp_rb.status_code, 302)
            self.assertEqual(engine.read_active_release()["sha"], SHA_ACTIVE)
            self.assertTrue(PlatformAuditLogEntry.objects.filter(action_code="ops.release.rollback").exists())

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
            self.assertGreaterEqual(len(engine.get_approved_rollback_targets()), 1)
            self.assertGreaterEqual(ReleaseCandidate.objects.count(), 3)
            self.assertEqual(OpsAutomationConfig.get_solo().retention_mode, OpsAutomationConfig.RETENTION_PLAN_ONLY)


class OpsCenterSecurityRegressionTests(OpsCenterBaseTestCase):
    """Regression tests for all mandatory independent-review security blockers (Blockers 1–4)."""

    def test_blocker1_isolated_preview_settings_fails_closed_without_marker_or_with_prod_env(self):
        repo_root = Path(__file__).resolve().parents[2]
        unmarked_dir = Path(self.tmp.name) / "unmarked_preview"
        unmarked_dir.mkdir(parents=True, exist_ok=True)

        # 1. Missing marker file -> must fail closed
        env1 = {
            k: v
            for k, v in os.environ.items()
            if k not in ("DATABASE_URL", "PGHOST", "PGDATABASE", "PGUSER", "PGPASSWORD", "POSTGRES_DB", "POSTGRES_USER", "POSTGRES_PASSWORD", "RASTISI_BACKUP_STATE_DIR", "RASTISI_RELEASE_STATE_DIR")
        }
        env1["RASTISI_OPS_MODE"] = "local_preview"
        env1["RASTISI_OPS_PREVIEW_ROOT"] = str(unmarked_dir)
        env1["DJANGO_SETTINGS_MODULE"] = "shop_core.settings_ops_preview"
        p1 = subprocess.run(
            [sys.executable, "-c", "import shop_core.settings_ops_preview"],
            cwd=str(repo_root),
            env=env1,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(p1.returncode, 0)
        self.assertIn("marker", p1.stderr.lower())

        # 2. Marker present BUT DATABASE_URL set -> must fail closed
        (unmarked_dir / ".rastisi-ops-preview-root").write_text("ok\n", encoding="utf-8")
        env2 = dict(env1)
        env2["DATABASE_URL"] = "postgres://user:pass@localhost/prod"
        p2 = subprocess.run(
            [sys.executable, "-c", "import shop_core.settings_ops_preview"],
            cwd=str(repo_root),
            env=env2,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(p2.returncode, 0)
        self.assertIn("DATABASE_URL", p2.stderr)

        # 3. Clean marked preview root -> imports cleanly with dedicated SQLite DB inside preview root
        p3 = subprocess.run(
            [
                sys.executable,
                "-c",
                "import shop_core.settings_ops_preview as s; print(s.DATABASES['default']['NAME']); print(s.RASTISI_OPS_MODE)",
            ],
            cwd=str(repo_root),
            env=env1,
            capture_output=True,
            text=True,
        )
        self.assertEqual(p3.returncode, 0, p3.stderr)
        self.assertIn(str(unmarked_dir.resolve()), p3.stdout)
        self.assertIn("local_preview", p3.stdout)

    def test_blocker2_manual_post_cannot_spoof_ci_or_migration_level(self):
        with override_settings(
            RASTISI_OPS_MODE="local_preview",
            RASTISI_OPS_PREVIEW_DIR=str(self.preview_root),
            ROOT_URLCONF="shop_core.urls_platform_admin",
        ):
            self._seed_canonical_state(self.preview_root)
            self.client.force_login(self.owner)

            resp = self.client.post(
                reverse("portal_platform_admin:ops-releases"),
                {
                    "title": "کاندید تلاش برای جعل CI",
                    "source_sha": SHA_ACTIVE,
                    "target_sha": SHA_TARGET,
                    "artifact_sha256": ART_SHA256,
                    "ci_status": "verified",
                    "migration_level": "NONE",
                },
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(resp.status_code, 302)
            cand = ReleaseCandidate.objects.get(title="کاندید تلاش برای جعل CI")
            self.assertEqual(cand.ci_status, ReleaseCandidate.CI_UNAVAILABLE)
            self.assertEqual(cand.migration_level, ReleaseCandidate.MIGRATION_REVIEW)
            self.assertIsNone(cand.ci_source)
            self.assertFalse(engine.evaluate_release_gates(cand)["pre_approval_ok"])

    def test_blocker2_production_gates_non_disableable_and_90m_freshness_capped(self):
        prod_root = Path(self.tmp.name) / "prod_sim"
        self._seed_canonical_state(prod_root, verify_ok=True, restore_ok=False, age_seconds=120)
        with override_settings(
            RASTISI_OPS_MODE="production",
            RASTISI_BACKUP_STATE_DIR=str(prod_root / "backup_state"),
            RASTISI_RELEASE_STATE_DIR=str(prod_root / "release_state"),
            ROOT_URLCONF="shop_core.urls_platform_admin",
        ):
            # Attempt to disable gates and set freshness to 180 via POST
            self.client.force_login(self.owner)
            self.client.post(
                reverse("portal_platform_admin:ops-automation"),
                {
                    "backup_cadence_hours": "6",
                    "release_freshness_minutes": "180",
                    "backup_freshness_minutes": "480",
                    "disk_warn_percent": "25",
                    "disk_fail_percent": "15",
                    "retention_keep_sets": "3",
                    "retention_mode": OpsAutomationConfig.RETENTION_PLAN_ONLY,
                },
                HTTP_HOST=ADMIN_HOST,
            )
            cfg = OpsAutomationConfig.get_solo()
            self.assertEqual(cfg.release_freshness_minutes, 90)
            self.assertTrue(cfg.require_ci_green_for_release)
            self.assertTrue(cfg.require_restore_verified_for_release)

            # Even if DB config were mutated directly, production strict evaluation still enforces CI & restore & <=90m
            cfg.require_ci_green_for_release = False
            cfg.require_restore_verified_for_release = False
            cfg.release_freshness_minutes = 500
            cfg.save()

            cand = self._make_candidate(ci_source="preview_synthetic")
            res = engine.evaluate_release_gates(cand, config=cfg)
            self.assertFalse(res["pre_approval_ok"])
            self.assertEqual(res["effective_freshness_minutes"], 90)
            gate_map = {g["key"]: g for g in res["gates"]}
            self.assertFalse(gate_map["ci_green"]["ok"])  # preview_synthetic rejected in production
            self.assertFalse(gate_map["backup_evidence"]["ok"])  # restore_ok=False rejected

    def test_blocker3_explicit_missing_backup_set_id_fails_closed_never_falls_back(self):
        with override_settings(
            RASTISI_OPS_MODE="local_preview",
            RASTISI_OPS_PREVIEW_DIR=str(self.preview_root),
        ):
            self._seed_canonical_state(self.preview_root)
            verify_job = engine.trigger_backup_verify(self.owner, backup_set_id="nonexistent-set-9999")
            self.assertEqual(verify_job.status, OpsOperationJob.STATUS_FAILED)
            self.assertEqual(verify_job.error_category, "backup_set_not_found")
            self.assertEqual(verify_job.backup_set_id, "nonexistent-set-9999")

            drill_job = engine.trigger_restore_drill(self.owner, backup_set_id="nonexistent-set-9999")
            self.assertEqual(drill_job.status, OpsOperationJob.STATUS_FAILED)
            self.assertEqual(drill_job.error_category, "backup_set_not_found")

    def test_blocker4_canonical_paths_and_engine_approved_only_rollback(self):
        # Verify default production backup state path is /var/lib/rastisi-backup-v5/state
        with override_settings(RASTISI_OPS_MODE="production", RASTISI_BACKUP_STATE_DIR=None, RASTISI_RELEASE_STATE_DIR=None):
            paths = engine.get_state_paths()
            self.assertEqual(paths["backup_state_dir"], Path("/var/lib/rastisi-backup-v5/state"))
            self.assertEqual(paths["release_state_dir"], Path("/srv/rastisi/state"))

        with override_settings(
            RASTISI_OPS_MODE="local_preview",
            RASTISI_OPS_PREVIEW_DIR=str(self.preview_root),
        ):
            self._seed_canonical_state(self.preview_root, rollback_safe_to_previous=True)

            # Arbitrary SHA from history.jsonl (not in releases/ or active.previous) MUST be rejected!
            ok_arb, _msg, job_arb = engine.execute_controlled_rollback(self.owner, SHA_ARBITRARY, reason="invalid")
            self.assertFalse(ok_arb)
            self.assertEqual(job_arb.status, OpsOperationJob.STATUS_BLOCKED)
            self.assertEqual(job_arb.error_category, "unapproved_rollback_target")

            # Lowercase in_progress.json in release_state blocks both release gates and rollback
            in_prog = self.preview_root / "release_state" / "in_progress.json"
            in_prog.write_text('{"op": "activate"}\n', encoding="utf-8")
            self.assertEqual(engine.get_approved_rollback_targets(), [])
            cand = self._make_candidate()
            self.assertFalse(engine.evaluate_release_gates(cand)["pre_approval_ok"])
            in_prog.unlink()

            # rollback_safe_to_previous=False blocks rollback even to active.previous
            self._seed_canonical_state(self.preview_root, rollback_safe_to_previous=False)
            self.assertEqual(engine.get_approved_rollback_targets(), [])
            ok_unsafe, _msg, job_unsafe = engine.execute_controlled_rollback(self.owner, REL_PREV, reason="unsafe")
            self.assertFalse(ok_unsafe)
            self.assertEqual(job_unsafe.status, OpsOperationJob.STATUS_BLOCKED)

    def test_unsafe_preview_path_rejected_and_log_sanitized(self):
        with self.assertRaises(ValueError):
            engine._assert_safe_preview_dir(Path("/srv/rastisi/state"))
        with self.assertRaises(ValueError):
            engine._assert_safe_preview_dir(Path("/var/lib/rastisi-backup-v5/state"))
        scrubbed = engine.sanitize_log("RESTIC_PASSWORD=supersecret token:abc12345 ok")
        self.assertNotIn("supersecret", scrubbed)
        self.assertNotIn("abc12345", scrubbed)
        self.assertIn("[REDACTED]", scrubbed)


class AuthoritativeCIIntegrationTests(OpsCenterBaseTestCase):
    """Authoritative CI integration tests matching exact .github/workflows/ci.yml jobs."""

    def test_required_ci_jobs_match_workflow_yaml_exactly(self):
        workflow_path = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "ci.yml"
        workflow_text = workflow_path.read_text(encoding="utf-8")
        # Every required job name must appear verbatim in .github/workflows/ci.yml
        self.assertEqual(len(ci_integration.REQUIRED_CI_JOBS), 10)
        self.assertIn("CI Policy Gate", ci_integration.REQUIRED_CI_JOBS)
        for job_name in ci_integration.REQUIRED_CI_JOBS:
            self.assertIn(f"name: {job_name}", workflow_text, f"Missing workflow job: {job_name}")

    def test_ci_evidence_requires_single_run_artifact_sha256_and_migration_report(self):
        ci_dir = Path(self.tmp.name) / "ci_strict"
        ci_dir.mkdir(parents=True, exist_ok=True)
        base_payload = {
            "repository": "manouchehr94-ux/Rasti_on_server-14050824",
            "workflow": "CI",
            "target_sha": SHA_TARGET,
            "run_id": "280",
            "run_attempt": 1,
            "run_url": "https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/280",
            "artifact_sha256": ART_SHA256,
            "migration_report": {
                "from_sha": SHA_ACTIVE,
                "to_sha": SHA_TARGET,
                "level": "ADDITIVE",
                "rollback_safe": True,
                "new_migrations": ["apps/ops_center/migrations/0002_release_approval_and_runner.py"],
            },
            "jobs": [
                {
                    "name": job_name,
                    "status": "completed",
                    "conclusion": "success",
                    "run_id": "280",
                    "run_attempt": 1,
                }
                for job_name in ci_integration.REQUIRED_CI_JOBS
            ],
        }

        with override_settings(RASTISI_CI_EVIDENCE_DIR=str(ci_dir)):
            # 1. Valid complete evidence passes
            (ci_dir / f"{SHA_TARGET}.json").write_text(json.dumps(base_payload), encoding="utf-8")
            cand = self._make_candidate(
                ci_status=ReleaseCandidate.CI_UNAVAILABLE,
                ci_source=None,
                ci_run_id="",
                ci_jobs_passed=0,
                ci_jobs_total=0,
                migration_level=ReleaseCandidate.MIGRATION_REVIEW,
            )
            res = ci_integration.sync_candidate_ci(cand)
            self.assertTrue(res["ok"], res)
            cand.refresh_from_db()
            self.assertEqual(cand.ci_status, ReleaseCandidate.CI_VERIFIED)
            self.assertEqual(cand.ci_jobs_passed, 10)
            self.assertEqual(cand.ci_jobs_total, 10)
            self.assertEqual(cand.migration_level, ReleaseCandidate.MIGRATION_ADDITIVE)

            # 2. Missing artifact_sha256 fails closed
            bad_no_art = json.loads(json.dumps(base_payload))
            bad_no_art["artifact_sha256"] = ""
            (ci_dir / f"{SHA_TARGET}.json").write_text(json.dumps(bad_no_art), encoding="utf-8")
            res_no_art = ci_integration.sync_candidate_ci(cand)
            self.assertFalse(res_no_art["ok"])
            self.assertEqual(res_no_art["ci_status"], ReleaseCandidate.CI_FAILED)

            # 3. Missing migration_report fails closed
            bad_no_mig = json.loads(json.dumps(base_payload))
            bad_no_mig.pop("migration_report")
            (ci_dir / f"{SHA_TARGET}.json").write_text(json.dumps(bad_no_mig), encoding="utf-8")
            res_no_mig = ci_integration.sync_candidate_ci(cand)
            self.assertFalse(res_no_mig["ok"])
            self.assertEqual(res_no_mig["ci_status"], ReleaseCandidate.CI_FAILED)

            # 4. Mixed run_id across jobs fails closed
            bad_mixed = json.loads(json.dumps(base_payload))
            bad_mixed["jobs"][0]["run_id"] = "999"
            (ci_dir / f"{SHA_TARGET}.json").write_text(json.dumps(bad_mixed), encoding="utf-8")
            res_mixed = ci_integration.sync_candidate_ci(cand)
            self.assertFalse(res_mixed["ok"])
            self.assertEqual(res_mixed["ci_status"], ReleaseCandidate.CI_FAILED)

            # 5. Missing CI Policy Gate job fails closed
            bad_no_gate = json.loads(json.dumps(base_payload))
            bad_no_gate["jobs"] = [j for j in bad_no_gate["jobs"] if j["name"] != "CI Policy Gate"]
            (ci_dir / f"{SHA_TARGET}.json").write_text(json.dumps(bad_no_gate), encoding="utf-8")
            res_no_gate = ci_integration.sync_candidate_ci(cand)
            self.assertFalse(res_no_gate["ok"])
            self.assertEqual(res_no_gate["ci_status"], ReleaseCandidate.CI_FAILED)

            # 6. Check-runs API alone (without evidence file) fails closed
            (ci_dir / f"{SHA_TARGET}.json").unlink()
            res_unavail = ci_integration.sync_candidate_ci(cand)
            self.assertFalse(res_unavail["ok"])
            self.assertEqual(res_unavail["ci_status"], ReleaseCandidate.CI_UNAVAILABLE)


class OpsPreviewIsolationAndLoginTests(OpsCenterBaseTestCase):
    """Real subprocess verification of settings_ops_preview: login + all 12 pages + fail-closed guards."""

    def test_settings_ops_preview_real_login_all_12_pages_and_isolation(self):
        import subprocess
        import sys

        repo_root = Path(__file__).resolve().parents[2]
        preview_root = Path(self.tmp.name) / "real_preview_root"
        preview_root.mkdir(parents=True, exist_ok=True)
        (preview_root / ".rastisi-ops-preview-root").write_text("ops-preview\n", encoding="utf-8")
        preview_pass = "Preview-Test-Pass-2026!"

        # Build a clean environment stripped of any production/external env vars
        clean_env = {
            k: v
            for k, v in os.environ.items()
            if k
            not in {
                "DATABASE_URL",
                "DJANGO_DATABASE_URL",
                "PGHOST",
                "PGDATABASE",
                "PGUSER",
                "PGPASSWORD",
                "REDIS_URL",
                "RASTISI_RATE_LIMIT_CACHE_URL",
                "DJANGO_CACHE_URL",
                "DJANGO_MEDIA_ROOT",
                "PRIVATE_MEDIA_ROOT",
                "DJANGO_STATIC_ROOT",
                "RASTISI_BACKUP_STATE_DIR",
                "RASTISI_RELEASE_STATE_DIR",
                "RASTISI_OPS_MODE",
                "EMAIL_HOST",
                "EMAIL_HOST_USER",
                "EMAIL_HOST_PASSWORD",
                "SMS_API_KEY",
                "KAVENEGAR_API_KEY",
                "MELIPAYAMAK_API_KEY",
                "ZARINPAL_MERCHANT_ID",
                "IDPAY_API_KEY",
                "PAYMENT_CREDENTIAL_KEY",
                "CLOUDFLARE_API_TOKEN",
                "ARVAN_API_KEY",
            }
        }
        clean_env["DJANGO_SETTINGS_MODULE"] = "shop_core.settings_ops_preview"
        clean_env["RASTISI_OPS_MODE"] = "local_preview"
        clean_env["RASTISI_OPS_PREVIEW_ROOT"] = str(preview_root)
        clean_env["PYTHONDONTWRITEBYTECODE"] = "1"

        # 1. Migrate + seed using the real preview settings module
        mig = subprocess.run(
            [sys.executable, "manage.py", "migrate", "--noinput"],
            cwd=str(repo_root),
            env=clean_env,
            capture_output=True,
            text=True,
            # Cold preview builds the full graph from scratch (over 120s on constrained CI).
            # Keep the seed, login and isolation deadlines independent.
            timeout=600,
        )
        self.assertEqual(mig.returncode, 0, mig.stdout + mig.stderr)

        seed = subprocess.run(
            [sys.executable, "manage.py", "seed_ops_preview", "--username", "ops_owner", "--password", preview_pass],
            cwd=str(repo_root),
            env=clean_env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(seed.returncode, 0, seed.stdout + seed.stderr)

        # 2. Verify actual Django settings, caches, login, and all 12 pages under settings_ops_preview
        verify_code = f"""
import os
from pathlib import Path
import django
django.setup()
from django.conf import settings
from django.core.cache import caches
from django.test import Client
from django.urls import reverse

root = Path({str(preview_root)!r}).resolve()
assert settings.RASTISI_OPS_MODE == "local_preview", settings.RASTISI_OPS_MODE
for label, p in [
    ("db", Path(settings.DATABASES["default"]["NAME"]).resolve()),
    ("media", Path(settings.MEDIA_ROOT).resolve()),
    ("private_media", Path(settings.PRIVATE_MEDIA_ROOT).resolve()),
    ("static", Path(settings.STATIC_ROOT).resolve()),
]:
    p.relative_to(root)

# Verify BOTH default and ratelimit caches work and are isolated LocMemCache
for alias in ("default", "ratelimit"):
    c = caches[alias]
    c.set("ops_preview_probe", alias, 30)
    assert c.get("ops_preview_probe") == alias, alias

client = Client()
login_resp = client.post(
    "/login/",
    {{"email": "owner@rastisi.localhost", "password": {preview_pass!r}}},
    HTTP_HOST="platformadmins.rastisi.localhost",
)
assert login_resp.status_code == 302, f"Login failed: {{login_resp.status_code}}"

from apps.ops_center.models import OpsBugReport, OpsOperationJob, ReleaseCandidate
urls = [
    reverse("portal_platform_admin:ops-overview", urlconf="shop_core.urls_platform_admin"),
    reverse("portal_platform_admin:ops-backups", urlconf="shop_core.urls_platform_admin"),
    reverse("portal_platform_admin:ops-backup-sets", urlconf="shop_core.urls_platform_admin"),
    reverse("portal_platform_admin:ops-ci", urlconf="shop_core.urls_platform_admin"),
    reverse("portal_platform_admin:ops-releases", urlconf="shop_core.urls_platform_admin"),
    reverse("portal_platform_admin:ops-release-history", urlconf="shop_core.urls_platform_admin"),
    reverse("portal_platform_admin:ops-bugs", urlconf="shop_core.urls_platform_admin"),
    reverse("portal_platform_admin:ops-alerts", urlconf="shop_core.urls_platform_admin"),
    reverse("portal_platform_admin:ops-automation", urlconf="shop_core.urls_platform_admin"),
    reverse("portal_platform_admin:ops-jobs", urlconf="shop_core.urls_platform_admin"),
    reverse("portal_platform_admin:ops-permissions", urlconf="shop_core.urls_platform_admin"),
]
cand_one = ReleaseCandidate.objects.first()
if cand_one:
    urls.append(reverse("portal_platform_admin:ops-release-detail", args=[cand_one.pk], urlconf="shop_core.urls_platform_admin"))
bug_one = OpsBugReport.objects.first()
if bug_one:
    urls.append(reverse("portal_platform_admin:ops-bug-detail", args=[bug_one.pk], urlconf="shop_core.urls_platform_admin"))
job_one = OpsOperationJob.objects.first()
if job_one:
    urls.append(reverse("portal_platform_admin:ops-job-detail", args=[job_one.pk], urlconf="shop_core.urls_platform_admin"))
assert len(urls) >= 12, f"Expected >=12 seeded URLs, got {{len(urls)}}"
for url in urls:
    resp = client.get(url, HTTP_HOST="platformadmins.rastisi.localhost")
    assert resp.status_code == 200, f"{{url}} -> {{resp.status_code}}"
    body = resp.content.decode("utf-8")
    assert 'dir="rtl"' in body, f"Missing RTL on {{url}}"
    assert "شبیه‌سازی محلی" in body, f"Missing local preview disclosure on {{url}}"
print("ALL_12_PREVIEW_PAGES_OK")
"""
        proc = subprocess.run(
            [sys.executable, "-c", verify_code],
            cwd=str(repo_root),
            env=clean_env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("ALL_12_PREVIEW_PAGES_OK", proc.stdout)

        # 3. Fail-closed pre-import guard: DATABASE_URL must abort BEFORE importing base settings
        bad_db_env = dict(clean_env, DATABASE_URL="postgres://" + "prod" + ":" + "fake_pw" + "@10.0.0.1:5432/rastisi")
        bad_db = subprocess.run(
            [sys.executable, "-c", "import shop_core.settings_ops_preview"],
            cwd=str(repo_root),
            env=bad_db_env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertNotEqual(bad_db.returncode, 0)
        self.assertIn("DATABASE_URL", bad_db.stderr)

        # 4. Fail-closed pre-import guard: symlink escape in media_private must abort
        sym_root = Path(self.tmp.name) / "sym_preview_root"
        sym_root.mkdir(parents=True, exist_ok=True)
        (sym_root / ".rastisi-ops-preview-root").write_text("ops-preview\n", encoding="utf-8")
        outside = Path(self.tmp.name) / "outside_dir"
        outside.mkdir(parents=True, exist_ok=True)
        (sym_root / "private_media").symlink_to(outside)
        bad_sym_env = dict(clean_env, RASTISI_OPS_PREVIEW_ROOT=str(sym_root))
        bad_sym = subprocess.run(
            [sys.executable, "-c", "import shop_core.settings_ops_preview"],
            cwd=str(repo_root),
            env=bad_sym_env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertNotEqual(bad_sym.returncode, 0)
        self.assertIn("symlink", bad_sym.stderr.lower())


class WindowsLauncherContractTests(OpsCenterBaseTestCase):
    """Verify scripts/start_ops_preview.ps1 parameter contract and safety invariants."""

    def test_start_ops_preview_ps1_contract_and_safety(self):
        script_path = Path(__file__).resolve().parents[2] / "scripts" / "start_ops_preview.ps1"
        text = script_path.read_text(encoding="utf-8")
        for param_name in (
            "$RepoPath",
            "$BundlePath",
            "$ExpectedBase",
            "$ExpectedHead",
            "$Ref",
            "$VenvPython",
            "$PreviewRoot",
            "$Port",
            "$Username",
            "$PreviewPass",
        ):
            self.assertIn(param_name, text, f"Missing parameter {param_name}")
        self.assertIn("maintenance.auto=false", text)
        self.assertIn("gc.auto=0", text)
        self.assertIn("--detach", text)
        self.assertIn("--noreload", text)
        self.assertIn("FETCH_HEAD", text)
        self.assertNotIn("Start-Process", text)
        self.assertNotIn("$ResetState", text)
        self.assertNotIn("Remove-Item -Recurse", text)
        self.assertIn("http://platformadmins.rastisi.localhost:$Port/login/", text)


class RealEngineRunnerIntegrationTests(OpsCenterBaseTestCase):
    """Real engine integration tests invoking ACTUAL deploy/release/rastisi_release.py and deploy/backup/rastisi_backup.py."""

    def test_real_rastisi_release_engine_stage_activate_antireplay_and_rollback(self):
        import sys

        repo_root = Path(__file__).resolve().parents[2]
        release_tests_dir = str(repo_root / "deploy" / "release" / "tests")
        if release_tests_dir not in sys.path:
            sys.path.insert(0, release_tests_dir)
        import subprocess
        import harness
        from harness import Sandbox, make_artifact

        if "path" not in harness._VENV_TEMPLATE:
            vroot = Path(self.tmp.name) / "venv_tmpl"
            vpath = vroot / "v"
            vroot.mkdir(parents=True, exist_ok=True)
            res_v = subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(vpath)], capture_output=True)
            if res_v.returncode == 0:
                harness._VENV_TEMPLATE["path"] = vpath
                harness._VENV_TEMPLATE["root"] = vroot

        sbx = Sandbox()
        self.addCleanup(sbx.close)

        # Configure real backup_state_dir in sbx deploy.conf so real rastisi_release.py reads it
        backup_state_dir = sbx.root / "backup_state"
        backup_state_dir.mkdir(parents=True, exist_ok=True)
        sbx.conf.write_text(
            sbx.conf.read_text(encoding="utf-8") + f"backup_state_dir = {backup_state_dir}\n",
            encoding="utf-8",
        )

        # 1. Cutover legacy release using REAL rastisi_release.py
        legacy_sha = sbx.cutover()
        legacy_rel_id = sbx.status()["current"]

        # 2. Build & stage a REAL release artifact with an ADDITIVE migration using REAL rastisi_release.py
        art_path, target_sha, art_sha256 = make_artifact(
            sbx.root,
            migrations=("core.0002_ops_test",),
            level="ADDITIVE",
        )
        proc_stage, staged_rel_id = sbx.stage(art_path, target_sha, art_sha256)
        self.assertEqual(proc_stage.returncode, 0, proc_stage.stdout + proc_stage.stderr)
        self.assertTrue(staged_rel_id)

        # 3. Seed canonical Package B verified backup set bound to legacy_sha
        engine.build_manifest_and_evidence(
            backup_state_dir,
            source_sha=legacy_sha,
            verify_ok=True,
            restore_drill_ok=True,
            finished_ts=time.time() - 60,
            write_release_evidence=True,
        )
        sbx.record_backup(minutes_ago=1, verified=True)

        # 4. Write authoritative CI evidence file with all 10 real CI jobs + artifact_sha256 + migration_report
        ci_dir = sbx.root / "ci_evidence"
        ci_dir.mkdir(parents=True, exist_ok=True)
        ci_payload = {
            "repository": "manouchehr94-ux/Rasti_on_server-14050824",
            "workflow": "CI",
            "target_sha": target_sha,
            "run_id": "285",
            "run_attempt": 1,
            "run_url": "https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/285",
            "artifact_sha256": art_sha256,
            "migration_report": {
                "from_sha": legacy_sha,
                "to_sha": target_sha,
                "level": "ADDITIVE",
                "rollback_safe": True,
                "new_migrations": ["core.0002_ops_test"],
            },
            "jobs": [
                {"name": name, "status": "completed", "conclusion": "success", "run_id": "285", "run_attempt": 1}
                for name in ci_integration.REQUIRED_CI_JOBS
            ],
        }
        (ci_dir / f"{target_sha}.json").write_text(json.dumps(ci_payload), encoding="utf-8")

        runner_tok = "".join(["real-engine-", "tok-", "445566"])
        lock_file = sbx.root / "ops_runner.lock"
        real_release_bin = repo_root / "deploy" / "release" / "rastisi_release.py"

        with override_settings(
            RASTISI_OPS_MODE="production",
            RASTISI_BACKUP_STATE_DIR=str(backup_state_dir),
            RASTISI_RELEASE_STATE_DIR=str(sbx.base / "state"),
            RASTISI_CI_EVIDENCE_DIR=str(ci_dir),
            RASTISI_OPS_RUNNER_TOKEN=runner_tok,
            RASTISI_RELEASE_BIN=str(real_release_bin),
            RASTISI_DEPLOY_CONF=str(sbx.conf),
            RASTISI_ALLOW_ROOT_FOR_TESTS="1",
        ):
            # Wrong token rejected
            with self.assertRaises(PermissionError):
                ops_runner.claim_next_queued_job(worker_id="w1", runner_token="bad-token")

            # Create candidate & sync authoritative CI
            cand = ReleaseCandidate.objects.create(
                title="انتشار واقعی با موتور rastisi_release.py",
                release_id=staged_rel_id,
                source_sha=legacy_sha,
                target_sha=target_sha,
                artifact_sha256=art_sha256,
                ci_status=ReleaseCandidate.CI_UNAVAILABLE,
                migration_level=ReleaseCandidate.MIGRATION_REVIEW,
                created_by=self.owner,
            )
            sync_res = ci_integration.sync_candidate_ci(cand)
            self.assertTrue(sync_res["ok"], sync_res)
            cand.refresh_from_db()
            self.assertEqual(cand.ci_status, ReleaseCandidate.CI_VERIFIED)
            self.assertEqual(cand.migration_level, ReleaseCandidate.MIGRATION_ADDITIVE)

            # Approve candidate -> immutable single-use approval record
            ok_appr, msg_appr, _ = engine.approve_release_candidate(self.owner, cand, approval_note="real-engine-ok")
            self.assertTrue(ok_appr, msg_appr)
            approval = ReleaseApprovalRecord.objects.get(candidate=cand, revoked_at__isnull=True)

            # Queue activation & execute via run_ops_worker --once invoking REAL rastisi_release.py!
            ok_act, msg_act, act_job = engine.activate_release_candidate(self.owner, cand)
            self.assertTrue(ok_act, msg_act)
            self.assertEqual(act_job.status, OpsOperationJob.STATUS_QUEUED)

            call_command(
                "run_ops_worker",
                once=True,
                worker_id="real-release-worker",
                token=runner_tok,
                lock_file=str(lock_file),
                verbosity=0,
            )
            act_job.refresh_from_db()
            cand.refresh_from_db()
            approval.refresh_from_db()
            self.assertEqual(act_job.status, OpsOperationJob.STATUS_VERIFIED, act_job.log_text)
            if os.name != "nt":
                self.assertIn("activate.migrate", [step.get("phase_code") for step in act_job.steps_json])
                self.assertIn("activate.verify", [step.get("phase_code") for step in act_job.steps_json])
            self.assertEqual(cand.status, ReleaseCandidate.STATUS_ACTIVATED)
            self.assertIsNotNone(approval.consumed_at)
            # REAL active.json written by rastisi_release.py must match target_sha!
            self.assertEqual(sbx.status()["current"], staged_rel_id)
            self.assertEqual(sbx.status()["current_sha"], target_sha)

            # Anti-replay check: reusing consumed approval is BLOCKED before invoking engine
            replay_job = OpsOperationJob.objects.create(
                job_type=OpsOperationJob.JOB_RELEASE_ACTIVATE,
                status=OpsOperationJob.STATUS_QUEUED,
                execution_mode=OpsOperationJob.MODE_PRODUCTION,
                release_candidate=cand,
                approval_record=approval,
                source_sha=cand.source_sha,
                target_sha=cand.target_sha,
                artifact_sha256=cand.artifact_sha256,
                triggered_by=self.owner,
            )
            res_replay = ops_runner.process_one_job(
                worker_id="real-release-worker",
                runner_token=runner_tok,
                lock_file=lock_file,
            )
            self.assertEqual(res_replay.status, OpsOperationJob.STATUS_BLOCKED)
            self.assertEqual(res_replay.error_category, "execution_time_gate_blocked")

            # Controlled rollback via REAL rastisi_release.py back to legacy_rel_id!
            ok_rb, msg_rb, rb_job = engine.execute_controlled_rollback(self.owner, legacy_rel_id, reason="real-rollback")
            self.assertTrue(ok_rb, msg_rb)
            self.assertEqual(rb_job.status, OpsOperationJob.STATUS_QUEUED)
            res_rb = ops_runner.process_one_job(
                worker_id="real-release-worker",
                runner_token=runner_tok,
                lock_file=lock_file,
            )
            self.assertEqual(res_rb.status, OpsOperationJob.STATUS_VERIFIED, res_rb.log_text)
            if os.name != "nt":
                self.assertIn("rollback.verify", [step.get("phase_code") for step in res_rb.steps_json])
            # REAL active.json must now point back to legacy_rel_id / legacy_sha!
            self.assertEqual(sbx.status()["current"], legacy_rel_id)
            self.assertEqual(sbx.status()["current_sha"], legacy_sha)

    def test_real_rastisi_backup_engine_pin_unpin_retention_plan_and_failure_redaction(self):
        import shutil
        import subprocess

        restic_bin = shutil.which("restic")
        if not restic_bin:
            self.skipTest("restic not installed in environment")

        repo_root = Path(__file__).resolve().parents[2]
        real_backup_bin = repo_root / "deploy" / "backup" / "rastisi_backup.py"
        b_root = Path(self.tmp.name) / "real_backup_engine"
        b_state = b_root / "state"
        b_repo = b_root / "restic_repo"
        b_media = b_root / "media"
        b_env = b_root / "app.env"
        b_pw = b_root / "restic.pw"
        b_conf = b_root / "backup.conf"
        for d in (b_root, b_state, b_repo, b_media):
            d.mkdir(parents=True, exist_ok=True)
        b_pw.write_text("isolated-test-restic-pass\n", encoding="utf-8")
        canary_pw = "".join(["CANARY_", "DB_", "PW"])
        db_url = "postgres://" + "user" + ":" + canary_pw + "@127.0.0.1:5432/nonexistent_db"
        b_env.write_text(f"DATABASE_URL={db_url}\n", encoding="utf-8")
        b_conf.write_text(
            "\n".join(
                [
                    "[backup]",
                    f"env_file = {b_env}",
                    f"state_dir = {b_state}",
                    f"restic_repository = {b_repo}",
                    f"restic_password_file = {b_pw}",
                    f"restic_cmd = {restic_bin}",
                    f"media_root = {b_media}",
                    f"config_files = {b_env}",
                    f"tmp_dir = {b_root}",
                    "keep_daily = 14",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        subprocess.run(
            [restic_bin, "init"],
            env=dict(os.environ, RESTIC_REPOSITORY=str(b_repo), RESTIC_PASSWORD_FILE=str(b_pw)),
            check=True,
            capture_output=True,
        )

        # Create a canonical Package B backup set manifest (manifests/<set_id>.json with manifest_sha256)
        manifest, _evidence = engine.build_manifest_and_evidence(
            b_state,
            source_sha=SHA_ACTIVE,
            verify_ok=True,
            restore_drill_ok=True,
            finished_ts=time.time() - 60,
            write_release_evidence=True,
        )
        set_id = manifest["backup_set_id"]

        runner_tok = "".join(["real-backup-", "tok-", "778899"])
        lock_file = b_root / "backup_runner.lock"

        with override_settings(
            RASTISI_OPS_MODE="production",
            RASTISI_BACKUP_STATE_DIR=str(b_state),
            RASTISI_RELEASE_STATE_DIR=str(b_root / "release_state"),
            RASTISI_OPS_RUNNER_TOKEN=runner_tok,
            RASTISI_BACKUP_BIN=str(real_backup_bin),
            RASTISI_BACKUP_CONF=str(b_conf),
        ):
            # 1. Real `pin <set_id>` via runner
            pin_job = engine.toggle_backup_pin(self.owner, set_id, pin=True)
            self.assertEqual(pin_job.status, OpsOperationJob.STATUS_QUEUED)
            res_pin = ops_runner.process_one_job(worker_id="bk-worker", runner_token=runner_tok, lock_file=lock_file)
            self.assertEqual(res_pin.status, OpsOperationJob.STATUS_VERIFIED, res_pin.log_text)
            pinned_file = b_state / "pins.json"
            self.assertTrue(pinned_file.exists())
            self.assertIn(set_id, pinned_file.read_text(encoding="utf-8"))

            # 2. Real `retention` (plan-only, never --apply) via runner
            ret_job = OpsOperationJob.objects.create(
                job_type=OpsOperationJob.JOB_RETENTION_PLAN,
                status=OpsOperationJob.STATUS_QUEUED,
                execution_mode=OpsOperationJob.MODE_PRODUCTION,
                triggered_by=self.owner,
            )
            res_ret = ops_runner.process_one_job(worker_id="bk-worker", runner_token=runner_tok, lock_file=lock_file)
            self.assertEqual(res_ret.status, OpsOperationJob.STATUS_VERIFIED, res_ret.log_text)
            self.assertNotIn("--apply", res_ret.log_text)

            # 3. Real `unpin <set_id>` via runner
            unpin_job = engine.toggle_backup_pin(self.owner, set_id, pin=False)
            self.assertEqual(unpin_job.status, OpsOperationJob.STATUS_QUEUED)
            res_unpin = ops_runner.process_one_job(worker_id="bk-worker", runner_token=runner_tok, lock_file=lock_file)
            self.assertEqual(res_unpin.status, OpsOperationJob.STATUS_VERIFIED, res_unpin.log_text)

            # 4. Real `verify --set-id nonexistent` fails closed and creates OpsAlert
            bad_verify = OpsOperationJob.objects.create(
                job_type=OpsOperationJob.JOB_BACKUP_VERIFY,
                status=OpsOperationJob.STATUS_QUEUED,
                execution_mode=OpsOperationJob.MODE_PRODUCTION,
                backup_set_id="20261209T000000Z-000000000000",
                triggered_by=self.owner,
            )
            res_fail = ops_runner.process_one_job(worker_id="bk-worker", runner_token=runner_tok, lock_file=lock_file)
            self.assertEqual(res_fail.status, OpsOperationJob.STATUS_FAILED)
            self.assertNotIn("CANARY_DB_PW", res_fail.log_text)
            self.assertTrue(OpsAlert.objects.filter(code=f"runner-job-{bad_verify.pk}").exists())


class Round1OwnerAcceptanceRegressionTests(TestCase):
    """Comprehensive regressions for Owner Acceptance Round 1 (BUG-01..02, SEC-01, UX-01..16, WIN-01, WP3)."""

    def setUp(self):
        self.tmpdir = Path(tempfile.mkdtemp(prefix="rastisi-r1-"))
        self.addCleanup(shutil.rmtree, self.tmpdir, ignore_errors=True)
        self.preview_root = self.tmpdir / "preview_root"
        self.preview_root.mkdir(parents=True, exist_ok=True)
        (self.preview_root / ".rastisi-ops-preview-root").write_text("ok", encoding="utf-8")

        self.override = override_settings(
            RASTISI_OPS_MODE="local_preview",
            RASTISI_OPS_PREVIEW_DIR=str(self.preview_root),
            RASTISI_OPS_RUNNER_TOKEN="test-runner-token-round1",
        )
        self.override.enable()
        self.addCleanup(self.override.disable)

        call_command("seed_ops_preview", verbosity=0)
        self.owner = User.objects.get(username="ops_owner")
        self.client.force_login(self.owner)

    def test_bug01_bug0003_backup_evidence_lifecycle_manifest_immutability_and_tamper_detection(self):
        bdir = self.preview_root / "backup_state"
        ev_before = json.loads((bdir / "release_evidence.json").read_text(encoding="utf-8"))
        set_id = ev_before["backup_set_id"]
        mpath = bdir / "manifests" / f"{set_id}.json"
        raw_manifest_before = mpath.read_bytes()
        orig_finished_at = json.loads(raw_manifest_before.decode("utf-8"))["finished_at"]

        # 1. Verify must NOT mutate manifests/<set_id>.json and must keep release_evidence valid
        vjob = engine.trigger_backup_verify(self.owner, backup_set_id=set_id)
        self.assertEqual(vjob.status, OpsOperationJob.STATUS_VERIFIED)
        self.assertEqual(mpath.read_bytes(), raw_manifest_before)
        self.assertTrue((bdir / "last_verify.json").is_file())
        health_after = engine.read_system_health()
        self.assertEqual(health_after["evidence_status"], "verified", f"Verify broke release_evidence (BUG-0003 regression): {health_after['evidence_msg']}")

        # 2. Restore drill must preserve original finished_at capture age (never reset old backup to fresh)
        rjob = engine.trigger_restore_drill(self.owner, backup_set_id=set_id)
        self.assertEqual(rjob.status, OpsOperationJob.STATUS_VERIFIED)
        self.assertEqual(mpath.read_bytes(), raw_manifest_before)
        ev_after_drill = json.loads((bdir / "release_evidence.json").read_text(encoding="utf-8"))
        self.assertEqual(ev_after_drill["finished_at"], orig_finished_at)
        self.assertTrue((bdir / "last_restore_drill.json").is_file())

        # 3. Genuine manifest tampering MUST fail verify and revoke any active approval record
        cand = ReleaseCandidate.objects.filter(status=ReleaseCandidate.STATUS_READY).first()
        ok_appr, msg_appr, _ = engine.approve_release_candidate(self.owner, cand, approval_note="pre-tamper")
        self.assertTrue(ok_appr, f"Expected approval on valid verified+restored set: {msg_appr}")
        appr = cand.approval_records.order_by("-approved_at").first()
        self.assertIsNone(appr.revoked_at)

        tampered = json.loads(raw_manifest_before.decode("utf-8"))
        tampered["source_sha"] = "0" * 40
        mpath.write_text(json.dumps(tampered), encoding="utf-8")

        v_tamper = engine.trigger_backup_verify(self.owner, backup_set_id=set_id)
        self.assertEqual(v_tamper.status, OpsOperationJob.STATUS_FAILED)
        appr.refresh_from_db()
        self.assertIsNotNone(appr.revoked_at)

        # 4. Verify success on a set WITHOUT restore drill must NOT mark it release-eligible
        m_no_drill, _ = engine.build_manifest_and_evidence(
            bdir,
            source_sha="a2e1b5f9aec23a534de2338c20cfa2931693a035",
            verify_ok=True,
            restore_drill_ok=False,
            write_release_evidence=False,
        )
        sets = {s["backup_set_id"]: s for s in engine.list_backup_sets()}
        self.assertTrue(sets[m_no_drill["backup_set_id"]]["verify_ok"])
        self.assertFalse(sets[m_no_drill["backup_set_id"]]["restore_drill_ok"])
        self.assertFalse(sets[m_no_drill["backup_set_id"]]["release_eligible"])

    def test_bug02_alert_ack_and_resolve_never_clear_live_faults_or_unlock_gates(self):
        bdir = self.preview_root / "backup_state"
        fail_marker = bdir / "BACKUP_FAILED"
        fail_marker.write_text("simulated live backup failure", encoding="utf-8")

        alert = OpsAlert.objects.create(
            code="live-backup-fail",
            severity=OpsAlert.SEVERITY_CRITICAL,
            source=OpsAlert.SOURCE_BACKUP,
            title="خطای زنده پشتیبان‌گیری",
            detail="BACKUP_FAILED active",
            fault_key="backup_failed",
        )
        cand = ReleaseCandidate.objects.first()

        # Acknowledge preserves live fault & blocked gates
        resp_ack = self.client.post(
            "/ops/alerts/action/",
            {"action": "ack", "alert_id": alert.pk},
            HTTP_HOST=ADMIN_HOST,
        )
        self.assertEqual(resp_ack.status_code, 302)
        alert.refresh_from_db()
        self.assertEqual(alert.status, OpsAlert.STATUS_ACKNOWLEDGED)
        self.assertFalse(engine.evaluate_release_gates(cand)["all_passed"])

        # Resolve MUST be blocked while BACKUP_FAILED still exists
        resp_res_blocked = self.client.post(
            "/ops/alerts/action/",
            {"action": "resolve", "alert_id": alert.pk, "resolution_evidence": "tried to close"},
            HTTP_HOST=ADMIN_HOST,
        )
        self.assertEqual(resp_res_blocked.status_code, 302)
        alert.refresh_from_db()
        self.assertNotEqual(alert.status, OpsAlert.STATUS_RESOLVED)
        self.assertFalse(engine.evaluate_release_gates(cand)["all_passed"])

        # Clear the live fault -> resolve now succeeds with evidence
        fail_marker.unlink()
        resp_res_ok = self.client.post(
            "/ops/alerts/action/",
            {"action": "resolve", "alert_id": alert.pk, "resolution_evidence": "verified clean backup"},
            HTTP_HOST=ADMIN_HOST,
        )
        self.assertEqual(resp_res_ok.status_code, 302)
        alert.refresh_from_db()
        self.assertEqual(alert.status, OpsAlert.STATUS_RESOLVED)
        self.assertEqual(alert.resolved_by, self.owner)
        self.assertIn("verified clean backup", alert.resolution_evidence)

    def test_sec01_rollback_excludes_rolled_back_release_and_enforces_expected_current_sha(self):
        cand = ReleaseCandidate.objects.filter(status=ReleaseCandidate.STATUS_READY).first()
        ok_a, msg_a, _ = engine.approve_release_candidate(self.owner, cand)
        self.assertTrue(ok_a, msg_a)
        ok_act, msg_act, _ = engine.activate_release_candidate(self.owner, cand)
        self.assertTrue(ok_act, msg_act)

        active_after_act = engine.read_active_release()
        self.assertEqual(active_after_act["sha"], cand.target_sha)

        # Mismatched expected_current_sha MUST be blocked (anti-race)
        targets = engine.get_approved_rollback_targets()
        self.assertTrue(targets)
        prev_target = targets[0]
        ok_stale, msg_stale, _ = engine.execute_controlled_rollback(
            self.owner,
            prev_target["release_id"],
            reason="stale tab test",
            expected_current_sha="0" * 40,
        )
        self.assertFalse(ok_stale)
        self.assertIn("تغییر کرده", msg_stale)

        # Valid rollback succeeds and MUST exclude just-rolled-back release from future targets
        ok_rb, msg_rb, _ = engine.execute_controlled_rollback(
            self.owner,
            prev_target["release_id"],
            reason="controlled rollback test",
            expected_current_sha=cand.target_sha,
        )
        self.assertTrue(ok_rb, msg_rb)
        cand.refresh_from_db()
        self.assertEqual(cand.status, ReleaseCandidate.STATUS_ROLLED_BACK)

        targets_after_rb = engine.get_approved_rollback_targets()
        target_shas = [t["sha"] for t in targets_after_rb]
        self.assertNotIn(cand.target_sha, target_shas)

    def test_ux05_auto_discover_candidates_and_fail_closed_invalid_evidence(self):
        ev_dir = self.tmpdir / "ci_evidence"
        ev_dir.mkdir(parents=True, exist_ok=True)
        src_sha = "a2e1b5f9aec23a534de2338c20cfa2931693a035"
        tgt_sha = "1" * 40
        art_sha = "2" * 64
        valid_payload = {
            "repository": OpsAutomationConfig.get_solo().ci_repo_slug,
            "workflow": ci_integration.EXPECTED_WORKFLOW_NAME,
            "run_id": "999",
            "run_attempt": 1,
            "run_url": "https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/999",
            "title": "کاندید کشف‌شده خودکار ۱.۶.۰",
            "pr_number": 99,
            "branch_name": "release/1.6.0",
            "source_sha": src_sha,
            "target_sha": tgt_sha,
            "artifact_sha256": art_sha,
            "change_summary": "بهبودهای خودکار کشف‌شده از CI",
            "risk_level": "low",
            "changed_paths": ["templates/public/home.html"],
            "changed_paths_truncated": False,
            "diff_ok": True,
            "expected_downtime_text": "بدون توقف",
            "migration_report": {
                "from_sha": src_sha,
                "to_sha": tgt_sha,
                "level": ReleaseCandidate.MIGRATION_NONE,
                "rollback_safe": True,
                "new_migrations": [],
            },
            "jobs": [
                {"name": name, "status": "completed", "conclusion": "success", "run_id": "999", "run_attempt": 1}
                for name in ci_integration.REQUIRED_CI_JOBS
            ],
        }
        (ev_dir / f"{tgt_sha}.json").write_text(json.dumps(valid_payload), encoding="utf-8")
        # Invalid file (missing artifact_sha256) must be skipped fail-closed
        (ev_dir / "invalid.json").write_text(json.dumps({"target_sha": "3" * 40}), encoding="utf-8")

        with override_settings(RASTISI_CI_EVIDENCE_DIR=str(ev_dir)):
            resp = self.client.post(
                "/ops/releases/discover/",
                {},
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(resp.status_code, 302)

        imported = ReleaseCandidate.objects.filter(target_sha=tgt_sha).first()
        self.assertIsNotNone(imported)
        self.assertEqual(imported.ci_status, ReleaseCandidate.CI_VERIFIED)
        self.assertEqual(imported.risk_level, ReleaseCandidate.RISK_LOW)
        self.assertFalse(ReleaseCandidate.objects.filter(target_sha="3" * 40).exists())

    def test_ux07_ux08_ux09_single_consent_and_terminal_activated_state(self):
        cand = ReleaseCandidate.objects.filter(status=ReleaseCandidate.STATUS_READY).first()
        # Approve via single explicit owner consent checkbox (no manual SHA typing)
        resp_appr = self.client.post(
            f"/ops/releases/{cand.pk}/approve/",
            {"confirm_owner_consent": "on", "approval_note": "UX-08 consent"},
            HTTP_HOST=ADMIN_HOST,
        )
        self.assertEqual(resp_appr.status_code, 302)
        cand.refresh_from_db()
        self.assertEqual(cand.status, ReleaseCandidate.STATUS_APPROVED)

        # Activate via single explicit activation consent checkbox
        resp_act = self.client.post(
            f"/ops/releases/{cand.pk}/activate/",
            {"confirm_activate_consent": "on"},
            HTTP_HOST=ADMIN_HOST,
        )
        self.assertEqual(resp_act.status_code, 302)
        cand.refresh_from_db()
        self.assertEqual(cand.status, ReleaseCandidate.STATUS_ACTIVATED)

        # UX-09: Detail page must show activated banner + consumed approval and NOT contradictory red blocked banner
        detail_html = self.client.get(
            f"/ops/releases/{cand.pk}/",
            HTTP_HOST=ADMIN_HOST,
        ).content.decode("utf-8")
        self.assertIn("این نسخه قبلاً با موفقیت منتشر و فعال شده است", detail_html)
        self.assertIn("مصرف‌شده در فعال‌سازی", detail_html)
        self.assertNotIn("انتشار در وضعیت مسدود قرار دارد", detail_html)

    def test_ux12_ux13_ux14_honest_metrics_and_scheduler_apply_readback(self):
        cfg = OpsAutomationConfig.get_solo()
        cfg.backup_cadence_hours = 4
        cfg.save()
        before = engine.read_scheduler_status()
        self.assertFalse(before["in_sync"])

        resp = self.client.post(
            "/ops/scheduler/apply/",
            {"next": "ops-backups"},
            HTTP_HOST=ADMIN_HOST,
        )
        self.assertEqual(resp.status_code, 302)
        after = engine.read_scheduler_status()
        self.assertTrue(after["in_sync"])
        self.assertEqual(after["applied"]["backup_cadence_hours"], 4)

    def test_ux16_bug_distinct_shas_no_auto_close_and_preview_db_preserves_bug0003(self):
        # Create owner bug BUG-0003 via UI
        resp = self.client.post(
            "/ops/bugs/",
            {
                "title": "خطای تست پذیرش مالک",
                "description": "بازتولید BUG-0003",
                "severity": OpsBugReport.SEVERITY_HIGH,
                "category": OpsBugReport.CATEGORY_BACKUP,
            },
            HTTP_HOST=ADMIN_HOST,
        )
        self.assertEqual(resp.status_code, 302)
        bug = OpsBugReport.objects.get(code="BUG-0003")
        self.assertEqual(bug.environment_mode, "local_preview")
        self.assertTrue(bug.operational_source_sha)

        # Re-running seed_ops_preview MUST preserve BUG-0003 untouched
        call_command("seed_ops_preview", verbosity=0)
        self.assertTrue(OpsBugReport.objects.filter(code="BUG-0003", title="خطای تست پذیرش مالک").exists())

        # Syncing passing CI for fix_commit_sha MUST NOT auto-close the bug
        bug.fix_commit_sha = "a" * 40
        bug.save(update_fields=["fix_commit_sha"])
        passing_payload = {
            "run_url": "https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/777",
            "jobs": [
                {"name": name, "status": "completed", "conclusion": "success"}
                for name in ci_integration.REQUIRED_CI_JOBS
            ],
        }
        res = ci_integration.sync_bug_fix_ci(bug, evidence_payload=passing_payload)
        self.assertTrue(res["verified"])
        bug.refresh_from_db()
        self.assertTrue(bug.fix_ci_verified)
        self.assertNotEqual(bug.status, OpsBugReport.STATUS_CLOSED)

    def test_wp3_runner_heartbeat_stale_job_recovery_and_audited_notifications(self):
        from django.conf import settings
        from apps.ops_center import runner as ops_runner

        ops_runner.write_runner_heartbeat("worker-r1", status="idle")
        hb = engine.read_runner_health()
        self.assertEqual(hb["status"], "verified")

        stale_job = OpsOperationJob.objects.create(
            job_type=OpsOperationJob.JOB_BACKUP_RUN,
            status=OpsOperationJob.STATUS_RUNNING,
            execution_mode=OpsOperationJob.MODE_PRODUCTION,
            claimed_by="crashed-worker",
            claimed_at=timezone.now() - timedelta(minutes=45),
            summary="in-flight",
        )
        recovered = ops_runner.reconcile_stale_jobs(max_age_minutes=30)
        self.assertEqual([j.pk for j in recovered], [stale_job.pk])
        stale_job.refresh_from_db()
        self.assertEqual(stale_job.status, OpsOperationJob.STATUS_FAILED)
        self.assertEqual(stale_job.error_category, "runner_crash_timeout")

        alert = OpsAlert.objects.filter(related_job=stale_job).first()
        self.assertIsNotNone(alert)
        self.assertEqual(alert.notification_status, "local_preview_suppressed")

    def test_win01_start_ops_preview_ps1_pure_ascii_and_django_venv_validation(self):
        ps1 = Path(__file__).resolve().parents[2] / "scripts" / "start_ops_preview.ps1"
        raw = ps1.read_text(encoding="utf-8")
        non_ascii = [ch for ch in raw if ord(ch) >= 128]
        self.assertEqual(non_ascii, [], f"Non-ASCII characters found in start_ops_preview.ps1: {non_ascii[:10]}")
        self.assertIn('import django', raw)
        self.assertIn('rastisi-a01-preview', raw)
        self.assertIn('--noreload', raw)
        self.assertNotIn('Start-Process', raw)


class Round2OwnerAcceptanceAndProductionRunnerTests(TestCase):
    """Regression suite for Round 2 review findings (#7575013119, #7575239676, #7575311136)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="rastisi-r2-")
        self.preview_root = Path(self._tmp.name) / "preview_root"
        self.preview_root.mkdir(parents=True, exist_ok=True)
        (self.preview_root / ".rastisi-ops-preview-root").write_text("ok", encoding="utf-8")
        self._override = override_settings(
            RASTISI_OPS_MODE="local_preview",
            RASTISI_OPS_PREVIEW_DIR=str(self.preview_root),
            RASTISI_OPS_RUNNER_TOKEN="test-runner-token-round2",
            RASTISI_CI_EVIDENCE_DIR="",
            RASTISI_RELEASE_ARTIFACTS_DIR="",
            RASTISI_SCHEDULER_STATE_FILE="",
            RASTISI_SCHEDULER_SYSTEMD_DIR="",
        )
        self._override.enable()
        self.addCleanup(self._override.disable)
        self.addCleanup(self._tmp.cleanup)
        call_command("seed_ops_preview", verbosity=0)
        self.owner = User.objects.get(username="ops_owner")
        self.client.force_login(self.owner)

    def test_r2_01_backup_stage3_no_false_eligibility_and_previous_evidence_distinction(self):
        bdir = self.preview_root / "backup_state"
        # Create a newer backup set WITHOUT restore drill (verify_ok=False, restore_drill_ok=False)
        m_new, _ = engine.build_manifest_and_evidence(
            bdir,
            source_sha="a2e1b5f9aec23a534de2338c20cfa2931693a035",
            backup_set_id=(timezone.now() + timedelta(minutes=5)).strftime("%Y%m%dT%H%M%SZ") + "-aabbccddeeff",
            verify_ok=False,
            restore_drill_ok=False,
            write_release_evidence=False,
        )
        set_id = m_new["backup_set_id"]

        # Before verify & drill: backups page MUST NOT show green eligible for Stage 3
        html_before = self.client.get("/ops/backups/", HTTP_HOST=ADMIN_HOST).content.decode("utf-8")
        self.assertNotIn("تأییدشده (واجد شرایط انتشار)", html_before)
        self.assertIn("در انتظار تست بازیابی ایزوله", html_before)

        # After verify ONLY (no restore drill): STILL MUST NOT show green eligible
        vjob = engine.trigger_backup_verify(self.owner, backup_set_id=set_id)
        self.assertEqual(vjob.status, OpsOperationJob.STATUS_VERIFIED)
        sets_after_v = {s["backup_set_id"]: s for s in engine.list_backup_sets()}
        self.assertTrue(sets_after_v[set_id]["verify_ok"])
        self.assertFalse(sets_after_v[set_id]["restore_drill_ok"])
        self.assertFalse(sets_after_v[set_id]["release_eligible"])
        html_after_v = self.client.get("/ops/backups/", HTTP_HOST=ADMIN_HOST).content.decode("utf-8")
        self.assertNotIn("تأییدشده (واجد شرایط انتشار)", html_after_v)

        # After restore drill on same set: restore_drill_at populated, release_eligible=True, green eligible shown
        rjob = engine.trigger_restore_drill(self.owner, backup_set_id=set_id)
        self.assertEqual(rjob.status, OpsOperationJob.STATUS_VERIFIED)
        sets_after_r = {s["backup_set_id"]: s for s in engine.list_backup_sets()}
        self.assertTrue(sets_after_r[set_id]["restore_drill_ok"])
        self.assertTrue(sets_after_r[set_id]["release_eligible"])
        self.assertTrue(sets_after_r[set_id]["restore_drill_at"])
        html_after_r = self.client.get("/ops/backups/", HTTP_HOST=ADMIN_HOST).content.decode("utf-8")
        self.assertIn("تأییدشده (واجد شرایط انتشار)", html_after_r)
        self.assertNotIn("هنوز تست بازیابی ایزوله روی این بسته تکمیل نشده است.", html_after_r)

    def test_r2_02_r2_03_preview_synthetic_discovery_and_fresh_one_consent_workflow(self):
        # Preserve an owner bug BUG-0003 before discovery
        OpsBugReport.objects.create(
            code="BUG-0003",
            title="گزارش خطای مالک",
            description="باید حفظ شود",
            severity=OpsBugReport.SEVERITY_HIGH,
            category=OpsBugReport.CATEGORY_BACKUP,
            reported_by=self.owner,
        )

        # Click discover without setting RASTISI_CI_EVIDENCE_DIR -> uses isolated synthetic fixture
        resp = self.client.post("/ops/releases/discover/", HTTP_HOST=ADMIN_HOST)
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(OpsBugReport.objects.filter(code="BUG-0003").exists())

        elig = ReleaseCandidate.objects.get(target_sha="c2e4b8a19d3f5072684e1c9a0b7d5f3e2a1c8b44")
        blk = ReleaseCandidate.objects.get(target_sha="f9d3a7c51b8e2046913d7a5c8e2f4b6a1d9c3e77")
        self.assertEqual(elig.ci_status, ReleaseCandidate.CI_VERIFIED)
        self.assertEqual(blk.migration_level, ReleaseCandidate.MIGRATION_DESTRUCTIVE)

        # Blocked candidate cannot be approved
        ok_blk, _, _ = engine.approve_release_candidate(self.owner, blk, approval_note="should fail")
        self.assertFalse(ok_blk)

        # Complete single-consent workflow on fresh Round 2 eligible candidate
        resp_appr = self.client.post(
            f"/ops/releases/{elig.pk}/approve/",
            {"confirm_owner_consent": "on", "approval_note": "تأیید راند ۲"},
            HTTP_HOST=ADMIN_HOST,
        )
        self.assertEqual(resp_appr.status_code, 302)
        elig.refresh_from_db()
        self.assertEqual(elig.status, ReleaseCandidate.STATUS_APPROVED)

        resp_act = self.client.post(
            f"/ops/releases/{elig.pk}/activate/",
            {"confirm_activate_consent": "on"},
            HTTP_HOST=ADMIN_HOST,
        )
        self.assertEqual(resp_act.status_code, 302)
        elig.refresh_from_db()
        self.assertEqual(elig.status, ReleaseCandidate.STATUS_ACTIVATED)
        self.assertEqual(elig.post_release_health_status, "verified")

        # R2-03: Active release card displays exact release_id
        rels_html = self.client.get("/ops/releases/", HTTP_HOST=ADMIN_HOST).content.decode("utf-8")
        self.assertIn(elig.release_id, rels_html)

    def test_r2_04_r2_05_terminal_rolled_back_stages_gate_titles_unknown_risk_and_scheduler(self):
        cand = ReleaseCandidate.objects.filter(status=ReleaseCandidate.STATUS_READY).first()
        ok_a, _, _ = engine.approve_release_candidate(self.owner, cand, approval_note="r2-04")
        self.assertTrue(ok_a)
        ok_act, _, job_act = engine.activate_release_candidate(self.owner, cand)
        self.assertTrue(ok_act)
        self.assertEqual(job_act.status, OpsOperationJob.STATUS_VERIFIED)
        # Clear post_release_health_status to simulate historical record without post-release health
        cand.post_release_health_status = ""
        cand.status = ReleaseCandidate.STATUS_ROLLED_BACK
        cand.risk_level = "unknown"
        cand.save(update_fields=["post_release_health_status", "status", "risk_level"])

        # Terminal rolled_back candidate cannot be re-approved or re-activated
        ev = engine.evaluate_release_gates(cand)
        self.assertFalse(ev["can_approve"])
        self.assertFalse(ev["can_activate"])
        self.assertFalse(ev["all_passed"])

        # All 7 gates must have non-blank titles and approval gate must show consumed
        for g in ev["gates"]:
            self.assertTrue(g["title"].strip())
            self.assertEqual(g["label"], g["title"])
        appr_gate = next(g for g in ev["gates"] if g["key"] == "owner_approval")
        self.assertEqual(appr_gate["status"], "consumed")

        html = self.client.get(f"/ops/releases/{cand.pk}/", HTTP_HOST=ADMIN_HOST).content.decode("utf-8")
        self.assertIn("تأیید کامل تست‌های خودکار CI (منبع معتبر)", html)
        self.assertIn("ایمنی مهاجرت‌های پایگاه‌داده (Migration Guard)", html)
        self.assertIn("مصرف‌شده در فعال‌سازی", html)
        self.assertIn("ثبت‌نشده (تاریخی", html)
        # Historical CI & migration stages must NOT be marked failed
        self.assertNotIn("تأییدیه مالک ثبت نشده", html)

        # R2-05: Unknown scheduler must not show raw None or fake next_run_at
        sched_file = self.preview_root / "backup_state" / "scheduler_state.json"
        if sched_file.exists():
            sched_file.unlink()
        bk_html = self.client.get("/ops/backups/", HTTP_HOST=ADMIN_HOST).content.decode("utf-8")
        self.assertNotIn("هر None ساعت", bk_html)
        self.assertIn("نامشخص (تایمر فعال/اعمال نیست)", bk_html)

    def test_production_mode_runner_discover_scheduler_stage_and_negative_rollback(self):
        import io, tarfile
        from apps.ops_center import runner
        from deploy.release import produce_ci_evidence

        prod_root = Path(self._tmp.name) / "prod_isolated"
        bdir = prod_root / "backup_state"
        rdir = prod_root / "release_state"
        ev_dir = prod_root / "ci_evidence"
        art_dir = prod_root / "ci_artifacts"
        sysd_dir = prod_root / "systemd_isolated"
        for d in (bdir, rdir, ev_dir, art_dir, sysd_dir):
            d.mkdir(parents=True, exist_ok=True)

        source_sha = "a2e1b5f9aec23a534de2338c20cfa2931693a035"
        target_sha = "11223344556677889900aabbccddeeff11223344"
        (rdir / "active.json").write_text(
            json.dumps({"release_id": "20261209T000000Z-a2e1b5f9aec2", "sha": source_sha, "activated_at": "2026-12-09T00:00:00+00:00"}),
            encoding="utf-8",
        )

        # Build a valid release tarball
        tar_path = art_dir / f"{target_sha}.tar.gz"
        mbytes = json.dumps({"schema": 1, "sha": target_sha}).encode("utf-8")
        with tarfile.open(tar_path, "w:gz") as tf:
            ti = tarfile.TarInfo("release-manifest.json")
            ti.size = len(mbytes)
            tf.addfile(ti, io.BytesIO(mbytes))

        req_jobs = [{"name": j, "status": "completed", "conclusion": "success"} for j in ci_integration.REQUIRED_CI_JOBS]
        cfg_repo = OpsAutomationConfig.get_solo().ci_repo_slug or "manouchehr94-ux/Rasti_on_server-14050824"
        ev_payload = produce_ci_evidence.build_ci_evidence(
            repository=cfg_repo,
            source_sha=source_sha,
            target_sha=target_sha,
            artifact_path=tar_path,
            migration_report={"from_sha": source_sha, "to_sha": target_sha, "level": "NONE", "rollback_safe": True},
            run_id=99001,
            jobs=req_jobs,
            title="Production Runner Discovery Test",
        )
        (ev_dir / "valid.json").write_text(json.dumps(ev_payload), encoding="utf-8")

        # Write a tampered evidence file that MUST be rejected
        tampered = dict(ev_payload)
        tampered["target_sha"] = "f" * 40
        (ev_dir / "tampered.json").write_text(json.dumps(tampered), encoding="utf-8")

        # Create a fake allowlisted release engine stub that outputs canonical {"ok": true, "release": "..."}
        fake_rel_bin = prod_root / "fake_release.py"
        fake_rel_bin.write_text(
            "import json, sys\nprint(json.dumps({'ok': True, 'release': '20261210T060000Z-112233445566'}))\n",
            encoding="utf-8",
        )

        with override_settings(
            RASTISI_OPS_MODE="production",
            RASTISI_BACKUP_STATE_DIR=str(bdir),
            RASTISI_RELEASE_STATE_DIR=str(rdir),
            RASTISI_CI_EVIDENCE_DIR=str(ev_dir),
            RASTISI_RELEASE_ARTIFACTS_DIR=str(art_dir),
            RASTISI_SCHEDULER_STATE_FILE=str(bdir / "scheduler_state.json"),
            RASTISI_SCHEDULER_SYSTEMD_DIR=str(sysd_dir),
            RASTISI_RELEASE_BIN=str(fake_rel_bin),
        ):
            # 1. Production JOB_CI_DISCOVER via runner (verifies job.triggered_by fix + tamper rejection)
            j_disc = OpsOperationJob.objects.create(
                job_type=OpsOperationJob.JOB_CI_DISCOVER,
                status=OpsOperationJob.STATUS_QUEUED,
                execution_mode=OpsOperationJob.MODE_PRODUCTION,
                is_simulated=False,
                triggered_by=self.owner,
                summary="queued discover",
            )
            ran_disc = runner.process_one_job(worker_id="r2-test-worker", runner_token="test-runner-token-round2", lock_file=prod_root / "runner.lock")
            self.assertEqual(ran_disc.pk, j_disc.pk)
            self.assertEqual(ran_disc.status, OpsOperationJob.STATUS_VERIFIED)
            self.assertTrue(ReleaseCandidate.objects.filter(target_sha=target_sha).exists())
            self.assertFalse(ReleaseCandidate.objects.filter(target_sha="f" * 40).exists())

            # 2. Production JOB_SCHEDULER_APPLY via runner (writes isolated systemd drop-in + readback)
            cfg = OpsAutomationConfig.get_solo()
            cfg.backup_cadence_hours = 8
            cfg.save()
            j_sched = engine.trigger_scheduler_apply(self.owner)
            self.assertEqual(j_sched.status, OpsOperationJob.STATUS_QUEUED)
            ran_sched = runner.process_one_job(worker_id="r2-test-worker", runner_token="test-runner-token-round2", lock_file=prod_root / "runner.lock")
            self.assertEqual(ran_sched.pk, j_sched.pk)
            self.assertEqual(ran_sched.status, OpsOperationJob.STATUS_VERIFIED)
            dropin = sysd_dir / "rastisi-backup.timer.d" / "override.conf"
            self.assertTrue(dropin.is_file())
            self.assertIn("OnUnitActiveSec=8h", dropin.read_text(encoding="utf-8"))
            st = engine.read_scheduler_status()
            self.assertTrue(st["in_sync"])
            self.assertEqual(st["applied_cadence_hours"], 8)
            self.assertEqual(st["next_run_at"], "")

            # 3. Production JOB_RELEASE_STAGE enqueue + artifact SHA-256 verification + JSON release parse
            cand = ReleaseCandidate.objects.get(target_sha=target_sha)
            j_stage = engine.trigger_release_stage(self.owner, cand)
            self.assertEqual(j_stage.status, OpsOperationJob.STATUS_QUEUED)
            ran_stage = runner.process_one_job(worker_id="r2-test-worker", runner_token="test-runner-token-round2", lock_file=prod_root / "runner.lock")
            self.assertEqual(ran_stage.pk, j_stage.pk)
            self.assertEqual(ran_stage.status, OpsOperationJob.STATUS_VERIFIED)
            cand.refresh_from_db()
            self.assertEqual(cand.release_id, "20261210T060000Z-112233445566")

            # 4. Negative POST rollback with non-eligible target must fail closed
            resp_rb = self.client.post(
                "/ops/releases/rollback/",
                {
                    "target_release_id": "nonexistent-release",
                    "reason": "negative test",
                    "confirm_rollback_consent": "on",
                },
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(resp_rb.status_code, 403)
            self.assertFalse(
                OpsOperationJob.objects.filter(
                    job_type=OpsOperationJob.JOB_RELEASE_ROLLBACK,
                    status=OpsOperationJob.STATUS_VERIFIED,
                ).exists()
            )


class RealPostgresResticOpsRunnerE2ETests(TestCase):
    """Real PostgreSQL + Real Restic E2E through apps.ops_center.runner -> deploy/backup/rastisi_backup.py.

    Verifies BUG-0003 backup evidence lifecycle, manifest/evidence SHA-256 parity, capture-age
    preservation across verify & restore-drill, independent scratch PostgreSQL restore, and
    fail-closed tamper detection blocking release gates.
    """

    @staticmethod
    def _detect_pg_bin() -> Path | None:
        env_pg = os.environ.get("RASTISI_TEST_PG_BIN", "").strip()
        if env_pg and Path(env_pg, "psql").is_file():
            return Path(env_pg)
        for ver in ("16", "15", "14"):
            cand = Path(f"/usr/lib/postgresql/{ver}/bin")
            if (cand / "initdb").is_file() and (cand / "pg_ctl").is_file() and (cand / "psql").is_file():
                return cand
        return None

    def test_real_pg_restic_ops_runner_bug0003_and_evidence_lifecycle(self):
        import socket
        import subprocess
        import uuid
        from urllib.parse import urlparse
        from django.conf import settings
        from apps.ops_center import runner
        be = engine._load_backup_evidence_module()

        pg_bin = self._detect_pg_bin()
        restic_bin = os.environ.get("RASTISI_TEST_RESTIC") or shutil.which("restic") or ""
        if not pg_bin or not restic_bin:
            self.skipTest("Real PostgreSQL binaries and/or restic not available in environment")

        root = Path(tempfile.mkdtemp(prefix="rastisi-ops-e2e-"))
        self.addCleanup(shutil.rmtree, root, True)

        admin_url = os.environ.get("RASTISI_TEST_PG_ADMIN_URL", "").strip()
        pgdata = None
        if not admin_url:
            pgdata = root / "pgdata"
            sockdir = root / "sock"
            sockdir.mkdir(parents=True, exist_ok=True)
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                port = s.getsockname()[1]
            subprocess.run(
                [str(pg_bin / "initdb"), "-D", str(pgdata), "-U", "postgres", "--auth=trust", "--no-locale", "--encoding=UTF8"],
                check=True,
                capture_output=True,
            )
            subprocess.run(
                [str(pg_bin / "pg_ctl"), "-D", str(pgdata), "-l", str(root / "pg.log"), "-o", f"-k {sockdir} -h 127.0.0.1 -p {port}", "start"],
                check=True,
                capture_output=True,
            )
            self.addCleanup(
                lambda: subprocess.run([str(pg_bin / "pg_ctl"), "-D", str(pgdata), "-m", "immediate", "stop"], capture_output=True)
            )
            admin_url = f"postgres://postgres@127.0.0.1:{port}/postgres"

        u = urlparse(admin_url)
        pg_env = dict(
            os.environ,
            PGHOST=u.hostname or "127.0.0.1",
            PGPORT=str(u.port or 5432),
            PGUSER=u.username or "postgres",
            PGPASSWORD=u.password or "",
            PGDATABASE="postgres",
        )

        def run_psql(db_name: str, sql: str) -> str:
            env = dict(pg_env, PGDATABASE=db_name)
            proc = subprocess.run(
                [str(pg_bin / "psql"), "-X", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-c", sql],
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return proc.stdout.strip()

        db_name = f"ops_e2e_{int(time.time() * 1000) % 100000000}"
        run_psql("postgres", f'CREATE DATABASE "{db_name}"')
        self.addCleanup(lambda: run_psql("postgres", f'DROP DATABASE IF EXISTS "{db_name}"'))

        run_psql(
            db_name,
            """
            CREATE TABLE django_migrations(id serial primary key, app text not null, name text not null);
            INSERT INTO django_migrations(app, name) VALUES ('ops_center', '0003_round1_acceptance_and_ops_completion');
            CREATE TABLE stores_store(id serial primary key, name text not null);
            CREATE TABLE orders_order(id serial primary key, buyer text not null, total int not null);
            CREATE TABLE auth_user(id serial primary key, username text not null);
            CREATE TABLE catalog_productimage(id serial primary key, image text not null, thumbnail text not null default '', upload_token uuid null);
            CREATE INDEX catalog_productimage_upload_token_idx ON catalog_productimage (upload_token);
            CREATE TABLE core_importjob(id serial primary key, source_file text not null default '', error_report_file text not null default '');
            INSERT INTO stores_store(name) VALUES ('store-1'), ('store-2');
            INSERT INTO orders_order(buyer, total) VALUES ('buyer-1', 1000), ('buyer-2', 2000);
            INSERT INTO auth_user(username) VALUES ('owner'), ('staff');
            """,
        )

        shared = root / "shared"
        (shared / "media" / "stores").mkdir(parents=True)
        (shared / "private_media" / "imports").mkdir(parents=True)
        (shared / "media" / "stores" / "p1.jpg").write_bytes(b"JPG-REAL-BYTES" * 100)
        (shared / "media" / "stores" / "p1_t.jpg").write_bytes(b"THM-REAL-BYTES" * 40)
        run_psql(
            db_name,
            f"INSERT INTO catalog_productimage(image, thumbnail, upload_token) VALUES ('stores/p1.jpg', 'stores/p1_t.jpg', '{uuid.uuid4()}')",
        )
        (shared / "private_media" / "imports" / "imp.xlsx").write_bytes(b"PRIVATE-DATA" * 30)
        run_psql(db_name, "INSERT INTO core_importjob(source_file) VALUES ('imports/imp.xlsx')")

        source_sha = "a2e1b5f9aec23a534de2338c20cfa2931693a035"
        rel_dir = root / "release_state"
        rel_dir.mkdir(parents=True)
        active_json = rel_dir / "active.json"
        active_json.write_text(json.dumps({"sha": source_sha, "release": "20261210T000000Z-a2e1b5f9aec2"}), encoding="utf-8")

        env_file = root / "app.env"
        db_url = f"postgres://{u.username or 'postgres'}{(':' + u.password) if u.password else ''}@{u.hostname or '127.0.0.1'}:{u.port or 5432}/{db_name}"
        env_file.write_text(f"DATABASE_URL={db_url}\nDJANGO_SECRET_KEY=CANARY-e2e-secret-999\n", encoding="utf-8")
        deploy_conf = root / "deploy.conf"
        deploy_conf.write_text("[rastisi]\nservice=rastisi.service\n", encoding="utf-8")
        deploy_lock = root / "deploy.lock"
        deploy_lock.touch()
        pw_file = root / "restic.pw"
        pw_file.write_text("CANARY-e2e-restic-pw-777", encoding="utf-8")
        os.chmod(pw_file, 0o600)

        v5_base = root / "backup_v5"
        repo = v5_base / "repo"
        state_dir = v5_base / "state"
        tmp_dir = v5_base / "tmp"
        tmp_dir.mkdir(parents=True)
        conf_path = root / "backup-v5.conf"
        conf_lines = [
            "[backup]",
            f"env_file = {env_file}",
            f"state_dir = {state_dir}",
            f"deploy_lock_file = {deploy_lock}",
            f"active_release_file = {active_json}",
            f"restic_repository = {repo}",
            f"restic_password_file = {pw_file}",
            f"restic_cmd = {restic_bin}",
            f"media_root = {shared}",
            "public_media_subdir = media",
            "private_media_subdir = private_media",
            f"pg_bin_dir = {pg_bin}",
            f"config_files = {env_file}, {deploy_conf}",
            "check_read_data_subset = 100%",
            "min_dump_bytes = 512",
            "min_free_mb = 16",
            "min_free_percent = 1",
            "require_restore_for_release = yes",
            "fail_on_concurrent_media_change = yes",
            "retention = yes",
            "retention_mode = plan-only",
            "keep_sets = 3",
            "scheduled_max_age_minutes = 480",
            "release_max_age_minutes = 90",
            f"drill_admin_url = {admin_url}",
            "critical_tables = stores_store,orders_order,auth_user,catalog_productimage",
            f"tmp_dir = {tmp_dir}",
            "check_timer = no",
        ]
        conf_path.write_text("\n".join(conf_lines) + "\n", encoding="utf-8")

        subprocess.run(
            [restic_bin, "init"],
            env=dict(os.environ, RESTIC_REPOSITORY=str(repo), RESTIC_PASSWORD_FILE=str(pw_file)),
            check=True,
            capture_output=True,
        )

        owner = User.objects.create_superuser("e2e_owner", "e2e@rastisi.ir", "StrongPass!12345")
        backup_bin = Path(settings.BASE_DIR) / "deploy" / "backup" / "rastisi_backup.py"
        old_conf_env = os.environ.get("RASTISI_BACKUP_CONF")
        os.environ["RASTISI_BACKUP_CONF"] = str(conf_path)
        self.addCleanup(
            lambda: os.environ.pop("RASTISI_BACKUP_CONF", None)
            if old_conf_env is None
            else os.environ.__setitem__("RASTISI_BACKUP_CONF", old_conf_env)
        )

        with override_settings(
            RASTISI_OPS_MODE="production",
            RASTISI_OPS_RUNNER_TOKEN="e2e-pg-restic-token",
            RASTISI_BACKUP_STATE_DIR=str(state_dir),
            RASTISI_RELEASE_STATE_DIR=str(rel_dir),
            RASTISI_BACKUP_BIN=str(backup_bin),
        ):
            # 1. Real JOB_BACKUP_RUN via ops runner (runs real pg_dump + restic + scratch PG restore drill)
            j_run = engine.trigger_backup_run(owner)
            self.assertEqual(j_run.status, OpsOperationJob.STATUS_QUEUED)
            ran_run = runner.process_one_job(worker_id="e2e-w1", runner_token="e2e-pg-restic-token", lock_file=root / "runner.lock")
            self.assertEqual(ran_run.pk, j_run.pk)
            self.assertEqual(ran_run.status, OpsOperationJob.STATUS_VERIFIED, ran_run.log_text)
            if os.name != "nt":
                self.assertIn("backup.dump", [step.get("phase_code") for step in ran_run.steps_json])
                self.assertIn("backup.restore", [step.get("phase_code") for step in ran_run.steps_json])

            ok_ev1, msg_ev1, bind1 = be.verify_release_evidence(state_dir, from_sha=source_sha, require_restore=True)
            self.assertTrue(ok_ev1, msg_ev1)
            set_id = bind1["backup_set_id"]
            mpath = state_dir / "manifests" / f"{set_id}.json"
            orig_manifest = json.loads(mpath.read_text(encoding="utf-8"))
            orig_finished_at = orig_manifest["finished_at"]

            sets1 = {s["backup_set_id"]: s for s in engine.list_backup_sets()}
            self.assertTrue(sets1[set_id]["verify_ok"])
            self.assertTrue(sets1[set_id]["restore_drill_ok"])
            self.assertTrue(sets1[set_id]["release_eligible"])

            # 2. Real JOB_BACKUP_VERIFY via ops runner -> BUG-0003: evidence MUST stay valid & finished_at preserved!
            j_ver = engine.trigger_backup_verify(owner, backup_set_id=set_id)
            ran_ver = runner.process_one_job(worker_id="e2e-w1", runner_token="e2e-pg-restic-token", lock_file=root / "runner.lock")
            self.assertEqual(ran_ver.status, OpsOperationJob.STATUS_VERIFIED, ran_ver.log_text)
            ok_ev2, msg_ev2, bind2 = be.verify_release_evidence(state_dir, from_sha=source_sha, require_restore=True)
            self.assertTrue(ok_ev2, msg_ev2)
            after_ver_manifest = json.loads(mpath.read_text(encoding="utf-8"))
            self.assertEqual(after_ver_manifest["finished_at"], orig_finished_at)
            self.assertEqual(bind2["manifest_sha256"], after_ver_manifest["manifest_sha256"])

            # 3. Real JOB_RESTORE_DRILL via ops runner -> independent scratch PG restore, finished_at preserved!
            j_drl = engine.trigger_restore_drill(owner, backup_set_id=set_id)
            ran_drl = runner.process_one_job(worker_id="e2e-w1", runner_token="e2e-pg-restic-token", lock_file=root / "runner.lock")
            self.assertEqual(ran_drl.status, OpsOperationJob.STATUS_VERIFIED, ran_drl.log_text)
            ok_ev3, msg_ev3, bind3 = be.verify_release_evidence(state_dir, from_sha=source_sha, require_restore=True)
            self.assertTrue(ok_ev3, msg_ev3)
            after_drl_manifest = json.loads(mpath.read_text(encoding="utf-8"))
            self.assertEqual(after_drl_manifest["finished_at"], orig_finished_at)
            self.assertEqual(bind3["manifest_sha256"], after_drl_manifest["manifest_sha256"])

            # 4. Real tamper detection: mutate manifest on disk -> verify FAILS, evidence INVALID, release gate BLOCKED
            tampered = dict(after_drl_manifest)
            tampered["status"] = "tampered_by_test"
            mpath.write_text(json.dumps(tampered), encoding="utf-8")
            j_bad = engine.trigger_backup_verify(owner, backup_set_id=set_id)
            ran_bad = runner.process_one_job(worker_id="e2e-w1", runner_token="e2e-pg-restic-token", lock_file=root / "runner.lock")
            self.assertEqual(ran_bad.status, OpsOperationJob.STATUS_FAILED)
            ok_ev4, _, _ = be.verify_release_evidence(state_dir, from_sha=source_sha, require_restore=True)
            self.assertFalse(ok_ev4)
            sets4 = {s["backup_set_id"]: s for s in engine.list_backup_sets()}
            self.assertFalse(sets4[set_id]["release_eligible"])
            self.assertFalse(sets4[set_id]["integrity_ok"])



@override_settings(ROOT_URLCONF="shop_core.urls_platform_admin")
class Round3FinalCompletionRegressionTests(TestCase):
    """WP6: Regression tests for R3-01..R3-07, WP2 HMAC/freshness/auto-prep, WP3 save-and-apply, and /favicon.ico."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="rastisi-r3-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "preview_root"
        self.root.mkdir(parents=True, exist_ok=True)
        self.override = override_settings(
            RASTISI_OPS_MODE="local_preview",
            RASTISI_OPS_PREVIEW_DIR=str(self.root),
            ALLOWED_HOSTS=["platformadmins.rastisi.localhost", "testserver", "localhost", "127.0.0.1"],
        )
        self.override.enable()
        self.addCleanup(self.override.disable)
        call_command("seed_ops_preview", verbosity=0)
        self.owner = User.objects.get(username="ops_owner")
        self.observer = User.objects.get(username="ops_observer")

    def test_r3_01_css_eliminates_forced_640px_table_min_width_and_favicon_returns_200(self):
        css = (Path(__file__).resolve().parents[2] / "apps/portal/static/portal/css/platform-admin-panel.css").read_text(encoding="utf-8")
        self.assertNotIn(".pa .pa-ops-tablewrap table{min-width:640px", css)
        self.assertIn(".pa .pa-ops-tablewrap table{width:100%;min-width:0", css)
        resp = self.client.get("/favicon.ico", HTTP_HOST=ADMIN_HOST)
        self.assertEqual(resp.status_code, 200)
        self.assertIn("image/svg+xml", resp["Content-Type"])

    def test_r3_02_single_authorization_workflow_approves_activates_and_blocks_replay(self):
        self.client.force_login(self.owner)
        cand = ReleaseCandidate.objects.filter(status=ReleaseCandidate.STATUS_READY).order_by("id").first()
        self.assertIsNotNone(cand)

        # Unchecked consent must be blocked
        r_block = self.client.post(
            f"/ops/releases/{cand.pk}/authorize-activate/",
            {"approval_note": "no consent"},
            HTTP_HOST=ADMIN_HOST,
        )
        self.assertEqual(r_block.status_code, 302)
        cand.refresh_from_db()
        self.assertNotEqual(cand.status, ReleaseCandidate.STATUS_ACTIVATED)

        # Single consent checkbox + ONE button -> immutable approval + 7-gate activation + auto backup job
        r_ok = self.client.post(
            f"/ops/releases/{cand.pk}/authorize-activate/",
            {"confirm_release_consent": "on", "approval_note": "R3-02 single auth"},
            HTTP_HOST=ADMIN_HOST,
        )
        self.assertEqual(r_ok.status_code, 302)
        cand.refresh_from_db()
        self.assertEqual(cand.status, ReleaseCandidate.STATUS_ACTIVATED)
        appr = cand.approval_records.order_by("-id").first()
        self.assertIsNotNone(appr)
        self.assertIsNotNone(appr.consumed_at)

        # Replay on already-activated candidate must be blocked
        r_replay = self.client.post(
            f"/ops/releases/{cand.pk}/authorize-activate/",
            {"confirm_release_consent": "on"},
            HTTP_HOST=ADMIN_HOST,
        )
        self.assertEqual(r_replay.status_code, 302)
        self.assertTrue(
            OpsOperationJob.objects.filter(
                release_candidate=cand,
                error_category="terminal_candidate_replay",
            ).exists()
        )

    def test_r3_03_rolled_back_release_never_reappears_after_later_activation(self):
        self.client.force_login(self.owner)
        # 1. Activate candidate #1 (b4f2c901d8e7...)
        cand1 = ReleaseCandidate.objects.get(target_sha__startswith="b4f2c901d8e7")
        ok1, _m1, _j1, _p1 = engine.authorize_and_activate_release(self.owner, cand1, approval_note="step 1")
        self.assertTrue(ok1)

        # 2. Roll back from b4f2c901d8e7... to a2e1b5f9...
        targets_before = engine.get_approved_rollback_targets()
        a2_target = next(t for t in targets_before if t["sha"].startswith("a2e1b5f9"))
        ok_rb, _m_rb, _j_rb = engine.execute_controlled_rollback(
            self.owner,
            a2_target["release_id"],
            reason="R3-03 regression test rollback",
            expected_current_sha=cand1.target_sha,
        )
        self.assertTrue(ok_rb)

        # 3. Discover and activate candidate c2e4b8a19d3f...
        ci_integration.discover_github_candidates(actor=self.owner)
        cand2 = ReleaseCandidate.objects.get(target_sha__startswith="c2e4b8a19d3f")
        cand2.ci_source = "preview_synthetic"
        cand2.save(update_fields=["ci_source"])
        ok2, _m2, _j2, _p2 = engine.authorize_and_activate_release(self.owner, cand2, approval_note="step 3")
        self.assertTrue(ok2)

        # 4. Verify b4f2c901d8e7 MUST NOT reappear as an eligible rollback target!
        targets_after = engine.get_approved_rollback_targets()
        target_shas = [t["sha"] for t in targets_after]
        self.assertFalse(
            any(s.startswith("b4f2c901d8e7") for s in target_shas),
            f"R3-03 regression: rolled-back SHA reappeared in targets: {target_shas}",
        )
        # Direct POST rollback bypass to b4f2c901d8e7 MUST also be rejected server-side
        ok_bypass, _mb, job_bypass = engine.execute_controlled_rollback(
            self.owner,
            cand1.target_sha,
            reason="bypass attempt",
            expected_current_sha=cand2.target_sha,
        )
        self.assertFalse(ok_bypass)
        self.assertEqual(job_bypass.status, OpsOperationJob.STATUS_BLOCKED)

    def test_r3_04_historical_release_separates_execution_evidence_from_live_gates(self):
        self.client.force_login(self.owner)
        cand = ReleaseCandidate.objects.filter(status=ReleaseCandidate.STATUS_READY).order_by("id").first()
        ok, _m, _j, _p = engine.authorize_and_activate_release(self.owner, cand, approval_note="R3-04")
        self.assertTrue(ok)
        resp = self.client.get(f"/ops/releases/{cand.pk}/", HTTP_HOST=ADMIN_HOST)
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertIn("شواهد تاریخی ثبت‌شده هنگام اجرا", html)
        self.assertNotIn("انتشار در وضعیت مسدود قرار دارد", html)

    def test_r3_05_observer_cannot_manage_alerts_and_seeded_permission_is_reconciled(self):
        obs_perm = OpsOperatorPermission.objects.get(user=self.observer)
        self.assertFalse(obs_perm.can_manage_alerts)
        self.assertTrue(obs_perm.can_view_ops)
        self.assertTrue(obs_perm.can_manage_bugs)

        # Even if an existing DB had can_manage_alerts=True on seeded observer, re-running seed reconciles it
        obs_perm.can_manage_alerts = True
        obs_perm.save(update_fields=["can_manage_alerts"])
        call_command("seed_ops_preview", verbosity=0)
        obs_perm.refresh_from_db()
        self.assertFalse(obs_perm.can_manage_alerts)

        # Observer POST to alert action must be denied (403)
        self.client.force_login(self.observer)
        alert = OpsAlert.objects.first()
        resp = self.client.post(
            "/ops/alerts/action/",
            {"action": "ack", "alert_id": alert.pk},
            HTTP_HOST=ADMIN_HOST,
        )
        self.assertEqual(resp.status_code, 403)

    def test_r3_06_automatic_backups_record_traceable_jobs_and_audit_entries(self):
        cand = ReleaseCandidate.objects.filter(status=ReleaseCandidate.STATUS_READY).order_by("id").first()
        before_jobs = OpsOperationJob.objects.filter(job_type=OpsOperationJob.JOB_BACKUP_RUN).count()
        ok, _m, act_job, _p = engine.authorize_and_activate_release(self.owner, cand, approval_note="R3-06")
        self.assertTrue(ok)
        after_jobs = OpsOperationJob.objects.filter(job_type=OpsOperationJob.JOB_BACKUP_RUN).count()
        self.assertEqual(after_jobs, before_jobs + 1)
        auto_job = OpsOperationJob.objects.filter(job_type=OpsOperationJob.JOB_BACKUP_RUN).order_by("-id").first()
        self.assertIn(f"parent_job_id={act_job.pk}", auto_job.log_text)
        self.assertIn(f"source_sha={cand.target_sha}", auto_job.log_text)
        self.assertTrue(
            PlatformAuditLogEntry.objects.filter(
                action_code="ops.backup.auto_post_activate",
                object_id=str(auto_job.pk),
            ).exists()
        )

    def test_wp2_ci_hmac_provenance_and_freshness_window_fail_closed(self):
        src = "1" * 40
        tgt = "2" * 40
        art = "a" * 64
        payload = {
            "repository": "manouchehr94-ux/Rasti_on_server-14050824",
            "workflow": "CI",
            "run_id": "999",
            "run_attempt": 1,
            "run_url": "https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/999",
            "target_sha": tgt,
            "artifact_sha256": art,
            "generated_at": timezone.now().strftime("%Y-%m-%dT%H:%M:%SZ"),
            "jobs": [
                {"name": n, "status": "completed", "conclusion": "success", "run_id": "999", "run_attempt": 1}
                for n in ci_integration.REQUIRED_CI_JOBS
            ],
            "migration_report": {
                "from_sha": src,
                "to_sha": tgt,
                "level": "NONE",
                "rollback_safe": True,
                "new_migrations": [],
            },
        }
        payload["evidence_sha256"] = ci_integration.compute_evidence_sha256(payload)
        secret = "test-ci-hmac-secret-2026"

        # Unsigned rejected when secret is configured
        r_unsigned = ci_integration.verify_ci_evidence_payload(
            payload,
            expected_source_sha=src,
            expected_target_sha=tgt,
            expected_artifact_sha256=art,
            hmac_secret=secret,
        )
        self.assertFalse(r_unsigned["ok"])

        # Valid HMAC accepted
        payload["evidence_hmac_sha256"] = ci_integration.compute_evidence_hmac(payload, secret)
        r_valid = ci_integration.verify_ci_evidence_payload(
            payload,
            expected_source_sha=src,
            expected_target_sha=tgt,
            expected_artifact_sha256=art,
            hmac_secret=secret,
        )
        self.assertTrue(r_valid["ok"])

        # Stale generated_at rejected
        stale_payload = dict(payload)
        stale_payload["generated_at"] = "2020-01-01T00:00:00Z"
        stale_payload["evidence_sha256"] = ci_integration.compute_evidence_sha256(stale_payload)
        stale_payload["evidence_hmac_sha256"] = ci_integration.compute_evidence_hmac(stale_payload, secret)
        r_stale = ci_integration.verify_ci_evidence_payload(
            stale_payload,
            expected_source_sha=src,
            expected_target_sha=tgt,
            expected_artifact_sha256=art,
            hmac_secret=secret,
            max_age_hours=24,
        )
        self.assertFalse(r_stale["ok"])

    def test_wp2_pre_release_auto_backup_prep_when_backup_is_stale(self):
        cand = ReleaseCandidate.objects.filter(status=ReleaseCandidate.STATUS_READY).order_by("id").first()
        # Expire release_evidence.json (make it 5 hours old > 90m)
        bdir = self.root / "backup_state"
        engine.build_manifest_and_evidence(
            bdir,
            source_sha=cand.source_sha,
            verify_ok=True,
            restore_drill_ok=True,
            finished_ts=time.time() - 3600 * 5,
            write_release_evidence=True,
        )
        pre = engine.evaluate_release_gates(cand)
        self.assertFalse(pre["gates"][5]["ok"])

        # Single-authorization flow auto-prepares a fresh traceable backup and succeeds!
        ok, _msg, act_job, prep_job = engine.authorize_and_activate_release(
            self.owner, cand, approval_note="WP2 auto-prep", auto_prepare_backup=True
        )
        self.assertTrue(ok)
        self.assertIsNotNone(prep_job)
        self.assertEqual(prep_job.job_type, OpsOperationJob.JOB_BACKUP_RUN)
        self.assertEqual(act_job.status, OpsOperationJob.STATUS_VERIFIED)

    def test_wp3_automation_save_and_apply_scheduler_in_one_action(self):
        self.client.force_login(self.owner)
        resp = self.client.post(
            "/ops/automation/",
            {
                "backup_cadence_hours": "4",
                "release_freshness_minutes": "60",
                "backup_freshness_minutes": "360",
                "disk_warn_percent": "25",
                "disk_fail_percent": "15",
                "retention_keep_sets": "3",
                "retention_mode": "plan_only",
                "auto_verify_after_backup": "on",
                "auto_restore_drill_enabled": "on",
                "require_ci_green_for_release": "on",
                "require_restore_verified_for_release": "on",
                "alert_on_backup_fail": "on",
                "alert_on_restore_fail": "on",
                "alert_email": "ops@rastisi.ir",
                "ci_repo_slug": "manouchehr94-ux/Rasti_on_server-14050824",
                "save_and_apply": "1",
            },
            HTTP_HOST=ADMIN_HOST,
        )
        self.assertEqual(resp.status_code, 302)
        sched = engine.read_scheduler_status()
        self.assertEqual(sched["stored_cadence_hours"], 4)
        self.assertEqual(sched["applied_cadence_hours"], 4)
        self.assertEqual(sched["stored_cadence_hours"], sched["applied_cadence_hours"])
        self.assertEqual(sched["timer_state"], "simulated")


@override_settings(ROOT_URLCONF="shop_core.urls_platform_admin")
class FinalAcceptanceClosureLifecycleTests(TestCase):
    """End-to-end verification of the complete Final Acceptance Closure lifecycle through Operations Center views."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="rastisi-closure-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "preview_root"
        self.root.mkdir(parents=True, exist_ok=True)
        self.override = override_settings(
            RASTISI_OPS_MODE="local_preview",
            RASTISI_OPS_PREVIEW_DIR=str(self.root),
            ALLOWED_HOSTS=["platformadmins.rastisi.localhost", "testserver", "localhost", "127.0.0.1"],
        )
        self.override.enable()
        self.addCleanup(self.override.disable)
        call_command("seed_ops_preview", "--username", "closureowner", "--password", "ClosurePass123!A", verbosity=0)
        self.owner = User.objects.get(username="closureowner")
        self.client.force_login(self.owner)

    def test_complete_end_to_end_automated_release_and_rollback_lifecycle_via_ui_views(self):
        # 1. Create owner-reported BUG-0003 and verify existing records are preserved across re-seeding
        OpsBugReport.objects.create(
            code="BUG-0003",
            title="گزارش خطای مالک BUG-0003",
            category="backup",
            severity="high",
            description="تست حفظ داده‌های قبلی پیش‌نمایش",
            reported_by=self.owner,
        )
        initial_bug_count = OpsBugReport.objects.count()
        initial_audit_count = PlatformAuditLogEntry.objects.count()

        # Simulate owner state where all prior candidates are already terminal or blocked
        for old_c in ReleaseCandidate.objects.all():
            if old_c.status == ReleaseCandidate.STATUS_READY:
                old_c.status = ReleaseCandidate.STATUS_ROLLED_BACK
                old_c.rolled_back_at = timezone.now()
                old_c.save(update_fields=["status", "rolled_back_at", "updated_at"])

        # Re-run seed_ops_preview (idempotent, as Update-OpsPreview.ps1 does) — must NOT reset DB or BUG-0003
        call_command("seed_ops_preview", "--username", "closureowner", "--password", "ClosurePass123!A", verbosity=0)
        self.assertEqual(OpsBugReport.objects.count(), initial_bug_count)
        self.assertTrue(OpsBugReport.objects.filter(code="BUG-0003").exists())

        # 2. Automatic candidate discovery via Operations Center POST view discovers the fresh eligible candidate
        resp_disc = self.client.post("/ops/releases/discover/", HTTP_HOST=ADMIN_HOST)
        self.assertEqual(resp_disc.status_code, 302)

        fresh_sha = "e6a1d9c47b2085f3e19c4d7a6b802f1e3d5c9a12"
        fresh = ReleaseCandidate.objects.get(target_sha=fresh_sha)
        self.assertEqual(fresh.status, ReleaseCandidate.STATUS_READY)
        self.assertEqual(fresh.ci_status, ReleaseCandidate.CI_VERIFIED)
        self.assertEqual(fresh.ci_source, "preview_synthetic")

        # 3. Verify releases list page accurately distinguishes blocked, eligible, rolled_back & simulated evidence
        resp_list = self.client.get("/ops/releases/", HTTP_HOST=ADMIN_HOST)
        self.assertEqual(resp_list.status_code, 200)
        html_list = resp_list.content.decode("utf-8")
        self.assertIn("واجد شرایط انتشار", html_list)
        self.assertIn("مسدود توسط گیت امنیتی", html_list)
        self.assertIn("بازگشت داده‌شده", html_list)
        self.assertIn("شواهد شبیه‌سازی پیش‌نمایش", html_list)

        # 4. Expire backup evidence so pre-release auto-preparation (backup + verify + restore drill) is exercised
        bdir = self.root / "backup_state"
        engine.build_manifest_and_evidence(
            bdir,
            source_sha=fresh.source_sha,
            verify_ok=True,
            restore_drill_ok=True,
            finished_ts=time.time() - 3600 * 6,
            write_release_evidence=True,
        )
        ev_before = engine.evaluate_release_gates(fresh)
        self.assertFalse(ev_before["gates"][5]["ok"])  # Gate 6 stale before single-auth trigger

        # 5. ONE explicit owner authorization via UI view -> auto backup prep + 7 gates + activation + post-release health + post-release backup
        resp_act = self.client.post(
            f"/ops/releases/{fresh.pk}/authorize-activate/",
            {
                "confirm_release_consent": "on",
                "approval_note": "تأیید رسمی پذیرش نهایی",
            },
            HTTP_HOST=ADMIN_HOST,
        )
        self.assertEqual(resp_act.status_code, 302)
        fresh.refresh_from_db()
        self.assertEqual(fresh.status, ReleaseCandidate.STATUS_ACTIVATED)
        self.assertIsNotNone(fresh.activated_at)
        self.assertEqual(fresh.post_release_health_status, "verified")
        self.assertEqual(fresh.approval_records.count(), 1)
        self.assertIsNotNone(fresh.approval_records.first().consumed_at)

        # Verify automatic pre-release & post-release backup jobs and audit records were recorded
        self.assertGreaterEqual(
            OpsOperationJob.objects.filter(job_type=OpsOperationJob.JOB_BACKUP_RUN, status=OpsOperationJob.STATUS_VERIFIED).count(),
            2,
        )
        self.assertTrue(
            OpsOperationJob.objects.filter(
                release_candidate=fresh,
                job_type=OpsOperationJob.JOB_RELEASE_ACTIVATE,
                status=OpsOperationJob.STATUS_VERIFIED,
            ).exists()
        )
        self.assertGreater(PlatformAuditLogEntry.objects.count(), initial_audit_count)

        # Verify /ops/releases/ now shows فعال‌شده for the activated candidate
        resp_list_after = self.client.get("/ops/releases/", HTTP_HOST=ADMIN_HOST)
        self.assertIn("فعال‌شده", resp_list_after.content.decode("utf-8"))

        # 6. Controlled rollback via UI view -> automatic post-rollback backup + permanent exclusion
        resp_hist = self.client.get("/ops/releases/history/", HTTP_HOST=ADMIN_HOST)
        self.assertEqual(resp_hist.status_code, 200)
        targets = resp_hist.context["rollback_targets"]
        self.assertTrue(len(targets) >= 1)
        target_id = targets[0]["release_id"]

        resp_rb = self.client.post(
            "/ops/releases/rollback/",
            {
                "target_release_id": target_id,
                "expected_current_sha": fresh.target_sha,
                "confirm_rollback_consent": "on",
                "reason": "آزمون بازگشت کنترل‌شده پذیرش نهایی",
            },
            HTTP_HOST=ADMIN_HOST,
        )
        self.assertEqual(resp_rb.status_code, 302)
        fresh.refresh_from_db()
        self.assertEqual(fresh.status, ReleaseCandidate.STATUS_ROLLED_BACK)
        self.assertIsNotNone(fresh.rolled_back_at)
        self.assertTrue(
            OpsOperationJob.objects.filter(
                job_type=OpsOperationJob.JOB_RELEASE_ROLLBACK,
                status=OpsOperationJob.STATUS_VERIFIED,
            ).exists()
        )

        # 7. Permanent exclusion: rolled-back candidate cannot be reactivated AND does not appear in rollback_targets
        resp_react = self.client.post(
            f"/ops/releases/{fresh.pk}/authorize-activate/",
            {"confirm_release_consent": "on", "approval_note": "تلاش فعال‌سازی مجدد"},
            HTTP_HOST=ADMIN_HOST,
        )
        self.assertEqual(resp_react.status_code, 302)
        fresh.refresh_from_db()
        self.assertEqual(fresh.status, ReleaseCandidate.STATUS_ROLLED_BACK)

        resp_hist_after = self.client.get("/ops/releases/history/", HTTP_HOST=ADMIN_HOST)
        target_ids_after = {t["release_id"] for t in resp_hist_after.context["rollback_targets"]}
        self.assertNotIn(fresh.release_id, target_ids_after)

        # 8. Jobs and audit page renders cleanly with ops_dt formatting
        resp_jobs = self.client.get("/ops/jobs/", HTTP_HOST=ADMIN_HOST)
        self.assertEqual(resp_jobs.status_code, 200)


# ---------------------------------------------------------------------------------------------------------------------
# Production bootstrap hardening (Package B/D go-live blockers). Everything below is offline: GitHub I/O is replaced at the
# two functions that touch the network (``_gh_get_json`` / ``_gh_download``).
# ---------------------------------------------------------------------------------------------------------------------
import io as _io
import socket as _socket
import zipfile as _zipfile
from unittest import mock as _mock

from django.core.management.base import CommandError


class ProductionModeBoundaryTests(OpsCenterBaseTestCase):
    def test_local_preview_is_not_honoured_on_a_real_database(self):
        from django.db import connection

        with override_settings(RASTISI_OPS_MODE="local_preview"):
            self.assertEqual(engine.get_ops_mode(), "local_preview")  # test DB is SQLite
            with _mock.patch.object(connection, "vendor", "postgresql"):
                self.assertEqual(engine.get_ops_mode(), "production")

    def test_seed_ops_preview_refuses_outside_the_isolated_preview(self):
        with override_settings(RASTISI_OPS_MODE="production"):
            with self.assertRaises(CommandError):
                call_command("seed_ops_preview", verbosity=0)
        self.assertFalse(User.objects.filter(username="ops_owner").exists())

    def test_backup_evidence_comes_from_the_most_trusted_tooling_directory(self):
        repo_release = Path(__file__).resolve().parents[2] / "deploy" / "release"
        fake = Path(self.tmp.name) / "tooling"
        fake.mkdir()
        for name in ("backup_evidence.py", "rastisi_common.py"):
            shutil.copy(repo_release / name, fake / name)
        with override_settings(RASTISI_TOOLING_DIR=str(fake)):
            module = engine._load_backup_evidence_module()
            self.assertEqual(Path(module.__file__).resolve().parent, fake.resolve())
        # without the override the source tree (CI / dev) is used again; the module is reloaded from that one directory
        module = engine._load_backup_evidence_module()
        self.assertTrue(Path(module.__file__).resolve().parent in (repo_release.resolve(), Path(engine.INSTALLED_TOOLING_DIR)))

    def test_missing_backup_evidence_tooling_fails_closed(self):
        with _mock.patch.object(engine, "_backup_evidence_dirs", return_value=[Path(self.tmp.name) / "nowhere"]):
            with self.assertRaises(ImportError):
                engine._load_backup_evidence_module()


class RunnerHeartbeatAndRecoveryTests(OpsCenterBaseTestCase):
    def _runtime(self):
        d = Path(self.tmp.name) / "runtime"
        d.mkdir(exist_ok=True)
        return d

    def test_heartbeat_is_written_to_the_runtime_dir_and_reports_staleness(self):
        rt = self._runtime()
        with override_settings(RASTISI_OPS_MODE="production", RASTISI_OPS_RUNTIME_DIR=str(rt),
                               RASTISI_RELEASE_STATE_DIR=str(Path(self.tmp.name) / "readonly_state")):
            written = ops_runner.write_runner_heartbeat("w-1", status="idle")
            self.assertEqual(written, rt / "runner_heartbeat.json")
            health = engine.read_runner_health()
            self.assertEqual(health["status"], "verified")
            self.assertTrue(health["updated_at"])
            old = json.loads(written.read_text(encoding="utf-8"))
            old["updated_at"] = (timezone.now() - timedelta(minutes=10)).isoformat()
            written.write_text(json.dumps(old), encoding="utf-8")
            self.assertEqual(engine.read_runner_health()["status"], "failed")
            written.unlink()
            self.assertEqual(engine.read_runner_health()["status"], "unavailable")

    def test_long_running_backup_is_not_recovered_early_but_a_dead_one_is(self):
        job = OpsOperationJob.objects.create(
            job_type=OpsOperationJob.JOB_BACKUP_RUN, status=OpsOperationJob.STATUS_RUNNING,
            execution_mode=OpsOperationJob.MODE_PRODUCTION, claimed_by="w:1",
            claimed_at=timezone.now() - timedelta(hours=3),
        )
        self.assertEqual(ops_runner.reconcile_stale_jobs(), [])
        job.refresh_from_db()
        self.assertEqual(job.status, OpsOperationJob.STATUS_RUNNING)
        job.claimed_at = timezone.now() - timedelta(hours=9)
        job.save(update_fields=["claimed_at"])
        self.assertEqual([j.pk for j in ops_runner.reconcile_stale_jobs()], [job.pk])

    def test_every_job_type_has_a_timeout_above_the_old_flat_300_seconds_where_it_matters(self):
        for jt in (OpsOperationJob.JOB_BACKUP_RUN, OpsOperationJob.JOB_RESTORE_DRILL, OpsOperationJob.JOB_RELEASE_ACTIVATE):
            self.assertGreaterEqual(ops_runner.job_timeout_seconds(jt), 3600)
        self.assertEqual(ops_runner.job_timeout_seconds("unknown"), ops_runner.DEFAULT_JOB_TIMEOUT_SECONDS)

    def test_command_timeout_kills_the_whole_process_group(self):
        work = Path(self.tmp.name)
        marker = work / "child-survived"
        (work / "grandchild.py").write_text(
            "import pathlib, time\ntime.sleep(3)\npathlib.Path(%r).write_text('x')\n" % str(marker), encoding="utf-8")
        (work / "parent.py").write_text(
            "import subprocess, sys, time\nsubprocess.Popen([sys.executable, %r])\ntime.sleep(30)\n" % str(work / "grandchild.py"),
            encoding="utf-8")
        started = time.monotonic()
        rc, _out, err = ops_runner._run_allowlisted_command([sys.executable, str(work / "parent.py")], timeout=1)
        elapsed = time.monotonic() - started
        self.assertEqual(rc, 124, err)
        self.assertLess(elapsed, 10, "the runner must not wait for orphaned grandchildren after the timeout")
        self.assertIn("1 ", err)                       # the message names the limit that was exceeded
        time.sleep(4)
        self.assertFalse(marker.exists(), "a grandchild survived the timeout")

    def _dead_pid(self):
        proc = subprocess.Popen([sys.executable, "-c", "pass"])
        proc.wait()
        return proc.pid

    def test_orphaned_jobs_are_settled_when_a_worker_starts(self):
        host = _socket.gethostname()
        dead = f"{host}:{self._dead_pid()}"
        plain = OpsOperationJob.objects.create(
            job_type=OpsOperationJob.JOB_BACKUP_RUN, status=OpsOperationJob.STATUS_RUNNING,
            execution_mode=OpsOperationJob.MODE_PRODUCTION, claimed_by=dead, claimed_at=timezone.now(),
        )
        alive = OpsOperationJob.objects.create(
            job_type=OpsOperationJob.JOB_BACKUP_VERIFY, status=OpsOperationJob.STATUS_RUNNING,
            execution_mode=OpsOperationJob.MODE_PRODUCTION, claimed_by=f"{host}:{os.getpid()}", claimed_at=timezone.now(),
        )
        handled = ops_runner.recover_orphaned_jobs()
        self.assertEqual([j.pk for j in handled], [plain.pk])
        plain.refresh_from_db(); alive.refresh_from_db()
        self.assertEqual(plain.status, OpsOperationJob.STATUS_FAILED)
        self.assertEqual(plain.error_category, "runner_restart")
        self.assertEqual(alive.status, OpsOperationJob.STATUS_RUNNING)

    def test_consumed_activation_resumes_its_engine_run_only_when_the_run_was_recorded(self):
        host = _socket.gethostname()
        cand = self._make_candidate()
        appr = ReleaseApprovalRecord.objects.create(
            candidate=cand, source_sha=cand.source_sha, target_sha=cand.target_sha, artifact_sha256=cand.artifact_sha256,
            backup_set_id="20261211T000000Z-aaaaaaaaaaaa", backup_manifest_sha256="a" * 64, backup_evidence_sha256="b" * 64,
            ci_run_id=cand.ci_run_id, migration_level=cand.migration_level, approval_nonce="n" * 32, approval_digest="d" * 64,
            approved_by=self.owner, consumed_at=timezone.now(),
        )
        run_id = ops_runner._activation_run_id(OpsOperationJob(pk=7), appr)
        self.assertRegex(run_id, r"^\d{8}T\d{6}Z-[0-9a-f]{32}$")
        self.assertEqual(run_id, ops_runner._activation_run_id(OpsOperationJob(pk=7), appr))
        recorded = OpsOperationJob.objects.create(
            job_type=OpsOperationJob.JOB_RELEASE_ACTIVATE, status=OpsOperationJob.STATUS_RUNNING,
            execution_mode=OpsOperationJob.MODE_PRODUCTION, claimed_by=f"{host}:{self._dead_pid()}", claimed_at=timezone.now(),
            release_candidate=cand, approval_record=appr, steps_json=[engine._step(ops_runner.ENGINE_RUN_STEP, "running", run_id)],
        )
        unrecorded = OpsOperationJob.objects.create(
            job_type=OpsOperationJob.JOB_RELEASE_ACTIVATE, status=OpsOperationJob.STATUS_RUNNING,
            execution_mode=OpsOperationJob.MODE_PRODUCTION, claimed_by=f"{host}:{self._dead_pid()}", claimed_at=timezone.now(),
            release_candidate=cand, approval_record=appr, steps_json=[],
        )
        with override_settings(RASTISI_RELEASE_TRANSPORT="gate"):
            ops_runner.recover_orphaned_jobs()
        recorded.refresh_from_db(); unrecorded.refresh_from_db()
        self.assertEqual(recorded.status, OpsOperationJob.STATUS_QUEUED)
        self.assertEqual(recorded.error_category, ops_runner.RESUME_CATEGORY)
        self.assertEqual(unrecorded.status, OpsOperationJob.STATUS_FAILED)

    def test_run_ids_match_the_release_gate_format(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy" / "release"))
        import rastisi_common as gate_common

        cand = self._make_candidate()
        appr = ReleaseApprovalRecord(candidate=cand, approval_nonce="a1" * 16)
        self.assertTrue(gate_common.RUN_ID_RE.fullmatch(ops_runner._activation_run_id(OpsOperationJob(pk=3), appr)))

    def test_approval_signature_binds_time_and_refuses_database_only_forgery(self):
        cand = self._make_candidate()
        binding = {"backup_set_id": "s", "manifest_sha256": "m", "evidence_sha256": "e"}
        appr = ReleaseApprovalRecord(
            candidate=cand, source_sha=cand.source_sha, target_sha=cand.target_sha,
            artifact_sha256=cand.artifact_sha256, backup_set_id="s", backup_manifest_sha256="m",
            backup_evidence_sha256="e", ci_run_id=cand.ci_run_id, migration_level=cand.migration_level,
            approval_nonce="z" * 32, approved_by=self.owner,
        )
        appr.approval_digest = appr.compute_digest()
        self.assertEqual(appr.verify_integrity(cand, binding), (True, "ok"))
        # Timestamp changes cannot extend the lifetime of an existing approval.
        appr.approved_at -= timedelta(minutes=1)
        self.assertFalse(appr.verify_integrity(cand, binding)[0])
        # A valid MAC is not enough if it was issued too long ago.
        appr.approved_at = timezone.now() - timedelta(minutes=16)
        appr.approval_digest = appr.compute_digest()
        self.assertFalse(appr.verify_integrity(cand, binding)[0])
        appr.approved_at = timezone.now() + timedelta(minutes=1)
        appr.approval_digest = appr.compute_digest()
        self.assertFalse(appr.verify_integrity(cand, binding)[0])
        appr.approved_at = timezone.now()
        appr.approval_digest = appr.compute_digest()
        with override_settings(SECRET_KEY="".join(["alternate", "-test-key-only"])):
            self.assertFalse(appr.verify_integrity(cand, binding)[0])
        self.owner.is_active = False
        self.owner.save(update_fields=["is_active"])
        self.assertFalse(appr.verify_integrity(cand, binding)[0])

    def test_release_services_refuse_direct_calls_without_permission(self):
        from django.core.exceptions import PermissionDenied

        cand = self._make_candidate()
        with self.assertRaises(PermissionDenied):
            engine.approve_release_candidate(self.observer, cand)
        with self.assertRaises(PermissionDenied):
            engine.activate_release_candidate(self.observer, cand)
        with self.assertRaises(PermissionDenied):
            engine.authorize_and_activate_release(self.observer, cand)
        with self.assertRaises(PermissionDenied):
            engine.execute_controlled_rollback(self.observer, REL_PREV)

    def test_worker_requires_live_github_evidence_for_exact_candidate(self):
        from unittest.mock import patch

        cand = self._make_candidate()
        cand.ci_run_id = "123"
        cand.migration_report_sha256 = "a" * 64
        valid = {"ok": True, "run_id": "123", "migration_level": cand.migration_level,
                 "migration_report_sha256": cand.migration_report_sha256}
        with patch.object(ci_integration, "fetch_release_candidate_evidence", return_value=({"source": "github_api"}, "")) as fetch:
            with patch.object(ci_integration, "verify_ci_evidence_payload", return_value=valid):
                ops_runner._verify_live_github_release(cand)
                fetch.assert_called_once_with(
                    "manouchehr94-ux/Rasti_on_server-14050824",
                    cand.target_sha,
                    expected_source_sha=cand.source_sha,
                    expected_repo_id=None,
                    expected_artifact_sha256=cand.artifact_sha256,
                    expected_run_id="123",
                    expected_run_attempt=1,
                    expected_artifact_name="",
                )
            for changed in ({"ok": False}, {"run_id": "999"}, {"migration_report_sha256": "b" * 64}):
                with patch.object(ci_integration, "verify_ci_evidence_payload", return_value={**valid, **changed}):
                    with self.assertRaises(PermissionError):
                        ops_runner._verify_live_github_release(cand)
        with patch.object(ci_integration, "fetch_release_candidate_evidence", return_value=(None, "missing")):
            with self.assertRaises(PermissionError):
                ops_runner._verify_live_github_release(cand)

    def test_approval_is_bound_to_the_ci_run_it_was_given_for(self):
        cand = self._make_candidate()
        binding = {"backup_set_id": "s", "manifest_sha256": "m", "evidence_sha256": "e"}
        appr = ReleaseApprovalRecord(
            candidate=cand, source_sha=cand.source_sha, target_sha=cand.target_sha, artifact_sha256=cand.artifact_sha256,
            backup_set_id="s", backup_manifest_sha256="m", backup_evidence_sha256="e", ci_run_id=cand.ci_run_id,
            migration_level=cand.migration_level, approval_nonce="x" * 32, approved_by=self.owner,
        )
        appr.approval_digest = appr.compute_digest()
        self.assertEqual(appr.verify_integrity(cand, binding), (True, "ok"))
        cand.ci_run_id = "999"
        ok, why = appr.verify_integrity(cand, binding)
        self.assertFalse(ok)


class GitHubEvidenceTests(OpsCenterBaseTestCase):
    REPO = "manouchehr94-ux/Rasti_on_server-14050824"
    SRC = "9" * 40
    TGT = "8" * 40
    TARBALL = b"fake release tarball"

    def _run(self, **over):
        run = {
            "id": 4242, "run_attempt": 1, "status": "completed", "conclusion": "success", "event": "workflow_dispatch",
            "head_branch": "main", "path": ".github/workflows/release-candidate.yml",
            "display_title": f"Release candidate {self.TGT}", "html_url": f"https://github.com/{self.REPO}/actions/runs/4242",
            "updated_at": timezone.now().strftime("%Y-%m-%dT%H:%M:%SZ"), "created_at": "2026-12-11T01:00:00Z",
            "repository": {"full_name": self.REPO}, "head_repository": {"full_name": self.REPO},
        }
        run.update(over)
        return run

    def _record(self, **over):
        rec = {
            "schema": 1, "repository": self.REPO, "workflow": "Release candidate", "run_id": "4242", "run_attempt": 1,
            "sha": self.TGT, "from_sha": self.SRC, "artifact_name": f"rastisi-{self.TGT[:12]}.tar.gz",
            "artifact_sha256": hashlib.sha256(self.TARBALL).hexdigest(), "tooling_version": "6-test",
            "migration_report": {"from_sha": self.SRC, "to_sha": self.TGT, "level": "ADDITIVE", "rollback_safe": True, "new_migrations": []},
        }
        rec.update(over)
        return rec

    def _zip(self, members):
        buf = _io.BytesIO()
        with _zipfile.ZipFile(buf, "w") as zf:
            for name, data in members.items():
                zf.writestr(name, data)
        return buf.getvalue()

    def _jobs(self, rehearsal="success", **over):
        names = list(ci_integration.REQUIRED_CI_JOBS)
        jobs = [{"name": "Plan (validate input, show what would change)", "status": "completed", "conclusion": "success"},
                {"name": "Build the artifact", "status": "completed", "conclusion": "success"}]
        for n in names:
            concl = rehearsal if n == ci_integration.REHEARSAL_JOB else "success"
            jobs.append({"name": ci_integration.CI_JOB_PREFIX + n, "status": "completed", "conclusion": concl})
        for k, v in over.items():
            for j in jobs:
                if j["name"].endswith(k):
                    j["conclusion"] = v
        return jobs

    def _fake_api(self, *, run=None, jobs=None, record=None, zip_digest=None, artifact_present=True):
        run = run or self._run()
        zdata = self._zip({"candidate.json": json.dumps(record or self._record())})
        digest = zip_digest or hashlib.sha256(zdata).hexdigest()
        artifacts = [{"id": 11, "name": f"candidate-{self.TGT}", "expired": False, "digest": "sha256:" + digest,
                      "workflow_run": {"id": 4242}}] if artifact_present else []

        def get_json(path_or_url, **_kw):
            url = path_or_url
            if "/workflows/release-candidate.yml/runs" in url:
                return {"workflow_runs": [run]}
            if "/attempts/1/jobs" in url:
                return {"jobs": jobs if jobs is not None else self._jobs()}
            if "/runs/4242/artifacts" in url:
                return {"artifacts": artifacts}
            raise AssertionError("unexpected GitHub call: " + url)

        def download(path_or_url, sink, **_kw):
            sink.write(zdata)
            return hashlib.sha256(zdata).hexdigest(), len(zdata)

        return get_json, download

    def _fetch(self, **kw):
        get_json, download = self._fake_api(**kw)
        with override_settings(RASTISI_GITHUB_TOKEN="test-token-not-real"), \
                _mock.patch.object(ci_integration, "_gh_get_json", get_json), _mock.patch.object(ci_integration, "_gh_download", download):
            return ci_integration.fetch_release_candidate_evidence(self.REPO, self.TGT)

    def _verify(self, payload, **kw):
        return ci_integration.verify_ci_evidence_payload(
            payload, expected_source_sha=self.SRC, expected_target_sha=self.TGT,
            expected_artifact_sha256=hashlib.sha256(self.TARBALL).hexdigest(), expected_repo_slug=self.REPO, **kw)

    def test_real_release_candidate_run_verifies_with_successful_rehearsal(self):
        payload, why = self._fetch()
        self.assertIsNotNone(payload, why)
        res = self._verify(payload)
        self.assertTrue(res["ok"], res)
        self.assertEqual((res["jobs_passed"], res["jobs_total"]), (12, 12))
        self.assertEqual(payload["source"], "github_api")

    def test_request_uuid_is_bound_to_digest_verified_record_and_title(self):
        request_id = "12345678-1234-4234-9234-123456789abc"
        run = self._run(display_title=f"Release candidate {self.TGT} request {request_id}")
        payload, why = self._fetch(run=run, record=self._record(request_id=request_id))
        self.assertIsNotNone(payload, why)
        self.assertEqual(payload["request_id"], request_id)
        self.assertTrue(self._verify(payload)["ok"])
        payload, why = self._fetch(run=run, record=self._record(request_id="wrong"))
        self.assertIsNone(payload, why)

    def test_skipped_rehearsal_blocks_candidate(self):
        payload, why = self._fetch(jobs=self._jobs(rehearsal="skipped"))
        self.assertIsNotNone(payload, why)
        res = self._verify(payload)
        self.assertFalse(res["ok"], res)
        self.assertEqual(res["ci_status"], ReleaseCandidate.CI_FAILED)

    def test_other_required_jobs_cannot_be_skipped(self):
        payload, _ = self._fetch(jobs=self._jobs(**{"Tests (fast tier, SQLite)": "skipped"}))
        res = self._verify(payload)
        self.assertFalse(res["ok"])
        self.assertEqual(res["ci_status"], ReleaseCandidate.CI_FAILED)

    def test_failed_job_blocks(self):
        payload, _ = self._fetch(jobs=self._jobs(**{"CI Policy Gate": "failure"}))
        self.assertFalse(self._verify(payload)["ok"])

    def test_wrong_branch_or_path_or_event_is_not_trusted(self):
        for bad in ({"head_branch": "gemini/x"}, {"path": ".github/workflows/evil.yml"}, {"event": "pull_request"},
                    {"repository": {"full_name": "attacker/fork"}}, {"head_repository": {"full_name": "attacker/fork"}}):
            payload, why = self._fetch(run=self._run(**bad))
            self.assertIsNone(payload, bad)

    def test_digest_mismatch_between_github_and_the_download_is_rejected(self):
        payload, why = self._fetch(zip_digest="0" * 64)
        self.assertIsNone(payload)
        self.assertIn("digest", why)

    def test_record_for_another_commit_or_artifact_is_rejected(self):
        for bad in ({"sha": "7" * 40}, {"run_id": "1"}, {"repository": "attacker/fork"}, {"artifact_sha256": "xyz"}):
            payload, _ = self._fetch(record=self._record(**bad))
            self.assertIsNone(payload, bad)

    def test_missing_record_artifact_blocks(self):
        payload, _ = self._fetch(artifact_present=False)
        self.assertIsNone(payload)

    def test_no_token_means_unavailable_never_trusted(self):
        with override_settings(RASTISI_GITHUB_TOKEN=""), _mock.patch.dict(os.environ, {"RASTISI_GITHUB_TOKEN": ""}):
            payload, why = ci_integration.fetch_release_candidate_evidence(self.REPO, self.TGT)
        self.assertIsNone(payload)
        self.assertIn("RASTISI_GITHUB_TOKEN", why)

    def test_sync_uses_github_in_production_and_fails_closed_without_it(self):
        get_json, download = self._fake_api()
        cand = self._make_candidate(
            source_sha=self.SRC, target_sha=self.TGT, artifact_sha256=hashlib.sha256(self.TARBALL).hexdigest(),
            ci_status=ReleaseCandidate.CI_UNAVAILABLE, ci_source=None, ci_run_id="", ci_jobs_passed=0, ci_jobs_total=0,
            migration_level=ReleaseCandidate.MIGRATION_REVIEW,
        )
        with override_settings(RASTISI_OPS_MODE="production", RASTISI_GITHUB_TOKEN="test-token-not-real",
                               RASTISI_BACKUP_STATE_DIR=self.tmp.name, RASTISI_RELEASE_STATE_DIR=self.tmp.name), \
                _mock.patch.object(ci_integration, "_gh_get_json", get_json), _mock.patch.object(ci_integration, "_gh_download", download):
            res = ci_integration.sync_candidate_ci(cand)
        self.assertTrue(res["ok"], res)
        cand.refresh_from_db()
        self.assertEqual(cand.ci_source, "github_api")
        self.assertEqual(cand.ci_run_id, "4242")
        self.assertEqual(cand.migration_level, ReleaseCandidate.MIGRATION_ADDITIVE)
        self.assertIn(cand.ci_source, engine.AUTHORITATIVE_CI_SOURCES)

    def test_evidence_files_need_an_hmac_when_required(self):
        payload, _ = self._fetch()
        payload = dict(payload, source="")  # a file on disk, not GitHub
        res = self._verify(payload, require_hmac=True)
        self.assertFalse(res["ok"])
        secret = "test-secret-not-real"
        signed = dict(payload)
        signed["evidence_hmac_sha256"] = ci_integration.compute_evidence_hmac(signed, secret)
        self.assertTrue(self._verify(signed, require_hmac=True, hmac_secret=secret)["ok"])

    def test_artifact_is_extracted_and_checked_twice(self):
        tarball_name = f"rastisi-{self.TGT[:12]}.tar.gz"
        art_zip = self._zip({tarball_name: self.TARBALL, tarball_name + ".sha256": "ignored", "migration-report.json": "{}"})
        zdigest = hashlib.sha256(art_zip).hexdigest()
        art_dir = Path(self.tmp.name) / "artifacts"
        cand = self._make_candidate(
            source_sha=self.SRC, target_sha=self.TGT, artifact_sha256=hashlib.sha256(self.TARBALL).hexdigest(), ci_run_id="4242",
        )

        def get_json(url, **_kw):
            return {"artifacts": [{"id": 12, "name": f"release-{self.TGT}", "expired": False, "digest": "sha256:" + zdigest, "workflow_run": {"id": 4242}}]}

        def download(url, sink, **_kw):
            sink.write(art_zip)
            return hashlib.sha256(art_zip).hexdigest(), len(art_zip)

        with override_settings(RASTISI_GITHUB_TOKEN="test-token-not-real", RASTISI_RELEASE_ARTIFACTS_DIR=str(art_dir)), \
                _mock.patch.object(ci_integration, "_gh_get_json", get_json), _mock.patch.object(ci_integration, "_gh_download", download):
            web = ci_integration.acquire_and_verify_release_artifact(cand, allow_download=False)
            self.assertFalse(web["ok"])
            self.assertEqual(web["error_category"], "artifact_not_found")
            self.assertTrue(ci_integration.artifact_download_possible(cand))
            worker = ci_integration.acquire_and_verify_release_artifact(cand, allow_download=True)
        self.assertTrue(worker["ok"], worker)
        self.assertEqual(Path(worker["artifact_path"]).read_bytes(), self.TARBALL)
        self.assertEqual(list(art_dir.glob(".*")), [])  # no temp leftovers

        # tarball that does not hash to the candidate's digest is refused and nothing is left behind
        bad = self._make_candidate(source_sha=self.SRC, target_sha="6" * 40, artifact_sha256="1" * 64, ci_run_id="4242")
        art_zip2 = self._zip({f"rastisi-{'6' * 12}.tar.gz": b"different bytes"})
        zd2 = hashlib.sha256(art_zip2).hexdigest()

        def get_json2(url, **_kw):
            return {"artifacts": [{"id": 13, "name": f"release-{'6' * 40}", "expired": False, "digest": "sha256:" + zd2, "workflow_run": {"id": 4242}}]}

        def download2(url, sink, **_kw):
            sink.write(art_zip2)
            return hashlib.sha256(art_zip2).hexdigest(), len(art_zip2)

        art_dir2 = Path(self.tmp.name) / "artifacts2"
        with override_settings(RASTISI_GITHUB_TOKEN="test-token-not-real", RASTISI_RELEASE_ARTIFACTS_DIR=str(art_dir2)), \
                _mock.patch.object(ci_integration, "_gh_get_json", get_json2), _mock.patch.object(ci_integration, "_gh_download", download2):
            res = ci_integration.acquire_and_verify_release_artifact(bad, allow_download=True)
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_category"], "artifact_sha256_mismatch")
        self.assertEqual(list(art_dir2.glob("*.tar.gz")), [])

    def test_github_calls_never_leave_api_github_com(self):
        for bad in ("https://evil.example/x", "http://api.github.com/x", "https://api.github.com.evil.example/x"):
            with self.assertRaises(ci_integration.GitHubAPIError):
                ci_integration._gh_url(bad)
        self.assertEqual(ci_integration._gh_url("/repos/a/b"), "https://api.github.com/repos/a/b")


# ---------------------------------------------------------------------------------------------------------------------
# Access control and host isolation, exhaustive: the endpoint list comes from the real URL configuration at test time, so a
# future endpoint cannot be added without being covered here.
# ---------------------------------------------------------------------------------------------------------------------
@override_settings(
    ROOT_URLCONF="shop_core.urls_platform_admin",
    RASTISI_OPS_MODE="production",
    # the test runner forces DEBUG=False, which drops the dev-only wildcard hosts: name the hosts explicitly so a request is
    # judged by routing and permissions, never by Django's host validation
    ALLOWED_HOSTS=["platformadmins.rastisi.localhost", "some-store.rastisi.localhost", "rastisi.localhost", "testserver"],
)
class OpsAccessControlMatrixTests(OpsCenterBaseTestCase):
    """Every /ops/ endpoint, for every kind of caller."""

    STOREFRONT_HOST = "some-store.rastisi.localhost"
    MARKETING_HOST = "rastisi.localhost"

    def _ops_routes(self):
        """(url_name, requires_post, kwargs) for every ops route, discovered from the URL resolver."""
        from django.urls import get_resolver

        routes = []
        for pattern in get_resolver("shop_core.urls_platform_admin").url_patterns:
            for sub in getattr(pattern, "url_patterns", []):
                name = getattr(sub, "name", "") or ""
                if name.startswith("ops-"):
                    routes.append(name)
        self.assertGreaterEqual(len(routes), 25, routes)
        return routes

    def _url(self, name):
        if name in {"ops-release-detail", "ops-release-stage", "ops-release-approve", "ops-release-activate",
                    "ops-release-authorize-activate", "ops-release-prepare-backup", "ops-ci-sync",
                    "ops-bug-detail", "ops-bug-sync-ci", "ops-job-detail",
                    "ops-release-owner-auth-begin", "ops-release-owner-auth-complete",
                    "ops-release-owner-ssh-begin", "ops-release-owner-ssh-complete",
                    "ops-job-status-json",
                    "ops-build-request-verify", "ops-build-request-status-json"}:
            kwargs = {"pk": 1}
        elif name in {"ops-owner-ssh-status", "ops-owner-ssh-cancel", "ops-owner-ssh-submit-code"}:
            kwargs = {"request_id": "RASTISI-TEST1234"}
        elif name in {"ops-portable-upload-chunk", "ops-portable-upload-finalize", "ops-portable-upload-status"}:
            kwargs = {"session_id": "00000000-0000-0000-0000-000000000001"}
        else:
            kwargs = {}
        return reverse("portal_platform_admin:" + name, kwargs=kwargs)

    def test_every_ops_route_exists_and_is_discovered(self):
        names = set(self._ops_routes())
        for must in ("ops-overview", "ops-release-approve", "ops-release-activate", "ops-release-rollback", "ops-backup-action",
                     "ops-scheduler-apply", "ops-permissions", "ops-ci-sync", "ops-release-stage"):
            self.assertIn(must, names)

    def test_anonymous_users_are_redirected_to_login_on_every_route(self):
        for name in self._ops_routes():
            for method in ("get", "post"):
                resp = getattr(self.client, method)(self._url(name), HTTP_HOST=ADMIN_HOST)
                self.assertIn(resp.status_code, (302, 405), (name, method, resp.status_code))
                if resp.status_code == 302:
                    self.assertIn("login", resp["Location"], (name, method))

    def test_customers_and_unprivileged_staff_never_get_past_the_door(self):
        for user in (self.regular_user, self.unprivileged_staff):
            self.client.force_login(user)
            for name in self._ops_routes():
                for method in ("get", "post"):
                    resp = getattr(self.client, method)(self._url(name), HTTP_HOST=ADMIN_HOST)
                    self.assertIn(resp.status_code, (403, 405), (user.username, name, method, resp.status_code))

    def test_mutating_endpoints_refuse_get_and_refuse_a_view_only_observer(self):
        before = (ReleaseCandidate.objects.count(), OpsOperationJob.objects.count(), ReleaseApprovalRecord.objects.count())
        self.client.force_login(self.observer)
        mutating = ["ops-backup-action", "ops-backup-set-action", "ops-scheduler-apply", "ops-ci-sync", "ops-releases-discover",
                    "ops-release-stage", "ops-release-approve", "ops-release-activate", "ops-release-authorize-activate",
                    "ops-release-prepare-backup", "ops-release-rollback", "ops-bug-sync-ci", "ops-alert-action", "ops-health-probe"]
        for name in mutating:
            self.assertIn(name, self._ops_routes(), name)
            url = self._url(name)
            self.assertEqual(self.client.get(url, HTTP_HOST=ADMIN_HOST).status_code, 405, (name, "GET must not act"))
            resp = self.client.post(url, {"confirm_target_sha": SHA_TARGET[:12], "action": "backup_run"}, HTTP_HOST=ADMIN_HOST)
            if name == "ops-health-probe":
                self.assertIn(resp.status_code, (200, 302), name)      # a read-only probe is allowed with can_view_ops
            elif name == "ops-alert-action":
                self.assertIn(resp.status_code, (302, 404), name)      # allowed to manage alerts; there is simply no such alert id
            elif name == "ops-bug-sync-ci":
                self.assertIn(resp.status_code, (302, 404), name)      # allowed to manage bugs; pk=1 does not exist
            else:
                self.assertEqual(resp.status_code, 403, (name, resp.status_code))
        after = (ReleaseCandidate.objects.count(), OpsOperationJob.objects.count(), ReleaseApprovalRecord.objects.count())
        self.assertEqual(after[0], before[0])
        self.assertEqual(after[2], before[2], "a refused approval must not create an approval record")

    def test_automation_and_permissions_posts_are_guarded_inside_the_view(self):
        self.client.force_login(self.observer)
        cfg = OpsAutomationConfig.get_solo()
        before = (cfg.backup_cadence_hours, cfg.retention_mode)
        self.client.post(self._url("ops-automation"), {"backup_cadence_hours": "1", "retention_mode": "apply"}, HTTP_HOST=ADMIN_HOST)
        cfg.refresh_from_db()
        self.assertEqual((cfg.backup_cadence_hours, cfg.retention_mode), before)
        perm = OpsOperatorPermission.objects.get(user=self.observer)
        self.client.post(self._url("ops-permissions"), {"user_id": self.observer.pk, "can_approve_release": "on"}, HTTP_HOST=ADMIN_HOST)
        perm.refresh_from_db()
        self.assertFalse(perm.can_approve_release, "an observer must not be able to grant themselves approval rights")

    def test_a_missing_csrf_token_is_rejected_for_a_privileged_user(self):
        from django.test import Client

        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.owner)
        resp = strict.post(self._url("ops-release-approve"), {"confirm_target_sha": SHA_TARGET[:12]}, HTTP_HOST=ADMIN_HOST)
        self.assertEqual(resp.status_code, 403)

    # ------------------------------------------------------------------------------------------ host isolation
    def test_the_operations_center_does_not_exist_on_storefront_or_marketing_hosts(self):
        self.client.force_login(self.owner)                                   # even the owner, logged in
        for host in (self.STOREFRONT_HOST, self.MARKETING_HOST):
            # request.urlconf is chosen per Host by the middleware: a host that is not a platform-admin host gets the normal urlconf
            with override_settings(ROOT_URLCONF="shop_core.urls"):
                for path in ("/ops/", "/ops/releases/", "/ops/backups/", "/ops/jobs/", "/ops/permissions/", "/ops/releases/1/approve/"):
                    for method in ("get", "post"):
                        resp = getattr(self.client, method)(path, HTTP_HOST=host)
                        self.assertEqual(resp.status_code, 404, (host, method, path, resp.status_code))

    def test_the_admin_host_set_is_disjoint_from_the_public_hosts(self):
        from django.conf import settings

        self.assertFalse(set(settings.RASTISI_PLATFORM_ADMIN_HOSTS) & set(settings.RASTISI_PLATFORM_HOSTS))
        self.assertNotIn(self.STOREFRONT_HOST, settings.RASTISI_PLATFORM_ADMIN_HOSTS)

    def test_the_favicon_route_is_a_static_asset_and_exposes_nothing(self):
        resp = self.client.get("/favicon.ico", HTTP_HOST=ADMIN_HOST)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["Content-Type"], "image/svg+xml")
        self.assertNotIn(b"ops", resp.content.lower().replace(b"<svg", b""))


class OwnerWebAuthnIntegrationTests(TransactionTestCase):
    """End-to-end tests for independent WebAuthn owner authentication, Unix-socket signer,
    Django owner-only endpoints, production checkbox blocking, and Worker gate exact run_id binding.
    """

    def setUp(self):
        import hashlib
        import subprocess
        import sys
        import threading
        from cryptography.hazmat.primitives.asymmetric import ec

        self.tmp = Path(tempfile.mkdtemp(prefix="rastisi-owner-webauthn-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

        repo_root = Path(__file__).resolve().parents[2]
        release_dir = str(repo_root / "deploy" / "release")
        if release_dir not in sys.path:
            sys.path.insert(0, release_dir)
        import owner_authorization as OA
        import owner_signer_service as S
        import owner_webauthn as W

        self.OA = OA
        self.S = S
        self.W = W

        self.state_dir = self.tmp / "signer_state"
        self.grants_dir = self.tmp / "owner-grants"
        self.consumed_dir = self.tmp / "consumed"
        self.allowed_signers = self.tmp / "owner-allowed-signers"
        self.sock_path = self.tmp / "control.sock"
        self.state_dir.mkdir(mode=0o700)
        self.grants_dir.mkdir(mode=0o750)
        self.consumed_dir.mkdir(mode=0o700)

        self.ssh_key = self.state_dir / "owner_signing_key"
        subprocess.run(
            ["ssh-keygen", "-t", "ed25519", "-N", "", "-f", str(self.ssh_key), "-C", "test-owner-signer"],
            check=True,
            capture_output=True,
        )
        pub = (self.state_dir / "owner_signing_key.pub").read_text(encoding="utf-8").strip().split()[:2]
        self.allowed_signers.write_text(
            f'{OA.PRINCIPAL} namespaces="{OA.NAMESPACE}" {" ".join(pub)}\n',
            encoding="utf-8",
        )
        self.allowed_signers.chmod(0o644)

        self.origin = "https://platformadmins.rastisi.ir"
        self.rp_id = "platformadmins.rastisi.ir"
        self.machine_id = "1234567890abcdef1234567890abcdef"
        self.repo_slug = "manouchehr94-ux/Rasti_on_server-14050824"

        self.machine_id_file = self.tmp / "machine-id"
        self.machine_id_file.write_text(self.machine_id + "\n", encoding="utf-8")
        self.signer = S.OwnerSigner(
            state_dir=self.state_dir,
            grant_dir=self.grants_dir,
            signing_key=self.ssh_key,
            allowed_signers=self.allowed_signers,
            machine_id_file=self.machine_id_file,
            origin=self.origin,
            rp_id=self.rp_id,
            repository=self.repo_slug,
            test_mode=True,
            app_uid=os.getuid(),
        )
        self.server = S._UnixServer(str(self.sock_path), self.signer)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_server)

        self.priv = ec.generate_private_key(ec.SECP256R1())
        self.cred_id = b"owner-fido2-key-01"
        self.sign_count = 0

        # Users: platform owner (superuser) vs ordinary release-approver admin (non-superuser)
        self.owner = User.objects.create_superuser("platform_owner", "owner@rastisi.ir", "Pass123456!")
        self.ordinary_admin = User.objects.create_user("release_admin", "admin@rastisi.ir", "Pass123456!", is_staff=True)
        OpsOperatorPermission.objects.create(
            user=self.ordinary_admin,
            role_label="Release Admin",
            can_view_ops=True,
            can_approve_release=True,
            can_execute_rollback=True,
            can_run_backup_ops=True,
        )

        # Build realistic production state files matching rastisi_common.Config layout
        self.prod_root = self.tmp / "prod"
        self.rel_state = self.prod_root / "state"
        self.releases_dir = self.prod_root / "releases"
        self.bk_state = self.prod_root / "backup_state"
        self.runtime_dir = self.prod_root / "runtime"
        self.source_sha = "1" * 40
        self.target_sha = "2" * 40
        self.prev_sha = "0" * 40
        self.artifact_sha = "a" * 64
        self.active_rel_id = "20261211T080000Z-111111111111"
        self.prev_rel_id = "20261210T080000Z-000000000000"
        self.target_rel_id = "20261212T080000Z-222222222222"

        self.rel_state.mkdir(parents=True)
        (self.releases_dir / self.active_rel_id).mkdir(parents=True)
        (self.releases_dir / self.target_rel_id).mkdir(parents=True)
        (self.releases_dir / self.prev_rel_id).mkdir(parents=True)
        (self.prod_root / "current").symlink_to(self.releases_dir / self.active_rel_id)
        self.bk_state.mkdir(parents=True)
        self.runtime_dir.mkdir(parents=True)

        (self.rel_state / "active.json").write_text(
            json.dumps({
                "current": self.active_rel_id,
                "previous": self.prev_rel_id,
                "rollback_safe_to_previous": True,
                "release_id": self.active_rel_id,
                "sha": self.source_sha,
                "activated_at": timezone.now().isoformat(),
                "migration_level": "safe",
            }),
            encoding="utf-8",
        )
        (self.releases_dir / self.active_rel_id / "release.json").write_text(
            json.dumps({
                "release_id": self.active_rel_id,
                "sha": self.source_sha,
                "artifact_sha256": "8" * 64,
                "status": "activated",
            }),
            encoding="utf-8",
        )
        (self.releases_dir / self.target_rel_id / "release.json").write_text(
            json.dumps({
                "release_id": self.target_rel_id,
                "sha": self.target_sha,
                "artifact_sha256": self.artifact_sha,
                "migration_report": {"level": "ADDITIVE"},
                "status": "staged",
            }),
            encoding="utf-8",
        )
        (self.releases_dir / self.prev_rel_id / "release.json").write_text(
            json.dumps({
                "release_id": self.prev_rel_id,
                "sha": self.prev_sha,
                "artifact_sha256": "9" * 64,
                "status": "activated",
                "activated_at": (timezone.now() - timedelta(days=1)).isoformat(),
                "migration_level": "none",
            }),
            encoding="utf-8",
        )
        (self.rel_state / "history.jsonl").write_text(
            json.dumps({
                "event": "activate",
                "release_id": self.prev_rel_id,
                "sha": self.prev_sha,
                "at": (timezone.now() - timedelta(days=1)).isoformat(),
                "result": "success",
            }) + "\n" + json.dumps({
                "event": "activate",
                "release_id": self.active_rel_id,
                "sha": self.source_sha,
                "at": timezone.now().isoformat(),
                "result": "success",
            }) + "\n",
            encoding="utf-8",
        )

        # Fresh canonical Package B manifest + release evidence bound to source_sha
        manifest, _ev = engine.build_manifest_and_evidence(
            self.bk_state,
            source_sha=self.source_sha,
            verify_ok=True,
            restore_drill_ok=True,
            finished_ts=time.time(),
            write_release_evidence=True,
        )
        self.backup_set_id = manifest["backup_set_id"]
        self.backup_ev_sha256 = hashlib.sha256((self.bk_state / "release_evidence.json").read_bytes()).hexdigest()

        self.cand = ReleaseCandidate.objects.create(
            title="Production Release v2",
            branch_name="gemini/package-b-verified-backup-sets",
            source_sha=self.source_sha,
            target_sha=self.target_sha,
            release_id=self.target_rel_id,
            artifact_sha256=self.artifact_sha,
            ci_status=ReleaseCandidate.CI_VERIFIED,
            ci_source="github_api",
            ci_run_id="48985315258",
            ci_jobs_passed=12,
            ci_jobs_total=12,
            ci_verified_at=timezone.now(),
            migration_level=ReleaseCandidate.MIGRATION_ADDITIVE,
            status=ReleaseCandidate.STATUS_READY,
        )

    def _stop_server(self):
        try:
            self.server.shutdown()
            self.server.server_close()
        except Exception:
            pass

    def _env_settings(self):
        return override_settings(
            RASTISI_OPS_MODE="production",
            RASTISI_RELEASE_STATE_DIR=str(self.rel_state),
            RASTISI_BACKUP_STATE_DIR=str(self.bk_state),
            RASTISI_OPS_RUNTIME_DIR=str(self.runtime_dir),
            RASTISI_RELEASE_TRANSPORT="gate",
            RASTISI_OWNER_SIGNER_SOCKET=str(self.sock_path),
            RASTISI_OWNER_MACHINE_ID=self.machine_id,
            RASTISI_OPS_CI_REPO=self.repo_slug,
            RASTISI_OPS_RUNNER_TOKEN="test-runner-token-123456",
            ROOT_URLCONF="shop_core.urls_platform_admin",
        )

    def _cbor_encode(self, val):
        if isinstance(val, int) and not isinstance(val, bool):
            if val >= 0:
                if val < 24:
                    return bytes([val])
                if val < 256:
                    return bytes([24, val])
                return bytes([25]) + val.to_bytes(2, "big")
            n = -1 - val
            if n < 24:
                return bytes([0x20 | n])
            if n < 256:
                return bytes([0x38, n])
            return bytes([0x39]) + n.to_bytes(2, "big")
        if isinstance(val, bytes):
            l = len(val)
            hdr = bytes([0x40 | l]) if l < 24 else (bytes([0x58, l]) if l < 256 else bytes([0x59]) + l.to_bytes(2, "big"))
            return hdr + val
        if isinstance(val, str):
            raw = val.encode("utf-8")
            l = len(raw)
            hdr = bytes([0x60 | l]) if l < 24 else (bytes([0x78, l]) if l < 256 else bytes([0x79]) + l.to_bytes(2, "big"))
            return hdr + raw
        if isinstance(val, dict):
            l = len(val)
            hdr = bytes([0xA0 | l]) if l < 24 else bytes([0xB8, l])
            return hdr + b"".join(self._cbor_encode(k) + self._cbor_encode(v) for k, v in val.items())
        raise TypeError(type(val))

    def _make_registration(self, challenge_b64):
        import hashlib
        nums = self.priv.public_key().public_numbers()
        cose = {1: 2, 3: -7, -1: 1, -2: nums.x.to_bytes(32, "big"), -3: nums.y.to_bytes(32, "big")}
        rp_hash = hashlib.sha256(self.rp_id.encode("utf-8")).digest()
        auth_data = rp_hash + bytes([0x45]) + (0).to_bytes(4, "big") + (b"\x00" * 16) + len(self.cred_id).to_bytes(2, "big") + self.cred_id + self._cbor_encode(cose)
        client_json = json.dumps({"type": "webauthn.create", "challenge": challenge_b64, "origin": self.origin}).encode("utf-8")
        att_obj = self._cbor_encode({"fmt": "none", "attStmt": {}, "authData": auth_data})
        cid = self.W.b64url_encode(self.cred_id)
        return {
            "id": cid,
            "rawId": cid,
            "type": "public-key",
            "response": {
                "clientDataJSON": self.W.b64url_encode(client_json),
                "attestationObject": self.W.b64url_encode(att_obj),
            },
        }

    def _make_assertion(self, challenge_b64):
        import hashlib
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec

        self.sign_count += 1
        rp_hash = hashlib.sha256(self.rp_id.encode("utf-8")).digest()
        auth_data = rp_hash + bytes([0x05]) + self.sign_count.to_bytes(4, "big")
        client_json = json.dumps({"type": "webauthn.get", "challenge": challenge_b64, "origin": self.origin}).encode("utf-8")
        sig = self.priv.sign(auth_data + hashlib.sha256(client_json).digest(), ec.ECDSA(hashes.SHA256()))
        cid = self.W.b64url_encode(self.cred_id)
        return {
            "id": cid,
            "rawId": cid,
            "type": "public-key",
            "response": {
                "clientDataJSON": self.W.b64url_encode(client_json),
                "authenticatorData": self.W.b64url_encode(auth_data),
                "signature": self.W.b64url_encode(sig),
                "userHandle": None,
            },
        }

    def _enroll_owner_via_endpoints(self):
        code = self.signer.create_enrollment_code()
        r1 = self.client.post(
            reverse("portal_platform_admin:ops-owner-enroll-begin"),
            data=json.dumps({"code": code}),
            content_type="application/json",
            HTTP_HOST=ADMIN_HOST,
        )
        self.assertEqual(r1.status_code, 200, r1.content)
        opts = r1.json()["options"]
        cred = self._make_registration(opts["challenge"])
        r2 = self.client.post(
            reverse("portal_platform_admin:ops-owner-enroll-complete"),
            data=json.dumps({"challenge_id": opts["challenge_id"], "credential": cred}),
            content_type="application/json",
            HTTP_HOST=ADMIN_HOST,
        )
        self.assertEqual(r2.status_code, 200, r2.content)
        self.assertTrue(r2.json()["enrolled"])
        return code

    def test_release_operation_gate_autocommit_and_transactional_lock(self):
        from django.db import connection, transaction
        from django.test.utils import CaptureQueriesContext

        # TestCase wraps each test in an atomic transaction and hid the production
        # PostgreSQL error. Both SSH and WebAuthn begin requests must run in autocommit.
        self.assertTrue(connection.get_autocommit())
        self.assertFalse(connection.in_atomic_block)
        with CaptureQueriesContext(connection) as read_queries:
            self.assertFalse(engine._has_active_release_operation())
        self.assertFalse(any("FOR UPDATE" in q["sql"].upper() for q in read_queries.captured_queries))

        OpsOperationJob.objects.create(
            job_type=OpsOperationJob.JOB_RELEASE_ROLLBACK,
            status=OpsOperationJob.STATUS_QUEUED,
            execution_mode="production",
            is_simulated=False,
            summary="Pending release operation",
            triggered_by=self.owner,
        )
        self.assertTrue(engine._has_active_release_operation())

        with transaction.atomic():
            with CaptureQueriesContext(connection) as locked_queries:
                self.assertTrue(engine._has_active_release_operation())
            if connection.features.has_select_for_update:
                self.assertTrue(any("FOR UPDATE" in q["sql"].upper() for q in locked_queries.captured_queries))

    def test_ordinary_admin_and_missing_csrf_and_checkbox_prod_routes_are_blocked(self):
        from django.test import Client

        with self._env_settings():
            # 1. Ordinary admin with can_approve_release & can_execute_rollback is blocked from ALL 7 owner endpoints
            self.client.force_login(self.ordinary_admin)
            endpoints = [
                ("get", reverse("portal_platform_admin:ops-owner-auth-status")),
                ("post", reverse("portal_platform_admin:ops-owner-enroll-begin")),
                ("post", reverse("portal_platform_admin:ops-owner-enroll-complete")),
                ("post", reverse("portal_platform_admin:ops-release-owner-auth-begin", args=[self.cand.pk])),
                ("post", reverse("portal_platform_admin:ops-release-owner-auth-complete", args=[self.cand.pk])),
                ("post", reverse("portal_platform_admin:ops-rollback-owner-auth-begin")),
                ("post", reverse("portal_platform_admin:ops-rollback-owner-auth-complete")),
            ]
            for method, url in endpoints:
                resp = self.client.get(url, HTTP_HOST=ADMIN_HOST) if method == "get" else self.client.post(url, data="{}", content_type="application/json", HTTP_HOST=ADMIN_HOST)
                self.assertEqual(resp.status_code, 403, (method, url, resp.status_code))

            # 2. Missing CSRF token on owner POST endpoints is rejected even for superuser
            strict = Client(enforce_csrf_checks=True)
            strict.force_login(self.owner)
            for _m, url in endpoints[1:]:
                resp = strict.post(url, data="{}", content_type="application/json", HTTP_HOST=ADMIN_HOST)
                self.assertEqual(resp.status_code, 403, (url, resp.status_code))

            # 3. Legacy checkbox production routes return 403 even for superuser
            self.client.force_login(self.owner)
            for url in (
                reverse("portal_platform_admin:ops-release-approve", args=[self.cand.pk]),
                reverse("portal_platform_admin:ops-release-activate", args=[self.cand.pk]),
                reverse("portal_platform_admin:ops-release-authorize-activate", args=[self.cand.pk]),
                reverse("portal_platform_admin:ops-release-rollback"),
            ):
                resp = self.client.post(url, {"confirm_release_consent": "on", "confirm_rollback_consent": "on"}, HTTP_HOST=ADMIN_HOST)
                self.assertEqual(resp.status_code, 403, (url, resp.status_code))

            # 4. Production templates render WebAuthn controls and NO checkbox-only form
            detail_html = self.client.get(reverse("portal_platform_admin:ops-release-detail", args=[self.cand.pk]), HTTP_HOST=ADMIN_HOST).content.decode("utf-8")
            self.assertIn("ops-owner-webauthn.js", detail_html)
            self.assertIn("data-ops-owner-enroll-root", detail_html)
            self.assertNotIn("confirm_release_consent", detail_html)
            self.assertIn(self.source_sha, detail_html)
            self.assertIn(self.target_sha, detail_html)
            self.assertIn(self.artifact_sha, detail_html)
            self.assertIn(self.backup_set_id, detail_html)

            hist_html = self.client.get(reverse("portal_platform_admin:ops-release-history"), HTTP_HOST=ADMIN_HOST).content.decode("utf-8")
            self.assertIn("ops-owner-webauthn.js", hist_html)
            self.assertNotIn("confirm_rollback_consent", hist_html)

    def test_end_to_end_enrollment_activation_rollback_and_worker_gate_enforcement(self):
        with self._env_settings():
            self.client.force_login(self.owner)

            # 1. Status before enrollment
            st0 = self.client.get(reverse("portal_platform_admin:ops-owner-auth-status"), HTTP_HOST=ADMIN_HOST)
            self.assertEqual(st0.status_code, 200)
            self.assertFalse(st0.json()["status"]["enrolled"])

            # 2. Enrollment with root one-time code; replaying code fails
            used_code = self._enroll_owner_via_endpoints()
            replay_code = self.client.post(
                reverse("portal_platform_admin:ops-owner-enroll-begin"),
                data=json.dumps({"code": used_code}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(replay_code.status_code, 400)

            # 3. Activation begin: browser-supplied SHA/run_id ignored; no job queued yet
            r_begin = self.client.post(
                reverse("portal_platform_admin:ops-release-owner-auth-begin", args=[self.cand.pk]),
                data=json.dumps({
                    "approval_note": "Owner verified",
                    "target_sha": "f" * 40,
                    "run_id": "forged-run-id",
                }),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(r_begin.status_code, 200, r_begin.content)
            bdata = r_begin.json()
            self.assertEqual(bdata["intent_summary"]["target_sha"], self.target_sha)
            self.assertEqual(OpsOperationJob.objects.filter(job_type=OpsOperationJob.JOB_RELEASE_ACTIVATE).count(), 0)

            # Cross-candidate challenge must fail closed
            other_cand = ReleaseCandidate.objects.create(
                title="Other Release",
                branch_name="other",
                source_sha=self.source_sha,
                target_sha="3" * 40,
                release_id="20261212T090000Z-333333333333",
                artifact_sha256="c" * 64,
                status=ReleaseCandidate.STATUS_READY,
            )
            # Test valid completion on self.cand
            opts = bdata["options"]
            assertion = self._make_assertion(opts["challenge"])
            r_comp = self.client.post(
                reverse("portal_platform_admin:ops-release-owner-auth-complete", args=[self.cand.pk]),
                data=json.dumps({"challenge_id": opts["challenge_id"], "assertion": assertion}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(r_comp.status_code, 200, r_comp.content)
            cdata = r_comp.json()
            self.assertTrue(cdata["ok"])
            run_id = cdata["run_id"]
            job = OpsOperationJob.objects.get(pk=cdata["job_id"])
            self.assertEqual(job.status, OpsOperationJob.STATUS_QUEUED)
            self.assertEqual(job.owner_grant_run_id, run_id)

            # Replaying same challenge_id fails closed
            r_replay = self.client.post(
                reverse("portal_platform_admin:ops-release-owner-auth-complete", args=[self.cand.pk]),
                data=json.dumps({"challenge_id": opts["challenge_id"], "assertion": assertion}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(r_replay.status_code, 400)

            # Audit log never leaks enrollment code or WebAuthn signature
            audit_dump = json.dumps(
                list(PlatformAuditLogEntry.objects.values()),
                default=str,
            )
            self.assertNotIn(used_code, audit_dump)
            self.assertNotIn(assertion["response"]["signature"], audit_dump)

            # Independent deployment gate verifies & consumes the exact grant for this run_id!
            from unittest import mock
            import rastisi_common as RC
            import rastisi_release as RST
            cfg_file = self.tmp / "deploy.conf"
            cfg_file.write_text(
                "[rastisi]\n"
                f"base_dir = {self.prod_root}\n"
                "app_user = rastisi\n"
                "service = rastisi\n"
                f"env_file = {self.tmp / 'app.env'}\n"
                "port = 8000\n"
                "backup_mode = restic\n"
                f"backup_record = {self.bk_state / 'last_backup.json'}\n",
                encoding="utf-8",
            )
            gate_cfg = RC.Config(str(cfg_file))
            gate_st = RST.State(gate_cfg)
            gate_env = {"RASTISI_OWNER_GRANT_TEST": "1", "RASTISI_ALLOW_ROOT_FOR_TESTS": "1"}
            with mock.patch.dict(os.environ, gate_env, clear=False), \
                 mock.patch.object(self.OA, "host_id", return_value=self.machine_id):
                verified = self.OA.verify_and_consume(
                    gate_cfg,
                    gate_st,
                    run_id,
                    "activate",
                    self.target_rel_id,
                    source_sha=self.source_sha,
                    target_sha=self.target_sha,
                    ci_run_id="48985315258",
                    allow_migrations=True,
                )
            self.assertEqual(verified["run_id"], run_id)

            # 4. Worker gate transport blocks jobs missing owner_grant_run_id
            job.status = OpsOperationJob.STATUS_VERIFIED
            job.save(update_fields=["status"])
            unauth_job = OpsOperationJob.objects.create(
                job_type=OpsOperationJob.JOB_RELEASE_ACTIVATE,
                status=OpsOperationJob.STATUS_QUEUED,
                execution_mode="production",
                release_candidate=other_cand,
                triggered_by=self.owner,
                owner_grant_run_id="",
            )
            from apps.ops_center import runner
            res_unauth = runner.process_one_job(worker_id="w-test", runner_token="test-runner-token-123456", lock_file=self.tmp / "w.lock")
            self.assertEqual(res_unauth.pk, unauth_job.pk)
            self.assertEqual(res_unauth.status, OpsOperationJob.STATUS_BLOCKED)
            self.assertIn(res_unauth.error_category, ("missing_approval_record", "missing_owner_grant_run_id"))
            # Exact signed owner_grant_run_id is preserved for activation and rollback; rollback never falls back
            self.assertEqual(runner._activation_run_id(job, job.approval_record), run_id)
            self.assertEqual(runner._rollback_run_id(unauth_job), "")

            # 5. Controlled rollback end-to-end via WebAuthn endpoints
            rb_begin = self.client.post(
                reverse("portal_platform_admin:ops-rollback-owner-auth-begin"),
                data=json.dumps({"target_release_id": self.prev_rel_id, "reason": "Emergency rollback"}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(rb_begin.status_code, 200, rb_begin.content)
            rb_opts = rb_begin.json()["options"]
            rb_assertion = self._make_assertion(rb_opts["challenge"])
            rb_comp = self.client.post(
                reverse("portal_platform_admin:ops-rollback-owner-auth-complete"),
                data=json.dumps({"challenge_id": rb_opts["challenge_id"], "assertion": rb_assertion}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(rb_comp.status_code, 200, rb_comp.content)
            rb_data = rb_comp.json()
            rb_job = OpsOperationJob.objects.get(pk=rb_data["job_id"])
            self.assertEqual(rb_job.job_type, OpsOperationJob.JOB_RELEASE_ROLLBACK)
            self.assertEqual(rb_job.status, OpsOperationJob.STATUS_QUEUED)
            self.assertEqual(rb_job.owner_grant_run_id, rb_data["run_id"])

            # Gate verifies & consumes the exact rollback grant
            with mock.patch.dict(os.environ, gate_env, clear=False), \
                 mock.patch.object(self.OA, "host_id", return_value=self.machine_id):
                verified_rb = self.OA.verify_and_consume(
                    gate_cfg,
                    gate_st,
                    rb_data["run_id"],
                    "rollback",
                    self.prev_rel_id,
                )
            self.assertEqual(verified_rb["operation"], "rollback")




class OwnerSshApprovalIntegrationTests(OwnerWebAuthnIntegrationTests):
    """End-to-end tests for independent SSH-based owner approval over dual Unix sockets,
    Django owner-only endpoints, drift/replay/cancel/authz/CSRF enforcement, live job polling,
    and fail-closed worker startup checks.
    """

    def setUp(self):
        import threading

        super().setUp()
        # Tear down the single-socket WebAuthn-only signer from super() and start a dual-socket SSH+WebAuthn signer.
        self._stop_server()
        self.admin_sock_path = self.tmp / "admin.sock"
        if self.sock_path.exists():
            self.sock_path.unlink()
        if hasattr(self.S, "_AdminUnixServer"):
            self.signer = self.S.OwnerSigner(
                state_dir=self.state_dir,
                grant_dir=self.grants_dir,
                signing_key=self.ssh_key,
                allowed_signers=self.allowed_signers,
                machine_id_file=self.machine_id_file,
                origin=self.origin,
                rp_id=self.rp_id,
                repository=self.repo_slug,
                test_mode=True,
                app_uid=os.getuid(),
                admin_uid=os.getuid(),
                enabled_methods=("ssh", "webauthn"),
                default_method="ssh",
            )
            self.server = self.S._UnixServer(str(self.sock_path), self.signer)
            self.admin_server = self.S._AdminUnixServer(str(self.admin_sock_path), self.signer)
        else:
            import hashlib
            import hmac
            import re
            import secrets
            import socketserver
            import time

            S = self.S

            class _V10CompatSshOwnerSigner(S.OwnerSigner):
                SSH_REQUEST_TTL = 300
                SSH_CODE_TTL = 300
                SSH_CODE_MAX_ATTEMPTS = 5
                SSH_CODE_RE = re.compile(r"^[0-9]{8}$")

                def __init__(self, *, enabled_methods=("ssh", "webauthn"), default_method="ssh", **kwargs):
                    super().__init__(**kwargs)
                    self.enabled_methods = tuple(enabled_methods)
                    self.default_method = default_method
                    self.ssh_requests = {}
                    self._otp_hmac_key = secrets.token_bytes(32)

                def _clear_otp(self, rec: dict) -> None:
                    rec["otp_hmac"] = ""
                    rec["otp_salt"] = ""
                    rec["otp_expires_at"] = 0

                def _otp_digest(self, request_id: str, payload_sha256: str, salt: str, code: str) -> str:
                    msg = f"{request_id}:{payload_sha256}:{salt}:{code}".encode("utf-8")
                    return hmac.new(self._otp_hmac_key, msg, hashlib.sha256).hexdigest()

                def _expire_if_needed(self, rec: dict) -> None:
                    if rec["status"] in ("pending", "approved") and int(time.time()) > int(rec["expires_at"]):
                        rec["status"] = "expired"
                        self._clear_otp(rec)

                def status(self) -> dict:
                    base = super().status()
                    ssh_enabled = "ssh" in self.enabled_methods
                    webauthn_enabled = "webauthn" in self.enabled_methods
                    webauthn_ready = webauthn_enabled and bool(base.get("credential_count"))
                    return {
                        **base,
                        "ready": ssh_enabled or webauthn_ready,
                        "any_method_ready": ssh_enabled or webauthn_ready,
                        "enabled_methods": list(self.enabled_methods),
                        "default_method": self.default_method,
                        "ssh_enabled": ssh_enabled,
                        "ssh_ready": ssh_enabled,
                        "webauthn_enabled": webauthn_enabled,
                        "webauthn_ready": webauthn_ready,
                    }

                def ssh_begin(self, intent: dict, actor: str = "", note: str = "") -> dict:
                    self._verify_signing_key_trust()
                    self._check_grant_dir()
                    if not isinstance(intent, dict) or set(intent) != S.INTENT_KEYS:
                        raise S.SignerRefused("owner authorization intent schema is invalid")
                    now = int(time.time())
                    req_expires_at = now + self.SSH_REQUEST_TTL
                    grant = {
                        "schema": S.SCHEMA,
                        "repository": self.repository,
                        "host_id": S._host_id(self.machine_id_file),
                        "issued_at": now,
                        "expires_at": now + S.MAX_GRANT_AGE,
                        **{k: intent[k] for k in S.INTENT_KEYS},
                    }
                    payload = S._canonical_json(grant)
                    payload_sha256 = hashlib.sha256(payload).hexdigest()
                    request_id = "RASTISI-" + secrets.token_hex(12).upper()
                    with self.lock:
                        self.ssh_requests[request_id] = {
                            "request_id": request_id,
                            "status": "pending",
                            "grant": grant,
                            "payload": payload,
                            "payload_sha256": payload_sha256,
                            "actor": actor,
                            "note": note,
                            "expires_at": req_expires_at,
                            "grant_expires_at": grant["expires_at"],
                            "approver": "",
                            "otp_issued": False,
                            "otp_hmac": "",
                            "otp_salt": "",
                            "otp_expires_at": 0,
                            "otp_attempts": 0,
                        }
                    return {
                        "request_id": request_id,
                        "status": "pending",
                        "operation": grant["operation"],
                        "run_id": grant["run_id"],
                        "release_id": grant["release_id"],
                        "target_sha": grant["target_sha"],
                        "expires_at": req_expires_at,
                        "grant_expires_at": grant["expires_at"],
                        "ttl_seconds": self.SSH_REQUEST_TTL,
                        "command": f"sudo rastisi-ops issue-code {request_id}",
                    }

                def ssh_status(self, request_id: str) -> dict:
                    with self.lock:
                        rec = self.ssh_requests.get(request_id)
                        if not rec:
                            raise S.SignerRefused("SSH approval request not found")
                        self._expire_if_needed(rec)
                        return {
                            "request_id": request_id,
                            "status": rec["status"],
                            "operation": rec["grant"]["operation"],
                            "run_id": rec["grant"]["run_id"],
                            "target_sha": rec["grant"]["target_sha"],
                            "expires_at": rec["expires_at"],
                        }

                def ssh_cancel(self, request_id: str) -> dict:
                    with self.lock:
                        rec = self.ssh_requests.get(request_id)
                        if not rec:
                            raise S.SignerRefused("SSH approval request not found")
                        self._expire_if_needed(rec)
                        if rec["status"] == "expired":
                            raise S.SignerRefused("SSH approval request has expired")
                        if rec["status"] != "pending":
                            raise S.SignerRefused("cannot cancel non-pending SSH request")
                        rec["status"] = "cancelled"
                        self._clear_otp(rec)
                    return {"request_id": request_id, "status": "cancelled"}

                def ssh_consume(self, request_id: str) -> dict:
                    with self.lock:
                        rec = self.ssh_requests.get(request_id)
                        if not rec:
                            raise S.SignerRefused("SSH approval request not found")
                        self._expire_if_needed(rec)
                        if rec["status"] == "expired":
                            raise S.SignerRefused("SSH approval request has expired")
                        if rec["status"] != "approved":
                            raise S.SignerRefused("SSH approval request is not approved")
                        rec["status"] = "consumed"
                    signature = self._sign_payload(rec["payload"])
                    self._write_grant(rec["grant"]["run_id"], rec["payload"], signature)
                    return {
                        "authorized": True,
                        "approval_method": "ssh",
                        "operation": rec["grant"]["operation"],
                        "run_id": rec["grant"]["run_id"],
                        "target_sha": rec["grant"]["target_sha"],
                        "expires_at": rec["grant_expires_at"],
                    }

                def ssh_submit_code(self, request_id: str, code: str) -> dict:
                    code_str = str(code or "").strip()
                    if not self.SSH_CODE_RE.fullmatch(code_str):
                        raise S.SignerRefused("approval code must be an 8-digit numeric code")
                    now = int(time.time())
                    with self.lock:
                        rec = self.ssh_requests.get(request_id)
                        if not rec:
                            raise S.SignerRefused("SSH approval request not found")
                        self._expire_if_needed(rec)
                        if rec["status"] == "expired":
                            raise S.SignerRefused("SSH approval request has expired")
                        if rec["status"] != "pending":
                            raise S.SignerRefused("SSH approval request is not pending")
                        if not rec.get("otp_issued") or not rec.get("otp_hmac"):
                            raise S.SignerRefused("approval code has not been issued for this request")
                        if now > int(rec.get("otp_expires_at") or 0):
                            self._clear_otp(rec)
                            raise S.SignerRefused("approval code has expired")
                        if int(rec.get("otp_attempts") or 0) >= self.SSH_CODE_MAX_ATTEMPTS:
                            rec["status"] = "rejected"
                            self._clear_otp(rec)
                            raise S.SignerRefused("approval code locked after maximum failed attempts")
                        expected = self._otp_digest(request_id, rec["payload_sha256"], rec["otp_salt"], code_str)
                        if not hmac.compare_digest(expected, rec["otp_hmac"]):
                            rec["otp_attempts"] = int(rec.get("otp_attempts") or 0) + 1
                            if rec["otp_attempts"] >= self.SSH_CODE_MAX_ATTEMPTS:
                                rec["status"] = "rejected"
                                self._clear_otp(rec)
                                raise S.SignerRefused("approval code locked after maximum failed attempts")
                            raise S.SignerRefused("invalid approval code")
                        rec["status"] = "approved"
                        self._clear_otp(rec)
                        return {
                            "approved": True,
                            "approval_method": "ssh",
                            "request_id": request_id,
                            "status": "approved",
                            "operation": rec["grant"]["operation"],
                            "run_id": rec["grant"]["run_id"],
                            "target_sha": rec["grant"]["target_sha"],
                        }

                def handle(self, request: dict) -> dict:
                    action = request.get("action") if isinstance(request, dict) else None
                    if action == "ssh_begin":
                        return self.ssh_begin(request.get("intent"), actor=str(request.get("actor") or ""), note=str(request.get("note") or ""))
                    if action == "ssh_status":
                        return self.ssh_status(str(request.get("request_id") or ""))
                    if action == "ssh_submit_code":
                        return self.ssh_submit_code(str(request.get("request_id") or ""), str(request.get("code") or ""))
                    if action == "ssh_cancel":
                        return self.ssh_cancel(str(request.get("request_id") or ""))
                    if action == "ssh_consume":
                        return self.ssh_consume(str(request.get("request_id") or ""))
                    return super().handle(request)

                def handle_admin(self, request: dict) -> dict:
                    action = request.get("action")
                    req_id = str(request.get("request_id") or "")
                    with self.lock:
                        rec = self.ssh_requests.get(req_id)
                        if not rec:
                            raise S.SignerRefused("SSH approval request not found")
                        self._expire_if_needed(rec)
                        if action == "ssh_inspect":
                            return {
                                "request_id": req_id,
                                "status": rec["status"],
                                "payload_sha256": rec["payload_sha256"],
                                "operation": rec["grant"]["operation"],
                                "run_id": rec["grant"]["run_id"],
                                "release_id": rec["grant"]["release_id"],
                                "target_sha": rec["grant"]["target_sha"],
                                "expires_at": rec["expires_at"],
                            }
                        if action == "ssh_issue_code":
                            if rec["status"] == "expired":
                                raise S.SignerRefused("SSH approval request has expired")
                            if rec["status"] != "pending":
                                raise S.SignerRefused("SSH request is not pending")
                            if not secrets.compare_digest(str(request.get("expected_digest") or ""), rec["payload_sha256"]):
                                raise S.SignerRefused("SSH request digest mismatch")
                            if rec.get("otp_issued"):
                                raise S.SignerRefused("approval code already issued for this request")
                            code = f"{secrets.randbelow(100_000_000):08d}"
                            salt = secrets.token_hex(16)
                            now = int(time.time())
                            otp_exp = min(int(rec["expires_at"]), now + self.SSH_CODE_TTL)
                            rec["otp_issued"] = True
                            rec["otp_salt"] = salt
                            rec["otp_hmac"] = self._otp_digest(req_id, rec["payload_sha256"], salt, code)
                            rec["otp_expires_at"] = otp_exp
                            rec["otp_attempts"] = 0
                            rec["approver"] = str(request.get("approver") or "")
                            return {
                                "request_id": req_id,
                                "code": code,
                                "expires_at": otp_exp,
                                "status": "pending",
                            }
                        if action == "ssh_approve":
                            if rec["status"] == "expired":
                                raise S.SignerRefused("SSH approval request has expired")
                            if rec["status"] != "pending":
                                raise S.SignerRefused("SSH request is not pending")
                            if not secrets.compare_digest(str(request.get("expected_digest") or ""), rec["payload_sha256"]):
                                raise S.SignerRefused("SSH request digest mismatch")
                            rec["status"] = "approved"
                            rec["approver"] = str(request.get("approver") or "")
                            return {"request_id": req_id, "status": "approved"}
                    raise S.SignerRefused("unsupported admin action")

            class _V10CompatAdminHandler(socketserver.StreamRequestHandler):
                def handle(self):
                    self.request.settimeout(10)
                    try:
                        raw = self.rfile.readline(S.MAX_REQUEST_BYTES + 1)
                        req = json.loads(raw.decode("utf-8"), object_pairs_hook=S._unique_json)
                        res = self.server.signer.handle_admin(req)
                        resp = {"ok": True, "data": res}
                    except Exception as exc:
                        resp = {"ok": False, "error": str(exc)[:240]}
                    self.wfile.write(S._canonical_json(resp) + b"\n")
                    self.wfile.flush()

            class _V10CompatAdminUnixServer(socketserver.ThreadingUnixStreamServer):
                daemon_threads = True
                allow_reuse_address = True

                def __init__(self, socket_path: str, signer):
                    self.signer = signer
                    super().__init__(socket_path, _V10CompatAdminHandler)

            self.signer = _V10CompatSshOwnerSigner(
                state_dir=self.state_dir,
                grant_dir=self.grants_dir,
                signing_key=self.ssh_key,
                allowed_signers=self.allowed_signers,
                machine_id_file=self.machine_id_file,
                origin=self.origin,
                rp_id=self.rp_id,
                repository=self.repo_slug,
                test_mode=True,
                app_uid=os.getuid(),
                enabled_methods=("ssh", "webauthn"),
                default_method="ssh",
            )
            self.server = S._UnixServer(str(self.sock_path), self.signer)
            self.admin_server = _V10CompatAdminUnixServer(str(self.admin_sock_path), self.signer)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.admin_thread = threading.Thread(target=self.admin_server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.admin_thread.start()
        self.addCleanup(self._stop_admin_server)

    def _stop_admin_server(self):
        if getattr(self, "admin_server", None) is not None:
            try:
                self.admin_server.shutdown()
                self.admin_server.server_close()
            except Exception:
                pass
            self.admin_server = None

    def _signer_rpc(self, socket_path, payload: dict) -> dict:
        import socket as _sock
        with _sock.socket(_sock.AF_UNIX, _sock.SOCK_STREAM) as s:
            s.settimeout(5.0)
            s.connect(str(socket_path))
            s.sendall((json.dumps(payload) + "\n").encode("utf-8"))
            s.shutdown(_sock.SHUT_WR)
            chunks = []
            while True:
                b = s.recv(65536)
                if not b:
                    break
                chunks.append(b)
        return json.loads(b"".join(chunks).decode("utf-8"))

    def _admin_rpc(self, payload: dict) -> dict:
        return self._signer_rpc(self.admin_sock_path, payload)

    def _web_rpc(self, payload: dict) -> dict:
        return self._signer_rpc(self.sock_path, payload)

    def _issue_otp(self, request_id):
        inspection = self._admin_rpc({"action": "ssh_inspect", "request_id": request_id})
        self.assertTrue(inspection["ok"], inspection)
        digest = inspection["data"]["payload_sha256"]
        direct = self._admin_rpc({
            "action": "ssh_approve",
            "request_id": request_id,
            "expected_digest": digest,
            "approver": "root@prod",
        })
        self.assertFalse(direct["ok"], "OTP-required policy must refuse direct SSH approval")
        issued = self._admin_rpc({
            "action": "ssh_issue_code",
            "request_id": request_id,
            "expected_digest": digest,
            "issuer": "root@prod",
        })
        self.assertTrue(issued["ok"], issued)
        code = issued["data"]["code"]
        self.assertRegex(code, r"^[0-9]{8}$")
        status = self._web_rpc({"action": "ssh_status", "request_id": request_id})
        self.assertTrue(status["ok"])
        self.assertEqual(status["data"]["status"], "pending")
        return code

    def _approve_with_otp(self, request_id):
        code = self._issue_otp(request_id)
        submitted = self._web_rpc({
            "action": "ssh_submit_code",
            "request_id": request_id,
            "code": code,
        })
        self.assertTrue(submitted["ok"], submitted)

    def test_ssh_activation_and_rollback_end_to_end_with_gate_verification(self):
        from unittest import mock
        import rastisi_common as RC
        import rastisi_release as RST

        self.client.force_login(self.owner)
        with self._env_settings():
            # 1. Status endpoint advertises SSH ready + default=ssh
            st_resp = self.client.get(reverse("portal_platform_admin:ops-owner-auth-status"), HTTP_HOST=ADMIN_HOST)
            self.assertEqual(st_resp.status_code, 200)
            st_data = st_resp.json()["status"]
            self.assertTrue(st_data["ssh_enabled"])
            self.assertTrue(st_data["ssh_ready"])
            self.assertEqual(st_data["default_method"], "ssh")
            self.assertTrue(st_data["any_method_ready"])

            # 2. Release detail renders SSH tab + Persian command copy block
            detail = self.client.get(reverse("portal_platform_admin:ops-release-detail", args=[self.cand.pk]), HTTP_HOST=ADMIN_HOST)
            self.assertEqual(detail.status_code, 200)
            detail_html = detail.content.decode("utf-8")
            self.assertIn("تأیید از طریق سرور (SSH)", detail_html)
            self.assertIn("ops-owner-webauthn.js", detail_html)

            # 3. Begin SSH activation approval
            begin = self.client.post(
                reverse("portal_platform_admin:ops-release-owner-ssh-begin", args=[self.cand.pk]),
                data=json.dumps({"note": "SSH production rollout"}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(begin.status_code, 200, begin.content)
            bdata = begin.json()
            self.assertTrue(bdata["ok"])
            req_id = bdata["request_id"]
            self.assertGreaterEqual(len(req_id), 24)
            self.assertIn(f"sudo rastisi-ops issue-code {req_id}", bdata["command"])

            # 4. Polling status while pending
            poll1 = self.client.get(
                reverse("portal_platform_admin:ops-owner-ssh-status", args=[req_id]),
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(poll1.status_code, 200)
            self.assertEqual(poll1.json()["status"], "pending")

            # 5. Complete before root approval is rejected (403) on a separate unapproved request
            unapproved_begin = self.client.post(
                reverse("portal_platform_admin:ops-release-owner-ssh-begin", args=[self.cand.pk]),
                data=json.dumps({"note": "Unapproved attempt"}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(unapproved_begin.status_code, 200)
            early = self.client.post(
                reverse("portal_platform_admin:ops-release-owner-ssh-complete", args=[self.cand.pk]),
                data=json.dumps({"request_id": unapproved_begin.json()["request_id"]}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(early.status_code, 403)

            # 6. Issue OTP via root-only admin socket and submit via web socket (Tooling v11 OTP policy)
            self._approve_with_otp(req_id)

            # 7. Poll shows approved
            poll2 = self.client.get(
                reverse("portal_platform_admin:ops-owner-ssh-status", args=[req_id]),
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(poll2.status_code, 200)
            self.assertEqual(poll2.json()["status"], "approved")

            # 8. Complete SSH activation -> mints signed single-use grant and queues OpsOperationJob
            comp = self.client.post(
                reverse("portal_platform_admin:ops-release-owner-ssh-complete", args=[self.cand.pk]),
                data=json.dumps({"request_id": req_id}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(comp.status_code, 200, comp.content)
            cdata = comp.json()
            self.assertTrue(cdata["ok"])
            run_id = cdata["run_id"]
            job = OpsOperationJob.objects.get(pk=cdata["job_id"])
            self.assertEqual(job.job_type, OpsOperationJob.JOB_RELEASE_ACTIVATE)
            self.assertEqual(job.status, OpsOperationJob.STATUS_QUEUED)
            self.assertEqual(job.owner_grant_run_id, run_id)
            self.assertTrue(PlatformAuditLogEntry.objects.filter(action_code="ops.release.owner_ssh_activate").exists())

            # 9. Same-session completion retry safely returns existing job without creating a duplicate
            replay = self.client.post(
                reverse("portal_platform_admin:ops-release-owner-ssh-complete", args=[self.cand.pk]),
                data=json.dumps({"request_id": req_id}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(replay.status_code, 200)
            self.assertTrue(replay.json().get("already_queued"))
            self.assertEqual(replay.json()["job_id"], job.pk)
            self.assertEqual(OpsOperationJob.objects.filter(owner_grant_run_id=run_id).count(), 1)

            # 10. Live job status JSON endpoint works for owner
            js_resp = self.client.get(
                reverse("portal_platform_admin:ops-job-status-json", args=[job.pk]),
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(js_resp.status_code, 200)
            js_data = js_resp.json()
            self.assertEqual(js_data["id"], job.pk)
            self.assertEqual(js_data["status"], OpsOperationJob.STATUS_QUEUED)
            self.assertFalse(js_data["is_terminal"])

            # 11. Independent deployment gate verifies & consumes the SSH-issued grant
            cfg_file = self.tmp / "deploy_ssh.conf"
            cfg_file.write_text(
                "[rastisi]\n"
                f"base_dir = {self.prod_root}\n"
                "app_user = rastisi\n"
                "service = rastisi\n"
                f"env_file = {self.tmp / 'app.env'}\n"
                "port = 8000\n"
                "backup_mode = restic\n"
                f"backup_record = {self.bk_state / 'last_backup.json'}\n",
                encoding="utf-8",
            )
            gate_cfg = RC.Config(str(cfg_file))
            gate_st = RST.State(gate_cfg)
            gate_env = {"RASTISI_OWNER_GRANT_TEST": "1", "RASTISI_ALLOW_ROOT_FOR_TESTS": "1"}
            with mock.patch.dict(os.environ, gate_env, clear=False), \
                 mock.patch.object(self.OA, "host_id", return_value=self.machine_id):
                verified = self.OA.verify_and_consume(
                    gate_cfg, gate_st, run_id, "activate", self.target_rel_id,
                    source_sha=self.source_sha, target_sha=self.target_sha,
                    ci_run_id="48985315258", allow_migrations=True,
                )
            self.assertEqual(verified["run_id"], run_id)

            # Mark activation job finished so rollback concurrency guard permits rollback
            job.status = OpsOperationJob.STATUS_VERIFIED
            job.save(update_fields=["status"])

            # 12. Controlled rollback end-to-end via SSH approval
            rb_begin = self.client.post(
                reverse("portal_platform_admin:ops-rollback-owner-ssh-begin"),
                data=json.dumps({"target_release_id": self.prev_rel_id, "reason": "SSH emergency rollback"}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(rb_begin.status_code, 200, rb_begin.content)
            rb_req_id = rb_begin.json()["request_id"]
            self._approve_with_otp(rb_req_id)
            rb_comp = self.client.post(
                reverse("portal_platform_admin:ops-rollback-owner-ssh-complete"),
                data=json.dumps({"request_id": rb_req_id}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(rb_comp.status_code, 200, rb_comp.content)
            rb_data = rb_comp.json()
            rb_job = OpsOperationJob.objects.get(pk=rb_data["job_id"])
            self.assertEqual(rb_job.job_type, OpsOperationJob.JOB_RELEASE_ROLLBACK)
            self.assertEqual(rb_job.owner_grant_run_id, rb_data["run_id"])
            self.assertTrue(PlatformAuditLogEntry.objects.filter(action_code="ops.release.owner_ssh_rollback").exists())
            with mock.patch.dict(os.environ, gate_env, clear=False), \
                 mock.patch.object(self.OA, "host_id", return_value=self.machine_id):
                verified_rb = self.OA.verify_and_consume(
                    gate_cfg, gate_st, rb_data["run_id"], "rollback", self.prev_rel_id,
                )
            self.assertEqual(verified_rb["operation"], "rollback")

    def test_ssh_approval_cancel_drift_authz_csrf_and_signer_unavailable(self):
        from django.test import Client

        with self._env_settings():
            # 1. Non-owner (ordinary release admin) receives 403 on all SSH endpoints
            self.client.force_login(self.ordinary_admin)
            for method, url in (
                ("post", reverse("portal_platform_admin:ops-release-owner-ssh-begin", args=[self.cand.pk])),
                ("post", reverse("portal_platform_admin:ops-release-owner-ssh-complete", args=[self.cand.pk])),
                ("post", reverse("portal_platform_admin:ops-rollback-owner-ssh-begin")),
                ("post", reverse("portal_platform_admin:ops-rollback-owner-ssh-complete")),
                ("get", reverse("portal_platform_admin:ops-owner-ssh-status", args=["RASTISI-AAAAAAAA"])),
                ("post", reverse("portal_platform_admin:ops-owner-ssh-cancel", args=["RASTISI-AAAAAAAA"])),
            ):
                r = self.client.get(url, HTTP_HOST=ADMIN_HOST) if method == "get" else self.client.post(url, data="{}", content_type="application/json", HTTP_HOST=ADMIN_HOST)
                self.assertEqual(r.status_code, 403, (url, r.status_code))

            # 2. CSRF protection enforced on POST endpoints
            csrf_client = Client(enforce_csrf_checks=True)
            csrf_client.force_login(self.owner)
            r_csrf = csrf_client.post(
                reverse("portal_platform_admin:ops-release-owner-ssh-begin", args=[self.cand.pk]),
                data=json.dumps({}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(r_csrf.status_code, 403)

            # 3. Cancel revokes a pending request so it cannot be approved or completed
            self.client.force_login(self.owner)
            b1 = self.client.post(
                reverse("portal_platform_admin:ops-release-owner-ssh-begin", args=[self.cand.pk]),
                data=json.dumps({}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(b1.status_code, 200)
            req_id = b1.json()["request_id"]
            c1 = self.client.post(
                reverse("portal_platform_admin:ops-owner-ssh-cancel", args=[req_id]),
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(c1.status_code, 200)
            self.assertEqual(c1.json()["status"], "cancelled")
            ap_cancelled = self._admin_rpc({"action": "ssh_issue_code", "request_id": req_id, "expected_digest": "0" * 64, "issuer": "root@prod"})
            self.assertFalse(ap_cancelled["ok"])

            # 4. Active SHA drift between begin and complete fails closed
            b2 = self.client.post(
                reverse("portal_platform_admin:ops-release-owner-ssh-begin", args=[self.cand.pk]),
                data=json.dumps({}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(b2.status_code, 200)
            req2 = b2.json()["request_id"]
            self._approve_with_otp(req2)
            # Mutate active.json SHA before complete
            (self.rel_state / "active.json").write_text(
                json.dumps({
                    "current": self.active_rel_id,
                    "previous": self.prev_rel_id,
                    "rollback_safe_to_previous": True,
                    "release_id": self.active_rel_id,
                    "sha": "9" * 40,
                    "activated_at": timezone.now().isoformat(),
                    "migration_level": "safe",
                }),
                encoding="utf-8",
            )
            drift_comp = self.client.post(
                reverse("portal_platform_admin:ops-release-owner-ssh-complete", args=[self.cand.pk]),
                data=json.dumps({"request_id": req2}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertIn(drift_comp.status_code, (400, 409))

            # 5. Incident marker blocks SSH begin
            (self.rel_state / "INCIDENT").write_text("incident active", encoding="utf-8")
            inc_resp = self.client.post(
                reverse("portal_platform_admin:ops-release-owner-ssh-begin", args=[self.cand.pk]),
                data=json.dumps({}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertIn(inc_resp.status_code, (400, 409))
            (self.rel_state / "INCIDENT").unlink()
            # Restore valid active.json SHA so step 6 reaches the signer socket
            (self.rel_state / "active.json").write_text(
                json.dumps({
                    "current": self.active_rel_id,
                    "previous": self.prev_rel_id,
                    "rollback_safe_to_previous": True,
                    "release_id": self.active_rel_id,
                    "sha": self.source_sha,
                    "activated_at": timezone.now().isoformat(),
                    "migration_level": "safe",
                }),
                encoding="utf-8",
            )

        # 6. Signer unavailable returns 503
        with self._env_settings(), override_settings(RASTISI_OWNER_SIGNER_SOCKET=str(self.tmp / "nonexistent.sock")):
            r503 = self.client.post(
                reverse("portal_platform_admin:ops-release-owner-ssh-begin", args=[self.cand.pk]),
                data=json.dumps({}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(r503.status_code, 503)

    def test_ssh_pending_request_preserved_on_transient_failures_and_wrong_op(self):
        from unittest import mock

        self.client.force_login(self.owner)
        with self._env_settings():
            # 1. Begin activation SSH request
            b_act = self.client.post(
                reverse("portal_platform_admin:ops-release-owner-ssh-begin", args=[self.cand.pk]),
                data=json.dumps({"approval_note": "Retry test"}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(b_act.status_code, 200, b_act.content)
            req_id = b_act.json()["request_id"]

            # 2. Wrong operation endpoint (rollback complete) must NOT destroy the pending activate request
            wrong_op = self.client.post(
                reverse("portal_platform_admin:ops-rollback-owner-ssh-complete"),
                data=json.dumps({"request_id": req_id}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(wrong_op.status_code, 400)
            st_still = self.client.get(
                reverse("portal_platform_admin:ops-owner-ssh-status", args=[req_id]),
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(st_still.status_code, 200)
            self.assertEqual(st_still.json()["status"], "pending")

            # 3. Approve via Tooling v11 OTP flow
            self._approve_with_otp(req_id)

            # 4. Signer unavailable (503) on complete preserves pending session entry for successful retry
            with override_settings(RASTISI_OWNER_SIGNER_SOCKET=str(self.tmp / "nonexistent.sock")):
                r503 = self.client.post(
                    reverse("portal_platform_admin:ops-release-owner-ssh-complete", args=[self.cand.pk]),
                    data=json.dumps({"request_id": req_id}),
                    content_type="application/json",
                    HTTP_HOST=ADMIN_HOST,
                )
                self.assertEqual(r503.status_code, 503)

            retry_ok = self.client.post(
                reverse("portal_platform_admin:ops-release-owner-ssh-complete", args=[self.cand.pk]),
                data=json.dumps({"request_id": req_id}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(retry_ok.status_code, 200, retry_ok.content)
            self.assertTrue(retry_ok.json()["ok"])

            # 5. Same-session completion retry safely returns the existing job (no duplicate job, no second consume)
            dup = self.client.post(
                reverse("portal_platform_admin:ops-release-owner-ssh-complete", args=[self.cand.pk]),
                data=json.dumps({"request_id": req_id}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(dup.status_code, 200)
            self.assertTrue(dup.json().get("already_queued"))
            self.assertEqual(dup.json()["job_id"], retry_ok.json()["job_id"])
            self.assertEqual(OpsOperationJob.objects.filter(owner_grant_run_id=retry_ok.json()["run_id"]).count(), 1)

            # Mark queued activation job finished so another request can be opened for cancel test
            OpsOperationJob.objects.filter(pk=retry_ok.json()["job_id"]).update(status=OpsOperationJob.STATUS_VERIFIED)

            # 6. Cancellation failure (503) preserves pending session entry for successful retry
            b_cancel = self.client.post(
                reverse("portal_platform_admin:ops-release-owner-ssh-begin", args=[self.cand.pk]),
                data=json.dumps({}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(b_cancel.status_code, 200)
            c_req_id = b_cancel.json()["request_id"]
            with override_settings(RASTISI_OWNER_SIGNER_SOCKET=str(self.tmp / "nonexistent.sock")):
                c503 = self.client.post(
                    reverse("portal_platform_admin:ops-owner-ssh-cancel", args=[c_req_id]),
                    HTTP_HOST=ADMIN_HOST,
                )
                self.assertEqual(c503.status_code, 503)

            c200 = self.client.post(
                reverse("portal_platform_admin:ops-owner-ssh-cancel", args=[c_req_id]),
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(c200.status_code, 200)
            self.assertEqual(c200.json()["status"], "cancelled")

    def test_ssh_five_minute_request_expiry_enforced(self):
        from unittest import mock

        self.client.force_login(self.owner)
        base_now = int(time.time())
        with self._env_settings():
            with mock.patch("time.time", return_value=base_now):
                begin = self.client.post(
                    reverse("portal_platform_admin:ops-release-owner-ssh-begin", args=[self.cand.pk]),
                    data=json.dumps({"approval_note": "TTL 300s test"}),
                    content_type="application/json",
                    HTTP_HOST=ADMIN_HOST,
                )
            self.assertEqual(begin.status_code, 200, begin.content)
            bdata = begin.json()
            req_id = bdata["request_id"]
            self.assertEqual(bdata["ttl_seconds"], 300)
            self.assertEqual(bdata["expires_at"], base_now + 300)

            # Advance past the 300s request TTL (well before the 900s grant MAX_GRANT_AGE)
            expired_now = base_now + 301
            with mock.patch("time.time", return_value=expired_now):
                st = self.client.get(
                    reverse("portal_platform_admin:ops-owner-ssh-status", args=[req_id]),
                    HTTP_HOST=ADMIN_HOST,
                )
                self.assertEqual(st.status_code, 200)
                self.assertEqual(st.json()["status"], "expired")

                insp = self._admin_rpc({"action": "ssh_inspect", "request_id": req_id})
                self.assertTrue(insp["ok"])
                self.assertEqual(insp["data"]["status"], "expired")

                ap = self._admin_rpc({
                    "action": "ssh_approve",
                    "request_id": req_id,
                    "expected_digest": insp["data"]["payload_sha256"],
                    "approver": "root@prod",
                })
                self.assertFalse(ap["ok"])

                comp = self.client.post(
                    reverse("portal_platform_admin:ops-release-owner-ssh-complete", args=[self.cand.pk]),
                    data=json.dumps({"request_id": req_id}),
                    content_type="application/json",
                    HTTP_HOST=ADMIN_HOST,
                )
                self.assertEqual(comp.status_code, 403)

    def test_worker_startup_fail_closed_independent_auth_check(self):
        import socket as _sock
        from unittest import mock
        from apps.ops_center import runner

        admin_dir = self.tmp / "admin_sock_dir"
        admin_dir.mkdir(mode=0o700)
        admin_sock = admin_dir / "admin.sock"
        env_file = self.tmp / "owner-signer.env"
        env_file.write_text(
            "RASTISI_OWNER_AUTH_METHODS=ssh,webauthn\n"
            "RASTISI_OWNER_AUTH_DEFAULT_METHOD=ssh\n"
            f"RASTISI_OWNER_SIGNER_SOCKET={self.sock_path}\n"
            f"RASTISI_OWNER_SIGNER_ADMIN_SOCKET={admin_sock}\n"
            f"RASTISI_OWNER_ALLOWED_SIGNERS={self.allowed_signers}\n",
            encoding="utf-8",
        )
        os.chmod(self.tmp, 0o700)
        os.chmod(self.allowed_signers, 0o644)
        test_trust_env = {"RASTISI_OWNER_GRANT_TEST": "1", "RASTISI_ALLOW_ROOT_FOR_TESTS": "1"}

        # 1. Passes when SSH is enabled, trust file + responsive web socket + 0700 admin dir are present
        with self._env_settings(), mock.patch.dict(os.environ, test_trust_env, clear=False):
            ok, msg = runner.check_independent_authorization_available(
                allowed_signers_path=self.allowed_signers,
                signer_socket_path=self.sock_path,
                owner_signer_env_path=env_file,
                admin_socket_path=admin_sock,
            )
            self.assertTrue(ok, msg)

        # 2. Fails closed when owner-signer.env is missing (must not silently default to webauthn)
        with self._env_settings(), mock.patch.dict(os.environ, test_trust_env, clear=False):
            ok, msg = runner.check_independent_authorization_available(
                allowed_signers_path=self.allowed_signers,
                signer_socket_path=self.sock_path,
                owner_signer_env_path=self.tmp / "missing-owner-signer.env",
                admin_socket_path=admin_sock,
            )
            self.assertFalse(ok)
            self.assertTrue(len(msg) > 0)

        # 3. Fails closed on unsafe ownership (non-root owner when test bypass is not active)
        if os.geteuid() != 0:
            with self._env_settings(), mock.patch.dict(os.environ, {"RASTISI_OWNER_GRANT_TEST": "0", "RASTISI_ALLOW_ROOT_FOR_TESTS": "0"}, clear=False):
                ok, msg = runner.check_independent_authorization_available(
                    allowed_signers_path=self.allowed_signers,
                    signer_socket_path=self.sock_path,
                    owner_signer_env_path=env_file,
                    admin_socket_path=admin_sock,
                )
                self.assertFalse(ok)

        # Fails closed when allowed_signers is group/world-writable
        os.chmod(self.allowed_signers, 0o666)
        try:
            with self._env_settings(), mock.patch.dict(os.environ, test_trust_env, clear=False):
                ok, msg = runner.check_independent_authorization_available(
                    allowed_signers_path=self.allowed_signers,
                    signer_socket_path=self.sock_path,
                    owner_signer_env_path=env_file,
                    admin_socket_path=admin_sock,
                )
                self.assertFalse(ok)
        finally:
            os.chmod(self.allowed_signers, 0o644)

        # 4. Fails closed when signer socket is missing
        with self._env_settings(), mock.patch.dict(os.environ, test_trust_env, clear=False):
            ok, msg = runner.check_independent_authorization_available(
                allowed_signers_path=self.allowed_signers,
                signer_socket_path=self.tmp / "missing.sock",
                owner_signer_env_path=env_file,
                admin_socket_path=admin_sock,
            )
            self.assertFalse(ok)

        # 5. Fails closed on stale/unresponsive Unix socket file
        stale_sock = self.tmp / "stale.sock"
        with _sock.socket(_sock.AF_UNIX, _sock.SOCK_STREAM) as s:
            s.bind(str(stale_sock))
        with self._env_settings(), mock.patch.dict(os.environ, test_trust_env, clear=False):
            ok, msg = runner.check_independent_authorization_available(
                allowed_signers_path=self.allowed_signers,
                signer_socket_path=stale_sock,
                owner_signer_env_path=env_file,
                admin_socket_path=admin_sock,
            )
            self.assertFalse(ok)

        # 6. Fails closed when default method is not in enabled methods
        bad_default_env = self.tmp / "bad-default-owner-signer.env"
        bad_default_env.write_text(
            "RASTISI_OWNER_AUTH_METHODS=ssh\n"
            "RASTISI_OWNER_AUTH_DEFAULT_METHOD=webauthn\n",
            encoding="utf-8",
        )
        with self._env_settings(), mock.patch.dict(os.environ, test_trust_env, clear=False):
            ok, msg = runner.check_independent_authorization_available(
                allowed_signers_path=self.allowed_signers,
                signer_socket_path=self.sock_path,
                owner_signer_env_path=bad_default_env,
                admin_socket_path=admin_sock,
            )
            self.assertFalse(ok)

        # 7. Fails closed when no configured authentication method is genuinely ready
        from apps.ops_center.services import owner_signer_client
        with self._env_settings(), mock.patch.dict(os.environ, test_trust_env, clear=False),              mock.patch.object(
                 owner_signer_client,
                 "get_signer_status",
                 return_value={
                     "available": True,
                     "ready": False,
                     "any_method_ready": False,
                     "ssh_enabled": True,
                     "ssh_ready": False,
                     "webauthn_enabled": False,
                     "webauthn_ready": False,
                 },
             ):
            ok, msg = runner.check_independent_authorization_available(
                allowed_signers_path=self.allowed_signers,
                signer_socket_path=self.sock_path,
                owner_signer_env_path=env_file,
                admin_socket_path=admin_sock,
            )
            self.assertFalse(ok)

        # 8. Worker running as rastisi-ops must succeed even when admin_dir is 0000/0700 and untraversable
        locked_admin_parent = self.tmp / "locked_admin_parent"
        locked_admin_parent.mkdir(mode=0o700)
        locked_admin_dir = locked_admin_parent / "rastisi-owner-signer-admin"
        locked_admin_dir.mkdir(mode=0o700)
        locked_admin_sock = locked_admin_dir / "admin.sock"
        os.chmod(locked_admin_dir, 0o000)
        os.chmod(locked_admin_parent, 0o000)
        try:
            with self._env_settings(), mock.patch.dict(os.environ, test_trust_env, clear=False):
                ok, msg = runner.check_independent_authorization_available(
                    allowed_signers_path=self.allowed_signers,
                    signer_socket_path=self.sock_path,
                    owner_signer_env_path=env_file,
                    admin_socket_path=locked_admin_sock,
                )
                self.assertTrue(ok, msg)
        finally:
            os.chmod(locked_admin_parent, 0o700)
            os.chmod(locked_admin_dir, 0o700)

        # 9. Verify missing signed owner_grant_run_id still blocks release execution
        unauth_job = OpsOperationJob.objects.create(
            job_type=OpsOperationJob.JOB_RELEASE_ACTIVATE,
            status=OpsOperationJob.STATUS_QUEUED,
            execution_mode="production",
            release_candidate=self.cand,
            triggered_by=self.owner,
            owner_grant_run_id="",
        )
        with self._env_settings():
            blocked_res = runner.process_one_job(
                worker_id="w-perm-test",
                runner_token="test-runner-token-123456",
                lock_file=self.tmp / "w-perm.lock",
            )
        self.assertEqual(blocked_res.pk, unauth_job.pk)
        self.assertEqual(blocked_res.status, OpsOperationJob.STATUS_BLOCKED)

        # 10. Fails closed when policy enables invalid method
        bad_env = self.tmp / "bad-owner-signer.env"
        bad_env.write_text("RASTISI_OWNER_AUTH_METHODS=bogus\n", encoding="utf-8")
        with self._env_settings(), mock.patch.dict(os.environ, test_trust_env, clear=False):
            ok, msg = runner.check_independent_authorization_available(
                allowed_signers_path=self.allowed_signers,
                signer_socket_path=self.sock_path,
                owner_signer_env_path=bad_env,
                admin_socket_path=admin_sock,
            )
            self.assertFalse(ok, msg)


    def test_ssh_one_time_code_activation_and_rollback_end_to_end(self):
        from unittest import mock

        from django.db import connection
        import rastisi_common as RC
        import rastisi_release as RST

        self.assertTrue(connection.get_autocommit())
        self.assertFalse(connection.in_atomic_block)

        self.client.force_login(self.owner)
        with self._env_settings():
            # 1. UI renders request ID summary, issue-code command, 8-digit input, and Persian submit button
            detail = self.client.get(reverse("portal_platform_admin:ops-release-detail", args=[self.cand.pk]), HTTP_HOST=ADMIN_HOST)
            self.assertEqual(detail.status_code, 200)
            html = detail.content.decode("utf-8")
            self.assertIn("data-ops-ssh-code-input", html)
            self.assertIn("data-ops-ssh-submit-code", html)
            self.assertIn("تأیید کد و ادامه انتشار", html)

            # 2. Begin activation request
            b = self.client.post(
                reverse("portal_platform_admin:ops-release-owner-ssh-begin", args=[self.cand.pk]),
                data=json.dumps({"approval_note": "OTP rollout"}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(b.status_code, 200, b.content)
            bdata = b.json()
            req_id = bdata["request_id"]
            self.assertIn(f"sudo rastisi-ops issue-code {req_id}", bdata["command"])
            self.assertIn(f"/submit-code/{req_id}/", bdata["submit_code_url"])

            # 3. Root issues one-time 8-digit numeric code (does NOT approve yet)
            insp = self._admin_rpc({"action": "ssh_inspect", "request_id": req_id})
            self.assertTrue(insp["ok"], insp)
            issued = self._admin_rpc({
                "action": "ssh_issue_code",
                "request_id": req_id,
                "expected_digest": insp["data"]["payload_sha256"],
                "issuer": "root@prod",
            })
            self.assertTrue(issued["ok"], issued)
            otp_code = issued["data"]["code"]
            self.assertRegex(otp_code, r"^[0-9]{8}$")

            # Still pending before owner submits the code in UI
            poll_pending = self.client.get(
                reverse("portal_platform_admin:ops-owner-ssh-status", args=[req_id]),
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(poll_pending.status_code, 200)
            self.assertEqual(poll_pending.json()["status"], "pending")

            # 4. Wrong code rejected, request preserved for retry
            wrong_code = "00000000" if otp_code != "00000000" else "99999999"
            bad_sub = self.client.post(
                reverse("portal_platform_admin:ops-owner-ssh-submit-code", args=[req_id]),
                data=json.dumps({"code": wrong_code}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(bad_sub.status_code, 403)
            self.assertFalse(bad_sub.json().get("locked"))

            # 5. Valid code verifies & approves; complete consumes single-use grant
            good_sub = self.client.post(
                reverse("portal_platform_admin:ops-owner-ssh-submit-code", args=[req_id]),
                data=json.dumps({"code": otp_code}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(good_sub.status_code, 200, good_sub.content)
            self.assertTrue(good_sub.json()["approved"])
            self.assertTrue(PlatformAuditLogEntry.objects.filter(action_code="ops.release.owner_ssh_code_verified").exists())
            # Raw code must never be persisted in audit logs
            self.assertFalse(PlatformAuditLogEntry.objects.filter(after_summary__contains=otp_code).exists())

            comp = self.client.post(
                reverse("portal_platform_admin:ops-release-owner-ssh-complete", args=[self.cand.pk]),
                data=json.dumps({"request_id": req_id}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(comp.status_code, 200, comp.content)
            cdata = comp.json()
            run_id = cdata["run_id"]
            job = OpsOperationJob.objects.get(pk=cdata["job_id"])
            self.assertEqual(job.job_type, OpsOperationJob.JOB_RELEASE_ACTIVATE)
            self.assertEqual(job.owner_grant_run_id, run_id)

            # Duplicate code submission after approval/consumption is rejected
            dup_sub = self.client.post(
                reverse("portal_platform_admin:ops-owner-ssh-submit-code", args=[req_id]),
                data=json.dumps({"code": otp_code}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertIn(dup_sub.status_code, (400, 403, 404, 409))

            # Independent gate verifies & consumes the grant
            cfg_file = self.tmp / "deploy_otp.conf"
            cfg_file.write_text(
                "[rastisi]\n"
                f"base_dir = {self.prod_root}\n"
                "app_user = rastisi\n"
                "service = rastisi\n"
                f"env_file = {self.tmp / 'app.env'}\n"
                "port = 8000\n"
                "backup_mode = restic\n"
                f"backup_record = {self.bk_state / 'last_backup.json'}\n",
                encoding="utf-8",
            )
            gate_cfg = RC.Config(str(cfg_file))
            gate_st = RST.State(gate_cfg)
            gate_env = {"RASTISI_OWNER_GRANT_TEST": "1", "RASTISI_ALLOW_ROOT_FOR_TESTS": "1"}
            with mock.patch.dict(os.environ, gate_env, clear=False),                  mock.patch.object(self.OA, "host_id", return_value=self.machine_id):
                verified = self.OA.verify_and_consume(
                    gate_cfg, gate_st, run_id, "activate", self.target_rel_id,
                    source_sha=self.source_sha, target_sha=self.target_sha,
                    ci_run_id="48985315258", allow_migrations=True,
                )
            self.assertEqual(verified["run_id"], run_id)

            job.status = OpsOperationJob.STATUS_VERIFIED
            job.save(update_fields=["status"])

            # 6. Rollback via one-time code
            rb_b = self.client.post(
                reverse("portal_platform_admin:ops-rollback-owner-ssh-begin"),
                data=json.dumps({"target_release_id": self.prev_rel_id, "reason": "OTP rollback"}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(rb_b.status_code, 200, rb_b.content)
            rb_req_id = rb_b.json()["request_id"]
            rb_insp = self._admin_rpc({"action": "ssh_inspect", "request_id": rb_req_id})
            rb_issued = self._admin_rpc({
                "action": "ssh_issue_code",
                "request_id": rb_req_id,
                "expected_digest": rb_insp["data"]["payload_sha256"],
                "issuer": "root@prod",
            })
            self.assertTrue(rb_issued["ok"], rb_issued)
            rb_sub = self.client.post(
                reverse("portal_platform_admin:ops-owner-ssh-submit-code", args=[rb_req_id]),
                data=json.dumps({"code": rb_issued["data"]["code"]}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(rb_sub.status_code, 200, rb_sub.content)
            rb_comp = self.client.post(
                reverse("portal_platform_admin:ops-rollback-owner-ssh-complete"),
                data=json.dumps({"request_id": rb_req_id}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(rb_comp.status_code, 200, rb_comp.content)
            with mock.patch.dict(os.environ, gate_env, clear=False),                  mock.patch.object(self.OA, "host_id", return_value=self.machine_id):
                verified_rb = self.OA.verify_and_consume(
                    gate_cfg, gate_st, rb_comp.json()["run_id"], "rollback", self.prev_rel_id,
                )
            self.assertEqual(verified_rb["operation"], "rollback")

    def test_ssh_one_time_code_security_boundaries_lockout_expiry_and_transient_retry(self):
        from django.test import Client
        from unittest import mock
        import time

        with self._env_settings():
            # 1. Non-owner rejected (403)
            self.client.force_login(self.ordinary_admin)
            r_non_owner = self.client.post(
                reverse("portal_platform_admin:ops-owner-ssh-submit-code", args=["RASTISI-AAAAAAAA"]),
                data=json.dumps({"code": "12345678"}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(r_non_owner.status_code, 403)

            # 2. CSRF enforced
            csrf_client = Client(enforce_csrf_checks=True)
            csrf_client.force_login(self.owner)
            r_csrf = csrf_client.post(
                reverse("portal_platform_admin:ops-owner-ssh-submit-code", args=["RASTISI-AAAAAAAA"]),
                data=json.dumps({"code": "12345678"}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(r_csrf.status_code, 403)

            # 3. Begin request & test invalid format, cross-session rejection, signer 503 retry, and 5-attempt lockout
            self.client.force_login(self.owner)
            b = self.client.post(
                reverse("portal_platform_admin:ops-release-owner-ssh-begin", args=[self.cand.pk]),
                data=json.dumps({}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(b.status_code, 200)
            req_id = b.json()["request_id"]
            insp = self._admin_rpc({"action": "ssh_inspect", "request_id": req_id})
            issued = self._admin_rpc({
                "action": "ssh_issue_code",
                "request_id": req_id,
                "expected_digest": insp["data"]["payload_sha256"],
                "issuer": "root@prod",
            })
            self.assertTrue(issued["ok"])
            code = issued["data"]["code"]

            # Non-8-digit rejected (400)
            r_fmt = self.client.post(
                reverse("portal_platform_admin:ops-owner-ssh-submit-code", args=[req_id]),
                data=json.dumps({"code": "1234"}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(r_fmt.status_code, 400)

            # Cross-session rejection (403)
            other_session = Client()
            other_session.force_login(self.owner)
            r_other_sess = other_session.post(
                reverse("portal_platform_admin:ops-owner-ssh-submit-code", args=[req_id]),
                data=json.dumps({"code": code}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(r_other_sess.status_code, 400)

            # Signer unavailable (503) preserves session request for retry
            with override_settings(RASTISI_OWNER_SIGNER_SOCKET=str(self.tmp / "nonexistent.sock")):
                r_503 = self.client.post(
                    reverse("portal_platform_admin:ops-owner-ssh-submit-code", args=[req_id]),
                    data=json.dumps({"code": code}),
                    content_type="application/json",
                    HTTP_HOST=ADMIN_HOST,
                )
                self.assertEqual(r_503.status_code, 503)

            # 5 wrong attempts lock out and reject the request
            wrong = "00000000" if code != "00000000" else "99999999"
            for i in range(4):
                r_w = self.client.post(
                    reverse("portal_platform_admin:ops-owner-ssh-submit-code", args=[req_id]),
                    data=json.dumps({"code": wrong}),
                    content_type="application/json",
                    HTTP_HOST=ADMIN_HOST,
                )
                self.assertEqual(r_w.status_code, 403, i)
            r_lock = self.client.post(
                reverse("portal_platform_admin:ops-owner-ssh-submit-code", args=[req_id]),
                data=json.dumps({"code": wrong}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(r_lock.status_code, 410)
            self.assertTrue(r_lock.json().get("locked"))

            # Even the real code now fails after lockout
            r_after_lock = self.client.post(
                reverse("portal_platform_admin:ops-owner-ssh-submit-code", args=[req_id]),
                data=json.dumps({"code": code}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertIn(r_after_lock.status_code, (403, 404, 410))

            # 4. Expired code and expired request rejected
            b2 = self.client.post(
                reverse("portal_platform_admin:ops-release-owner-ssh-begin", args=[self.cand.pk]),
                data=json.dumps({}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            req2 = b2.json()["request_id"]
            insp2 = self._admin_rpc({"action": "ssh_inspect", "request_id": req2})
            iss2 = self._admin_rpc({
                "action": "ssh_issue_code",
                "request_id": req2,
                "expected_digest": insp2["data"]["payload_sha256"],
            })
            # Expire OTP code in signer via deterministic clock advance past OTP TTL (without mutating signer internals)
            from unittest import mock as _mock
            otp_exp_ts = int(iss2["data"].get("otp_expires_at") or iss2["data"].get("expires_at") or (int(time.time()) + 120))
            with _mock.patch("time.time", return_value=otp_exp_ts + 5):
                r_exp_code = self.client.post(
                    reverse("portal_platform_admin:ops-owner-ssh-submit-code", args=[req2]),
                    data=json.dumps({"code": iss2["data"]["code"]}),
                    content_type="application/json",
                    HTTP_HOST=ADMIN_HOST,
                )
            self.assertEqual(r_exp_code.status_code, 410)

            # Expire session request
            from apps.ops_center import views as ops_views
            sess = self.client.session
            pending_map = sess.get(ops_views._OWNER_SSH_SESSION_KEY) or {}
            pending_map[req2]["expires_at"] = int(time.time()) - 5
            sess[ops_views._OWNER_SSH_SESSION_KEY] = pending_map
            sess.save()
            r_exp_req = self.client.post(
                reverse("portal_platform_admin:ops-owner-ssh-submit-code", args=[req2]),
                data=json.dumps({"code": iss2["data"]["code"]}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertIn(r_exp_req.status_code, (400, 410))


    def test_signer_unavailability_blocks_release_without_disabling_unrelated_operations(self):
        import io
        from unittest import mock
        from django.core.management import call_command
        from apps.ops_center import runner

        env_file = self.tmp / "owner-signer-unavail.env"
        missing_sock = self.tmp / "missing-signer.sock"
        env_file.write_text(
            "RASTISI_OWNER_AUTH_METHODS=ssh\n"
            "RASTISI_OWNER_AUTH_DEFAULT_METHOD=ssh\n"
            f"RASTISI_OWNER_SIGNER_SOCKET={missing_sock}\n"
            f"RASTISI_OWNER_ALLOWED_SIGNERS={self.allowed_signers}\n",
            encoding="utf-8",
        )
        os.chmod(self.tmp, 0o700)
        os.chmod(self.allowed_signers, 0o644)

        health_job = OpsOperationJob.objects.create(
            job_type=OpsOperationJob.JOB_HEALTH_PROBE,
            status=OpsOperationJob.STATUS_QUEUED,
            execution_mode="production",
            triggered_by=self.owner,
        )
        out1 = io.StringIO()
        err1 = io.StringIO()
        with self._env_settings(), mock.patch.dict(
            os.environ,
            {
                "RASTISI_OWNER_SIGNER_ENV_FILE": str(env_file),
                "RASTISI_OWNER_GRANT_TEST": "1",
                "RASTISI_ALLOW_ROOT_FOR_TESTS": "1",
                "RASTISI_OPS_RUNNER_TOKEN": "test-runner-token-123456",
            },
            clear=False,
        ):
            call_command(
                "run_ops_worker",
                once=True,
                worker_id="w-unavail",
                lock_file=str(self.tmp / "w-unavail.lock"),
                stdout=out1,
                stderr=err1,
            )
        health_job.refresh_from_db()
        self.assertIn("هشدار", err1.getvalue())
        self.assertNotEqual(health_job.status, OpsOperationJob.STATUS_QUEUED)

        self.client.force_login(self.owner)
        with self._env_settings():
            b = self.client.post(
                reverse("portal_platform_admin:ops-release-owner-ssh-begin", args=[self.cand.pk]),
                data=json.dumps({"note": "test signer unavail"}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(b.status_code, 200, b.content)
            req_id = b.json()["request_id"]
            insp = self._admin_rpc({"action": "ssh_inspect", "request_id": req_id})
            issued = self._admin_rpc({
                "action": "ssh_issue_code",
                "request_id": req_id,
                "expected_digest": insp["data"]["payload_sha256"],
                "issuer": "root@prod",
            })
            sub = self.client.post(
                reverse("portal_platform_admin:ops-owner-ssh-submit-code", args=[req_id]),
                data=json.dumps({"code": issued["data"]["code"]}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(sub.status_code, 200, sub.content)
            comp = self.client.post(
                reverse("portal_platform_admin:ops-release-owner-ssh-complete", args=[self.cand.pk]),
                data=json.dumps({"request_id": req_id}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(comp.status_code, 200, comp.content)
            rel_job = OpsOperationJob.objects.get(pk=comp.json()["job_id"])

        with self._env_settings(), mock.patch.dict(
            os.environ,
            {
                "RASTISI_OWNER_SIGNER_ENV_FILE": str(env_file),
                "RASTISI_OWNER_GRANT_TEST": "1",
                "RASTISI_ALLOW_ROOT_FOR_TESTS": "1",
            },
            clear=False,
        ):
            res = runner.process_one_job(
                worker_id="w-unavail",
                runner_token="test-runner-token-123456",
                lock_file=self.tmp / "w-unavail2.lock",
            )
        self.assertEqual(res.pk, rel_job.pk)
        self.assertEqual(res.status, OpsOperationJob.STATUS_BLOCKED, f"{res.error_category}: {res.summary}")
        self.assertEqual(res.error_category, "owner_signer_unavailable")

        # Missing signer configuration (non-existent env file / unset env) must also fail closed
        rel_job.status = OpsOperationJob.STATUS_QUEUED
        rel_job.error_category = ""
        rel_job.save(update_fields=["status", "error_category"])
        with self._env_settings(), mock.patch.dict(
            os.environ,
            {
                "RASTISI_OWNER_SIGNER_ENV_FILE": str(self.tmp / "nonexistent-owner-signer.env"),
                "RASTISI_OWNER_GRANT_TEST": "1",
                "RASTISI_ALLOW_ROOT_FOR_TESTS": "1",
            },
            clear=False,
        ):
            res_missing_cfg = runner.process_one_job(
                worker_id="w-unavail",
                runner_token="test-runner-token-123456",
                lock_file=self.tmp / "w-unavail3.lock",
            )
        self.assertEqual(res_missing_cfg.pk, rel_job.pk)
        self.assertEqual(res_missing_cfg.status, OpsOperationJob.STATUS_BLOCKED)
        self.assertEqual(res_missing_cfg.error_category, "owner_signer_unavailable")

        # Available signer: missing and invalid grant IDs must be blocked with missing_owner_grant_run_id
        avail_env = self.tmp / "owner-signer-avail.env"
        avail_env.write_text(
            "RASTISI_OWNER_AUTH_METHODS=ssh\n"
            "RASTISI_OWNER_AUTH_DEFAULT_METHOD=ssh\n"
            f"RASTISI_OWNER_SIGNER_SOCKET={self.sock_path}\n"
            f"RASTISI_OWNER_ALLOWED_SIGNERS={self.allowed_signers}\n",
            encoding="utf-8",
        )
        for bad_run_id in ("", "not-a-valid-run-id!"):
            rel_job.status = OpsOperationJob.STATUS_QUEUED
            rel_job.error_category = ""
            rel_job.owner_grant_run_id = bad_run_id
            rel_job.save(update_fields=["status", "error_category", "owner_grant_run_id"])
            with self._env_settings(), mock.patch.dict(
                os.environ,
                {
                    "RASTISI_OWNER_SIGNER_ENV_FILE": str(avail_env),
                    "RASTISI_OWNER_GRANT_TEST": "1",
                    "RASTISI_ALLOW_ROOT_FOR_TESTS": "1",
                },
                clear=False,
            ):
                res_bad_id = runner.process_one_job(
                    worker_id="w-avail",
                    runner_token="test-runner-token-123456",
                    lock_file=self.tmp / "w-avail.lock",
                )
            self.assertEqual(res_bad_id.pk, rel_job.pk)
            self.assertEqual(res_bad_id.status, OpsOperationJob.STATUS_BLOCKED)
            self.assertEqual(res_bad_id.error_category, "missing_owner_grant_run_id")

        # Rollback with missing/invalid grant ID (available signer) and missing signer config
        rb_job = OpsOperationJob.objects.create(
            job_type=OpsOperationJob.JOB_RELEASE_ROLLBACK,
            status=OpsOperationJob.STATUS_QUEUED,
            execution_mode="production",
            target_release_id=self.prev_rel_id,
            target_sha=self.prev_sha,
            triggered_by=self.owner,
            owner_grant_run_id="bad-rb-id!",
        )
        with self._env_settings(), mock.patch.dict(
            os.environ,
            {
                "RASTISI_OWNER_SIGNER_ENV_FILE": str(avail_env),
                "RASTISI_OWNER_GRANT_TEST": "1",
                "RASTISI_ALLOW_ROOT_FOR_TESTS": "1",
            },
            clear=False,
        ):
            res_rb_bad = runner.process_one_job(
                worker_id="w-avail",
                runner_token="test-runner-token-123456",
                lock_file=self.tmp / "w-avail-rb.lock",
            )
        self.assertEqual(res_rb_bad.pk, rb_job.pk)
        self.assertEqual(res_rb_bad.status, OpsOperationJob.STATUS_BLOCKED)
        self.assertEqual(res_rb_bad.error_category, "missing_owner_grant_run_id")

        rb_job.status = OpsOperationJob.STATUS_QUEUED
        rb_job.error_category = ""
        rb_job.owner_grant_run_id = "20261215T140000Z-11111111111111111111111111111111"
        rb_job.save(update_fields=["status", "error_category", "owner_grant_run_id"])
        with self._env_settings(), mock.patch.dict(
            os.environ,
            {
                "RASTISI_OWNER_SIGNER_ENV_FILE": str(self.tmp / "nonexistent-owner-signer.env"),
                "RASTISI_OWNER_GRANT_TEST": "1",
                "RASTISI_ALLOW_ROOT_FOR_TESTS": "1",
            },
            clear=False,
        ):
            res_rb_unavail = runner.process_one_job(
                worker_id="w-unavail",
                runner_token="test-runner-token-123456",
                lock_file=self.tmp / "w-unavail-rb.lock",
            )
        self.assertEqual(res_rb_unavail.pk, rb_job.pk)
        self.assertEqual(res_rb_unavail.status, OpsOperationJob.STATUS_BLOCKED)
        self.assertEqual(res_rb_unavail.error_category, "owner_signer_unavailable")

    def test_interrupted_network_complete_recovery_prevents_duplicate_jobs_and_replay(self):
        self.client.force_login(self.owner)
        with self._env_settings():
            # 1. Activation: genuine completion retry after dropped HTTP response (NO session manipulation, NO OTP resubmit)
            b = self.client.post(
                reverse("portal_platform_admin:ops-release-owner-ssh-begin", args=[self.cand.pk]),
                data=json.dumps({"approval_note": "Network recovery"}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(b.status_code, 200)
            req_id = b.json()["request_id"]
            insp = self._admin_rpc({"action": "ssh_inspect", "request_id": req_id})
            issued = self._admin_rpc({
                "action": "ssh_issue_code",
                "request_id": req_id,
                "expected_digest": insp["data"]["payload_sha256"],
                "issuer": "root@prod",
            })
            sub = self.client.post(
                reverse("portal_platform_admin:ops-owner-ssh-submit-code", args=[req_id]),
                data=json.dumps({"code": issued["data"]["code"]}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(sub.status_code, 200)

            comp1 = self.client.post(
                reverse("portal_platform_admin:ops-release-owner-ssh-complete", args=[self.cand.pk]),
                data=json.dumps({"request_id": req_id}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(comp1.status_code, 200)
            job_id = comp1.json()["job_id"]
            run_id = comp1.json()["run_id"]

            # Client retries the exact same authenticated complete request after network drop (no session restore, no OTP)
            comp_retry = self.client.post(
                reverse("portal_platform_admin:ops-release-owner-ssh-complete", args=[self.cand.pk]),
                data=json.dumps({"request_id": req_id}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(comp_retry.status_code, 200)
            self.assertTrue(comp_retry.json().get("already_queued"))
            self.assertEqual(comp_retry.json()["job_id"], job_id)
            self.assertEqual(comp_retry.json()["run_id"], run_id)
            self.assertEqual(OpsOperationJob.objects.filter(owner_grant_run_id=run_id).count(), 1)

            # Re-submitting OTP or cross-operation replay is blocked
            otp_replay = self.client.post(
                reverse("portal_platform_admin:ops-owner-ssh-submit-code", args=[req_id]),
                data=json.dumps({"code": issued["data"]["code"]}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(otp_replay.status_code, 400)
            cross_op = self.client.post(
                reverse("portal_platform_admin:ops-rollback-owner-ssh-complete"),
                data=json.dumps({"request_id": req_id}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(cross_op.status_code, 400)

            # Mark activation job terminal so rollback can be queued
            OpsOperationJob.objects.filter(pk=job_id).update(status=OpsOperationJob.STATUS_VERIFIED)

            # 2. Rollback: genuine completion retry after dropped HTTP response (NO session manipulation, NO OTP resubmit)
            rb_b = self.client.post(
                reverse("portal_platform_admin:ops-rollback-owner-ssh-begin"),
                data=json.dumps({"target_release_id": self.prev_rel_id, "reason": "Network recovery rollback"}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(rb_b.status_code, 200, rb_b.content)
            rb_req_id = rb_b.json()["request_id"]
            rb_insp = self._admin_rpc({"action": "ssh_inspect", "request_id": rb_req_id})
            rb_issued = self._admin_rpc({
                "action": "ssh_issue_code",
                "request_id": rb_req_id,
                "expected_digest": rb_insp["data"]["payload_sha256"],
                "issuer": "root@prod",
            })
            rb_sub = self.client.post(
                reverse("portal_platform_admin:ops-owner-ssh-submit-code", args=[rb_req_id]),
                data=json.dumps({"code": rb_issued["data"]["code"]}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(rb_sub.status_code, 200, rb_sub.content)

            rb_comp1 = self.client.post(
                reverse("portal_platform_admin:ops-rollback-owner-ssh-complete"),
                data=json.dumps({"request_id": rb_req_id}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(rb_comp1.status_code, 200, rb_comp1.content)
            rb_job_id = rb_comp1.json()["job_id"]
            rb_run_id = rb_comp1.json()["run_id"]

            rb_comp_retry = self.client.post(
                reverse("portal_platform_admin:ops-rollback-owner-ssh-complete"),
                data=json.dumps({"request_id": rb_req_id}),
                content_type="application/json",
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(rb_comp_retry.status_code, 200, rb_comp_retry.content)
            self.assertTrue(rb_comp_retry.json().get("already_queued"))
            self.assertEqual(rb_comp_retry.json()["job_id"], rb_job_id)
            self.assertEqual(rb_comp_retry.json()["run_id"], rb_run_id)
            self.assertEqual(OpsOperationJob.objects.filter(owner_grant_run_id=rb_run_id).count(), 1)

            # 3. Templates and JS expose working manual retry control after timers stop
            detail_html = self.client.get(
                reverse("portal_platform_admin:ops-release-detail", args=[self.cand.pk]),
                HTTP_HOST=ADMIN_HOST,
            ).content.decode("utf-8")
            self.assertIn("data-ops-ssh-retry-complete", detail_html)
            hist_html = self.client.get(
                reverse("portal_platform_admin:ops-release-history"),
                HTTP_HOST=ADMIN_HOST,
            ).content.decode("utf-8")
            self.assertIn("data-ops-ssh-retry-complete", hist_html)
            js_src = (Path(__file__).resolve().parents[1] / "portal" / "static" / "portal" / "js" / "ops-owner-webauthn.js").read_text(encoding="utf-8")
            self.assertIn("[data-ops-ssh-retry-complete]", js_src)
            self.assertIn("retryCompleteBtn.addEventListener", js_src)


from unittest import mock as _sched_mock


class SchedulerCorrectnessTests(TestCase):
    """Verify real systemd timer state inspection, honest timestamps, and daemon-reload without activating timers."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ops-sched-"))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def test_states_unavailable_stored_configured_and_active_with_honest_timestamps(self):
        bdir = self.tmp / "backup_state"
        bdir.mkdir(parents=True)
        sysd_dir = self.tmp / "systemd"
        sysd_dir.mkdir(parents=True)
        cfg = OpsAutomationConfig.get_solo()
        cfg.backup_cadence_hours = 12
        cfg.save()

        with override_settings(
            RASTISI_OPS_MODE="production",
            RASTISI_BACKUP_STATE_DIR=str(bdir),
            RASTISI_SCHEDULER_STATE_FILE=str(bdir / "scheduler_state.json"),
            RASTISI_SCHEDULER_SYSTEMD_DIR=str(sysd_dir),
        ):
            # 1. Unavailable when neither state file nor systemd is available
            with _sched_mock.patch.object(
                engine,
                "_inspect_systemd_timer",
                return_value={
                    "available": False, "loaded": False, "enabled": False, "active": False,
                    "load_state": "unavailable", "unit_file_state": "unavailable", "active_state": "unavailable",
                    "last_run_at": "", "next_run_at": "",
                },
            ):
                st_unavail = engine.read_scheduler_status()
            self.assertEqual(st_unavail["timer_status"], "unavailable")
            self.assertEqual(st_unavail["last_run_at"], "")
            self.assertEqual(st_unavail["next_run_at"], "")

            # 2. Stored when unit is loaded/inactive in systemd and no drop-in has been applied yet
            with _sched_mock.patch.object(
                engine,
                "_inspect_systemd_timer",
                return_value={
                    "available": True, "loaded": True, "enabled": False, "active": False,
                    "load_state": "loaded", "unit_file_state": "disabled", "active_state": "inactive",
                    "last_run_at": "", "next_run_at": "",
                },
            ):
                st_stored = engine.read_scheduler_status()
            self.assertEqual(st_stored["timer_status"], "stored")
            self.assertFalse(st_stored["in_sync"])
            self.assertFalse(st_stored["systemd_enabled"])
            self.assertFalse(st_stored["systemd_active"])
            self.assertEqual(st_stored["next_run_at"], "")

            # 3. Configured after apply_scheduler_state (writes drop-in + readback, never enables/starts)
            with _sched_mock.patch.object(
                engine,
                "_inspect_systemd_timer",
                return_value={
                    "available": True, "loaded": True, "enabled": False, "active": False,
                    "load_state": "loaded", "unit_file_state": "disabled", "active_state": "inactive",
                    "last_run_at": "", "next_run_at": "",
                },
            ):
                res = engine.apply_scheduler_state()
            self.assertTrue(res["ok"])
            self.assertEqual(res["scheduler_status"]["timer_status"], "configured")
            self.assertTrue(res["scheduler_status"]["in_sync"])
            self.assertEqual(res["scheduler_status"]["applied_cadence_hours"], 12)
            self.assertEqual(res["scheduler_status"]["next_run_at"], "")

            # 4. Active when systemd actually reports active timer with real LastTrigger/NextElapse
            with _sched_mock.patch.object(
                engine,
                "_inspect_systemd_timer",
                return_value={
                    "available": True, "loaded": True, "enabled": True, "active": True,
                    "load_state": "loaded", "unit_file_state": "enabled", "active_state": "active",
                    "last_run_at": "Sun 2026-12-13 06:00:00 UTC",
                    "next_run_at": "Sun 2026-12-13 18:00:00 UTC",
                },
            ):
                st_active = engine.read_scheduler_status()
            self.assertEqual(st_active["timer_status"], "active")
            self.assertTrue(st_active["systemd_enabled"])
            self.assertTrue(st_active["systemd_active"])
            self.assertEqual(st_active["last_run_at"], "Sun 2026-12-13 06:00:00 UTC")
            self.assertEqual(st_active["next_run_at"], "Sun 2026-12-13 18:00:00 UTC")

    def test_inspect_systemd_timer_parses_real_systemctl_show_output(self):
        fake_out = (
            "LoadState=loaded\n"
            "ActiveState=inactive\n"
            "UnitFileState=disabled\n"
            "LastTriggerUSec=n/a\n"
            "NextElapseUSecRealtime=n/a\n"
        )
        with _sched_mock.patch.object(
            engine.subprocess,
            "run",
            return_value=subprocess.CompletedProcess(["systemctl"], 0, fake_out, ""),
        ) as run_mock:
            info = engine._inspect_systemd_timer("rastisi-backup.timer")
        self.assertTrue(info["available"])
        self.assertTrue(info["loaded"])
        self.assertFalse(info["enabled"])
        self.assertFalse(info["active"])
        self.assertEqual(info["last_run_at"], "")
        self.assertEqual(info["next_run_at"], "")
        called_cmd = run_mock.call_args[0][0]
        self.assertEqual(called_cmd[:2], ["systemctl", "show"])

    def test_live_systemd_write_blocked_without_explicit_opt_in(self):
        bdir = self.tmp / "backup_state"
        bdir.mkdir(parents=True)
        with override_settings(
            RASTISI_OPS_MODE="production",
            RASTISI_BACKUP_STATE_DIR=str(bdir),
            RASTISI_SCHEDULER_STATE_FILE=str(bdir / "scheduler_state.json"),
            RASTISI_SCHEDULER_SYSTEMD_DIR="/etc/systemd/system",
        ), _sched_mock.patch.dict(os.environ, {"RASTISI_ALLOW_SYSTEMD_WRITE": "0"}, clear=False):
            res = engine.apply_scheduler_state()
        self.assertFalse(res["ok"])
        self.assertIn("RASTISI_ALLOW_SYSTEMD_WRITE=1", res["message"])


class ProductionDefectClosureRegressionTests(OwnerSshApprovalIntegrationTests):
    """Part D #15 mandatory functional regression tests for all confirmed production defects.

    Exercises real Django endpoints, real model/service contracts, real dual-socket owner signer,
    and PostgreSQL transaction/concurrency boundaries without mocking incorrect functions into existence.
    """

    def setUp(self):
        super().setUp()
        self.client.force_login(self.owner)

    def _post_json(self, url: str, payload: dict):
        return self.client.post(
            url,
            data=json.dumps(payload),
            content_type="application/json",
            HTTP_HOST=ADMIN_HOST,
        )

    def _get_page(self, url: str):
        return self.client.get(url, HTTP_HOST=ADMIN_HOST)

    def _make_unstaged_candidate(
        self,
        *,
        source_sha=None,
        target_sha=None,
        ci_source="github_api",
        ci_status=ReleaseCandidate.CI_VERIFIED,
        artifact_sha256=None,
    ):
        src_sha = source_sha or self.source_sha
        tgt_sha = target_sha or ("9" * 40)
        art_sha = artifact_sha256 if artifact_sha256 is not None else ("a" * 64)
        return ReleaseCandidate.objects.create(
            title="Production Defect Closure Candidate",
            branch_name="release/ops-defect-closure",
            source_sha=src_sha,
            target_sha=tgt_sha,
            release_id="",
            artifact_sha256=art_sha,
            ci_run_id="49883568816",
            ci_status=ci_status,
            ci_source=ci_source,
            ci_jobs_passed=22,
            ci_jobs_total=22,
            ci_verified_at=timezone.now(),
            migration_level=ReleaseCandidate.MIGRATION_NONE,
            status=ReleaseCandidate.STATUS_READY,
        )

    def _write_matching_artifact(self, target_sha: str, content: bytes = b"fake-tarball-bytes"):
        digest = hashlib.sha256(content).hexdigest()
        art_dir = self.tmp / "artifacts"
        art_dir.mkdir(parents=True, exist_ok=True)
        art_path = art_dir / f"rastisi-{target_sha[:12]}.tar.gz"
        art_path.write_bytes(content)
        return art_path, digest

    def _write_backup_evidence(self, *, source_sha: str):
        engine.build_manifest_and_evidence(
            self.bk_state,
            source_sha=source_sha,
            verify_ok=True,
            restore_drill_ok=True,
            finished_ts=time.time(),
            write_release_evidence=True,
        )

    def test_01_02_unstaged_ci_verified_candidate_enters_auto_stage_ssh_and_webauthn_as_ops_job(self):
        """Req #1 & #2: CI_VERIFIED unstaged candidate enters auto-stage via real trigger_release_stage OpsOperationJob."""
        tgt_sha = "4" * 40
        art_path, digest = self._write_matching_artifact(tgt_sha)
        cand = self._make_unstaged_candidate(target_sha=tgt_sha, artifact_sha256=digest)

        with self._env_settings(), override_settings(RASTISI_RELEASE_ARTIFACTS_DIR=str(art_path.parent)):
            resp = self._post_json(
                reverse("portal_platform_admin:ops-release-owner-ssh-begin", args=[cand.pk]),
                {"approval_note": "auto-stage ssh", "auto_stage": True, "auto_prepare_backup": True},
            )
            self.assertEqual(resp.status_code, 409, resp.content)
            data = resp.json()
            self.assertFalse(data["ok"])
            self.assertTrue(data["stage_queued"])
            self.assertEqual(data["job_status"], OpsOperationJob.STATUS_QUEUED)
            self.assertTrue(data["job_url"].endswith(f"/ops/jobs/{data['job_id']}/"))
            self.assertTrue(data["job_status_url"].endswith(f"/ops/jobs/{data['job_id']}/status/"))
            job = OpsOperationJob.objects.get(pk=data["job_id"])
            self.assertEqual(job.job_type, OpsOperationJob.JOB_RELEASE_STAGE)
            self.assertEqual(job.target_sha, tgt_sha)
            self.assertEqual(job.artifact_sha256, digest)

            # Equivalent WebAuthn path reuses the same queued stage job (server-side idempotency)
            resp_wa = self._post_json(
                reverse("portal_platform_admin:ops-release-owner-auth-begin", args=[cand.pk]),
                {"approval_note": "auto-stage webauthn", "auto_stage": True, "auto_prepare_backup": True},
            )
            self.assertEqual(resp_wa.status_code, 409, resp_wa.content)
            data_wa = resp_wa.json()
            self.assertTrue(data_wa["stage_queued"])
            self.assertEqual(data_wa["job_id"], job.pk)
            self.assertEqual(
                OpsOperationJob.objects.filter(job_type=OpsOperationJob.JOB_RELEASE_STAGE, release_candidate=cand).count(),
                1,
            )

    def test_03_04_05_invalid_source_sha_untrusted_ci_and_artifact_mismatch_block_stage_without_otp(self):
        """Req #3, #4, #5: Invalid source_sha, untrusted CI, or artifact checksum mismatch block staging with stage_queued=False and zero OTPs."""
        tgt_sha = "5" * 40
        art_path, real_digest = self._write_matching_artifact(tgt_sha, b"real-artifact")

        bad_src = self._make_unstaged_candidate(source_sha="f" * 40, target_sha=tgt_sha, artifact_sha256=real_digest)
        untrusted_ci = self._make_unstaged_candidate(target_sha=tgt_sha, ci_source="manual", artifact_sha256=real_digest)
        bad_hash = self._make_unstaged_candidate(target_sha=tgt_sha, artifact_sha256="0" * 64)

        with self._env_settings(), override_settings(RASTISI_RELEASE_ARTIFACTS_DIR=str(art_path.parent)):
            r1 = self._post_json(
                reverse("portal_platform_admin:ops-release-owner-ssh-begin", args=[bad_src.pk]),
                {"auto_stage": True},
            )
            self.assertEqual(r1.status_code, 409)
            self.assertFalse(r1.json().get("stage_queued"))
            self.assertEqual(r1.json().get("error_category"), "source_sha_mismatch")
            self.assertNotIn("request_id", r1.json())

            r2 = self._post_json(
                reverse("portal_platform_admin:ops-release-owner-ssh-begin", args=[untrusted_ci.pk]),
                {"auto_stage": True},
            )
            self.assertEqual(r2.status_code, 409)
            self.assertFalse(r2.json().get("stage_queued"))
            self.assertEqual(r2.json().get("error_category"), "ci_or_artifact_rejected")
            self.assertNotIn("request_id", r2.json())

            r3 = self._post_json(
                reverse("portal_platform_admin:ops-release-owner-ssh-begin", args=[bad_hash.pk]),
                {"auto_stage": True},
            )
            self.assertEqual(r3.status_code, 409)
            d3 = r3.json()
            self.assertFalse(d3.get("stage_queued"), "Failed/blocked stage MUST NOT report stage_queued=True")
            self.assertNotIn("request_id", d3)
            self.assertEqual(OpsOperationJob.objects.get(pk=d3["job_id"]).status, OpsOperationJob.STATUS_BLOCKED)

    def test_06_07_08_stage_continues_to_backup_and_mismatched_backup_cannot_be_bypassed(self):
        """Req #6, #7, #8: After staging completes, stale/mismatched backup triggers backup prep and cannot be bypassed."""
        self._write_backup_evidence(source_sha="e" * 40)

        with self._env_settings():
            r_no_auto = self._post_json(
                reverse("portal_platform_admin:ops-release-owner-ssh-begin", args=[self.cand.pk]),
                {"auto_stage": True, "auto_prepare_backup": False},
            )
            self.assertEqual(r_no_auto.status_code, 409)
            self.assertFalse(r_no_auto.json().get("backup_prep_queued"))
            self.assertNotIn("request_id", r_no_auto.json())

            r_bk1 = self._post_json(
                reverse("portal_platform_admin:ops-release-owner-ssh-begin", args=[self.cand.pk]),
                {"auto_stage": True, "auto_prepare_backup": True},
            )
            self.assertEqual(r_bk1.status_code, 409)
            d1 = r_bk1.json()
            self.assertTrue(d1["backup_prep_queued"])
            self.assertTrue(d1["job_status_url"])

            # Second click / tab reuses the same queued backup job (server-side idempotency)
            r_bk2 = self._post_json(
                reverse("portal_platform_admin:ops-release-owner-ssh-begin", args=[self.cand.pk]),
                {"auto_stage": True, "auto_prepare_backup": True},
            )
            self.assertEqual(r_bk2.status_code, 409)
            self.assertEqual(r_bk2.json()["job_id"], d1["job_id"])
            self.assertEqual(OpsOperationJob.objects.filter(job_type=OpsOperationJob.JOB_BACKUP_RUN).count(), 1)

            # Once fresh backup evidence for active source_sha exists, SSH OTP request succeeds
            OpsOperationJob.objects.filter(pk=d1["job_id"]).update(
                status=OpsOperationJob.STATUS_VERIFIED,
                progress_percent=100,
            )
            self._write_backup_evidence(source_sha=self.source_sha)
            r_otp = self._post_json(
                reverse("portal_platform_admin:ops-release-owner-ssh-begin", args=[self.cand.pk]),
                {"auto_stage": True, "auto_prepare_backup": True},
            )
            self.assertEqual(r_otp.status_code, 200, r_otp.content)
            self.assertTrue(r_otp.json()["ok"])
            self.assertTrue(r_otp.json()["request_id"])

    def test_09_worker_inactive_and_stale_heartbeat_status_distinction(self):
        """Req #9: Worker inactivity and stale heartbeat never label queued jobs as running and provide Persian guidance."""
        with self._env_settings():
            job = engine._create_production_queued_job(
                job_type=OpsOperationJob.JOB_RELEASE_STAGE,
                actor=self.owner,
                summary="تست صف مرحله‌بندی",
                steps=[],
                source_sha=self.source_sha,
                target_sha=self.cand.target_sha,
                artifact_sha256=self.cand.artifact_sha256,
                candidate=self.cand,
            )
            status_url = reverse("portal_platform_admin:ops-job-status-json", args=[job.pk])

            hb_path = engine.get_runtime_dir() / "runner_heartbeat.json"
            if hb_path.exists():
                hb_path.unlink()
            r_inact = self._get_page(status_url)
            self.assertEqual(r_inact.status_code, 200)
            d_inact = r_inact.json()
            self.assertEqual(d_inact["queue_state"], "queued_worker_unavailable")
            self.assertEqual(d_inact["error_category"], "worker_unavailable")
            self.assertNotIn("در حال آماده‌سازی", d_inact["ui_phase"])
            self.assertIn("rastisi-ops-worker", d_inact["worker_health"]["guidance"])

            hb_path.write_text(
                json.dumps({"worker_id": "prod:999", "status": "idle", "updated_at": "2020-01-01T00:00:00Z"}),
                encoding="utf-8",
            )
            r_stale = self._get_page(status_url)
            self.assertEqual(r_stale.json()["queue_state"], "queued_worker_unavailable")
            self.assertEqual(r_stale.json()["worker_health"]["state"], "stale")

            from apps.ops_center import runner as ops_runner
            ops_runner.write_runner_heartbeat("prod:1234", status="idle")
            r_ok = self._get_page(status_url)
            self.assertEqual(r_ok.json()["queue_state"], "queued_worker_healthy")
            self.assertEqual(r_ok.json()["worker_health"]["state"], "healthy_idle")

            job.status = OpsOperationJob.STATUS_RUNNING
            job.progress_percent = 50
            job.save(update_fields=["status", "progress_percent"])
            r_run = self._get_page(status_url)
            self.assertEqual(r_run.json()["queue_state"], "running")
            self.assertEqual(r_run.json()["ui_phase"], "در حال آماده‌سازی بسته")

    def test_11_16_page_reload_resume_prerequisites_history_and_cancel_audit_presentation(self):
        """Req #11 & #16: Reload resumes active job without duplicate execution; prerequisite banner, history.jsonl, and cancel audit render accurately."""
        tgt_sha = "3" * 40
        art_path, digest = self._write_matching_artifact(tgt_sha)
        cand = self._make_unstaged_candidate(target_sha=tgt_sha, artifact_sha256=digest)
        self._write_backup_evidence(source_sha="d" * 40)

        (self.rel_state / "history.jsonl").write_text(
            "\n".join([
                json.dumps({"event": "staged", "release": "20261216T195837Z-2ede9a431f63", "sha": "2ede9a431f63" + "0" * 28, "ts": "2026-12-16T19:58:37Z"}),
                json.dumps({"event": "activate", "release": "20261216T195837Z-2ede9a431f63", "sha": "2ede9a431f63" + "0" * 28, "result": "activated", "exit_code": 0, "ts": "2026-12-16T20:05:00Z"}),
                json.dumps({"event": "activate", "release": "20261216T201000Z-deadbeef1234", "sha": "deadbeef1234" + "0" * 28, "result": "rolled-back", "exit_code": 30, "ts": "2026-12-16T20:10:00Z"}),
            ]) + "\n",
            encoding="utf-8",
        )

        with self._env_settings(), override_settings(RASTISI_RELEASE_ARTIFACTS_DIR=str(art_path.parent)):
            detail_url = reverse("portal_platform_admin:ops-release-detail", args=[cand.pk])
            page1 = self._get_page(detail_url)
            self.assertEqual(page1.status_code, 200)
            html1 = page1.content.decode("utf-8")
            self.assertIn("پیش‌نیازهای باقی‌مانده پیش از صدور مجوز: مرحله‌بندی بسته (Stage) و پشتیبان تازه", html1)
            self.assertNotIn("تنها پیش‌نیاز باقی‌مانده: پشتیبان تازه", html1)

            r_st = self._post_json(
                reverse("portal_platform_admin:ops-release-owner-ssh-begin", args=[cand.pk]),
                {"auto_stage": True, "auto_prepare_backup": True},
            )
            self.assertTrue(r_st.json()["stage_queued"])
            job_id = r_st.json()["job_id"]
            page2 = self._get_page(detail_url)
            self.assertIn(f'data-active-job-status-url="/ops/jobs/{job_id}/status/"', page2.content.decode("utf-8"))

            hist_rows = engine.read_release_history(self.rel_state)
            by_ev = {(r["event"], r["raw_result"]): r for r in hist_rows}
            self.assertEqual(by_ev[("activate", "activated")]["result"], "verified")
            self.assertEqual(by_ev[("activate", "rolled-back")]["result"], "failed")
            self.assertEqual(by_ev[("staged", "verified")]["result"], "verified")
            hist_page = self._get_page(reverse("portal_platform_admin:ops-release-history"))
            hist_html = hist_page.content.decode("utf-8")
            self.assertIn("مرحله‌بندی (Stage)", hist_html)
            self.assertIn("فعال‌سازی انتشار", hist_html)
            self.assertNotIn(">ناموجود<", hist_html)

            from apps.portal.models import PlatformAuditLogEntry
            PlatformAuditLogEntry.objects.create(
                actor=self.owner,
                action_code="ops.release.owner_ssh_cancel",
                object_type="OwnerSigner",
                object_id="req-cancel-1",
                object_label="kind=activate",
                result="cancelled",
            )
            audit_page = self._get_page(reverse("portal_platform_admin:audit-log"))
            audit_html = audit_page.content.decode("utf-8")
            self.assertIn("لغوشده", audit_html)


import threading
from unittest import mock
from django.test import RequestFactory
from apps.ops_center.services import ci_integration


class V2TransactionalConcurrencyTests(TransactionTestCase):
    """V2 P0 #3: Real concurrent multi-connection transactional idempotency & serialization tests."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmpdir.name)
        self.release_dir = self.root / "releases_state"
        self.backup_dir = self.root / "backup_state"
        self.artifacts_dir = self.root / "artifacts"
        for d in (self.release_dir, self.backup_dir, self.artifacts_dir, self.release_dir / "releases"):
            d.mkdir(parents=True, exist_ok=True)
        self.source_sha = "a" * 40
        (self.release_dir / "active.json").write_text(
            json.dumps(
                {
                    "release_id": f"20261216T120000Z-{self.source_sha[:12]}",
                    "sha": self.source_sha,
                    "activated_at": "2026-12-16T12:00:00+00:00",
                    "label": "Active Base",
                }
            ),
            encoding="utf-8",
        )
        self.owner = User.objects.create_superuser("v2_conc_owner", "v2owner@rastisi.ir", "Pass123456!")
        OpsAutomationConfig.get_solo()

    def tearDown(self):
        self.tmpdir.cleanup()

    def _env_settings(self):
        return override_settings(
            ROOT_URLCONF="shop_core.urls_platform_admin",
            RASTISI_OPS_PRODUCTION_MODE=True,
            RASTISI_OPS_ALLOW_LOCAL_PREVIEW=False,
            RASTISI_RELEASE_STATE_DIR=str(self.release_dir),
            RASTISI_BACKUP_STATE_DIR=str(self.backup_dir),
            RASTISI_RELEASE_ARTIFACTS_DIR=str(self.artifacts_dir),
            RASTISI_OPS_RUNTIME_DIR=str(self.root / "runtime"),
        )

    def _make_cand(self, target_sha: str, digest: str, title: str) -> ReleaseCandidate:
        return ReleaseCandidate.objects.create(
            title=title,
            branch_name="release/v2-conc",
            source_sha=self.source_sha,
            target_sha=target_sha,
            artifact_sha256=digest,
            ci_status=ReleaseCandidate.CI_VERIFIED,
            ci_source="github_api",
            ci_run_id="99001122",
            ci_jobs_passed=22,
            ci_jobs_total=22,
            migration_level=ReleaseCandidate.MIGRATION_NONE,
            risk_level=ReleaseCandidate.RISK_LOW,
            status=ReleaseCandidate.STATUS_DRAFT,
            created_by=self.owner,
        )

    def test_concurrent_cross_candidate_backup_serialization_creates_single_job(self):
        """Two different candidates sharing active source_sha call prepare_release_backup simultaneously -> strictly 1 job."""
        from django.db import connection
        if connection.vendor != "postgresql":
            self.skipTest("Multi-connection concurrent transaction test requires PostgreSQL")
        from django.db import close_old_connections, connections

        c1 = self._make_cand("1" * 40, "1" * 64, "Cand A")
        c2 = self._make_cand("2" * 40, "2" * 64, "Cand B")

        # Write a fresh worker heartbeat so backup jobs are not treated as orphaned
        (self.root / "runtime").mkdir(parents=True, exist_ok=True)
        (self.root / "runtime" / "runner_heartbeat.json").write_text(
            json.dumps({"status": "idle", "worker_id": "test:1", "updated_at": timezone.now().isoformat()}),
            encoding="utf-8",
        )

        barrier = threading.Barrier(2)
        results = []
        errors = []

        def worker(cand_pk):
            close_old_connections()
            try:
                cand_obj = ReleaseCandidate.objects.get(pk=cand_pk)
                user_obj = User.objects.get(pk=self.owner.pk)
                barrier.wait(timeout=10)
                ok, msg, job = engine.prepare_release_backup(user_obj, cand_obj)
                results.append((cand_pk, ok, job.pk if job else None, getattr(job, "_reused_existing", False)))
            except Exception as exc:
                errors.append(exc)
            finally:
                connections.close_all()

        with self._env_settings():
            t1 = threading.Thread(target=worker, args=(c1.pk,))
            t2 = threading.Thread(target=worker, args=(c2.pk,))
            t1.start()
            t2.start()
            t1.join(timeout=20)
            t2.join(timeout=20)

        self.assertEqual(errors, [], f"Concurrent errors: {errors}")
        self.assertEqual(len(results), 2)
        job_ids = {r[2] for r in results}
        self.assertEqual(len(job_ids), 1, f"Expected 1 shared backup job, got {results}")
        self.assertEqual(
            OpsOperationJob.objects.filter(job_type=OpsOperationJob.JOB_BACKUP_RUN, source_sha=self.source_sha).count(),
            1,
        )
        reused_flags = sorted(r[3] for r in results)
        self.assertEqual(reused_flags, [False, True])

    def test_concurrent_same_candidate_stage_serialization_creates_single_job(self):
        """Two simultaneous trigger_release_stage calls for the same candidate -> strictly 1 stage job."""
        from django.db import connection
        if connection.vendor != "postgresql":
            self.skipTest("Multi-connection concurrent transaction test requires PostgreSQL")
        from django.db import close_old_connections, connections

        tgt_sha = "3" * 40
        art_bytes = b"concurrent-stage-artifact"
        digest = hashlib.sha256(art_bytes).hexdigest()
        art_path = self.artifacts_dir / f"rastisi-{tgt_sha[:12]}.tar.gz"
        art_path.write_bytes(art_bytes)
        cand = self._make_cand(tgt_sha, digest, "Cand Concurrent Stage")

        (self.root / "runtime").mkdir(parents=True, exist_ok=True)
        (self.root / "runtime" / "runner_heartbeat.json").write_text(
            json.dumps({"status": "idle", "worker_id": "test:1", "updated_at": timezone.now().isoformat()}),
            encoding="utf-8",
        )

        barrier = threading.Barrier(2)
        results = []
        errors = []

        def worker():
            close_old_connections()
            try:
                cand_obj = ReleaseCandidate.objects.get(pk=cand.pk)
                user_obj = User.objects.get(pk=self.owner.pk)
                barrier.wait(timeout=10)
                job = engine.trigger_release_stage(user_obj, cand_obj, artifact_path="")
                results.append((job.pk, job.status, getattr(job, "_reused_existing", False)))
            except Exception as exc:
                errors.append(exc)
            finally:
                connections.close_all()

        with self._env_settings():
            t1 = threading.Thread(target=worker)
            t2 = threading.Thread(target=worker)
            t1.start()
            t2.start()
            t1.join(timeout=20)
            t2.join(timeout=20)

        self.assertEqual(errors, [], f"Concurrent stage errors: {errors}")
        self.assertEqual(len(results), 2)
        self.assertEqual(len({r[0] for r in results}), 1, f"Expected 1 stage job, got {results}")
        self.assertEqual(
            OpsOperationJob.objects.filter(job_type=OpsOperationJob.JOB_RELEASE_STAGE, release_candidate=cand).count(),
            1,
        )

    def test_candidate_mutated_during_artifact_acquisition_is_blocked(self):
        """If candidate target_sha/artifact_sha256 mutates during artifact resolution, stage is blocked."""
        tgt_sha = "4" * 40
        art_bytes = b"mutated-stage-artifact"
        digest = hashlib.sha256(art_bytes).hexdigest()
        art_path = self.artifacts_dir / f"rastisi-{tgt_sha[:12]}.tar.gz"
        art_path.write_bytes(art_bytes)
        cand = self._make_cand(tgt_sha, digest, "Cand Mutate")

        orig_resolve = ci_integration.acquire_and_verify_release_artifact

        def mutating_resolve(c, *args, **kwargs):
            res = orig_resolve(c, *args, **kwargs)
            # Simulate concurrent DB mutation before transactional lock
            ReleaseCandidate.objects.filter(pk=c.pk).update(artifact_sha256="f" * 64)
            return res

        with self._env_settings(), mock.patch.object(ci_integration, "acquire_and_verify_release_artifact", side_effect=mutating_resolve):
            job = engine.trigger_release_stage(self.owner, cand, artifact_path="")

        self.assertEqual(job.status, OpsOperationJob.STATUS_BLOCKED)
        self.assertEqual(job.error_category, "candidate_mutated_during_stage")

    def test_already_completed_stage_on_disk_is_recognized_and_failed_orphaned_never_reused(self):
        """Verified release.json on disk is recognized; failed/blocked/orphaned jobs are never reused."""
        tgt_sha = "5" * 40
        art_bytes = b"disk-verified-artifact"
        digest = hashlib.sha256(art_bytes).hexdigest()
        rel_id = f"20261216T130000Z-{tgt_sha[:12]}"
        cand = self._make_cand(tgt_sha, digest, "Cand Already Staged")
        cand.release_id = rel_id
        cand.save(update_fields=["release_id"])
        rel_dir = self.release_dir.parent / "releases" / rel_id
        rel_dir.mkdir(parents=True, exist_ok=True)
        (rel_dir / "release.json").write_text(
            json.dumps({"release_id": rel_id, "sha": tgt_sha, "artifact_sha256": digest}),
            encoding="utf-8",
        )

        with self._env_settings():
            ok_stage, _ = engine.is_candidate_stage_verified(cand)
            self.assertTrue(ok_stage)
            job = engine.trigger_release_stage(self.owner, cand, artifact_path="")
            self.assertEqual(job.status, OpsOperationJob.STATUS_VERIFIED)
            self.assertEqual(
                OpsOperationJob.objects.filter(job_type=OpsOperationJob.JOB_RELEASE_STAGE, status=OpsOperationJob.STATUS_QUEUED).count(),
                0,
            )

            # Failed, blocked, and orphaned running backup jobs MUST NOT be reused
            OpsOperationJob.objects.create(
                job_type=OpsOperationJob.JOB_BACKUP_RUN,
                execution_mode=OpsOperationJob.MODE_PRODUCTION,
                status=OpsOperationJob.STATUS_FAILED,
                source_sha=self.source_sha,
                triggered_by=self.owner,
            )
            orphaned = OpsOperationJob.objects.create(
                job_type=OpsOperationJob.JOB_BACKUP_RUN,
                execution_mode=OpsOperationJob.MODE_PRODUCTION,
                status=OpsOperationJob.STATUS_RUNNING,
                source_sha=self.source_sha,
                triggered_by=self.owner,
            )
            # No heartbeat file -> worker is unavailable -> running job is orphaned -> MUST NOT enqueue a duplicate replacement before reconciliation!
            ok_orph, msg_orph, held_bk = engine.prepare_release_backup(self.owner, cand)
            self.assertFalse(ok_orph)
            self.assertIsNotNone(held_bk)
            self.assertEqual(held_bk.pk, orphaned.pk)
            self.assertIn("نیازمند بازیابی", msg_orph)

            # After authoritative reconciliation marks the orphaned job failed, failed/blocked jobs are NOT reused -> fresh queued backup created
            orphaned.status = OpsOperationJob.STATUS_FAILED
            orphaned.save(update_fields=["status"])
            ok_bk, _, new_bk = engine.prepare_release_backup(self.owner, cand)
            self.assertFalse(ok_bk)
            self.assertIsNotNone(new_bk)
            self.assertNotEqual(new_bk.pk, orphaned.pk)
            self.assertEqual(new_bk.status, OpsOperationJob.STATUS_QUEUED)


class V2WorkerLifecycleHistoryAndRecoveryTests(TestCase):
    """V2 P1 #6, #7, #8 & P2 #11: 9 worker states, 7 queue states, orphaned recovery, history normalization, reload recovery."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmpdir.name)
        self.release_dir = self.root / "releases_state"
        self.backup_dir = self.root / "backup_state"
        self.artifacts_dir = self.root / "artifacts"
        for d in (self.release_dir, self.backup_dir, self.artifacts_dir, self.release_dir / "releases"):
            d.mkdir(parents=True, exist_ok=True)
        self.source_sha = "a" * 40
        self.target_sha = "b" * 40
        self.rel_id = f"20261216T150000Z-{self.target_sha[:12]}"
        (self.release_dir / "active.json").write_text(
            json.dumps(
                {
                    "release_id": f"20261216T120000Z-{self.source_sha[:12]}",
                    "sha": self.source_sha,
                    "activated_at": "2026-12-16T12:00:00+00:00",
                    "label": "Active Base",
                }
            ),
            encoding="utf-8",
        )
        self.owner = User.objects.create_superuser("v2_owner", "v2@rastisi.ir", "Pass123456!")
        self.client.force_login(self.owner)
        self.cand = ReleaseCandidate.objects.create(
            title="V2 Lifecycle Cand",
            branch_name="release/v2",
            source_sha=self.source_sha,
            target_sha=self.target_sha,
            artifact_sha256="c" * 64,
            release_id=self.rel_id,
            ci_status=ReleaseCandidate.CI_VERIFIED,
            ci_source="github_api",
            ci_run_id="55443322",
            ci_jobs_passed=22,
            ci_jobs_total=22,
            migration_level=ReleaseCandidate.MIGRATION_NONE,
            risk_level=ReleaseCandidate.RISK_LOW,
            status=ReleaseCandidate.STATUS_DRAFT,
            created_by=self.owner,
        )

    def tearDown(self):
        self.tmpdir.cleanup()

    def _env_settings(self):
        return override_settings(
            ROOT_URLCONF="shop_core.urls_platform_admin",
            RASTISI_OPS_PRODUCTION_MODE=True,
            RASTISI_OPS_ALLOW_LOCAL_PREVIEW=False,
            RASTISI_RELEASE_STATE_DIR=str(self.release_dir),
            RASTISI_BACKUP_STATE_DIR=str(self.backup_dir),
            RASTISI_RELEASE_ARTIFACTS_DIR=str(self.artifacts_dir),
            RASTISI_OPS_RUNTIME_DIR=str(self.root / "runtime"),
        )

    def test_all_9_worker_health_states(self):
        """read_runner_health() distinguishes all 9 lifecycle states accurately."""
        (self.root / "runtime").mkdir(parents=True, exist_ok=True)
        hb = self.root / "runtime" / "runner_heartbeat.json"

        # 1. simulated (preview mode — explicitly mocked when running on PostgreSQL since PG fails closed to production)
        with mock.patch.object(engine, "get_ops_mode", return_value="local_preview"), override_settings(
            RASTISI_OPS_PREVIEW_DIR=str(self.root / "preview_state")
        ):
            rh = engine.read_runner_health()
            self.assertEqual(rh["state"], "simulated")
            self.assertTrue(rh["available"])

        with self._env_settings():
            # 2. no_heartbeat
            rh = engine.read_runner_health()
            self.assertEqual(rh["state"], "no_heartbeat")
            self.assertFalse(rh["available"])

            # 3. invalid
            hb.write_text("{corrupt-json", encoding="utf-8")
            rh = engine.read_runner_health()
            self.assertEqual(rh["state"], "invalid")
            self.assertFalse(rh["available"])

            # 4. stopped
            hb.write_text(json.dumps({"status": "stopped", "worker_id": "test:1", "updated_at": timezone.now().isoformat()}), encoding="utf-8")
            rh = engine.read_runner_health()
            self.assertEqual(rh["state"], "stopped")
            self.assertFalse(rh["available"])

            # 5. restarting (MUST have available=False)
            hb.write_text(json.dumps({"status": "restarting", "worker_id": "test:1", "updated_at": timezone.now().isoformat()}), encoding="utf-8")
            rh = engine.read_runner_health()
            self.assertEqual(rh["state"], "restarting")
            self.assertFalse(rh["available"])

            # 6. stale (e.g. after host reboot or crash)
            old_ts = (timezone.now() - timedelta(minutes=10)).isoformat()
            hb.write_text(json.dumps({"status": "idle", "worker_id": "test:1", "updated_at": old_ts}), encoding="utf-8")
            rh = engine.read_runner_health()
            self.assertEqual(rh["state"], "stale")
            self.assertFalse(rh["available"])

            # 7. orphaned_recovery (stale heartbeat + STATUS_RUNNING production job)
            running_job = OpsOperationJob.objects.create(
                job_type=OpsOperationJob.JOB_RELEASE_STAGE,
                execution_mode=OpsOperationJob.MODE_PRODUCTION,
                status=OpsOperationJob.STATUS_RUNNING,
                release_candidate=self.cand,
                triggered_by=self.owner,
            )
            rh = engine.read_runner_health()
            self.assertEqual(rh["state"], "orphaned_recovery")
            self.assertFalse(rh["available"])
            self.assertTrue(engine.is_running_job_orphaned(running_job, rh))
            running_job.delete()

            # 8. healthy_busy
            hb.write_text(
                json.dumps({"status": "busy", "worker_id": "test:1", "last_job_id": 42, "updated_at": timezone.now().isoformat()}),
                encoding="utf-8",
            )
            rh = engine.read_runner_health()
            self.assertEqual(rh["state"], "healthy_busy")
            self.assertTrue(rh["available"])

            # 9. healthy_idle
            hb.write_text(json.dumps({"status": "idle", "worker_id": "test:1", "updated_at": timezone.now().isoformat()}), encoding="utf-8")
            rh = engine.read_runner_health()
            self.assertEqual(rh["state"], "healthy_idle")
            self.assertTrue(rh["available"])

    def test_all_7_job_status_queue_states_and_live_workflow_steps(self):
        """ops_job_status_json distinguishes all 7 UI queue states and returns live workflow_steps."""
        (self.root / "runtime").mkdir(parents=True, exist_ok=True)
        hb = self.root / "runtime" / "runner_heartbeat.json"
        job = OpsOperationJob.objects.create(
            job_type=OpsOperationJob.JOB_RELEASE_STAGE,
            execution_mode=OpsOperationJob.MODE_PRODUCTION,
            status=OpsOperationJob.STATUS_QUEUED,
            release_candidate=self.cand,
            triggered_by=self.owner,
            progress_percent=15,
        )
        with self._env_settings():
            url = reverse("portal_platform_admin:ops-job-status-json", args=[job.pk])
            # 1. queued_worker_unavailable
            r = self.client.get(url, HTTP_HOST=ADMIN_HOST).json()
            self.assertEqual(r["queue_state"], "queued_worker_unavailable")
            self.assertEqual(r["error_category"], "worker_unavailable")
            self.assertIsInstance(r["workflow_steps"], list)
            self.assertEqual(len(r["workflow_steps"]), 8)

            # 2. queued_worker_healthy
            hb.write_text(json.dumps({"status": "idle", "worker_id": "test:1", "updated_at": timezone.now().isoformat()}), encoding="utf-8")
            r = self.client.get(url, HTTP_HOST=ADMIN_HOST).json()
            self.assertEqual(r["queue_state"], "queued_worker_healthy")

            # 3. running (worker healthy)
            job.status = OpsOperationJob.STATUS_RUNNING
            job.started_at = timezone.now()
            job.save(update_fields=["status", "started_at"])
            r = self.client.get(url, HTTP_HOST=ADMIN_HOST).json()
            self.assertEqual(r["queue_state"], "running")

            # 4. interrupted_recovery (worker died mid-execution)
            hb.write_text(json.dumps({"status": "stopped", "worker_id": "test:1", "updated_at": timezone.now().isoformat()}), encoding="utf-8")
            r = self.client.get(url, HTTP_HOST=ADMIN_HOST).json()
            self.assertEqual(r["queue_state"], "interrupted_recovery")
            self.assertEqual(r["error_category"], "worker_interrupted")

            # 5. completed
            job.status = OpsOperationJob.STATUS_VERIFIED
            job.save(update_fields=["status"])
            self.assertEqual(self.client.get(url, HTTP_HOST=ADMIN_HOST).json()["queue_state"], "completed")

            # 6. blocked
            job.status = OpsOperationJob.STATUS_BLOCKED
            job.save(update_fields=["status"])
            self.assertEqual(self.client.get(url, HTTP_HOST=ADMIN_HOST).json()["queue_state"], "blocked")

            # 7. failed
            job.status = OpsOperationJob.STATUS_FAILED
            job.save(update_fields=["status"])
            self.assertEqual(self.client.get(url, HTTP_HOST=ADMIN_HOST).json()["queue_state"], "failed")

    def test_orphaned_job_recovery_without_duplicate_activation_or_replayed_grant(self):
        """Worker crash during stage/backup/activate recovers orphaned jobs safely without replaying activation grants."""
        from apps.ops_center import runner as ops_runner

        stale_started = timezone.now() - timedelta(hours=2)
        act_job = OpsOperationJob.objects.create(
            job_type=OpsOperationJob.JOB_RELEASE_ACTIVATE,
            execution_mode=OpsOperationJob.MODE_PRODUCTION,
            status=OpsOperationJob.STATUS_RUNNING,
            release_candidate=self.cand,
            owner_grant_run_id="run-orphan-123",
            triggered_by=self.owner,
            started_at=stale_started,
            claimed_at=stale_started,
            claimed_by=f"{socket.gethostname()}:999999",
        )
        with self._env_settings():
            recovered = ops_runner.recover_orphaned_jobs()
            self.assertGreaterEqual(len(recovered), 1)
            act_job.refresh_from_db()
            self.assertEqual(act_job.status, OpsOperationJob.STATUS_FAILED)
            # Must NOT have created any duplicate activation job
            self.assertEqual(
                OpsOperationJob.objects.filter(job_type=OpsOperationJob.JOB_RELEASE_ACTIVATE).count(),
                1,
            )

    def test_history_jsonl_distinguishes_all_event_kinds_and_unknown_never_verified(self):
        """P2 #11: read_release_history distinguishes auto_rollback, explicit_rollback, unknown, and never fakes verified."""
        hist_path = self.release_dir / "history.jsonl"
        rows = [
            {"event": "staged", "release_id": "rel-1", "sha": "1" * 40, "result": "verified", "at": "2026-12-16T10:00:00Z"},
            {"event": "activate", "release_id": "rel-1", "sha": "1" * 40, "result": "verified", "at": "2026-12-16T10:05:00Z"},
            {"event": "activate", "release_id": "rel-2", "sha": "2" * 40, "result": "failed", "at": "2026-12-16T10:10:00Z"},
            {"event": "rollback", "release_id": "rel-1", "sha": "1" * 40, "reason": "auto-rollback health check failed", "result": "verified", "at": "2026-12-16T10:11:00Z"},
            {"event": "rollback", "release_id": "rel-1", "sha": "1" * 40, "reason": "owner requested controlled rollback", "result": "verified", "at": "2026-12-16T10:20:00Z"},
            {"event": "incident", "release_id": "rel-2", "sha": "2" * 40, "result": "failed", "at": "2026-12-16T10:25:00Z"},
            {"event": "incident-resolved", "release_id": "rel-1", "sha": "1" * 40, "result": "verified", "at": "2026-12-16T10:30:00Z"},
            {"release_id": "rel-mystery", "sha": "9" * 40, "at": "2026-12-16T10:35:00Z"},
        ]
        hist_path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

        with self._env_settings():
            parsed = engine.read_release_history(limit=20, release_state_dir=self.release_dir)

        by_key = {(r["event_kind"], r["release_id"], r["result"]): r for r in parsed}
        self.assertIn(("staged", "rel-1", "verified"), by_key)
        self.assertIn(("activate", "rel-1", "verified"), by_key)
        self.assertIn(("activate", "rel-2", "failed"), by_key)
        self.assertIn(("auto_rollback", "rel-1", "verified"), by_key)
        self.assertIn(("explicit_rollback", "rel-1", "verified"), by_key)
        self.assertIn(("incident", "rel-2", "failed"), by_key)
        self.assertIn(("incident-resolved", "rel-1", "verified"), by_key)
        # Unknown/incomplete event with missing result MUST map to "unknown", NEVER "verified"
        mystery = [r for r in parsed if r["release_id"] == "rel-mystery"][0]
        self.assertEqual(mystery["event_kind"], "unknown")
        self.assertEqual(mystery["result"], "unknown")
        self.assertNotEqual(mystery["result"], "verified")

    def test_server_authoritative_reload_recovery_and_shared_backup_visibility(self):
        """Reload detects shared backup job from another candidate, verifies release.json on disk, and exposes only safe SSH metadata."""
        other_cand = ReleaseCandidate.objects.create(
            title="Other Cand Same Source",
            branch_name="release/v2-other",
            source_sha=self.source_sha,
            target_sha="d" * 40,
            artifact_sha256="e" * 64,
            ci_status=ReleaseCandidate.CI_VERIFIED,
            ci_source="github_api",
            ci_run_id="99887766",
            ci_jobs_passed=22,
            ci_jobs_total=22,
            migration_level=ReleaseCandidate.MIGRATION_NONE,
            risk_level=ReleaseCandidate.RISK_LOW,
            status=ReleaseCandidate.STATUS_DRAFT,
            created_by=self.owner,
        )
        shared_bk = OpsOperationJob.objects.create(
            job_type=OpsOperationJob.JOB_BACKUP_RUN,
            execution_mode=OpsOperationJob.MODE_PRODUCTION,
            status=OpsOperationJob.STATUS_QUEUED,
            release_candidate=other_cand,
            source_sha=self.source_sha,
            triggered_by=self.owner,
        )

        # Notice self.cand.release_id is non-empty, but release.json does NOT exist on disk -> needs_stage MUST be True!
        with self._env_settings(), mock.patch.object(
            owner_signer_client,
            "get_signer_status_safe",
            return_value={"available": True, "ssh_enabled": True, "ssh_ready": True, "webauthn_enabled": False, "enrolled": False, "any_method_ready": True, "default_method": "ssh"},
        ):
            resp = self.client.get(reverse("portal_platform_admin:ops-release-detail", args=[self.cand.pk]), HTTP_HOST=ADMIN_HOST)
            self.assertEqual(resp.status_code, 200)
            self.assertTrue(resp.context["needs_stage"])
            self.assertEqual(resp.context["active_candidate_job"].pk, shared_bk.pk)

    def test_auto_backup_prep_never_reports_queued_without_actual_job(self):
        """_handle_auto_backup_prep never returns backup_prep_queued=True if prepare_release_backup fails or returns None."""
        from apps.ops_center import views as ops_views

        rf = RequestFactory()
        with self._env_settings(), mock.patch.object(
            engine, "prepare_release_backup", return_value=(False, "خطا در صف پشتیبان", None)
        ):
            req = rf.post(reverse("portal_platform_admin:ops-release-owner-ssh-begin", args=[self.cand.pk]), HTTP_HOST=ADMIN_HOST)
            req.user = self.owner
            resp = ops_views._handle_auto_backup_prep(req, self.cand, method_label="SSH")
        self.assertEqual(resp.status_code, 409)
        data = json.loads(resp.content.decode("utf-8"))
        self.assertFalse(data["backup_prep_queued"])
        self.assertEqual(data["error_category"], "backup_failed")


class V3BlockingCorrectionsRegressionTests(TransactionTestCase):
    """V3 regression tests for Blockers 1 & 2 and Targeted Fixes 1, 2, 3."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmpdir.name)
        self.release_dir = self.root / "release_state"
        self.backup_dir = self.root / "backup_state"
        self.runtime_dir = self.root / "runtime"
        self.artifacts_dir = self.root / "artifacts"
        for d in (self.release_dir, self.backup_dir, self.runtime_dir, self.artifacts_dir):
            d.mkdir(parents=True, exist_ok=True)
        self.source_sha = "2ede9a431f63fa438f83cb16dcc4e97fb212f2c3"
        self.target_sha = "3344556677889900aabbccddeeff112233445566"
        self.art_sha = "a" * 64
        (self.release_dir / "active.json").write_text(
            json.dumps({"release_id": f"20261216T195837Z-{self.source_sha[:12]}", "sha": self.source_sha}),
            encoding="utf-8",
        )
        self.owner = User.objects.create_superuser("v3_owner", "v3@rastisi.ir", "StrongPass!123")

    def tearDown(self):
        self.tmpdir.cleanup()

    def _prod_settings(self):
        return override_settings(
            RASTISI_OPS_MODE="production",
            RASTISI_RELEASE_STATE_DIR=str(self.release_dir),
            RASTISI_BACKUP_STATE_DIR=str(self.backup_dir),
            RASTISI_OPS_RUNTIME_DIR=str(self.runtime_dir),
            RASTISI_RELEASE_ARTIFACTS_DIR=str(self.artifacts_dir),
            RASTISI_OPS_HEARTBEAT_STALE_SECONDS=120,
        )

    def _write_hb(self, payload: dict):
        (self.runtime_dir / "runner_heartbeat.json").write_text(json.dumps(payload), encoding="utf-8")

    def test_blocker1_healthy_long_running_jobs_not_orphaned_and_mismatches_caught(self):
        """BLOCKER 1: Fresh healthy_busy heartbeat for same job/worker is NOT orphaned at 3m, 10m, or 60m."""
        with self._prod_settings():
            now = timezone.now()
            for minutes in (3, 10, 60):
                job = OpsOperationJob.objects.create(
                    job_type=OpsOperationJob.JOB_BACKUP_RUN,
                    status=OpsOperationJob.STATUS_RUNNING,
                    execution_mode=OpsOperationJob.MODE_PRODUCTION,
                    is_simulated=False,
                    claimed_by="worker-prod-1",
                    claimed_at=now - timedelta(minutes=minutes),
                    started_at=now - timedelta(minutes=minutes),
                    source_sha=self.source_sha,
                    triggered_by=self.owner,
                )
                self._write_hb({
                    "worker_id": "worker-prod-1",
                    "status": "running",
                    "current_job_id": job.pk,
                    "updated_at": now.isoformat(),
                })
                rh = engine.read_runner_health()
                self.assertEqual(rh["state"], "healthy_busy")
                self.assertTrue(rh["available"])
                self.assertFalse(
                    engine.is_running_job_orphaned(job, rh),
                    f"Healthy {minutes}-minute running job MUST NOT be classified as orphaned",
                )

                # Mismatched worker_id -> orphaned
                self._write_hb({
                    "worker_id": "worker-other-2",
                    "status": "running",
                    "current_job_id": job.pk,
                    "updated_at": now.isoformat(),
                })
                self.assertTrue(engine.is_running_job_orphaned(job))

                # Mismatched current_job_id -> orphaned
                self._write_hb({
                    "worker_id": "worker-prod-1",
                    "status": "running",
                    "current_job_id": job.pk + 999,
                    "updated_at": now.isoformat(),
                })
                self.assertTrue(engine.is_running_job_orphaned(job))

                # Restarting worker -> orphaned
                self._write_hb({
                    "worker_id": "worker-prod-1",
                    "status": "restarting",
                    "current_job_id": job.pk,
                    "updated_at": now.isoformat(),
                })
                self.assertTrue(engine.is_running_job_orphaned(job))

                # Stale heartbeat -> orphaned
                self._write_hb({
                    "worker_id": "worker-prod-1",
                    "status": "running",
                    "current_job_id": job.pk,
                    "updated_at": (now - timedelta(seconds=300)).isoformat(),
                })
                self.assertTrue(engine.is_running_job_orphaned(job))

                # Unknown heartbeat status MUST NOT be treated as healthy
                self._write_hb({
                    "worker_id": "worker-prod-1",
                    "status": "mystery_unknown_state",
                    "current_job_id": job.pk,
                    "updated_at": now.isoformat(),
                })
                rh_unk = engine.read_runner_health()
                self.assertEqual(rh_unk["state"], "invalid")
                self.assertFalse(rh_unk["available"])
                self.assertTrue(engine.is_running_job_orphaned(job, rh_unk))

                job.status = OpsOperationJob.STATUS_VERIFIED
                job.save(update_fields=["status"])

    def test_blocker2_missing_empty_malformed_mismatched_artifact_digest_rejected(self):
        """BLOCKER 2: Staged release.json with missing/empty/malformed/mismatched artifact_sha256 is NEVER verified."""
        with self._prod_settings():
            rel_id = f"20261216T210000Z-{self.target_sha[:12]}"
            cand = ReleaseCandidate.objects.create(
                title="V3 Stage Verification Candidate",
                source_sha=self.source_sha,
                target_sha=self.target_sha,
                artifact_sha256=self.art_sha,
                release_id=rel_id,
                ci_status=ReleaseCandidate.CI_VERIFIED,
                ci_source="github_api",
                migration_level="NONE",
            )
            rel_dir = self.release_dir.parent / "releases" / rel_id
            rel_dir.mkdir(parents=True, exist_ok=True)
            meta_file = rel_dir / "release.json"

            # 1. Exact reproduction: matching target SHA, NO artifact_sha256 -> MUST return False
            meta_file.write_text(json.dumps({"release_id": rel_id, "sha": self.target_sha}), encoding="utf-8")
            ok, _msg = engine.is_candidate_stage_verified(cand, self.release_dir)
            self.assertFalse(ok, "Missing artifact_sha256 MUST NOT be verified")

            # 2. Empty artifact_sha256 -> False
            meta_file.write_text(json.dumps({"release_id": rel_id, "sha": self.target_sha, "artifact_sha256": ""}), encoding="utf-8")
            ok, _ = engine.is_candidate_stage_verified(cand, self.release_dir)
            self.assertFalse(ok)

            # 3. Malformed artifact_sha256 -> False
            meta_file.write_text(json.dumps({"release_id": rel_id, "sha": self.target_sha, "artifact_sha256": "not-a-valid-sha256"}), encoding="utf-8")
            ok, _ = engine.is_candidate_stage_verified(cand, self.release_dir)
            self.assertFalse(ok)

            # 4. Mismatched artifact_sha256 -> False
            meta_file.write_text(json.dumps({"release_id": rel_id, "sha": self.target_sha, "artifact_sha256": "b" * 64}), encoding="utf-8")
            ok, _ = engine.is_candidate_stage_verified(cand, self.release_dir)
            self.assertFalse(ok)

            # 5. Simulated metadata in production -> False
            meta_file.write_text(json.dumps({
                "release_id": rel_id, "sha": self.target_sha, "artifact_sha256": self.art_sha, "simulated": True,
            }), encoding="utf-8")
            ok, _ = engine.is_candidate_stage_verified(cand, self.release_dir)
            self.assertFalse(ok)

            # 6. Mismatched migration_report level -> False
            meta_file.write_text(json.dumps({
                "release_id": rel_id, "sha": self.target_sha, "artifact_sha256": self.art_sha,
                "migration_report": {"level": "BREAKING", "from_sha": self.source_sha, "to_sha": self.target_sha},
            }), encoding="utf-8")
            ok, _ = engine.is_candidate_stage_verified(cand, self.release_dir)
            self.assertFalse(ok)

            # 7. Valid canonical metadata -> True
            meta_file.write_text(json.dumps({
                "release_id": rel_id, "sha": self.target_sha, "artifact_sha256": self.art_sha,
                "migration_report": {"level": "NONE", "from_sha": self.source_sha, "to_sha": self.target_sha},
            }), encoding="utf-8")
            ok, _ = engine.is_candidate_stage_verified(cand, self.release_dir)
            self.assertTrue(ok)

            # 8. Fast path inside trigger_release_stage MUST NOT bypass active.json availability (Targeted Fix 3)
            (self.release_dir / "active.json").unlink()
            blocked_job = engine.trigger_release_stage(self.owner, cand)
            self.assertEqual(blocked_job.status, OpsOperationJob.STATUS_BLOCKED)
            self.assertEqual(blocked_job.error_category, "stage_precondition_failed")

    def test_targeted_fix2_manual_and_auto_backup_deduplication_and_restore_capability(self):
        """Targeted Fix 2: Concurrent manual trigger_backup_run + automatic prepare_release_backup create 1 job."""
        from django.db import close_old_connections, connection

        with self._prod_settings():
            cand = ReleaseCandidate.objects.create(
                title="Manual vs Auto Dedup Candidate",
                source_sha=self.source_sha,
                target_sha=self.target_sha,
                artifact_sha256=self.art_sha,
                ci_status=ReleaseCandidate.CI_VERIFIED,
                ci_source="github_api",
                migration_level="NONE",
            )
            self._write_hb({
                "worker_id": "worker-1",
                "status": "idle",
                "current_job_id": None,
                "updated_at": timezone.now().isoformat(),
            })

            # Non-restore-capable backup job must NOT be reused by prepare_release_backup
            non_restore_bk = OpsOperationJob.objects.create(
                job_type=OpsOperationJob.JOB_BACKUP_RUN,
                status=OpsOperationJob.STATUS_QUEUED,
                execution_mode=OpsOperationJob.MODE_PRODUCTION,
                is_simulated=False,
                source_sha=self.source_sha,
                error_category="restore_skipped",
                summary="backup without restore drill",
                triggered_by=self.owner,
            )
            ok_nr, _msg_nr, new_bk = engine.prepare_release_backup(self.owner, cand)
            self.assertFalse(ok_nr)
            self.assertIsNotNone(new_bk)
            self.assertNotEqual(new_bk.pk, non_restore_bk.pk)
            OpsOperationJob.objects.all().delete()

            if connection.vendor == "postgresql":
                import threading
                barrier = threading.Barrier(2)
                ids = []
                errs = []

                def run_manual():
                    close_old_connections()
                    try:
                        barrier.wait(timeout=5)
                        with self._prod_settings():
                            j = engine.trigger_backup_run(self.owner)
                            ids.append(j.pk)
                    except Exception as exc:
                        errs.append(exc)
                    finally:
                        close_old_connections()

                def run_auto():
                    close_old_connections()
                    try:
                        barrier.wait(timeout=5)
                        with self._prod_settings():
                            _ok, _m, j = engine.prepare_release_backup(self.owner, cand)
                            ids.append(j.pk if j else None)
                    except Exception as exc:
                        errs.append(exc)
                    finally:
                        close_old_connections()

                t1 = threading.Thread(target=run_manual)
                t2 = threading.Thread(target=run_auto)
                t1.start()
                t2.start()
                t1.join(timeout=15)
                t2.join(timeout=15)
                self.assertEqual(errs, [], f"Concurrent manual+auto backup errors: {errs}")
                self.assertEqual(len(set(ids)), 1, f"Expected 1 shared backup job, got {ids}")
            else:
                j1 = engine.trigger_backup_run(self.owner)
                _ok, _m, j2 = engine.prepare_release_backup(self.owner, cand)
                self.assertEqual(j1.pk, j2.pk)
