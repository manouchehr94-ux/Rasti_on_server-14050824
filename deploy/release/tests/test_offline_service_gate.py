import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import offline_service_gate as g


class ServiceGateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.base = self.root / "srv"
        self.directory = self.root / "policy"
        self.directory.mkdir()
        (self.base / "state").mkdir(parents=True)
        self.target = "a" * 40
        self.release = "20261220T122616Z-" + self.target[:12]
        self.run = "20261220T122615Z-bb85d56a"
        self.targetdir = self.base / "releases" / self.release
        self.targetdir.mkdir(parents=True)
        self.write(self.targetdir / "release.json", {"sha": self.target})
        (self.base / "current").symlink_to(self.targetdir)
        for key, value in (("BASE", self.base), ("DIRECTORY", self.directory)):
            p = patch.object(g, key, value)
            p.start()
            self.addCleanup(p.stop)
        # Production ancestry is tested separately; temp paths aren't root-owned.
        p = patch.object(g, "trusted_root")
        p.start()
        self.addCleanup(p.stop)

    def write(self, path, value):
        path.write_text(json.dumps(value))

    def close(self):
        self.write(self.directory / "closed.json", dict(run_id=self.run, release=self.release, target=self.target))

    def phase(self, phase, **overrides):
        record = dict(run_id=self.run, release=self.release, phase=phase)
        record.update(overrides)
        self.write(self.base / "state/in_progress.json", record)

    def test_open_all_known_units_only(self):
        for unit in {g.WEB, *g.WORKERS}:
            self.assertTrue(g.allowed(unit))
        self.assertFalse(g.allowed("nginx.service"))

    def test_workers_never_start_while_closed(self):
        self.close()
        self.phase("offline-switch")
        for worker in g.WORKERS:
            self.assertFalse(g.allowed(worker))

    def test_no_web_during_migration_or_missing_phase(self):
        self.close()
        self.assertFalse(g.allowed(g.WEB))
        self.phase("offline-migrate")
        self.assertFalse(g.allowed(g.WEB))

    def test_exact_target_switch_and_verify_only(self):
        self.close()
        for phase in ("offline-switch", "offline-verify"):
            self.phase(phase)
            self.assertTrue(g.allowed(g.WEB))

    def test_run_mismatch_or_incident(self):
        self.close()
        self.phase("offline-switch", run_id="different")
        self.assertFalse(g.allowed(g.WEB))
        self.phase("offline-switch")
        (self.base / "state/INCIDENT").touch()
        self.assertFalse(g.allowed(g.WEB))

    def test_current_mismatch(self):
        self.close()
        self.phase("offline-switch")
        self.write(self.targetdir / "release.json", {"sha": "b" * 40})
        self.assertFalse(g.allowed(g.WEB))

    def test_missing_trusted_ancestry(self):
        g.trusted_root.side_effect = PermissionError
        self.assertFalse(g.allowed(g.WEB))

    def test_symlink_or_malformed_policy(self):
        p = self.directory / "closed.json"
        p.symlink_to(self.directory / "absent")
        self.assertFalse(g.allowed(g.WEB))
        p.unlink()
        p.write_text("invalid json")
        self.assertFalse(g.allowed(g.WEB))

    def test_resume_permit_for_exact_activated_target(self):
        self.close()
        journal = self.directory / "runs" / self.run
        journal.mkdir(parents=True)
        self.write(journal / "resume.json", dict(run_id=self.run,kind="reopen",release=self.release,sha=self.target))
        self.write(self.base / "state/active.json", dict(current=self.release,sha=self.target,run_id=self.run))
        for unit in (g.WEB, *g.WORKERS):
            self.assertTrue(g.allowed(unit))
        self.phase("offline-migrate")
        self.assertFalse(g.allowed(g.WEB))
        self.assertFalse(g.allowed(next(iter(g.WORKERS))))

    def test_abort_permit_for_source_only(self):
        self.close()
        sha = "b"*40
        release = "20261217T173127Z-"+sha[:12]
        old = self.base / "releases" / release
        old.mkdir()
        self.write(old/"release.json", {"sha":sha})
        (self.base/"current").unlink()
        (self.base/"current").symlink_to(old)
        self.write(self.base/"state/active.json", {"current":release,"sha":sha})
        journal = self.directory / "runs" / self.run
        journal.mkdir(parents=True)
        self.write(journal / "resume.json", dict(run_id=self.run,kind="abort",release=release,sha=sha))
        self.assertTrue(g.allowed(g.WEB))
        self.assertTrue(g.allowed(next(iter(g.WORKERS))))
        (self.base/"state/INCIDENT").touch()
        self.assertFalse(g.allowed(g.WEB))

    def test_success_without_reopen_still_blocks_new_start(self):
        self.close()
        self.phase("offline-verify")
        (self.base / "state/in_progress.json").unlink()
        self.assertFalse(g.allowed(g.WEB))

if __name__ == "__main__":
    unittest.main()
