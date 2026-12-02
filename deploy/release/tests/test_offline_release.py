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
        self.assertIsNone(self.s.status()["in_progress"])
        self.assertEqual(self.s.history()[-1]["result"], "activated-under-maintenance")
        rollback = self.s.release("rollback", "--unsafe-ack", R.UNSAFE_ROLLBACK_PHRASE)
        self.assertEqual(rollback.returncode, C.EXIT_POLICY)
        self.assertEqual(self.s.status()["current_sha"], self.sha)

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
