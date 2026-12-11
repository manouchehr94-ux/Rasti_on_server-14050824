"""Unit tests for Package B backup evidence verification, fail-closed blockers, and no-legacy-fallback."""

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import backup_evidence as EV  # noqa: E402
import rastisi_common as C  # noqa: E402
import rastisi_release as R  # noqa: E402

SRC_SHA = "96b599604e87c60f8e43aa48a63b73d4f4662b8d"
TGT_SHA = "97080999e5924f80e7bc0f1d8a15a7b959c9202b"
ART_SHA = "b" * 64


class BackupEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state = self.root / "backup-state"
        (self.state / "manifests").mkdir(parents=True)
        self.set_id = "20261209T050000Z-abcdef012345"
        self.now = time.time()
        self.ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now - 600))
        self.write_valid_set()

    def write_valid_set(self, *, restore_ok=True, source_sha=SRC_SHA, ts=None):
        ts = ts or self.ts
        manifest = {
            "manifest_version": 2,
            "backup_set_id": self.set_id,
            "status": "verified_and_restored" if restore_ok else "verified",
            "release_eligible": restore_ok,
            "created_at": ts,
            "verified_at": ts,
            "restored_at": ts if restore_ok else None,
            "finished_at": ts,
            "source_sha": source_sha,
            "tooling_version": "5-resumable-offline-review-cancel",
            "host_label": "rastisi-test",
            "database": "rastisi_test",
            "snapshots": {
                "db": {"id": "1" * 64, "short_id": "11111111", "bytes": 4096, "sha256": "c" * 64},
                "media": {"id": "2" * 64, "short_id": "22222222", "file_count": 3, "total_bytes": 100, "inventory_sha256": "d" * 64},
                "config": {"id": "3" * 64, "short_id": "33333333", "file_count": 2, "inventory_sha256": "e" * 64},
            },
            "media_consistency": {"consistent": True, "concurrent_changes": {"added_count": 0, "deleted_count": 0, "modified_count": 0}},
            "evidence": {"verify_ok": True, "restore_drill_ok": restore_ok},
        }
        manifest["manifest_sha256"] = EV.canonical_sha256(manifest, exclude_keys=("manifest_sha256",))
        (self.state / "manifests" / ("%s.json" % self.set_id)).write_text(json.dumps(manifest), encoding="utf-8")

        ev = {
            "evidence_version": 2,
            "backup_set_id": self.set_id,
            "manifest_sha256": manifest["manifest_sha256"],
            "source_sha": source_sha,
            "tooling_version": manifest["tooling_version"],
            "finished_at": ts,
            "verified_at": ts,
            "restored_at": ts if restore_ok else None,
            "db_snapshot_id": "1" * 64,
            "media_snapshot_id": "2" * 64,
            "config_snapshot_id": "3" * 64,
            "db_sha256": "c" * 64,
            "db_bytes": 4096,
            "media_inventory_sha256": "d" * 64,
            "config_inventory_sha256": "e" * 64,
            "release_eligible": restore_ok,
        }
        ev["evidence_sha256"] = EV.canonical_sha256(ev, exclude_keys=("evidence_sha256",))
        (self.state / "release_evidence.json").write_text(json.dumps(ev), encoding="utf-8")
        (self.state / "last_backup.json").write_text(
            json.dumps({"manifest_version": 2, "backup_set_id": self.set_id, "finished_at": ts, "verified": True}),
            encoding="utf-8",
        )

    def test_valid_evidence_returns_unpersisted_package_d_binding_candidate(self):
        ok, why, binding = EV.verify_release_evidence(
            self.state, from_sha=SRC_SHA, target_sha=TGT_SHA, artifact_sha256=ART_SHA, now_ts=self.now
        )
        self.assertTrue(ok, why)
        self.assertEqual(binding["interface_status"], "package_d_binding_candidate_unpersisted")
        self.assertEqual(binding["backup_set_id"], self.set_id)

    def test_missing_source_sha_blocks_fail_closed(self):
        self.write_valid_set(source_sha=None)
        ok, why, _ = EV.verify_release_evidence(self.state, now_ts=self.now)
        self.assertFalse(ok)
        self.assertIn("missing a valid active source_sha", why)

    def test_crash_in_progress_marker_blocks_release(self):
        (self.state / "IN_PROGRESS.json").write_text(json.dumps({"operation": "run"}), encoding="utf-8")
        ok, why, _ = EV.verify_release_evidence(self.state, from_sha=SRC_SHA, now_ts=self.now)
        self.assertFalse(ok)
        self.assertIn("in progress or crashed", why)

    def test_failed_last_restore_drill_blocks_even_without_marker(self):
        (self.state / "last_restore_drill.json").write_text(json.dumps({"ok": False}), encoding="utf-8")
        ok, why, _ = EV.verify_release_evidence(self.state, from_sha=SRC_SHA, now_ts=self.now)
        self.assertFalse(ok)
        self.assertIn("latest restore drill failed", why)

    def test_stale_evidence_vs_newer_backup_set_blocks(self):
        (self.state / "last_backup.json").write_text(
            json.dumps({"manifest_version": 2, "backup_set_id": "20261209T060000Z-111122223333", "finished_at": self.ts, "verified": True}),
            encoding="utf-8",
        )
        ok, why, _ = EV.verify_release_evidence(self.state, from_sha=SRC_SHA, now_ts=self.now)
        self.assertFalse(ok)
        self.assertIn("stale relative to newer backup set", why)

    def test_no_fallback_to_legacy_once_package_b_state_exists(self):
        # Remove release_evidence.json and write legacy-looking last_backup.json, but manifests/ dir exists -> MUST NOT fall back!
        (self.state / "release_evidence.json").unlink()
        (self.state / "last_backup.json").write_text(json.dumps({"finished_at": self.ts, "verified": True}), encoding="utf-8")
        conf = self.root / "deploy.conf"
        conf.write_text(
            "[rastisi]\nbase_dir = %s\napp_user = rastisi\nservice = rastisi.service\n"
            "env_file = /etc/rastisi/test.env\nport = 18082\nbackup_mode = restic\n"
            "backup_record = %s\n" % (self.root / "srv", self.state / "last_backup.json"),
            encoding="utf-8",
        )
        cfg = C.Config(str(conf))
        st = R.State(cfg)
        ok, why = R.backup_is_fresh(cfg, st, from_sha=SRC_SHA, to_sha=TGT_SHA, artifact_sha256=ART_SHA)
        self.assertFalse(ok)
        self.assertIn("no release-eligible backup evidence found", why)


    def test_unrestored_evidence_blocked_and_release_integration_positive_negative_paths(self):
        conf = self.root / "deploy_rel.conf"
        conf.write_text(
            "[rastisi]\nbase_dir = %s\napp_user = rastisi\nservice = rastisi.service\n"
            "env_file = /etc/rastisi/test.env\nport = 18082\nbackup_mode = restic\n"
            "backup_record = %s\n" % (self.root / "srv", self.state / "last_backup.json"),
            encoding="utf-8",
        )
        cfg = C.Config(str(conf))
        st = R.State(cfg)

        # Positive path: valid verified+restored Package B evidence authorizes release
        ok_pos, why_pos = R.backup_is_fresh(cfg, st, from_sha=SRC_SHA, to_sha=TGT_SHA, artifact_sha256=ART_SHA)
        self.assertTrue(ok_pos, why_pos)

        # Negative path 1: wrong from_sha blocks release
        ok_sha, why_sha = R.backup_is_fresh(cfg, st, from_sha="f" * 40, to_sha=TGT_SHA, artifact_sha256=ART_SHA)
        self.assertFalse(ok_sha)
        self.assertIn("does not match active release", why_sha)

        # Negative path 2: unrestored evidence (restore_ok=False) blocks release
        self.write_valid_set(restore_ok=False)
        ok_unrestored, why_unrestored = R.backup_is_fresh(cfg, st, from_sha=SRC_SHA, to_sha=TGT_SHA, artifact_sha256=ART_SHA)
        self.assertFalse(ok_unrestored)
        self.assertIn("not marked release-eligible", why_unrestored)

    def test_code_only_release_cannot_bypass_explicit_manifest_policy(self):
        from types import SimpleNamespace
        from unittest.mock import patch

        conf = self.root / "strict.conf"
        conf.write_text(
            "[rastisi]\nbase_dir = %s\napp_user = rastisi\nservice = rastisi.service\n"
            "env_file = /etc/rastisi/test.env\nport = 18082\nbackup_mode = restic\n"
            "backup_require_manifest = true\nbackup_require_restore = true\nbackup_record = %s\n"
            % (self.root / "srv", self.state / "last_backup.json"), encoding="utf-8",
        )
        cfg = C.Config(str(conf))
        state = R.State(cfg)
        meta_path = cfg.releases / "r1" / "release.json"
        meta_path.parent.mkdir(parents=True, exist_ok=True)
        meta_path.write_text(json.dumps({"sha": SRC_SHA}), encoding="utf-8")
        runner = SimpleNamespace(say=lambda msg: None)
        target = {"sha": TGT_SHA, "artifact_sha256": ART_SHA}
        with patch.object(R, "current_release_id", return_value="r1"):
            for dry in (False, True):
                with self.subTest(dry_run=dry):
                    args = SimpleNamespace(dry_run=dry)
                    self.write_valid_set()
                    R.migration_policy(cfg, state, runner, [], {"level": "NONE"}, target, args)
                    self.write_valid_set(restore_ok=False)
                    with self.assertRaises(R.Abort):
                        R.migration_policy(cfg, state, runner, [], {"level": "NONE"}, target, args)
                    (self.state / "release_evidence.json").unlink()
                    with self.assertRaises(R.Abort):
                        R.migration_policy(cfg, state, runner, [], {"level": "NONE"}, target, args)

    def test_installed_layout_run_helper_preserves_default_timeout_and_fails_on_timeout_or_nonzero(self):
        import inspect
        import subprocess
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "selftest"))
        import installed_layout_test as ILT

        sig = inspect.signature(ILT.run)
        self.assertEqual(sig.parameters["timeout"].default, 180)
        with self.assertRaises(subprocess.TimeoutExpired):
            ILT.run([sys.executable, "-c", "import time; time.sleep(2)"], timeout=0.2)
        with self.assertRaises(AssertionError):
            ILT.run([sys.executable, "-c", "import sys; sys.exit(3)"], timeout=5)

if __name__ == "__main__":
    unittest.main(verbosity=2)
