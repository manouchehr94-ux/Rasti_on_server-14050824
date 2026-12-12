"""The local bridge the Operations Center worker uses to reach the release gate.

remote_client -> local_gate_ssh.py -> (sudo, modelled by fake_sudo.py with the exact shape of the sudoers rule)
              -> rastisi_gate_local.py -> rastisi_gate.py -> the real release engine, in the same sandbox as the other release tests.
"""

import base64
import json
import os
import time
import stat
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from harness import PY, STUBS, TOOLS, SandboxTestCase, cleanup_templates, make_artifact  # noqa: E402

sys.path.insert(0, str(TOOLS))
import rastisi_common as C  # noqa: E402
import rastisi_gate_local as bridge  # noqa: E402


def tearDownModule():
    cleanup_templates()


class BridgeTests(SandboxTestCase):
    def setUp(self):
        super().setUp()
        self.sudo_log = self.sbx.root / "sudo.log"
        self.owner_key = self.sbx.root / "owner-key"
        subprocess.run(["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(self.owner_key)], check=True, capture_output=True)
        (self.sbx.root / "owner-allowed-signers").write_text("rastisi-owner " + self.owner_key.with_suffix(".pub").read_text())
        (self.sbx.root / "owner-grants").mkdir(mode=0o700)
        wrapper = self.sbx.root / "fake-sudo"
        wrapper.write_text('#!/bin/sh\nexec "%s" "%s" "$@"\n' % (PY, STUBS / "fake_sudo.py"))
        wrapper.chmod(wrapper.stat().st_mode | stat.S_IXUSR)
        self.env = dict(
            self.sbx.env,
            GATE=str(TOOLS / "rastisi_gate.py"),
            RASTISI_RETRY_DELAY="0.2",
            RASTISI_SSH="%s %s" % (PY, TOOLS / "local_gate_ssh.py"),
            RASTISI_GATE_SUDO=str(wrapper),
            RASTISI_GATE_PYTHON=PY,
            RASTISI_GATE_BRIDGE=str(TOOLS / "rastisi_gate_local.py"),
            FAKE_SUDO_BRIDGE=str(TOOLS / "rastisi_gate_local.py"),
            FAKE_SUDO_CALLER="tester",            # = app_user of the sandbox deploy.conf
            FAKE_SUDO_LOG=str(self.sudo_log),
        )

    def client(self, *args, env=None, timeout=240):
        return subprocess.run([PY, str(TOOLS / "remote_client.py")] + [str(a) for a in args], capture_output=True, text=True,
                              env=env or self.env, timeout=timeout)

    def gate(self, command, *, env=None, data=b""):
        return subprocess.run([PY, str(TOOLS / "local_gate_ssh.py"), command], input=data, capture_output=True, env=env or self.env)

    def stage(self):
        art, sha, digest = make_artifact(self.sbx.root)
        self.sbx._seed_venv()
        proc = self.client("stage", "--sha", sha, "--sha256", digest, "--artifact", art)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return proc.stdout.strip().splitlines()[-1], sha

    def prepare_backup(self):
        from test_backup_evidence import BackupEvidenceTests
        fixture = BackupEvidenceTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.write_valid_set(source_sha=self.legacy_sha)
        with self.sbx.conf.open("a", encoding="utf-8") as fh:
            fh.write("backup_mode = restic\nbackup_record = %s\nbackup_require_manifest = true\nbackup_require_restore = true\n" % (fixture.state / "last_backup.json"))
        return json.loads((fixture.state / "release_evidence.json").read_text())

    def grant(self, run_id, requested_operation, rid, *, evidence=None, **changes):
        import owner_authorization as A

        active = json.loads((self.sbx.base / "state/active.json").read_text())
        meta = json.loads((self.sbx.base / "releases" / rid / "release.json").read_text())
        now = int(time.time())
        grant = {
            "schema": 1, "repository": A.REPOSITORY, "host_id": A.host_id(),
            "operation": requested_operation, "run_id": run_id, "release_id": rid,
            "source_sha": active["sha"], "target_sha": meta["sha"],
            "artifact_sha256": meta.get("artifact_sha256", ""),
            "ci_run_id": "123" if requested_operation == "activate" else "",
            "migration_level": meta["migration_report"]["level"] if requested_operation == "activate" else "",
            "backup_set_id": (evidence or {}).get("backup_set_id", ""),
            "manifest_sha256": (evidence or {}).get("manifest_sha256", ""),
            "evidence_sha256": (evidence or {}).get("evidence_sha256", ""),
            "issued_at": now - 1, "expires_at": now + 899,
        }
        grant.update(changes)
        payload = json.dumps(grant, sort_keys=True).encode()
        path = self.sbx.root / ("payload-" + run_id)
        path.write_bytes(payload)
        sig = Path(str(path) + ".sig")
        sig.unlink(missing_ok=True)
        subprocess.run(["/usr/bin/ssh-keygen", "-Y", "sign", "-f", str(self.owner_key), "-n", A.NAMESPACE, str(path)],
                       check=True, capture_output=True)
        envelope = {"payload": base64.b64encode(payload).decode("ascii"), "signature": sig.read_text()}
        output = self.sbx.root / "owner-grants" / (run_id + ".json")
        output.write_text(json.dumps(envelope))
        return output

    # ---------------------------------------------------------------------------------------------- the happy path, for real
    def test_stage_activate_and_rollback_through_the_bridge(self):
        legacy = self.current()
        rid, sha = self.stage()
        evidence = self.prepare_backup()
        run = "19700101T000000Z-" + "ab" * 16
        self.grant(run, "activate", rid, evidence=evidence)
        proc = self.client("activate", "--release", rid, "--sha", sha, "--from-sha", self.legacy_sha, "--owner-ci-run", "123", "--run", run)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("RESULT: OK", proc.stdout)
        self.assertServing(rid)

        # the worker restarted and asks again with the SAME run id: it re-attaches, it does not activate twice
        again = self.client("activate", "--release", rid, "--sha", sha, "--from-sha", self.legacy_sha, "--owner-ci-run", "123", "--run", run)
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertEqual(sum(1 for h in self.sbx.history() if h.get("event") == "activate" and h.get("release") == rid), 1)

        rb_run = "19700101T000000Z-" + "cd" * 16
        self.grant(rb_run, "rollback", legacy)
        back = self.client("rollback", "--to", legacy, "--run", rb_run)
        self.assertEqual(back.returncode, 0, back.stdout + back.stderr)
        self.assertNotEqual(self.current(), rid)
        again_back = self.client("rollback", "--to", legacy, "--run", rb_run)       # a repeated request must not flip back again
        self.assertEqual(again_back.returncode, 0, again_back.stdout + again_back.stderr)
        self.assertNotEqual(self.current(), rid)

    def test_missing_forged_expired_and_wrong_binding_grants_cannot_activate(self):
        rid, sha = self.stage()
        evidence = self.prepare_backup()
        original = self.current()
        for index, changes in enumerate((None, {"expires_at": int(time.time()) - 1},
                                         {"source_sha": "f" * 40}, {"ci_run_id": "456"},
                                         {"artifact_sha256": "c" * 64},
                                         {"manifest_sha256": "d" * 64}, {"host_id": "1" * 32},
                                         {"operation": "rollback"}, {"tamper": True})):
            run = "19700101T000000Z-" + ("%032x" % (index + 100))
            if changes is not None:
                if "tamper" in changes:
                    file = self.grant(run, "activate", rid, evidence=evidence)
                    envelope = json.loads(file.read_text())
                    body = json.loads(base64.b64decode(envelope["payload"]))
                    body["expires_at"] += 1
                    envelope["payload"] = base64.b64encode(json.dumps(body).encode()).decode()
                    file.write_text(json.dumps(envelope))
                else:
                    self.grant(run, "activate", rid, evidence=evidence, **changes)
            result = self.client("activate", "--release", rid, "--sha", sha, "--from-sha", self.legacy_sha,
                                 "--owner-ci-run", "123", "--run", run)
            self.assertEqual(result.returncode, C.EXIT_POLICY, result.stdout + result.stderr)
            self.assertIn("owner authorization refused", result.stdout)
            self.assertEqual(self.current(), original)
        self.assertFalse((self.sbx.base / "state/owner-grant-consumed").exists())

    def test_every_request_goes_through_exactly_the_sudo_rule_shape(self):
        self.client("status")
        calls = [json.loads(l) for l in self.sudo_log.read_text().splitlines()]
        self.assertTrue(calls)
        for argv in calls:
            self.assertEqual(argv[:2], ["-n", "-u"])
            self.assertEqual(len(argv), 6, "sudoers allows the isolated bridge with NO extra arguments: %r" % argv)
            self.assertEqual(argv[4], "-I")
            self.assertTrue(argv[5].endswith("rastisi_gate_local.py"))

    # ---------------------------------------------------------------------------------------------- what must be refused
    def test_caller_other_than_the_application_user_is_refused(self):
        proc = self.gate("version", env=dict(self.env, FAKE_SUDO_CALLER="mallory"))
        self.assertEqual(proc.returncode, C.EXIT_POLICY)
        self.assertIn(b"not the dedicated operations worker", proc.stderr)

    def test_sudo_rule_does_not_match_any_other_command(self):
        proc = self.gate("version", env=dict(self.env, RASTISI_GATE_BRIDGE=str(TOOLS / "rastisi_release.py")))
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn(b"password is required", proc.stderr)

    def test_the_gate_allowlist_is_the_boundary_and_the_skip_backup_flag_is_unreachable(self):
        rid, sha = self.stage()
        for command in ("bash -c id", "status; id", "$(id)", "activate %s %s %s skip-backup-check-ack" % (rid, sha, self.legacy_sha),
                        "activate %s %s %s --skip-backup-check-ack" % (rid, sha, self.legacy_sha)):
            proc = self.gate(command)
            self.assertEqual(proc.returncode, C.EXIT_POLICY, (command, proc.stdout, proc.stderr))
        self.assertNotEqual(self.current(), rid)

    def test_local_gate_refuses_laptop_receipts_and_override_flags(self):
        self.assertFalse(bridge.allowed_local_command("backup-receipt"))
        self.assertFalse(bridge.allowed_local_command("activate x y z destructive-ack=whatever"))
        self.assertFalse(bridge.allowed_local_command("rollback previous unsafe-ack=whatever"))
        self.assertTrue(bridge.allowed_local_command("status"))

    def test_control_characters_and_non_ascii_never_leave_the_client(self):
        for bad in ("status\nactivate x", "status\x07", "وضعیت", ""):
            proc = self.gate(bad)
            self.assertEqual(proc.returncode, 255, repr(bad))
        self.assertFalse(self.sudo_log.exists(), "nothing may be forwarded for an invalid command")

    def test_bridge_ignores_the_callers_deploy_conf_and_environment(self):
        if os.geteuid() == 0:
            self.skipTest("the bridge refuses to run as root; this check needs an unprivileged user")
        env = {"PATH": os.environ["PATH"], "SUDO_USER": "tester", "SUDO_UID": "1000", "RASTISI_DEPLOY_CONF": self.env["RASTISI_DEPLOY_CONF"],
               "RASTISI_GATE_LOCAL_TEST": "1", "PYTHONPATH": "/evil"}
        proc = subprocess.run([PY, str(TOOLS / "rastisi_gate_local.py")], input=b"version\n", capture_output=True, env=env)
        # under sudo (SUDO_UID set) the test hook is inert, so the caller's RASTISI_DEPLOY_CONF is NOT honoured
        self.assertEqual(proc.returncode, C.EXIT_POLICY)
        self.assertIn(b"configuration error", proc.stderr)

    def test_bridge_takes_no_command_line_arguments(self):
        proc = subprocess.run([PY, str(TOOLS / "rastisi_gate_local.py"), "version"], input=b"version\n", capture_output=True, env=dict(self.env, SUDO_USER="tester"))
        self.assertEqual(proc.returncode, C.EXIT_POLICY)

    def test_first_line_is_read_without_consuming_the_rest(self):
        r, w = os.pipe()
        try:
            os.write(w, b"upload-chunk a b 1 0 c\nBINARY\x00DATA")
            os.close(w)
            self.assertEqual(bridge.read_command_line(r), "upload-chunk a b 1 0 c")
            self.assertEqual(os.read(r, 100), b"BINARY\x00DATA")
        finally:
            os.close(r)

    def test_overlong_or_empty_command_line_is_rejected(self):
        for payload in (b"x" * 5000 + b"\n", b"\n", b"", b"ver\x01sion\n"):
            r, w = os.pipe()
            os.write(w, payload)
            os.close(w)
            with self.assertRaises(ValueError):
                bridge.read_command_line(r)
            os.close(r)


if __name__ == "__main__":
    unittest.main(verbosity=2)
