"""Orchestration refusal tests only; no real service or database mutation."""
import contextlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "offline_controls"))
import maintenance_controller as m


class ControllerTests(unittest.TestCase):
    def setUp(self):
        pin = patch.object(
            m, "pin_backup_unit",
            return_value=contextlib.nullcontext()
        )
        pin.start()
        self.addCleanup(pin.stop)
        self.c = object.__new__(m.Controller)
        self.c.run = "20261220T122615Z-bb85d56a"
        self.c.digest = "d"*64
        self.c.inv = dict(source="a"*40, target="b"*40, release="r", migrations=["app.1"])
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.c.journal = Path(self.tmp.name)
        self.c.database_acl = Mock(return_value="original")
        self.c.idle_state = Mock(return_value={"current":"r","sha":"b"*40})
        self.c.marker = Mock()
        self.c.event = Mock()
        self.c.record = Mock()
        self.c.lock = lambda: contextlib.nullcontext()
        self.c.replace_edge = Mock()

    def test_activation_requires_approval_event(self):
        self.c.event.side_effect = ValueError("no approval")
        with patch.object(m, "command") as cmd, self.assertRaises(ValueError):
            self.c.activate()
        cmd.assert_not_called()

    def test_failed_activation_not_marked_activated(self):
        with patch.object(m, "command", side_effect=ValueError("failed")), self.assertRaises(ValueError):
            self.c.activate()
        self.c.record.assert_called_once_with("activation-requested")

    def test_reopen_requires_active_target(self):
        self.c.idle_state.side_effect = ValueError("not target")
        with patch.object(m, "command") as cmd, self.assertRaises(ValueError):
            self.c.reopen()
        cmd.assert_not_called()
        self.c.replace_edge.assert_not_called()

    def test_reopen_requires_live_fence(self):
        with patch.object(m.observe, "verify", side_effect=ValueError("bad fence")), patch.object(m, "command") as cmd, self.assertRaises(ValueError):
            self.c.reopen()
        cmd.assert_not_called()
        self.c.replace_edge.assert_not_called()

    def test_abort_changed_migration_history_refuses(self):
        self.c.event.return_value = {"source_release":"old","migration_sha256":"a"*64}
        self.c.migration_fingerprint = Mock(return_value="b"*64)
        with patch.object(m, "command") as cmd, self.assertRaises(ValueError):
            self.c.abort()
        cmd.assert_not_called()

    def test_abort_uncertain_activation_refuses(self):
        self.c.event.return_value = {"source_release":"old","migration_sha256":"a"*64}
        self.c.migration_fingerprint = Mock(return_value="a"*64)
        self.c.optional_event = Mock(return_value={"at":"earlier"})
        with patch.object(m, "load_json", side_effect=FileNotFoundError), patch.object(m, "command") as cmd, self.assertRaises(FileNotFoundError):
            self.c.abort()
        cmd.assert_not_called()

    def test_resume_prevents_activation(self):
        (self.c.journal / "resume.json").touch()
        with patch.object(m, "command") as cmd, self.assertRaises(ValueError):
            self.c.activate()
        cmd.assert_not_called()

    def test_worker_failure_keeps_ingress_unopened(self):
        self.c.probe_local = Mock()
        self.c.restore_edge = Mock()
        def execute(*args, **kwargs):
            if args[1:3] == ("start", m.WORKERS[0]):
                raise ValueError("worker failed")
        with patch.object(m.observe, "verify"), patch.object(m, "save"), patch.object(m, "command", side_effect=execute), self.assertRaises(ValueError):
            self.c.reopen()
        self.c.restore_edge.assert_not_called()

    def test_backup_cannot_start_without_fence(self):
        with patch.object(m.observe, "verify", side_effect=ValueError("bad fence")), patch.object(m, "command") as cmd, self.assertRaises(ValueError):
            self.c.backup()
        cmd.assert_not_called()


    def test_backup_waits_and_checks_new_invocation(self):
        before = dict(Type="exec", ActiveState="inactive", MainPID="0", Job="",
                      ExecMainStartTimestampMonotonic="100")
        after = dict(ActiveState="inactive", SubState="dead", Result="success",
                     MainPID="0", Job="", ExecMainCode="1", ExecMainStatus="0",
                     ExecMainStartTimestampMonotonic="200", ExecMainExitTimestampMonotonic="300")
        with patch.object(m, "backup_unit_snapshot", side_effect=[before, after]), patch.object(m, "command") as cmd:
            m.run_backup_service()
        cmd.assert_called_once_with("/usr/bin/systemctl", "start", "--wait", m.BACKUP_UNIT, timeout=m.BACKUP_TIMEOUT)

    def test_backup_stale_or_running_or_failed_refused(self):
        before = dict(Type="exec", ActiveState="inactive", MainPID="0", Job="",
                      ExecMainStartTimestampMonotonic="100")
        after = dict(ActiveState="inactive", SubState="dead", Result="success",
                     MainPID="0", Job="", ExecMainCode="1", ExecMainStatus="0",
                     ExecMainStartTimestampMonotonic="200", ExecMainExitTimestampMonotonic="300")
        for diff in ({"ActiveState":"activating"}, {"Job":"9"}, {"ExecMainStatus":"75"},
                     {"ExecMainExitTimestampMonotonic":"100"}, {"ExecMainStartTimestampMonotonic":"100"},
                     {"Result":"exit-code"}):
            with self.subTest(diff=diff), patch.object(m, "backup_unit_snapshot", side_effect=[before, after | diff]), patch.object(m, "command"), self.assertRaises(ValueError):
                m.run_backup_service()

    def test_active_backup_never_started_again(self):
        before = dict(Type="exec", ActiveState="active", MainPID="2", Job="")
        with patch.object(m, "backup_unit_snapshot", return_value=before), patch.object(m, "command") as cmd, self.assertRaises(ValueError):
            m.run_backup_service()
        cmd.assert_not_called()

if __name__ == "__main__":
    unittest.main()
