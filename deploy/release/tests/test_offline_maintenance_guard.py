import os
from pathlib import Path
import stat
import sys
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import offline_maintenance_guard as g
import rastisi_release as R


class MaintenanceGuardTests(unittest.TestCase):
    def trusted(self, path):
        if path.name == g.MARKER:
            raise FileNotFoundError
        return Mock(st_mode=stat.S_IFDIR | 0o755, st_uid=0)

    def test_open_when_trusted_directory_and_no_marker(self):
        with patch.object(Path, "lstat", autospec=True, side_effect=self.trusted), patch.object(Path, "resolve", return_value=g.BASE):
            self.assertFalse(g.blocked(g.BASE))

    def test_any_marker_blocks_including_symlink(self):
        for mode in (stat.S_IFREG, stat.S_IFDIR, stat.S_IFLNK):
            def probe(path):
                return Mock(st_mode=mode | 0o644, st_uid=0) if path.name == g.MARKER else self.trusted(path)
            with self.subTest(mode=mode), patch.object(Path, "lstat", autospec=True, side_effect=probe), patch.object(Path, "resolve", return_value=g.BASE):
                self.assertTrue(g.blocked(g.BASE))

    def test_missing_or_unreadable_directory_fails_closed(self):
        for exc in (FileNotFoundError, PermissionError, OSError):
            with self.subTest(exc=exc), patch.object(Path, "lstat", side_effect=exc), patch.object(Path, "resolve", return_value=g.BASE):
                self.assertTrue(g.blocked(g.BASE))

    def test_untrusted_parent_fails_closed(self):
        for uid, mode in ((1000, stat.S_IFDIR | 0o755), (0, stat.S_IFDIR | 0o775), (0, stat.S_IFLNK | 0o755)):
            def probe(path):
                return Mock(st_mode=mode, st_uid=uid) if path == g.DIRECTORY.parent else self.trusted(path)
            with self.subTest(uid=uid, mode=mode), patch.object(Path, "lstat", autospec=True, side_effect=probe), patch.object(Path, "resolve", return_value=g.BASE):
                self.assertTrue(g.blocked(g.BASE))

    def test_other_base_unaffected(self):
        self.assertFalse(g.blocked("/srv/other-site"))

    def test_normal_engine_returns_busy(self):
        cfg = Mock(base=g.BASE)
        with patch.object(g, "blocked", return_value=True):
            with self.assertRaises(R.Abort) as ctx:
                R.check_offline_maintenance(cfg)
            self.assertEqual(ctx.exception.code, 75)


if __name__ == "__main__":
    unittest.main()
