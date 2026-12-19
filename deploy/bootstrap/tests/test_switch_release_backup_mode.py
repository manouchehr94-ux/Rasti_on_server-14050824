"""switch_release_backup_mode.py against the REAL backup_evidence verifier (valid evidence is built the way its own tests build it)."""

import json
import os
import shutil
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "deploy" / "bootstrap"))
sys.path.insert(0, str(REPO / "deploy" / "release"))
import backup_evidence as EV  # noqa: E402
import bootstrap_common as K  # noqa: E402
import switch_release_backup_mode as S  # noqa: E402

ACTIVE = "96b599604e87c60f8e43aa48a63b73d4f4662b8d"
LAPTOP_CONF = """[rastisi]
base_dir = /srv/rastisi
app_user = rastisi
service = rastisi-rc-20261111.service
env_file = /etc/rastisi/rc-20261111.env
port = 18082
backup_mode = laptop
backup_record = /var/lib/rastisi-backup/last_backup.json
backup_allowed_signers = /etc/rastisi/backup_allowed_signers
backup_max_age_minutes = 90
keep_releases = 5
"""


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="switch-"))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.root = self.tmp
        state = self.root / "srv/rastisi/state"
        state.mkdir(parents=True)
        (state / "active.json").write_text(json.dumps({"sha": ACTIVE, "current": "r1"}), encoding="utf-8")
        (state / "deploy.lock").write_text("", encoding="utf-8")
        self.conf = self.root / "etc/rastisi/deploy.conf"
        self.conf.parent.mkdir(parents=True)
        self.conf.write_text(LAPTOP_CONF, encoding="utf-8")
        self.conf.chmod(0o644)
        self.bstate = self.root / "var/lib/rastisi-backup-v5/state"
        (self.bstate / "manifests").mkdir(parents=True)
        self.set_id = "20261211T050000Z-abcdef012345"
        self.write_evidence()

    def write_evidence(self, *, restore_ok=True, source_sha=ACTIVE, age=600):
        ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - age))
        manifest = {
            "manifest_version": 2, "backup_set_id": self.set_id, "status": "verified_and_restored" if restore_ok else "verified",
            "release_eligible": restore_ok, "created_at": ts, "verified_at": ts, "restored_at": ts if restore_ok else None, "finished_at": ts,
            "source_sha": source_sha, "tooling_version": "6-x", "host_label": "t", "database": "d",
            "snapshots": {"db": {"id": "1" * 64, "short_id": "11111111", "bytes": 1, "sha256": "c" * 64},
                          "media": {"id": "2" * 64, "short_id": "22222222", "file_count": 1, "total_bytes": 1, "inventory_sha256": "d" * 64},
                          "config": {"id": "3" * 64, "short_id": "33333333", "file_count": 1, "inventory_sha256": "e" * 64}},
            "media_consistency": {"consistent": True, "concurrent_changes": {"added_count": 0, "deleted_count": 0, "modified_count": 0}},
            "evidence": {"verify_ok": True, "restore_drill_ok": restore_ok},
        }
        manifest["manifest_sha256"] = EV.canonical_sha256(manifest, exclude_keys=("manifest_sha256",))
        (self.bstate / "manifests" / ("%s.json" % self.set_id)).write_text(json.dumps(manifest), encoding="utf-8")
        ev = {"evidence_version": 2, "backup_set_id": self.set_id, "manifest_sha256": manifest["manifest_sha256"], "source_sha": source_sha,
              "tooling_version": "6-x", "finished_at": ts, "verified_at": ts, "restored_at": ts if restore_ok else None,
              "db_snapshot_id": "1" * 64, "media_snapshot_id": "2" * 64, "config_snapshot_id": "3" * 64, "db_sha256": "c" * 64, "db_bytes": 1,
              "media_inventory_sha256": "d" * 64, "config_inventory_sha256": "e" * 64, "release_eligible": restore_ok}
        ev["evidence_sha256"] = EV.canonical_sha256(ev, exclude_keys=("evidence_sha256",))
        (self.bstate / "release_evidence.json").write_text(json.dumps(ev), encoding="utf-8")
        (self.bstate / "last_backup.json").write_text(json.dumps({"manifest_version": 2, "backup_set_id": self.set_id, "finished_at": ts, "verified": True}), encoding="utf-8")

    def run_cli(self, *args):
        return S.main(["--root", str(self.root), "--conf", str(self.conf)] + list(args))


