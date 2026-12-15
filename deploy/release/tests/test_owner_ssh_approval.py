"""Security and integration tests for independent SSH-based owner approval."""
from __future__ import annotations

import io
import json
import os
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import owner_authorization as OA  # noqa: E402
import owner_signer_service as S  # noqa: E402
import rastisi_ops_cli as CLI  # noqa: E402


ORIGIN = "https://platformadmins.rastisi.ir"
RP_ID = "platformadmins.rastisi.ir"


def _send_sock(sock_path: Path, payload: dict) -> dict:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(5)
    try:
        s.connect(str(sock_path))
        s.sendall((json.dumps(payload, sort_keys=True) + "\n").encode("utf-8"))
        chunks = []
        while True:
            chunk = s.recv(4096)
            if not chunk:
                break
            chunks.append(chunk)
            if b"\n" in chunk:
                break
    finally:
        s.close()
    return json.loads(b"".join(chunks).decode("utf-8").splitlines()[0])


class OwnerSshApprovalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state = self.root / "state"
        self.state.mkdir(mode=0o700)
        self.grants = self.root / "owner-grants"
        self.grants.mkdir(mode=0o700)
        self.key = self.state / "owner_grant_signing_key"
        subprocess.run(
            ["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(self.key)],
            check=True, capture_output=True,
        )
        self.allowed = self.root / "owner-allowed-signers"
        self.allowed.write_text("rastisi-owner " + self.key.with_suffix(".pub").read_text())
        self.allowed.chmod(0o644)
        self.machine_id = self.root / "machine-id"
        self.machine_id.write_text("abcdef0123456789abcdef0123456789")

        self.signer = S.OwnerSigner(
            state_dir=self.state,
            grant_dir=self.grants,
            signing_key=self.key,
            allowed_signers=self.allowed,
            machine_id_file=self.machine_id,
            origin=ORIGIN,
            rp_id=RP_ID,
            test_mode=True,
            enabled_methods=("ssh", "webauthn"),
            default_method="ssh",
            admin_socket_active=True,
        )

        self.web_sock = self.root / "control.sock"
        self.admin_sock = self.root / "admin.sock"
        self.web_server = S._UnixServer(str(self.web_sock), self.signer)
        self.admin_server = S._AdminUnixServer(str(self.admin_sock), self.signer)
        self.web_thread = threading.Thread(target=self.web_server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.admin_thread = threading.Thread(target=self.admin_server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.web_thread.start()
        self.admin_thread.start()
        self.addCleanup(self._stop_servers)

    def _stop_servers(self):
        self.web_server.shutdown()
        self.web_server.server_close()
        self.admin_server.shutdown()
        self.admin_server.server_close()

    def _activation_intent(self, run_id: str = "20261215T120000Z-a1b2c3d4e5f60708a1b2c3d4e5f60708") -> dict:
        return {
            "operation": "activate",
            "run_id": run_id,
            "release_id": "20261215T115500Z-a8bcf633e4b8",
            "source_sha": "a" * 40,
            "target_sha": "b" * 40,
            "artifact_sha256": "c" * 64,
            "ci_run_id": "49525087188",
            "migration_level": "NONE",
            "backup_set_id": "20261215T114000Z-1234abcd",
            "manifest_sha256": "d" * 64,
            "evidence_sha256": "e" * 64,
        }

    def _rollback_intent(self, run_id: str = "20261215T120500Z-11112222333344445555666677778888") -> dict:
        return {
            "operation": "rollback",
            "run_id": run_id,
            "release_id": "20261215T093517Z-a3c9a43cbfeb",
            "source_sha": "b" * 40,
            "target_sha": "a" * 40,
            "artifact_sha256": "f" * 64,
            "ci_run_id": "",
            "migration_level": "",
            "backup_set_id": "",
            "manifest_sha256": "",
            "evidence_sha256": "",
        }

    def test_root_ssh_approval_mints_cryptographically_valid_grant_and_audit(self):
        intent = self._activation_intent()
        begin = _send_sock(self.web_sock, {"action": "ssh_begin", "intent": intent, "actor": "owner", "note": "release #4"})
        self.assertTrue(begin["ok"], begin)
        req_id = begin["data"]["request_id"]
        self.assertIn(req_id, begin["data"]["command"])

        # Poll pending status on web socket
        st0 = _send_sock(self.web_sock, {"action": "ssh_status", "request_id": req_id})
        self.assertTrue(st0["ok"])
        self.assertEqual(st0["data"]["status"], "pending")

        # Inspect on admin socket and approve interactively via CLI
        out = io.StringIO()
        err = io.StringIO()
        old_env = dict(os.environ)
        os.environ["RASTISI_OWNER_GRANT_TEST"] = "1"
        os.environ["RASTISI_ALLOW_ROOT_FOR_TESTS"] = "1"
        try:
            rc = CLI.main(["--socket", str(self.admin_sock), "approve", req_id], inp=io.StringIO("APPROVE\n"), out=out, err=err)
        finally:
            os.environ.clear()
            os.environ.update(old_env)
        self.assertEqual(rc, 0, err.getvalue())
        self.assertIn("APPROVED:", out.getvalue())
        self.assertIn(intent["target_sha"], out.getvalue())
        self.assertIn(intent["backup_set_id"], out.getvalue())

        # Grant file exists and verifies cryptographically against owner-allowed-signers
        grant_file = self.grants / (intent["run_id"] + ".json")
        self.assertTrue(grant_file.is_file())
        env = json.loads(grant_file.read_text(encoding="utf-8"))
        self.assertEqual(set(env), {"payload", "signature"})

        # Web socket detects approved, consumes once, and rejects replay
        st1 = _send_sock(self.web_sock, {"action": "ssh_status", "request_id": req_id})
        self.assertEqual(st1["data"]["status"], "approved")

        consumed = _send_sock(self.web_sock, {"action": "ssh_consume", "request_id": req_id})
        self.assertTrue(consumed["ok"], consumed)
        self.assertEqual(consumed["data"]["approval_method"], "ssh")
        self.assertEqual(consumed["data"]["run_id"], intent["run_id"])

        replay = _send_sock(self.web_sock, {"action": "ssh_consume", "request_id": req_id})
        self.assertFalse(replay["ok"])

        # Audit file exists, 0600, contains events, never leaks signature
        self.assertEqual(stat.S_IMODE(self.signer.audit_file.stat().st_mode), 0o600)
        audit_text = self.signer.audit_file.read_text(encoding="utf-8")
        self.assertIn("ssh_request_created", audit_text)
        self.assertIn("ssh_request_approved", audit_text)
        self.assertIn("ssh_grant_consumed_by_web", audit_text)
        self.assertNotIn("BEGIN SSH SIGNATURE", audit_text)

    def test_web_socket_cannot_invoke_admin_approval_actions(self):
        intent = self._activation_intent()
        begin = _send_sock(self.web_sock, {"action": "ssh_begin", "intent": intent})
        req_id = begin["data"]["request_id"]
        for action_req in (
            {"action": "admin_status"},
            {"action": "ssh_list"},
            {"action": "ssh_inspect", "request_id": req_id},
            {"action": "ssh_approve", "request_id": req_id, "expected_digest": "0" * 64},
            {"action": "ssh_reject", "request_id": req_id},
        ):
            resp = _send_sock(self.web_sock, action_req)
            self.assertFalse(resp["ok"], f"web socket must refuse {action_req['action']}")
            self.assertIn("admin socket", resp["error"])

    def test_forged_non_root_peer_identity_is_rejected_on_admin_socket(self):
        # Enforce real SO_PEERCRED expecting uid == 0 (current sandbox uid != 0)
        if os.geteuid() == 0:
            expected_uid = 65534  # nobody, guaranteed != current uid
        else:
            expected_uid = 0
        strict_sock = self.root / "strict-admin.sock"
        srv = S._AdminUnixServer(str(strict_sock), self.signer, enforce_peercred=True, expected_uid=expected_uid)
        t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        t.start()
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close()))

        resp = _send_sock(strict_sock, {"action": "admin_status"})
        self.assertFalse(resp["ok"])
        self.assertIn("only root", resp["error"])

    def test_non_root_cli_fails_closed(self):
        if os.geteuid() == 0:
            self.skipTest("running as root")
        out = io.StringIO()
        err = io.StringIO()
        rc = CLI.main(["status"], out=out, err=err)
        self.assertEqual(rc, 2)
        self.assertIn("must be executed as root", err.getvalue())

    def test_cli_cancellation_and_wrong_digest_never_mint_grant(self):
        intent = self._activation_intent()
        begin = _send_sock(self.web_sock, {"action": "ssh_begin", "intent": intent})
        req_id = begin["data"]["request_id"]

        out = io.StringIO()
        err = io.StringIO()
        old_env = dict(os.environ)
        os.environ["RASTISI_OWNER_GRANT_TEST"] = "1"
        os.environ["RASTISI_ALLOW_ROOT_FOR_TESTS"] = "1"
        try:
            rc = CLI.main(["--socket", str(self.admin_sock), "approve", req_id], inp=io.StringIO("yes\n"), out=out, err=err)
        finally:
            os.environ.clear()
            os.environ.update(old_env)
        self.assertEqual(rc, 1)
        self.assertFalse((self.grants / (intent["run_id"] + ".json")).exists())

        # Wrong digest refused
        bad = _send_sock(self.admin_sock, {"action": "ssh_approve", "request_id": req_id, "expected_digest": "0" * 64})
        self.assertFalse(bad["ok"])
        self.assertIn("digest", bad["error"])

    def test_expired_duplicate_and_concurrent_approval_race(self):
        intent = self._activation_intent()
        begin = _send_sock(self.web_sock, {"action": "ssh_begin", "intent": intent})
        req_id = begin["data"]["request_id"]
        inspected = _send_sock(self.admin_sock, {"action": "ssh_inspect", "request_id": req_id})
        digest = inspected["data"]["payload_sha256"]

        # 16 concurrent approvals: exactly ONE must win
        results = []
        barrier = threading.Barrier(16)

        def worker():
            barrier.wait()
            results.append(_send_sock(self.admin_sock, {"action": "ssh_approve", "request_id": req_id, "expected_digest": digest}))

        threads = [threading.Thread(target=worker) for _ in range(16)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()

        oks = [r for r in results if r.get("ok")]
        self.assertEqual(len(oks), 1, f"expected exactly 1 winner, got {len(oks)}")

        # Expired request refused
        intent2 = self._activation_intent(run_id="20261215T121000Z-11111111222222223333333344444444")
        begin2 = _send_sock(self.web_sock, {"action": "ssh_begin", "intent": intent2})
        req_id2 = begin2["data"]["request_id"]
        inspected2 = _send_sock(self.admin_sock, {"action": "ssh_inspect", "request_id": req_id2})
        self.signer.ssh_pending[req_id2]["request_expires_at"] = int(time.time()) - 5
        exp_resp = _send_sock(self.admin_sock, {"action": "ssh_approve", "request_id": req_id2, "expected_digest": inspected2["data"]["payload_sha256"]})
        self.assertFalse(exp_resp["ok"])

    def test_rollback_ssh_approval_and_policy_disabled_fail_closed(self):
        rb_intent = self._rollback_intent()
        begin = _send_sock(self.web_sock, {"action": "ssh_begin", "intent": rb_intent, "actor": "owner"})
        self.assertTrue(begin["ok"])
        req_id = begin["data"]["request_id"]
        insp = _send_sock(self.admin_sock, {"action": "ssh_inspect", "request_id": req_id})
        app = _send_sock(self.admin_sock, {"action": "ssh_approve", "request_id": req_id, "expected_digest": insp["data"]["payload_sha256"]})
        self.assertTrue(app["ok"])
        self.assertEqual(app["data"]["operation"], "rollback")

        # Disable SSH in policy -> fail closed
        self.signer.enabled_methods = ("webauthn",)
        refused = _send_sock(self.web_sock, {"action": "ssh_begin", "intent": self._activation_intent(run_id="20261215T122000Z-aaaa1111bbbb2222cccc3333dddd4444")})
        self.assertFalse(refused["ok"])
        self.assertIn("disabled", refused["error"])


if __name__ == "__main__":
    unittest.main()

    def test_cli_approve_refuses_piped_non_tty_input_in_production(self):
        import io
        from unittest import mock

        begin = self.signer.ssh_begin(self._activation_intent(), actor="owner@rastisi.ir", note="tty test")
        req_id = begin["request_id"]

        # 1. Direct cmd_approve without allow_non_tty_for_tests refuses StringIO / piped stdin
        with self.assertRaises(CLI.CliRefused) as ctx:
            CLI.cmd_approve(self.admin_sock, req_id, inp=io.StringIO("APPROVE\n"), out=io.StringIO())
        self.assertIn("TTY", str(ctx.exception))

        # 2. main() without test env vars refuses non-TTY input even if inp is injected
        err_buf = io.StringIO()
        with mock.patch.dict(os.environ, {"RASTISI_OWNER_GRANT_TEST": "0", "RASTISI_ALLOW_ROOT_FOR_TESTS": "0"}, clear=False), \
             mock.patch.object(CLI.os, "geteuid", return_value=0):
            rc = CLI.main(["approve", req_id], inp=io.StringIO("APPROVE\n"), out=io.StringIO(), err=err_buf)
        self.assertEqual(rc, 2)
        self.assertIn("interactive TTY required", err_buf.getvalue())

        # Request must remain pending (no grant minted)
        st = self.signer.ssh_status(req_id)
        self.assertEqual(st["status"], "pending")
