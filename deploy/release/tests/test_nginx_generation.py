from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "offline_controls"))
import nginx_generation as g


class GenerationTests(unittest.TestCase):
    def setUp(self):
        self.master = (101, 1000)
        self.old = (self.master, ((102, 1100), (103, 1200)))

    def test_old_worker_remains(self):
        self.assertFalse(g.drained(self.old, (self.master, (((102, 1100), True), ((104, 1300), False)))))

    def test_new_workers_only(self):
        self.assertTrue(g.drained(self.old, (self.master, (((104, 1300), False),))))

    def test_pid_reuse(self):
        self.assertTrue(g.drained(self.old, (self.master, (((102, 1400), False),))))

    def test_no_workers_or_shutdown(self):
        self.assertFalse(g.drained(self.old, (self.master, ())))
        self.assertFalse(g.drained(self.old, (self.master, (((104, 1300), True),))))

    def test_master_change(self):
        with self.assertRaises(ValueError):
            g.drained(self.old, ((101, 9999), (((104, 1300), False),)))

    def test_wait_checks_original_workers_even_outside_master_children(self):
        after = (self.master, (((104, 1300), False),))
        with patch.object(g, "master_pid", return_value=101), patch.object(g, "snapshot", return_value=after), patch.object(g, "identity", return_value=(102, 1100)):
            with self.assertRaises(TimeoutError):
                g.wait_drained(self.old, timeout=0.001, interval=0)

    def test_wait_success(self):
        after = (self.master, (((104, 1300), False),))
        with patch.object(g, "master_pid", return_value=101), patch.object(g, "snapshot", return_value=after), patch.object(g, "identity", side_effect=FileNotFoundError):
            g.wait_drained(self.old, timeout=0.1, interval=0)


if __name__ == "__main__":
    unittest.main()
