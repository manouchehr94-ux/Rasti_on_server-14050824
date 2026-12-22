import fcntl
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "offline_controls"))
import maintenance_state as m


class StateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.lock = self.root / "deploy.lock"
        self.lock.write_text("original")
        self.directory = self.root / "policy"
        self.directory.mkdir()
        self.target = "a" * 40
        self.options = dict(run="20261220T122615Z-bb85d56a",
                            release="20261220T122616Z-" + self.target[:12],
                            target=self.target, lock_path=self.lock,
                            lock_identity=m.identity(self.lock),
                            preconditions=lambda payload: True)
        p = patch.object(m, "trusted_root_directory")
        p.start()
        self.addCleanup(p.stop)

    def test_marker_exact_and_lock_not_modified(self):
        got = m.publish_marker(self.directory, **self.options)
        self.assertEqual(json.loads((self.directory / "closed.json").read_text()), got)
        self.assertEqual(self.lock.read_text(), "original")
        self.assertEqual(m.identity(self.lock), self.options["lock_identity"])

    def test_existing_marker_never_replaced(self):
        marker = self.directory / "closed.json"
        marker.write_text("original")
        with self.assertRaises(FileExistsError):
            m.publish_marker(self.directory, **self.options)
        self.assertEqual(marker.read_text(), "original")

    def test_dangling_marker_never_replaced(self):
        marker = self.directory / "closed.json"
        marker.symlink_to(self.directory / "absent")
        with self.assertRaises(FileExistsError):
            m.publish_marker(self.directory, **self.options)
        self.assertTrue(marker.is_symlink())

    def test_busy_lock(self):
        with self.lock.open() as stream:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(BlockingIOError):
                m.publish_marker(self.directory, **self.options)
        self.assertFalse((self.directory / "closed.json").exists())

    def test_lock_identity_mismatch(self):
        with self.assertRaises(ValueError):
            m.publish_marker(self.directory, **(self.options | {"lock_identity": (0, 0)}))

    def test_refused_preconditions(self):
        with self.assertRaises(ValueError):
            m.publish_marker(self.directory, **(self.options | {"preconditions": lambda payload: False}))
        self.assertFalse((self.directory / "closed.json").exists())

    def test_bad_release_binding(self):
        with self.assertRaises(ValueError):
            m.publish_marker(self.directory, **(self.options | {"target": "b" * 40}))

    def test_controller_lock_serializes_distinct_open_descriptions(self):
        with m.controller_lock(self.directory):
            with self.assertRaises(BlockingIOError):
                with m.controller_lock(self.directory):
                    self.fail("concurrent controller entered")
        with m.controller_lock(self.directory):
            pass

    def test_marker_locked_does_not_release_outer_deployment_lock(self):
        with m.existing_lock(self.lock, self.options["lock_identity"]):
            args = {k:v for k,v in self.options.items() if k not in ("lock_path","lock_identity")}
            m.publish_marker_locked(self.directory, **args)
            with self.assertRaises(BlockingIOError):
                with m.existing_lock(self.lock, self.options["lock_identity"]):
                    self.fail("deployment lock escaped during close")
        self.assertTrue((self.directory / "closed.json").is_file())

if __name__ == "__main__":
    unittest.main()
