"""Unit tests for Package B/D release-eligible backup evidence verification and release gate integration."""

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
                "config": {"id": "3" * 64, "short_id": "33333333", "file_count": 2, "files": ["a.env", "b.conf"], "inventory_sha256": "e" * 64},
            },
            "media_consistency": {"consistent": True, "concurrent_changes": {"added": [], "deleted": [], "modified": []}},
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

    def test_valid_evidence_passes_and_returns_package_d_binding(self):
        ok, why, binding = EV.verify_release_evidence(
            self.state, from_sha=SRC_SHA, target_sha=TGT_SHA, artifact_sha256=ART_SHA, now_ts=self.now
        )
        self.assertTrue(ok, why)
        self.assertEqual(binding["backup_set_id"], self.set_id)
        self.assertEqual(binding["target_sha"], TGT_SHA)
        self.assertEqual(binding["artifact_sha256"], ART_SHA)

    def test_unrestored_set_rejected_when_restore_required(self):
        self.write_valid_set(restore_ok=False)
        ok, why, _ = EV.verify_release_evidence(self.state, from_sha=SRC_SHA, require_restore=True, now_ts=self.now)
        self.assertFalse(ok)
        self.assertIn("not marked release-eligible", why)

    def test_backup_is_fresh_uses_package_b_evidence_when_present(self):
        conf = self.root / "deploy.conf"
        conf.write_text(
            "[rastisi]\nbase_dir = %s\napp_user = rastisi\nservice = rastisi.service\n"
            "env_file = /etc/rastisi/test.env\nport = 18082\nbackup_mode = restic\n"
            "backup_record = %s\nbackup_require_manifest = true\n" % (self.root / "srv", self.state / "last_backup.json"),
            encoding="utf-8",
        )
        cfg = C.Config(str(conf))
        st = R.State(cfg)
        ok, why = R.backup_is_fresh(cfg, st, from_sha=SRC_SHA, to_sha=TGT_SHA, artifact_sha256=ART_SHA)
        self.assertTrue(ok, why)
        ok_bad, why_bad = R.backup_is_fresh(cfg, st, from_sha="0" * 40, to_sha=TGT_SHA, artifact_sha256=ART_SHA)
        self.assertFalse(ok_bad)
        self.assertIn("does not match active release", why_bad)


if __name__ == "__main__":
    unittest.main(verbosity=2)
