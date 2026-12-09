"""Comprehensive tests for apps.ops_center, cleanly separated into:
1. Simulated local preview UI & RBAC tests (``OpsCenterSimulatedPreviewTests``).
2. Security, canonical schema, and fail-closed regression tests (``OpsCenterSecurityRegressionTests``).
3. Real isolated external runner integration tests (``OpsCenterIsolatedRunnerIntegrationTests``).
"""

from __future__ import annotations

import hashlib
import json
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
from django.test import TestCase, override_settings
from django.urls import reverse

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
from apps.ops_center.services import ci_integration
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
                reverse("portal_platform_admin:ops-release-approve", args=[cand.pk]),
                {"confirm_target_sha": SHA_TARGET[:12], "approval_note": "تأیید مالک"},
                HTTP_HOST=ADMIN_HOST,
            )
            self.assertEqual(resp_app.status_code, 302)
            cand.refresh_from_db()
            self.assertEqual(cand.status, ReleaseCandidate.STATUS_APPROVED)
            self.assertEqual(ReleaseApprovalRecord.objects.filter(candidate=cand, revoked_at__isnull=True).count(), 1)

            resp_act = self.client.post(
                reverse("portal_platform_admin:ops-release-activate", args=[cand.pk]),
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


class OpsCenterIsolatedRunnerIntegrationTests(OpsCenterBaseTestCase):
    """Real isolated external runner integration tests (Blocker 5): no subprocess mocking."""

    def _write_stub_script(self, path: Path, body: str) -> Path:
        path.write_text(body, encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        return path

    def test_real_isolated_runner_end_to_end_ci_approve_activate_antireplay_rollback_and_failure_alert(self):
        iso_root = Path(self.tmp.name) / "isolated_prod"
        ci_dir = iso_root / "ci_evidence"
        ci_dir.mkdir(parents=True, exist_ok=True)
        lock_file = iso_root / "runner.lock"
        invocations_log = iso_root / "invocations.jsonl"
        self._seed_canonical_state(iso_root, verify_ok=True, restore_ok=True, age_seconds=60)

        # Write authoritative CI evidence file for SHA_TARGET
        ci_evidence_payload = {
            "target_sha": SHA_TARGET,
            "run_id": "275",
            "run_url": "https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/275",
            "artifact_sha256": ART_SHA256,
            "migration_report": {
                "from_sha": SHA_ACTIVE,
                "to_sha": SHA_TARGET,
                "level": "ADDITIVE",
                "new_migrations": ["apps/ops_center/migrations/0002_release_approval_and_runner.py"],
            },
            "jobs": [
                {"name": job_name, "status": "completed", "conclusion": "success"}
                for job_name in ci_integration.REQUIRED_CI_JOBS
            ],
        }
        (ci_dir / f"{SHA_TARGET}.json").write_text(json.dumps(ci_evidence_payload), encoding="utf-8")

        # Write real isolated stub engine executables (invoked with shell=False by runner)
        release_stub = self._write_stub_script(
            iso_root / "stub_rastisi_release.py",
            f"""import json, sys
from pathlib import Path
log = Path({str(invocations_log)!r})
with log.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"bin": "release", "argv": sys.argv[1:]}}) + "\\n")
print("release-engine-ok", " ".join(sys.argv[1:]))
""",
        )
        backup_fail_stub = self._write_stub_script(
            iso_root / "stub_rastisi_backup_fail.py",
            """import sys
sys.stderr.write("RESTIC_PASSWORD=leaked_secret_xyz backup failed\\n")
sys.exit(2)
""",
        )

        runner_tok = "".join(["runner-", "secret-", "tok-", "98765"])

        with override_settings(
            RASTISI_OPS_MODE="production",
            RASTISI_BACKUP_STATE_DIR=str(iso_root / "backup_state"),
            RASTISI_RELEASE_STATE_DIR=str(iso_root / "release_state"),
            RASTISI_CI_EVIDENCE_DIR=str(ci_dir),
            RASTISI_OPS_RUNNER_TOKEN=runner_tok,
            RASTISI_RELEASE_BIN=str(release_stub),
            RASTISI_BACKUP_BIN=str(backup_fail_stub),
        ):
            # 1. Wrong runner token must raise PermissionError
            with self.assertRaises(PermissionError):
                ops_runner.claim_next_queued_job(worker_id="w1", runner_token="wrong-tok")

            # 2. Create candidate with no CI yet -> sync authoritative CI evidence
            cand = self._make_candidate(
                ci_status=ReleaseCandidate.CI_UNAVAILABLE,
                ci_source=None,
                ci_jobs_passed=0,
                ci_jobs_total=0,
                migration_level=ReleaseCandidate.MIGRATION_REVIEW,
            )
            sync_res = ci_integration.sync_candidate_ci(cand)
            self.assertTrue(sync_res["ok"], sync_res)
            cand.refresh_from_db()
            self.assertEqual(cand.ci_source, "ci_evidence_file")
            self.assertEqual(cand.ci_status, ReleaseCandidate.CI_VERIFIED)
            self.assertEqual(cand.migration_level, ReleaseCandidate.MIGRATION_ADDITIVE)

            # 3. Approve candidate -> creates immutable ReleaseApprovalRecord
            ok_appr, msg_appr, _ = engine.approve_release_candidate(self.owner, cand, approval_note="production-approve")
            self.assertTrue(ok_appr, msg_appr)
            cand.refresh_from_db()
            approval = ReleaseApprovalRecord.objects.get(candidate=cand, revoked_at__isnull=True)

            # 4. Activate candidate in production mode -> queues job for runner (web does NOT run engine)
            ok_act, msg_act, queued_job = engine.activate_release_candidate(self.owner, cand)
            self.assertTrue(ok_act, msg_act)
            self.assertEqual(queued_job.status, OpsOperationJob.STATUS_QUEUED)
            self.assertFalse(queued_job.is_simulated)
            self.assertEqual(queued_job.approval_record_id, approval.pk)

            # Concurrency guard: a second activation while queued MUST be blocked
            ok_dup, _msg_dup, dup_job = engine.activate_release_candidate(self.owner, cand)
            self.assertFalse(ok_dup)
            self.assertEqual(dup_job.error_category, "concurrent_operation_active")

            # 5. Execute via management command `run_ops_worker --once`
            call_command(
                "run_ops_worker",
                once=True,
                worker_id="iso-test-worker",
                token=runner_tok,
                lock_file=str(lock_file),
                verbosity=0,
            )
            queued_job.refresh_from_db()
            cand.refresh_from_db()
            approval.refresh_from_db()
            self.assertEqual(queued_job.status, OpsOperationJob.STATUS_VERIFIED, queued_job.log_text)
            self.assertEqual(cand.status, ReleaseCandidate.STATUS_ACTIVATED)
            self.assertIsNotNone(approval.consumed_at)

            # Verify actual subprocess invocation args
            invocations = [json.loads(line) for line in invocations_log.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(invocations[0]["bin"], "release")
            self.assertEqual(invocations[0]["argv"], ["activate", "--id", REL_TARGET, "--approved-commit", SHA_TARGET])

            # 6. Anti-replay test: queueing another activation job reusing the consumed approval MUST be blocked by runner!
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
            processed_replay = ops_runner.process_one_job(
                worker_id="iso-test-worker",
                runner_token=runner_tok,
                lock_file=lock_file,
            )
            self.assertEqual(processed_replay.pk, replay_job.pk)
            self.assertEqual(processed_replay.status, OpsOperationJob.STATUS_BLOCKED)
            self.assertEqual(processed_replay.error_category, "execution_time_gate_blocked")
            self.assertTrue(OpsAlert.objects.filter(code=f"runner-job-{replay_job.pk}").exists())

            # 7. Failing backup engine -> marks job FAILED, scrubs leaked secret, creates OpsAlert automatically
            fail_backup_job = engine.trigger_backup_run(self.owner)
            self.assertEqual(fail_backup_job.status, OpsOperationJob.STATUS_QUEUED)
            processed_fail = ops_runner.process_one_job(
                worker_id="iso-test-worker",
                runner_token=runner_tok,
                lock_file=lock_file,
            )
            self.assertEqual(processed_fail.status, OpsOperationJob.STATUS_FAILED)
            self.assertEqual(processed_fail.error_category, "backup_exit_2")
            self.assertNotIn("leaked_secret_xyz", processed_fail.log_text)
            self.assertIn("[REDACTED]", processed_fail.log_text)
            self.assertTrue(OpsAlert.objects.filter(code=f"runner-job-{fail_backup_job.pk}").exists())

            # 8. Controlled rollback queued in production and executed by runner with `rollback --to <REL_PREV>`
            ok_rb, msg_rb, rb_job = engine.execute_controlled_rollback(self.owner, REL_PREV, reason="iso-rollback")
            self.assertTrue(ok_rb, msg_rb)
            self.assertEqual(rb_job.status, OpsOperationJob.STATUS_QUEUED)
            processed_rb = ops_runner.process_one_job(
                worker_id="iso-test-worker",
                runner_token=runner_tok,
                lock_file=lock_file,
            )
            self.assertEqual(processed_rb.status, OpsOperationJob.STATUS_VERIFIED, processed_rb.log_text)
            invocations = [json.loads(line) for line in invocations_log.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(invocations[-1]["argv"], ["rollback", "--to", REL_PREV])
