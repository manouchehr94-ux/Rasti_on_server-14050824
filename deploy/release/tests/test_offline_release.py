"""Offline choreography using real release state, flock, subprocesses and stage."""

import json
import os
from pathlib import Path
import subprocess
import time
import sys
import unittest
from unittest import mock

import harness
sys.path.insert(0, str(harness.TOOLS))
import laptop_backup_source
import offline_release as O
import rastisi_common as C
import rastisi_release as R


class OfflineReleaseTests(unittest.TestCase):
    def setUp(self):
        self.s = harness.Sandbox()
        env = mock.patch.dict(os.environ, self.s.env)
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self.s.close)
        self.source = self.s.cutover()
        self.migrations = ["core.0002_review_a", "core.0003_review_b"]
        self.target, self.sha = self.stage()
        self.cfg = C.Config(self.s.conf)
        self.state = R.State(self.cfg)
        self.run_id = R.new_run_id()
        self.backup = self.state.dir / "last_backup.json"
        self.s.record_backup(minutes_ago=1)
        self.snapshot = self.s.db.read_bytes()
        self.approval = self.make_approval()
        self.s.set_flags(service_inactive=True)
        for obj, attr, options in (
            (O.os, "geteuid", {"return_value": 1000}),
            (O, "read_approval", {"side_effect": lambda *_: (self.approval, "a" * 64)}),
            (O, "check_fence", {"side_effect": self.fence}),
        ):
            patcher = mock.patch.object(obj, attr, **options)
            self.addCleanup(patcher.stop)
            patcher.start()
        self.blocked_phase = None
        self.fence_checks = []

    def stage(self):
        def set_metadata(root):
            path = root / "release-manifest.json"
            manifest = json.loads(path.read_text())
            manifest["from_sha"] = self.source
            manifest["migration_report"].update(
                from_sha=self.source, to_sha=manifest["sha"], requires_allow_migrations=True,
                requires_destructive_ack=False,
            )
            path.write_text(json.dumps(manifest))

        return self.s.make_and_stage(migrations=self.migrations, level="REVIEW", tamper=set_metadata)

    def make_approval(self):
        meta = R.read_release(self.cfg, self.target)
        stamp = lambda offset: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + offset))
        return dict(
            run_id=self.run_id, release=self.target, from_sha=self.source, to_sha=self.sha,
            tree_sha=meta["tree_sha"], artifact_sha256=meta["artifact_sha256"], lock_sha256=meta["lock_sha256"],
            manifest_sha256=meta["manifest_sha256"],
            fenced_at=stamp(-180), backup_started_at=stamp(-120), expires_at=stamp(120),
            backup_record_sha256=C.sha256_file(self.backup), inventory_sha256="b" * 64,
            migrations=self.migrations[:], restore_drill_ref="synthetic restore",
            artifact_ci_ref="synthetic CI",
        )

    def fence(self, _cfg, _approval, phase):
        self.fence_checks.append(phase)
        if phase == self.blocked_phase:
            raise ValueError("unfenced database writer")
        if phase == "before-reopen":
            self.assertEqual(self.s.db_state()["applied"][-2:], self.migrations)

    def activate(self):
        result = O.activate(self.cfg, self.run_id, R)
        self.last_result = (self.state.dir / "runs" / self.run_id / "result.json").read_text()
        return result

    def test_success_updates_canonical_state_and_preserves_rows_and_media(self):
        before = self.s.data_fingerprint()

        def fenced_service_restart(cfg, state, runner, target, previous):
            self.s.set_flags(service_inactive=False)
            original(cfg, state, runner, target, previous)

        original = R.switch_to
        finish = R.Runner.finish

        def check_completion(runner, code, result, **details):
            self.assertEqual(code, C.EXIT_OK)
            self.assertFalse(self.state.in_progress_file.exists())
            self.assertEqual(self.state.active()["current"], self.target)
            return finish(runner, code, result, **details)

        with (mock.patch.object(R, "switch_to", side_effect=fenced_service_restart),
              mock.patch.object(R.Runner, "finish", check_completion)):
            self.assertEqual(self.activate(), C.EXIT_OK, self.last_result)
        self.assertEqual(self.fence_checks, ["before-migration"] * 3 + ["before-reopen"])
        self.assertEqual(self.s.data_fingerprint(), before)
        active = self.s.status()["active"]
        self.assertEqual(active["sha"], self.sha)
        self.assertFalse(active["rollback_safe_to_previous"])
        self.assertEqual(active["manifest_sha256"], R.read_release(self.cfg, self.target)["manifest_sha256"])
        self.assertIsNone(self.s.status()["in_progress"])
        self.assertEqual(self.s.history()[-1]["result"], "activated-under-maintenance")
        rollback = self.s.release("rollback", "--unsafe-ack", R.UNSAFE_ROLLBACK_PHRASE)
        self.assertEqual(rollback.returncode, C.EXIT_POLICY)
        self.assertEqual(self.s.status()["current_sha"], self.sha)

    def test_tampered_staged_app_refused_before_migration(self):
        path = self.cfg.releases / self.target / "app/manage.py"
        path.chmod(0o644)
        path.write_text("# corrupted after staging")
        self.assertEqual(self.activate(), C.EXIT_POLICY, self.last_result)
        self.assertEqual(self.s.db.read_bytes(), self.snapshot)
        self.assertIsNone(self.state.active().get("manifest_sha256"))
        self.assertEqual(self.s.status()["current_sha"], self.source)

    def test_writer_backup_and_plan_fail_before_migration(self):
        for name in ("writer", "database-session", "backup", "old-backup", "plan"):
            with self.subTest(name=name):
                self.run_id = R.new_run_id()
                approval = self.make_approval()
                self.approval = approval
                self.blocked_phase = "before-migration" if name == "writer" else None
                self.s.set_control({"database_writer": name == "database-session"})
                if name == "backup":
                    approval["backup_record_sha256"] = "0" * 64
                if name == "old-backup":
                    approval["fenced_at"] = approval["expires_at"]
                if name == "plan":
                    approval["migrations"].reverse()
                self.assertEqual(self.activate(), C.EXIT_POLICY)
                self.assertEqual(self.s.db.read_bytes(), self.snapshot)
                self.assertIsNone(self.s.status()["in_progress"])

    def test_shared_backup_lock_prevents_activation(self):
        import fcntl
        with self.state.lock_file.open() as lock:
            fcntl.flock(lock, fcntl.LOCK_SH)
            with self.assertRaises(R.Abort) as error:
                self.activate()
            self.assertEqual(error.exception.code, C.EXIT_BUSY)
        self.assertFalse((self.state.dir / "runs" / self.run_id).exists())

    def test_laptop_backup_stream_cannot_start_during_activation(self):
        lock = R.Lock(self.state.lock_file)
        self.assertTrue(lock.acquire())
        try:
            with mock.patch.object(laptop_backup_source, "stream_backup") as stream:
                self.assertEqual(laptop_backup_source.stream_locked(self.cfg, "database"), C.EXIT_BUSY)
                stream.assert_not_called()
        finally:
            lock.release()

    def test_partial_migration_retains_marker_blocks_retry_and_cron(self):
        self.s.set_control({"migrate": "fail_after_first"})
        self.assertEqual(self.activate(), C.EXIT_NEEDS_HUMAN, self.last_result)
        status = self.s.status()
        self.assertEqual(status["in_progress"]["phase"], "offline-migrate")
        self.assertEqual(status["current_sha"], self.source)
        self.assertIsNotNone(status["incident"])
        self.assertIn(self.migrations[0], self.s.db_state()["applied"])
        with self.assertRaises(R.Abort):
            self.activate()
        cron = subprocess.run(
            ["bash", str(harness.TOOLS / "run_current_job.sh")],
            env={"RASTISI_RELEASE_BASE": str(self.s.base)}, capture_output=True,
        )
        self.assertEqual(cron.returncode, C.EXIT_BUSY)
        # Rehearse restoring the pre-window data into an isolated recovery destination.
        restored = self.s.root / "recovery-db.json"
        restored.write_bytes(self.snapshot)
        self.assertEqual(json.loads(restored.read_bytes())["applied"], ["core.0001_initial"])
        self.assertEqual(json.loads(restored.read_bytes())["rows"], self.s.db_state()["rows"])

    def test_successful_systemctl_but_service_skipped_is_diagnosed(self):
        # ExecCondition can skip a restart without systemctl returning failure.
        with mock.patch.object(R.Runner, "say"), mock.patch.object(R, "verify_release") as verify:
            self.assertEqual(self.activate(), C.EXIT_NEEDS_HUMAN, self.last_result)
        verify.assert_not_called()
        result = json.loads(self.last_result)
        self.assertEqual(result["phase"], "offline-verify")
        self.assertEqual(result["failure_reason"], "web-service-not-active-after-switch")
        self.assertEqual(self.state.active()["sha"], self.source)
        self.assertIsNotNone(self.state.incident())

    def test_failed_restart_keeps_target_link_and_blocks_code_rollback(self):
        self.s.set_flags(fail_restart=True)
        self.assertEqual(self.activate(), C.EXIT_NEEDS_HUMAN, self.last_result)
        status = self.s.status()
        self.assertEqual(status["current_sha"], self.sha)
        self.assertEqual(status["active"]["sha"], self.source)
        self.assertEqual(status["in_progress"]["phase"], "offline-switch")
        self.assertNotEqual(self.s.release("rollback").returncode, C.EXIT_OK)


