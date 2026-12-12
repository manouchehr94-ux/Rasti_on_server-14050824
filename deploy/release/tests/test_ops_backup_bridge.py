import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import ops_backup_bridge as bridge


class BackupBridgeTests(unittest.TestCase):
    def test_exact_allowed_requests(self):
        key = "20261212T010203Z-" + "a" * 12
        for request in (["run", "--with-restore-drill"], ["verify"], ["restore-drill"],
                        ["verify", "--set-id", key], ["restore-drill", "--set-id", key],
                        ["retention"], ["pin", key], ["unpin", key]):
            self.assertEqual(bridge.validate_request(request), request)

    def test_refuses_every_other_shape(self):
        for request in (["retention", "--apply"], ["run"], ["run", "--with-restore-drill", "--apply"],
                        ["verify", "--set-id", "../../etc"], ["pin", "--help"], ["bash"],
                        ["restore-drill", "--set-id", "-x"], ["verify", "--config", "/tmp/bad"],
                        [], {}, ["verify", 3]):
            with self.subTest(request=request), self.assertRaises(ValueError):
                bridge.validate_request(request)


if __name__ == "__main__":
    unittest.main()