class SwitchTests(Case):
    def test_check_never_writes_and_reports_the_changes(self):
        before = self.conf.read_bytes()
        self.assertEqual(self.run_cli("--check"), 0)
        self.assertEqual(self.conf.read_bytes(), before)
        self.assertEqual([p.name for p in self.conf.parent.iterdir() if ".bak" in p.name], [])

    def test_apply_needs_the_owner_to_type_the_active_sha(self):
        self.assertEqual(self.run_cli("--apply"), 2)
        self.assertEqual(self.run_cli("--apply", "--owner-approved-sha", "f" * 40), 2)       # wrong sha: the host moved or a typo
        self.assertEqual(self.conf.read_text(), LAPTOP_CONF)

    def test_apply_switches_exactly_the_five_keys_and_keeps_everything_else(self):
        self.assertEqual(self.run_cli("--apply", "--owner-approved-sha", ACTIVE), 0)
        keys = {k: v["value"] for k, v in K.read_keys(self.conf.read_text(), "rastisi").items()}
        self.assertEqual(keys["backup_mode"], "restic")
        self.assertEqual(keys["backup_record"], "/var/lib/rastisi-backup-v5/state/last_backup.json")
        self.assertEqual(keys["backup_require_manifest"], "true")
        self.assertEqual(keys["backup_require_restore"], "true")
        self.assertEqual(keys["backup_max_age_minutes"], "90")
        for untouched in ("base_dir", "app_user", "service", "backup_allowed_signers", "keep_releases"):
            self.assertIn("%s = " % untouched, self.conf.read_text())
        self.assertEqual(keys["keep_releases"], "5")
        self.assertEqual(stat.S_IMODE(self.conf.stat().st_mode), 0o644)

    def test_the_release_engine_really_uses_the_new_gate_afterwards(self):
        import rastisi_release as R
        self.run_cli("--apply", "--owner-approved-sha", ACTIVE)
        cfg_path = self.conf
        os.environ["RASTISI_DEPLOY_CONF"] = str(cfg_path)
        try:
            conf_text = cfg_path.read_text()
            conf_text = conf_text.replace("backup_record = /var/lib/rastisi-backup-v5/state/last_backup.json", "backup_record = %s" % (self.bstate / "last_backup.json"))
            cfg_path.write_text(conf_text)
            cfg = R.C.Config(str(cfg_path))
            ok, why = R.backup_is_fresh(cfg, type("S", (), {"dir": self.tmp})(), from_sha=ACTIVE, to_sha="a" * 40, artifact_sha256="b" * 64)
            self.assertTrue(ok, why)
            self.assertIn(self.set_id, why)
            # and a laptop-style, un-bound record can no longer satisfy it
            (self.bstate / "release_evidence.json").unlink()
            ok, why = R.backup_is_fresh(cfg, type("S", (), {"dir": self.tmp})(), from_sha=ACTIVE, to_sha="a" * 40, artifact_sha256="b" * 64)
            self.assertFalse(ok)
        finally:
            os.environ.pop("RASTISI_DEPLOY_CONF", None)

    def test_apply_is_idempotent_and_rollback_restores_the_exact_bytes(self):
        self.run_cli("--apply", "--owner-approved-sha", ACTIVE)
        after_first = self.conf.read_bytes()
        self.assertEqual(self.run_cli("--apply", "--owner-approved-sha", ACTIVE), 0)
        self.assertEqual(self.conf.read_bytes(), after_first)
        backups = sorted(self.conf.parent.glob("deploy.conf.bak-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(self.run_cli("--rollback", str(backups[0])), 0)
        self.assertEqual(self.conf.read_text(), LAPTOP_CONF)


class SwitchRefusals(Case):
    def refuse(self, *args):
        self.assertEqual(self.run_cli("--apply", "--owner-approved-sha", ACTIVE, *args), 2)
        self.assertEqual(self.conf.read_text(), LAPTOP_CONF, "a refused switch must not change the file")

    def test_no_evidence_at_all(self):
        (self.bstate / "release_evidence.json").unlink()
        self.refuse()

    def test_evidence_without_an_isolated_restore(self):
        # a set that is verified and otherwise perfectly formed, marked release-eligible, but with NO isolated restore:
        # the only thing wrong with it is the missing restore, so only require_restore=True can refuse it
        self.write_evidence(restore_ok=True)
        mpath = self.bstate / "manifests" / ("%s.json" % self.set_id)
        manifest = json.loads(mpath.read_text())
        manifest.update(status="verified", restored_at=None)
        manifest["evidence"]["restore_drill_ok"] = False
        manifest["manifest_sha256"] = EV.canonical_sha256(manifest, exclude_keys=("manifest_sha256",))
        mpath.write_text(json.dumps(manifest))
        epath = self.bstate / "release_evidence.json"
        ev = json.loads(epath.read_text())
        ev.update(restored_at=None, manifest_sha256=manifest["manifest_sha256"])
        ev["evidence_sha256"] = EV.canonical_sha256(ev, exclude_keys=("evidence_sha256",))
        epath.write_text(json.dumps(ev))
        ok, why, _ = EV.verify_release_evidence(self.bstate, from_sha=ACTIVE, max_age_minutes=90, require_restore=False)
        self.assertTrue(ok, "fixture must be acceptable WITHOUT the restore requirement, otherwise this test proves nothing: %s" % why)
        self.refuse()

    def test_stale_evidence(self):
        self.write_evidence(age=3 * 3600)
        self.refuse()

    def test_evidence_bound_to_another_source_sha(self):
        self.write_evidence(source_sha="1" * 40)
        self.refuse()

    def test_tampered_manifest(self):
        path = self.bstate / "manifests" / ("%s.json" % self.set_id)
        data = json.loads(path.read_text())
        data["host_label"] = "tampered"
        path.write_text(json.dumps(data))
        self.refuse()

    def test_failure_marker(self):
        (self.bstate / "RESTORE_DRILL_FAILED").write_text("x")
        self.refuse()

    def test_incident_marker(self):
        (self.root / "srv/rastisi/state/INCIDENT").write_text("x")
        self.refuse()

    def test_a_running_deployment(self):
        import fcntl

        fd = os.open(str(self.root / "srv/rastisi/state/deploy.lock"), os.O_RDONLY)
        fcntl.flock(fd, fcntl.LOCK_EX)
        self.addCleanup(os.close, fd)
        self.refuse()

    def test_apply_holds_exclusive_lock_during_config_write(self):
        import fcntl
        from unittest.mock import patch

        original = K.atomic_write
        lock_path = self.root / "srv/rastisi/state/deploy.lock"

        def checked_write(*args, **kwargs):
            fd = os.open(str(lock_path), os.O_RDONLY)
            try:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(fd)
            return original(*args, **kwargs)

        with patch.object(K, "atomic_write", side_effect=checked_write):
            self.assertEqual(self.run_cli("--apply", "--owner-approved-sha", ACTIVE), 0)

    def test_rollback_refuses_while_deployment_holds_lock(self):
        import fcntl

        self.assertEqual(self.run_cli("--apply", "--owner-approved-sha", ACTIVE), 0)
        previous = next(self.conf.parent.glob("deploy.conf.bak-*"))
        before = self.conf.read_bytes()
        fd = os.open(str(self.root / "srv/rastisi/state/deploy.lock"), os.O_RDONLY)
        fcntl.flock(fd, fcntl.LOCK_EX)
        self.addCleanup(os.close, fd)
        self.assertEqual(self.run_cli("--rollback", str(previous)), 2)
        self.assertEqual(self.conf.read_bytes(), before)

    def test_a_duplicate_key_in_deploy_conf_is_refused_not_guessed(self):
        self.conf.write_text(LAPTOP_CONF + "backup_mode = restic\n")
        self.assertEqual(self.run_cli("--apply", "--owner-approved-sha", ACTIVE), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