class FenceVerifierTests(unittest.TestCase):
    def test_non_owned_missing_or_incomplete_fence_is_refused(self):
        approval = dict(run_id=R.new_run_id(), inventory_sha256="c" * 64)
        cfg = mock.Mock()
        cfg.get.return_value = str(Path(__file__).resolve())
        with mock.patch.object(O.laptop_receipt, "signers_trusted", return_value=False):
            with self.assertRaises(ValueError):
                O.check_fence(cfg, approval, "before-migration")
        with mock.patch.object(O.laptop_receipt, "signers_trusted", return_value=True):
            with mock.patch.object(O.subprocess, "run", return_value=mock.Mock(stdout=b"{}")):
                with self.assertRaises(ValueError):
                    O.check_fence(cfg, approval, "before-migration")

    def test_numeric_fence_evidence_is_refused(self):
        approval = dict(run_id=R.new_run_id(), inventory_sha256="c" * 64)
        cfg = mock.Mock()
        cfg.get.return_value = str(Path(__file__).resolve())
        status = dict(approval, phase="before-migration", edge_fenced=1, other_writers_fenced=True)
        with (mock.patch.object(O.laptop_receipt, "signers_trusted", return_value=True),
              mock.patch.object(O.subprocess, "run", return_value=mock.Mock(stdout=json.dumps(status)))):
            with self.assertRaises(ValueError):
                O.check_fence(cfg, approval, "before-migration")


