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

    def test_preflight_prepares_traverse_only_journal_and_probes_all_units(self):
        import stat
        self.c.journal.chmod(0o700)
        secret = self.c.journal / "private.json"
        secret.write_text("{}")
        secret.chmod(0o600)
        with patch.object(m.observe, "trusted"), patch.object(m, "command", return_value=b"rastisi") as cmd:
            self.c.preflight_service_access("source-release")
        self.assertEqual(stat.S_IMODE(self.c.journal.stat().st_mode), 0o711)
        self.assertEqual(stat.S_IMODE(secret.stat().st_mode), 0o600)
        probes = [call.args for call in cmd.call_args_list if call.args[0] == "/usr/sbin/runuser"]
        self.assertEqual(len(probes), 3)
        for args in probes:
            self.assertIn("--preflight", args)
            self.assertIn("rastisi", args)

    def test_preflight_refusal_does_not_publish_marker(self):
        self.c.preflight_close = Mock(side_effect=m.GatePreflightError("service refused"))
        def publish(*args, **kwargs):
            kwargs["preconditions"]({})
        with patch.object(m.state, "publish_marker_locked", side_effect=publish), patch.object(m, "command") as cmd:
            with self.assertRaises(m.GatePreflightError):
                self.c.close()
        cmd.assert_not_called()
        self.c.replace_edge.assert_not_called()

    def test_close_recovery_rechecks_fence_without_replaying_mutations(self):
        self.c.event.return_value = {"source_release": "old", "migration_sha256": "a" * 64}
        self.c.optional_event = Mock(return_value=None)
        self.c.installed_guards = Mock()
        self.c.migration_fingerprint = Mock(return_value="a" * 64)
        self.c.milestone = Mock()
        with patch.object(m.observe, "verify") as verify, patch.object(m, "command") as cmd:
            self.c.recover_close()
        verify.assert_called_once_with(self.c.run, self.c.digest, "before-migration")
        self.c.milestone.assert_called_once_with("fenced")
        cmd.assert_not_called()
        self.c.replace_edge.assert_not_called()

    def test_close_recovery_refuses_changed_migration_or_unverified_fence(self):
        self.c.event.return_value = {"source_release": "old", "migration_sha256": "a" * 64}
        self.c.optional_event = Mock(return_value=None)
        self.c.installed_guards = Mock()
        self.c.migration_fingerprint = Mock(return_value="b" * 64)
        self.c.milestone = Mock()
        with patch.object(m.observe, "verify") as verify, self.assertRaises(ValueError):
            self.c.recover_close()
        verify.assert_not_called()
        self.c.migration_fingerprint.return_value = "a" * 64
        with patch.object(m.observe, "verify", side_effect=ValueError("not fenced")), self.assertRaises(ValueError):
            self.c.recover_close()
        self.c.milestone.assert_not_called()

    def test_close_read_only_timeout_retry_is_bounded(self):
        import subprocess
        timeout = subprocess.TimeoutExpired("observer", 5)
        with patch.object(m.observe, "verify", side_effect=[timeout, {"ok": True}]) as verify:
            self.assertEqual(self.c.verify_closed(), {"ok": True})
        self.assertEqual(verify.call_count, 2)
        with patch.object(m.observe, "verify", side_effect=timeout) as verify, self.assertRaises(subprocess.TimeoutExpired):
            self.c.verify_closed()
        self.assertEqual(verify.call_count, 2)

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

    def test_historical_handoff_is_durable_before_any_resume(self):
        self.c.inv["historical_payment_policy"] = "carry-forward-paid-invoice-v1"
        watcher = Mock()
        entries = [{"id": 8, "disposition": "unresolved-historical-carry-forward",
                    "provider": "zibal", "snapshot_sha256": "a"*64}]
        watcher.payments.return_value = entries
        watcher.witness.return_value = {"recovery_plan_ref": "plan.txt"}
        trail = []
        self.c.record.side_effect = lambda *a, **kw: trail.append(("record", a, kw))
        def resume_save(*args, **kwargs):
            trail.append(("permit", args, kwargs))
        with patch.object(m.observe, "verify"), patch.object(m.observe, "Observer", return_value=watcher), \
                patch.object(m, "save", side_effect=resume_save), \
                patch.object(m, "command", side_effect=ValueError("test stops before service start")), self.assertRaises(ValueError):
            self.c.resume("reopen", {"current": "r", "sha": "b"*40})
        self.assertEqual([x[0] for x in trail], ["record", "permit"])
        self.assertEqual(trail[0][1], ("historical-payment-recovery-pending",))
        self.assertEqual(trail[0][2], {"payments": entries, "recovery_plan_ref": "plan.txt", "provider_outcomes": "unknown"})

    def test_review_content_historical_handoff_is_durable_before_any_resume(self):
        self.c.inv["historical_payment_policy"] = m.observe.REVIEW_CONTENT_POLICY
        watcher = Mock()
        entries = [{"id": 8, "disposition": "unresolved-historical-carry-forward",
                    "provider": "zibal", "snapshot_sha256": "a"*64}]
        watcher.payments.return_value = entries
        watcher.witness.return_value = {"recovery_plan_ref": "plan.txt"}
        trail = []
        self.c.record.side_effect = lambda *a, **kw: trail.append(("record", a, kw))
        def resume_save(*args, **kwargs):
            trail.append(("permit", args, kwargs))
        with patch.object(m.observe, "verify"), patch.object(m.observe, "Observer", return_value=watcher), \
                patch.object(m, "save", side_effect=resume_save), \
                patch.object(m, "command", side_effect=ValueError("test stops before service start")), self.assertRaises(ValueError):
            self.c.resume("reopen", {"current": "r", "sha": "b"*40})
        self.assertEqual([x[0] for x in trail], ["record", "permit"])
        self.assertEqual(trail[0][1], ("historical-payment-recovery-pending",))
        self.assertEqual(trail[0][2], {"payments": entries, "recovery_plan_ref": "plan.txt", "provider_outcomes": "unknown"})

    def test_failed_historical_handoff_blocks_all_service_commands(self):
        self.c.inv["historical_payment_policy"] = "carry-forward-paid-invoice-v1"
        watcher = Mock()
        watcher.payments.return_value = [{"id": 8}]
        watcher.witness.return_value = {"recovery_plan_ref": "plan.txt"}
        self.c.record.side_effect = OSError("journal unavailable")
        with patch.object(m.observe, "verify"), patch.object(m.observe, "Observer", return_value=watcher), \
                patch.object(m, "save") as save, patch.object(m, "command") as cmd, self.assertRaises(OSError):
            self.c.resume("reopen", {"current": "r", "sha": "b"*40})
        save.assert_not_called()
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

    def destructive_inventory(self):
        target = self.c.inv["target"]
        self.c.inv.update(migration_level="DESTRUCTIVE", tree_sha="e"*40,
                          artifact_sha256="f"*64, lock_sha256="1"*64, artifact_ci_ref="test-ci", manifest_sha256="5"*64,
                          destructive_ack_phrase="I-ACCEPT-DESTRUCTIVE-MIGRATION-" + target[:12])
        return dict(level="DESTRUCTIVE", from_sha=self.c.inv["source"], to_sha=target,
                    rollback_safe=False, requires_allow_migrations=True, requires_destructive_ack=True,
                    destructive_ack_phrase=self.c.inv["destructive_ack_phrase"], new_migrations=["app.1"])

    def test_report_requires_exact_destructive_inventory(self):
        report = self.destructive_inventory()
        self.assertEqual(m.check_migration_report(self.c.inv, report), "DESTRUCTIVE")
        for diff in ({"level": "REVIEW"}, {"rollback_safe": True}, {"requires_destructive_ack": False},
                     {"destructive_ack_phrase": "wrong"}, {"new_migrations": ["app.2"]}):
            with self.subTest(diff=diff), self.assertRaises(ValueError):
                m.check_migration_report(self.c.inv, report | diff)
        self.c.inv.pop("migration_level")
        with self.assertRaises(ValueError):
            m.check_migration_report(self.c.inv, report)
        self.assertEqual(m.check_migration_report(self.c.inv, {"level":"REVIEW"}), "REVIEW")

    def test_owner_approval_bound_to_final_backup_and_expiry(self):
        self.destructive_inventory()
        backup, drill = "2"*64, "3"*64
        record = dict(self.c.destructive_binding(), schema=1, approved=True,
                      backup_record_sha256=backup, restore_drill_sha256=drill,
                      expires_at=m.stamp(m.datetime.now(m.timezone.utc)+m.timedelta(minutes=10)))
        import json
        with patch.object(m.observe, "read", return_value=json.dumps(record).encode()):
            ref, expires = self.c.destructive_owner_approval(backup, drill)
            self.assertTrue(ref.startswith("sha256:"))
            self.assertEqual(expires, record["expires_at"])
        for diff in ({"approved": 1}, {"backup_record_sha256": "0"*64},
                     {"target": "0"*40}, {"expires_at":"2000-01-01T00:00:00Z"}):
            with self.subTest(diff=diff), patch.object(m.observe, "read", return_value=json.dumps(record | diff).encode()), self.assertRaises(ValueError):
                self.c.destructive_owner_approval(backup, drill)
        with patch.object(m.observe, "read", side_effect=FileNotFoundError), self.assertRaises(FileNotFoundError):
            self.c.destructive_owner_approval(backup, drill)

    def test_destructive_approval_missing_owner_never_writes_approval(self):
        report = self.destructive_inventory()
        self.c.check_backup = Mock(return_value=("2"*64, "3"*64))
        self.c.destructive_owner_approval = Mock(side_effect=ValueError("owner approval missing"))
        with patch.object(m.observe, "verify"), patch.object(m, "load_json", return_value={"migration_report":report,"manifest_sha256":"5"*64}), patch.object(m, "save") as save, patch.object(m, "command") as cmd, self.assertRaises(ValueError):
            self.c.approval()
        save.assert_not_called()
        cmd.assert_not_called()

    def test_destructive_controller_writes_exact_bound_engine_approval(self):
        report = self.destructive_inventory()
        self.c.check_backup = Mock(return_value=("2"*64, "3"*64))
        expiry = m.stamp(m.datetime.now(m.timezone.utc)+m.timedelta(minutes=5))
        self.c.destructive_owner_approval = Mock(return_value=("sha256:"+"4"*64, expiry))
        self.c.event.return_value = {"at":"2026-12-20T12:00:00Z"}
        import json
        with patch.object(m.observe, "verify"), patch.object(m.observe, "trusted"), patch.object(m, "load_json", return_value={"migration_report":report,"manifest_sha256":"5"*64}), patch.object(m, "save") as save, patch.object(m, "command", return_value=json.dumps({"ok":True,"plan":["app.1"]}).encode()):
            self.c.approval()
        self.c.destructive_owner_approval.assert_called_once_with("2"*64, "3"*64)
        payload = save.call_args.args[1]
        self.assertEqual(payload["migration_level"], "DESTRUCTIVE")
        self.assertEqual(payload["manifest_sha256"], "5"*64)
        self.assertEqual(payload["destructive_ack_phrase"], report["destructive_ack_phrase"])
        self.assertEqual(payload["owner_destructive_approval_ref"], "sha256:"+"4"*64)
        self.assertEqual(payload["recovery_point_ref"], "sha256:"+"2"*64)
        self.assertEqual(payload["expires_at"], expiry)
        self.assertEqual(payload["migrations"], ["app.1"])

    def test_destructive_reopen_requires_independent_evidence(self):
        self.destructive_inventory()
        self.c.verify_destructive_reopen = Mock(side_effect=ValueError("missing evidence"))
        self.c.resume = Mock()
        with self.assertRaises(ValueError):
            self.c.reopen()
        self.c.resume.assert_not_called()

    def test_destructive_reopen_evidence_bound_to_owner_decision(self):
        self.destructive_inventory()
        import json
        evidence = dict(run_id=self.c.run, target=self.c.inv["target"],
                        domain_records_reconciled=True, ownership_history_reconciled=True,
                        retired_hostname_preserved=True, migration_plan_empty=True,
                        cart_checkout_payment_verified=True, existing_local_https_verified=True,
                        edge_worker_fencing_verified=True, media_verified=True, evidence_refs=["reviewed-report"])
        raw = json.dumps(evidence).encode()
        decision = dict(self.c.destructive_binding(), schema=1, approved=True,
                        post_migration_evidence_sha256=m.observe.digest(raw))
        with patch.object(m.observe, "read", return_value=raw), patch.object(m, "load_json", return_value=decision):
            self.c.verify_destructive_reopen()
        with patch.object(m.observe, "read", return_value=raw), patch.object(m, "load_json", return_value=decision | {"post_migration_evidence_sha256":"0"*64}), self.assertRaises(ValueError):
            self.c.verify_destructive_reopen()
        with patch.object(m.observe, "read", return_value=json.dumps(evidence | {"retired_hostname_preserved":False}).encode()), self.assertRaises(ValueError):
            self.c.verify_destructive_reopen()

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
