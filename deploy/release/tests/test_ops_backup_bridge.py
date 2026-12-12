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

    def test_backup_policy_refuses_pruning_and_live_scratch(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "backup.conf"
            for mode, scratch, valid in (("plan-only", "yes", True), ("apply", "yes", False),
                                         ("plan-only", "no", False), ("disabled", "", False)):
                path.write_text("[backup]\\nretention_mode = %s\\nrequire_independent_scratch = %s\\n" % (mode, scratch))
                if valid:
                    bridge.validate_backup_policy(path)
                else:
                    with self.assertRaises(ValueError):
                        bridge.validate_backup_policy(path)

    def test_refuses_every_other_shape(self):
        for request in (["retention", "--apply"], ["run"], ["run", "--with-restore-drill", "--apply"],
                        ["verify", "--set-id", "../../etc"], ["pin", "--help"], ["bash"],
                        ["restore-drill", "--set-id", "-x"], ["verify", "--config", "/tmp/bad"],
                        [], {}, ["verify", 3]):
            with self.subTest(request=request), self.assertRaises(ValueError):
                bridge.validate_request(request)


if __name__ == "__main__":
    unittest.main()