class DestructiveOfflineReleaseTests(unittest.TestCase):
    def setUp(self):
        self.s = harness.Sandbox()
        env = mock.patch.dict(os.environ, self.s.env)
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self.s.close)
        self.source = self.s.cutover()
        self.migrations = ["stores.0029_domain_a", "stores.0031_domain_b"]
        def set_metadata(root):
            path = root / "release-manifest.json"
            manifest = json.loads(path.read_text())
            manifest["from_sha"] = self.source
            manifest["migration_report"].update(
                level="DESTRUCTIVE",
                rollback_safe=False,
                from_sha=self.source,
                to_sha=manifest["sha"],
                requires_allow_migrations=True,
                requires_destructive_ack=True,
                destructive_ack_phrase="I-ACCEPT-DESTRUCTIVE-MIGRATION-" + manifest["sha"][:12],
            )
            path.write_text(json.dumps(manifest))
        self.target, self.sha = self.s.make_and_stage(
            migrations=self.migrations, level="DESTRUCTIVE", tamper=set_metadata,
        )
        self.phrase = "I-ACCEPT-DESTRUCTIVE-MIGRATION-" + self.sha[:12]
        self.cfg = C.Config(self.s.conf)
        self.state = R.State(self.cfg)
        self.backup = self.state.dir / "last_backup.json"
        self.s.record_backup(minutes_ago=1)
        self.s.set_flags(service_inactive=True)
        for obj, attr, options in (
            (O.os, "geteuid", {"return_value": 1000}),
            (O, "check_fence", {"side_effect": lambda *_a: None}),
        ):
            patcher = mock.patch.object(obj, attr, **options)
            self.addCleanup(patcher.stop)
            patcher.start()

    def _base_approval(self, run_id, **extra):
        meta = R.read_release(self.cfg, self.target)
        stamp = lambda offset: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + offset))
        data = dict(
            schema=1,
            service=self.cfg.get("service"),
            backup_database=self.cfg.get("backup_database"),
            base_dir=self.cfg.get("base_dir"),
            run_id=run_id, release=self.target, from_sha=self.source, to_sha=self.sha,
            tree_sha=meta["tree_sha"], artifact_sha256=meta["artifact_sha256"], lock_sha256=meta["lock_sha256"],
            manifest_sha256=meta["manifest_sha256"],
            fenced_at=stamp(-180), backup_started_at=stamp(-120), expires_at=stamp(120),
            backup_record_sha256=C.sha256_file(self.backup), inventory_sha256="b" * 64,
            migrations=self.migrations[:], restore_drill_ref="pg-rehearsal-001",
            artifact_ci_ref="ci-pr51-verified",
        )
        data.update(extra)
        return data

    def test_read_approval_rejects_missing_destructive_fields_or_unknown_level(self):
        approval_dir = self.s.root / "approvals"
        approval_dir.mkdir(exist_ok=True)
        self.cfg._v["offline_approval_dir"] = str(approval_dir)
        with mock.patch.object(O.laptop_receipt, "signers_trusted", return_value=True):
            for bad_extra in (
                {"migration_level": "UNKNOWN"},
                {"migration_level": "DESTRUCTIVE", "destructive_ack_phrase": self.phrase, "recovery_point_ref": "rp-1"},
                {"migration_level": "DESTRUCTIVE", "destructive_ack_phrase": self.phrase, "owner_destructive_approval_ref": "own-1"},
                {"migration_level": "DESTRUCTIVE", "recovery_point_ref": "rp-1", "owner_destructive_approval_ref": "own-1"},
            ):
                rid = R.new_run_id()
                (approval_dir / (rid + ".json")).write_text(json.dumps(self._base_approval(rid, **bad_extra)))
                with self.assertRaises(ValueError):
                    O.read_approval(self.cfg, rid)

    def test_destructive_release_refused_with_review_or_wrong_phrase_and_succeeds_when_bound(self):
        # 1. Default REVIEW approval refuses DESTRUCTIVE report
        rid1 = R.new_run_id()
        app1 = self._base_approval(rid1)
        with mock.patch.object(O, "read_approval", return_value=(app1, "a" * 64)):
            self.assertEqual(O.activate(self.cfg, rid1, R), C.EXIT_POLICY)
        self.assertEqual(self.s.status()["current_sha"], self.source)

        # 2. Mismatched destructive_ack_phrase refuses before migration
        rid2 = R.new_run_id()
        app2 = self._base_approval(
            rid2,
            migration_level="DESTRUCTIVE",
            destructive_ack_phrase="I-ACCEPT-DESTRUCTIVE-MIGRATION-000000000000",
            recovery_point_ref="pg-backup-pre-pr51",
            owner_destructive_approval_ref="owner-pr51-sig",
        )
        with mock.patch.object(O, "read_approval", return_value=(app2, "b" * 64)):
            self.assertEqual(O.activate(self.cfg, rid2, R), C.EXIT_POLICY)
        self.assertEqual(self.s.status()["current_sha"], self.source)

        # A root-approved manifest digest is mandatory and immutable.
        rid_bad = R.new_run_id()
        bad = self._base_approval(rid_bad, migration_level="DESTRUCTIVE",
                                  destructive_ack_phrase=self.phrase,
                                  recovery_point_ref="pg-backup-pre-pr51",
                                  owner_destructive_approval_ref="owner-pr51-sig",
                                  manifest_sha256="0"*64)
        with mock.patch.object(O, "read_approval", return_value=(bad, "a"*64)):
            self.assertEqual(O.activate(self.cfg, rid_bad, R), C.EXIT_POLICY)
        self.assertEqual(self.s.status()["current_sha"], self.source)

        # 3. Exact bound DESTRUCTIVE approval succeeds and writes full audit history
        rid3 = R.new_run_id()
        app3 = self._base_approval(
            rid3,
            migration_level="DESTRUCTIVE",
            destructive_ack_phrase=self.phrase,
            recovery_point_ref="pg-backup-pre-pr51",
            owner_destructive_approval_ref="owner-pr51-sig",
        )
        original_switch = R.switch_to
        def fenced_service_restart(cfg, state, runner, target, previous):
            self.s.set_flags(service_inactive=False)
            original_switch(cfg, state, runner, target, previous)
        with (mock.patch.object(O, "read_approval", return_value=(app3, "c" * 64)),
              mock.patch.object(R, "switch_to", side_effect=fenced_service_restart)):
            rc3 = O.activate(self.cfg, rid3, R)
            res3 = (self.state.dir / "runs" / rid3 / "result.json").read_text()
            self.assertEqual(rc3, C.EXIT_OK, res3)
        self.assertEqual(self.s.status()["current_sha"], self.sha)
        history = [
            json.loads(line)
            for line in (self.state.dir / "history.jsonl").read_text().splitlines()
            if line.strip()
        ]
        approved = [h for h in history if h.get("event") == "offline-approved"][-1]
        self.assertEqual(approved["migration_level"], "DESTRUCTIVE")
        self.assertEqual(approved["recovery_point_ref"], "pg-backup-pre-pr51")
        self.assertEqual(approved["owner_destructive_approval_ref"], "owner-pr51-sig")
        self.assertIn("destructive_ack_sha256", approved)
        self.assertFalse(self.s.status()["active"]["rollback_safe_to_previous"])
        rollback = self.s.release("rollback", "--unsafe-ack", R.UNSAFE_ROLLBACK_PHRASE)
        self.assertEqual(rollback.returncode, C.EXIT_POLICY)
        self.assertEqual(json.loads(rollback.stdout.strip().splitlines()[-1])["message"],
                         "code-only rollback from a DESTRUCTIVE release requires separately verified recovery")
        self.assertEqual(self.s.status()["current_sha"], self.sha)
