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
        self.signer.require_ssh_otp = False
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
        self.signer.require_ssh_otp = False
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
        self.signer.require_ssh_otp = False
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
        self.signer.require_ssh_otp = False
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


    def test_otp_issue_and_submit_end_to_end_and_security_boundaries(self):
        import io
        from unittest import mock

        intent = self._activation_intent(run_id="20261215T130000Z-11111111222222223333333344444444")
        begin = _send_sock(self.web_sock, {"action": "ssh_begin", "intent": intent, "actor": "owner@rastisi.ir"})
        self.assertTrue(begin["ok"], begin)
        req_id = begin["data"]["request_id"]
        self.assertEqual(begin["data"]["command"], f"sudo rastisi-ops issue-code {req_id}")

        # 1. Web-facing socket cannot invoke ssh_issue_code
        web_issue = _send_sock(self.web_sock, {"action": "ssh_issue_code", "request_id": req_id, "expected_digest": "0" * 64})
        self.assertFalse(web_issue["ok"])
        self.assertIn("admin socket", web_issue["error"])

        # 2. Only root (uid == 0) can issue a code on admin socket (even with exact valid digest)
        insp_priv = _send_sock(self.admin_sock, {"action": "ssh_inspect", "request_id": req_id})
        self.assertTrue(insp_priv["ok"], insp_priv)
        with self.assertRaises(S.SignerRefused) as priv_ctx:
            self.signer.ssh_issue_code(req_id, expected_digest=insp_priv["data"]["payload_sha256"], peer_uid=1000)
        self.assertIn("only root", str(priv_ctx.exception).lower())

        # 3. Root CLI issue-code requires interactive TTY
        with self.assertRaises(CLI.CliRefused) as tty_ctx:
            CLI.cmd_issue_code(self.admin_sock, req_id, inp=io.StringIO("ISSUE CODE\n"), out=io.StringIO())
        self.assertIn("TTY", str(tty_ctx.exception))

        # 4. Non-matching confirmation in issue-code cancels without issuing code or grant
        out_cancel = io.StringIO()
        rc_cancel = CLI.cmd_issue_code(
            self.admin_sock, req_id,
            inp=io.StringIO("APPROVE\n"),
            out=out_cancel,
            allow_non_tty_for_tests=True,
        )
        self.assertEqual(rc_cancel, 1)
        self.assertNotIn("ONE-TIME APPROVAL CODE", out_cancel.getvalue())

        # 5. Root CLI issue-code with 'ISSUE CODE' prints 8-digit code once; NO grant minted yet
        out_ok = io.StringIO()
        rc_ok = CLI.cmd_issue_code(
            self.admin_sock, req_id,
            inp=io.StringIO("ISSUE CODE\n"),
            out=out_ok,
            allow_non_tty_for_tests=True,
        )
        self.assertEqual(rc_ok, 0)
        cli_text = out_ok.getvalue()
        m = __import__("re").search(r"ONE-TIME APPROVAL CODE\s*:\s*([0-9]{8})", cli_text)
        self.assertIsNotNone(m, cli_text)
        code = m.group(1)

        grant_file = self.signer.grant_dir / f"{intent['run_id']}.json"
        self.assertFalse(grant_file.exists(), "issuing code must NOT mint a signed grant")

        # 6. One code issuance per request (second issue-code refused)
        insp = _send_sock(self.admin_sock, {"action": "ssh_inspect", "request_id": req_id})
        second_issue = _send_sock(self.admin_sock, {
            "action": "ssh_issue_code",
            "request_id": req_id,
            "expected_digest": insp["data"]["payload_sha256"],
        })
        self.assertFalse(second_issue["ok"])

        # 7. Code never appears in audit log or status/inspect responses
        audit_text = self.signer.audit_file.read_text(encoding="utf-8")
        self.assertNotIn(code, audit_text)
        st_resp = _send_sock(self.web_sock, {"action": "ssh_status", "request_id": req_id})
        self.assertNotIn(code, json.dumps(st_resp))
        self.assertNotIn(code, json.dumps(insp))

        # 8. Code cannot authorize a different request
        intent2 = self._activation_intent(run_id="20261215T130100Z-22222222333333334444444455555555")
        begin2 = _send_sock(self.web_sock, {"action": "ssh_begin", "intent": intent2})
        req_id2 = begin2["data"]["request_id"]
        insp2 = _send_sock(self.admin_sock, {"action": "ssh_inspect", "request_id": req_id2})
        _send_sock(self.admin_sock, {"action": "ssh_issue_code", "request_id": req_id2, "expected_digest": insp2["data"]["payload_sha256"]})
        cross_sub = _send_sock(self.web_sock, {"action": "ssh_submit_code", "request_id": req_id2, "code": code})
        self.assertFalse(cross_sub["ok"])

        # 9. Correct code via web socket approves request & mints signed single-use grant
        sub_ok = _send_sock(self.web_sock, {"action": "ssh_submit_code", "request_id": req_id, "code": code})
        self.assertTrue(sub_ok["ok"], sub_ok)
        self.assertTrue(sub_ok["data"]["approved"])
        self.assertTrue(grant_file.exists())

        # 10. Code cannot be reused
        reuse = _send_sock(self.web_sock, {"action": "ssh_submit_code", "request_id": req_id, "code": code})
        self.assertFalse(reuse["ok"])

        # 11. Consume & verify cryptographic signature via owner_authorization
        cons = _send_sock(self.web_sock, {"action": "ssh_consume", "request_id": req_id})
        self.assertTrue(cons["ok"], cons)
        import base64
        import subprocess
        env_data = json.loads(grant_file.read_text(encoding="utf-8"))
        self.assertEqual(set(env_data), {"payload", "signature"})
        payload_bytes = base64.b64decode(env_data["payload"])
        sig_file = self.root / "verify.sig"
        sig_file.write_text(env_data["signature"], encoding="ascii")
        vproc = subprocess.run(
            [
                "/usr/bin/ssh-keygen", "-Y", "verify",
                "-f", str(self.signer.allowed_signers),
                "-I", S.PRINCIPAL,
                "-n", S.NAMESPACE,
                "-s", str(sig_file),
            ],
            input=payload_bytes,
            capture_output=True,
            timeout=15,
        )
        self.assertEqual(vproc.returncode, 0, vproc.stderr)
        verified_grant = json.loads(payload_bytes.decode("ascii"))
        self.assertEqual(verified_grant["run_id"], intent["run_id"])
        self.assertEqual(verified_grant["operation"], "activate")

        # Finalized request cannot receive a code
        fin_issue = _send_sock(self.admin_sock, {"action": "ssh_issue_code", "request_id": req_id, "expected_digest": insp["data"]["payload_sha256"]})
        self.assertFalse(fin_issue["ok"])

    def test_otp_five_attempts_lockout_expiry_and_cancel(self):
        # 1. Five failed attempts lock/reject the request
        intent = self._activation_intent(run_id="20261215T131000Z-aaaa1111bbbb2222cccc3333dddd4444")
        begin = _send_sock(self.web_sock, {"action": "ssh_begin", "intent": intent})
        req_id = begin["data"]["request_id"]
        insp = _send_sock(self.admin_sock, {"action": "ssh_inspect", "request_id": req_id})
        issued = _send_sock(self.admin_sock, {"action": "ssh_issue_code", "request_id": req_id, "expected_digest": insp["data"]["payload_sha256"]})
        real_code = issued["data"]["code"]
        wrong_code = "00000000" if real_code != "00000000" else "99999999"

        for i in range(5):
            r = _send_sock(self.web_sock, {"action": "ssh_submit_code", "request_id": req_id, "code": wrong_code})
            self.assertFalse(r["ok"])
            self.assertNotIn(real_code, r["error"])

        # Even the real code is now rejected because request is locked/rejected
        after_lock = _send_sock(self.web_sock, {"action": "ssh_submit_code", "request_id": req_id, "code": real_code})
        self.assertFalse(after_lock["ok"])
        self.assertEqual(self.signer.ssh_status(req_id)["status"], "rejected")

        # 2. Expired code is rejected
        intent2 = self._activation_intent(run_id="20261215T131100Z-bbbb1111cccc2222dddd3333eeee4444")
        begin2 = _send_sock(self.web_sock, {"action": "ssh_begin", "intent": intent2})
        req_id2 = begin2["data"]["request_id"]
        insp2 = _send_sock(self.admin_sock, {"action": "ssh_inspect", "request_id": req_id2})
        issued2 = _send_sock(self.admin_sock, {"action": "ssh_issue_code", "request_id": req_id2, "expected_digest": insp2["data"]["payload_sha256"]})
        self.signer.ssh_pending[req_id2]["otp_expires_at"] = int(time.time()) - 2
        exp_sub = _send_sock(self.web_sock, {"action": "ssh_submit_code", "request_id": req_id2, "code": issued2["data"]["code"]})
        self.assertFalse(exp_sub["ok"])
        self.assertIn("expired", exp_sub["error"])

        # 3. Cancelled request cannot receive a code
        intent3 = self._activation_intent(run_id="20261215T131200Z-cccc1111dddd2222eeee3333ffff4444")
        begin3 = _send_sock(self.web_sock, {"action": "ssh_begin", "intent": intent3})
        req_id3 = begin3["data"]["request_id"]
        insp3 = _send_sock(self.admin_sock, {"action": "ssh_inspect", "request_id": req_id3})
        self.assertTrue(_send_sock(self.web_sock, {"action": "ssh_cancel", "request_id": req_id3})["ok"])
        can_issue = _send_sock(self.admin_sock, {"action": "ssh_issue_code", "request_id": req_id3, "expected_digest": insp3["data"]["payload_sha256"]})
        self.assertFalse(can_issue["ok"])



    def test_issue_code_tty_enforcement_stdin_stdout_and_test_streams(self):
        class _TtyStringIO(io.StringIO):
            def isatty(self) -> bool:
                return True

        intent = self._activation_intent(run_id="20261215T130000Z-11111111111111111111111111111111")
        begun = _send_sock(self.web_sock, {"action": "ssh_begin", "intent": intent, "actor": "owner@rastisi.ir"})
        req_id = begun["data"]["request_id"]

        # 1. Non-interactive stdin (even with TTY stdout) is refused
        with self.assertRaises(CLI.CliRefused) as ctx1:
            CLI.cmd_issue_code(self.admin_sock, req_id, inp=io.StringIO("ISSUE CODE\n"), out=_TtyStringIO())
        self.assertIn("stdin", str(ctx1.exception))

        # 2. Redirected stdout (even with TTY stdin) is refused
        with self.assertRaises(CLI.CliRefused) as ctx2:
            CLI.cmd_issue_code(self.admin_sock, req_id, inp=_TtyStringIO("ISSUE CODE\n"), out=io.StringIO())
        self.assertIn("stdout", str(ctx2.exception))

        # 3. Fully interactive terminal (both stdin & stdout are TTYs) succeeds without allow_non_tty_for_tests
        tty_out = _TtyStringIO()
        rc_tty = CLI.cmd_issue_code(
            self.admin_sock,
            req_id,
            inp=_TtyStringIO("ISSUE CODE\n"),
            out=tty_out,
        )
        self.assertEqual(rc_tty, 0)
        self.assertRegex(tty_out.getvalue(), r"ONE-TIME APPROVAL CODE\s*:\s*[0-9]{8}")

        # 4. Test-mode injected non-TTY streams succeed when allow_non_tty_for_tests=True
        intent2 = self._activation_intent(run_id="20261215T130001Z-22222222222222222222222222222222")
        begun2 = _send_sock(self.web_sock, {"action": "ssh_begin", "intent": intent2, "actor": "owner@rastisi.ir"})
        req_id2 = begun2["data"]["request_id"]
        stream_out = io.StringIO()
        rc_stream = CLI.cmd_issue_code(
            self.admin_sock,
            req_id2,
            inp=io.StringIO("ISSUE CODE\n"),
            out=stream_out,
            allow_non_tty_for_tests=True,
        )
        self.assertEqual(rc_stream, 0)
        self.assertRegex(stream_out.getvalue(), r"ONE-TIME APPROVAL CODE\s*:\s*[0-9]{8}")



    def test_legacy_ssh_approve_cannot_bypass_otp_by_default(self):
        self.assertTrue(self.signer.require_ssh_otp)
        intent = self._activation_intent(run_id="20261215T130500Z-33333333333333333333333333333333")
        begun = _send_sock(self.web_sock, {"action": "ssh_begin", "intent": intent, "actor": "owner@rastisi.ir"})
        req_id = begun["data"]["request_id"]
        insp = _send_sock(self.admin_sock, {"action": "ssh_inspect", "request_id": req_id})
        self.assertTrue(insp["ok"], insp)
        ap = _send_sock(
            self.admin_sock,
            {
                "action": "ssh_approve",
                "request_id": req_id,
                "expected_digest": insp["data"]["payload_sha256"],
                "approver": "root@prod",
            },
        )
        self.assertFalse(ap["ok"])
        self.assertIn("OTP", ap["error"])
        grant_file = self.signer.grant_dir / f"{intent['run_id']}.json"
        self.assertFalse(grant_file.exists())

    def test_failed_audit_or_signing_leaves_no_usable_grant(self):
        intent = self._activation_intent(run_id="20261215T130600Z-44444444444444444444444444444444")
        begun = _send_sock(self.web_sock, {"action": "ssh_begin", "intent": intent, "actor": "owner@rastisi.ir"})
        req_id = begun["data"]["request_id"]
        insp = _send_sock(self.admin_sock, {"action": "ssh_inspect", "request_id": req_id})
        issued = _send_sock(
            self.admin_sock,
            {
                "action": "ssh_issue_code",
                "request_id": req_id,
                "expected_digest": insp["data"]["payload_sha256"],
                "issuer": "root@prod",
            },
        )
        self.assertTrue(issued["ok"], issued)
        code = issued["data"]["code"]

        from unittest import mock
        with mock.patch.object(self.signer, "_append_audit", side_effect=S.SignerRefused("audit disk full")):
            sub = _send_sock(self.web_sock, {"action": "ssh_submit_code", "request_id": req_id, "code": code})
        self.assertFalse(sub["ok"])
        grant_file = self.signer.grant_dir / f"{intent['run_id']}.json"
        self.assertFalse(grant_file.exists(), "failed audit must remove any partial/un-audited grant")
        st = _send_sock(self.web_sock, {"action": "ssh_status", "request_id": req_id})
        self.assertEqual(st["data"]["status"], "pending")

    def test_worker_uid_peercred_status_only_and_admin_isolation(self):
        import threading
        from unittest import mock

        peer_sock = Path(self.tmp.name) / "peer-web.sock"
        peer_admin_sock = Path(self.tmp.name) / "peer-admin.sock"
        web_srv = S._UnixServer(
            str(peer_sock),
            self.signer,
            enforce_peercred=True,
            expected_uid=1001,
            worker_uid=1002,
        )
        adm_srv = S._AdminUnixServer(
            str(peer_admin_sock),
            self.signer,
            enforce_peercred=True,
            expected_uid=0,
        )
        t1 = threading.Thread(target=web_srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        t2 = threading.Thread(target=adm_srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        t1.start()
        t2.start()
        try:
            # 1. Worker UID (1002) can query status
            with mock.patch.object(S, "_read_peercred", return_value=(111, 1002, 1001)):
                st = _send_sock(peer_sock, {"action": "status"})
                self.assertTrue(st["ok"], st)
                self.assertTrue(st["data"]["ssh_ready"])
                # Worker UID (1002) is refused on non-status actions
                intent = self._activation_intent(run_id="20261215T130700Z-55555555555555555555555555555555")
                beg = _send_sock(peer_sock, {"action": "ssh_begin", "intent": intent})
                self.assertFalse(beg["ok"])
                self.assertIn("worker", beg["error"].lower())

            # 2. Unrelated UID (9999) is refused even on status
            with mock.patch.object(S, "_read_peercred", return_value=(222, 9999, 9999)):
                st_stranger = _send_sock(peer_sock, {"action": "status"})
                self.assertFalse(st_stranger["ok"])

            # 3. Worker (1002) and App (1001) are both refused on Admin socket
            import socket as _sock
            for bad_uid in (1001, 1002):
                with mock.patch.object(S, "_read_peercred", return_value=(333, bad_uid, bad_uid)):
                    with _sock.socket(_sock.AF_UNIX, _sock.SOCK_STREAM) as cs:
                        cs.settimeout(5)
                        cs.connect(str(peer_admin_sock))
                        try:
                            cs.sendall(b'{"action":"ssh_inspect","request_id":"RASTISI-AAAAAAAAAAAAAAAAAAAAAAAA"}\n')
                        except BrokenPipeError:
                            pass
                        raw_resp = cs.recv(65536)
                    adm_bad = json.loads(raw_resp.decode("utf-8"))
                    self.assertFalse(adm_bad["ok"])
                    self.assertIn("only root", adm_bad["error"].lower())
        finally:
            web_srv.shutdown()
            web_srv.server_close()
            adm_srv.shutdown()
            adm_srv.server_close()

    def test_generated_ssh_request_ids_are_hex_and_never_start_with_hyphen(self):
        """F05 regression: generated SSH request_ids must be 36-char hex (144-bit) matching REQUEST_ID_RE and CLI-safe."""
        import re as _re

        hex36 = _re.compile(r"^[0-9a-f]{36}$")
        seen = set()
        for i in range(25):
            intent = self._activation_intent(run_id=f"20261221T120000Z-{i:032x}")
            begin = _send_sock(self.web_sock, {"action": "ssh_begin", "intent": intent, "actor": "owner"})
            self.assertTrue(begin["ok"], begin)
            req_id = begin["data"]["request_id"]
            self.assertRegex(req_id, S.REQUEST_ID_RE)
            self.assertRegex(req_id, hex36)
            self.assertFalse(req_id.startswith("-"))
            self.assertNotIn(req_id, seen)
            seen.add(req_id)
            cancel = _send_sock(self.web_sock, {"action": "ssh_cancel", "request_id": req_id})
            self.assertTrue(cancel["ok"], cancel)

    def test_cli_standard_argparse_handles_legacy_hyphen_id_with_double_dash_and_preserves_flags(self):
        """F05 deterministic regression: legacy leading-hyphen IDs require POSIX '--', while unknown long options and --help retain standard argparse behavior."""
        self.signer.require_ssh_otp = False
        old_env = dict(os.environ)
        os.environ["RASTISI_OWNER_GRANT_TEST"] = "1"
        os.environ["RASTISI_ALLOW_ROOT_FOR_TESTS"] = "1"
        try:
            # 1. Standard argparse rejects long unknown options (never mistaken for request_id)
            with self.assertRaises(SystemExit) as cm_long_opt:
                CLI.main(["--socket", str(self.admin_sock), "approve", "--this-is-a-long-unknown-option"], out=io.StringIO(), err=io.StringIO())
            self.assertEqual(cm_long_opt.exception.code, 2)

            # 2. Standard argparse shows help when --help is passed even alongside a hyphen-prefixed token
            with self.assertRaises(SystemExit) as cm_help:
                CLI.main(["--socket", str(self.admin_sock), "reject", "-AbCdEfGhIjKlMnOpQrStUvWx", "--help"], out=io.StringIO(), err=io.StringIO())
            self.assertEqual(cm_help.exception.code, 0)

            # 3. Missing request_id still exits with code 2
            with self.assertRaises(SystemExit) as cm_missing:
                CLI.main(["--socket", str(self.admin_sock), "approve"], out=io.StringIO(), err=io.StringIO())
            self.assertEqual(cm_missing.exception.code, 2)

            # 4. Legacy leading-hyphen ID works end-to-end with standard POSIX '--' across approve, issue-code, and reject
            intent_app = self._activation_intent(run_id="20261221T121000Z-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
            beg_app = _send_sock(self.web_sock, {"action": "ssh_begin", "intent": intent_app, "actor": "owner"})
            self.assertTrue(beg_app["ok"], beg_app)
            orig_id = beg_app["data"]["request_id"]
            hyphen_app_id = "-hAbCdEfGhIjKlMnOpQrStUvWx"
            with self.signer.lock:
                entry = self.signer.ssh_pending.pop(orig_id)
                entry["request_id"] = hyphen_app_id
                self.signer.ssh_pending[hyphen_app_id] = entry

            # Without '--', argparse rejects the leading-hyphen token (exact CI #410 behavior)
            with self.assertRaises(SystemExit) as cm_no_sep:
                CLI.main(["--socket", str(self.admin_sock), "approve", "-AbCdEfGhIjKlMnOpQrStUvWx"], inp=io.StringIO("APPROVE\n"), out=io.StringIO(), err=io.StringIO())
            self.assertEqual(cm_no_sep.exception.code, 2)

            # With standard POSIX '--', approve mints a cryptographically valid grant and writes audit
            out = io.StringIO()
            err = io.StringIO()
            rc = CLI.main(
                ["--socket", str(self.admin_sock), "approve", "--", hyphen_app_id],
                inp=io.StringIO("APPROVE\n"),
                out=out,
                err=err,
            )
            self.assertEqual(rc, 0, err.getvalue())
            self.assertIn("APPROVED:", out.getvalue())
            grant_file = self.grants / (intent_app["run_id"] + ".json")
            self.assertTrue(grant_file.is_file())
            self.assertEqual(set(json.loads(grant_file.read_text(encoding="utf-8"))), {"payload", "signature"})
            st_app = _send_sock(self.web_sock, {"action": "ssh_status", "request_id": hyphen_app_id})
            self.assertEqual(st_app["data"]["status"], "approved")

            # issue-code with '--'
            self.signer.require_ssh_otp = True
            intent_otp = self._activation_intent(run_id="20261221T121100Z-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb")
            beg_otp = _send_sock(self.web_sock, {"action": "ssh_begin", "intent": intent_otp, "actor": "owner"})
            orig_otp_id = beg_otp["data"]["request_id"]
            hyphen_otp_id = "-ZyXwVuTsRqPoNmLkJiHgFeDcB"
            with self.signer.lock:
                entry = self.signer.ssh_pending.pop(orig_otp_id)
                entry["request_id"] = hyphen_otp_id
                self.signer.ssh_pending[hyphen_otp_id] = entry

            out_otp = io.StringIO()
            err_otp = io.StringIO()
            rc_otp = CLI.main(
                ["--socket", str(self.admin_sock), "issue-code", "--", hyphen_otp_id],
                inp=io.StringIO("ISSUE CODE\n"),
                out=out_otp,
                err=err_otp,
            )
            self.assertEqual(rc_otp, 0, err_otp.getvalue())
            self.assertIn("ONE-TIME APPROVAL CODE :", out_otp.getvalue())

            # reject with '--reason' and '--'
            intent_rej = self._activation_intent(run_id="20261221T121200Z-cccccccccccccccccccccccccccccccc")
            beg_rej = _send_sock(self.web_sock, {"action": "ssh_begin", "intent": intent_rej, "actor": "owner"})
            orig_rej_id = beg_rej["data"]["request_id"]
            hyphen_rej_id = "-RejId1234567890abcdefghij"
            with self.signer.lock:
                entry = self.signer.ssh_pending.pop(orig_rej_id)
                entry["request_id"] = hyphen_rej_id
                self.signer.ssh_pending[hyphen_rej_id] = entry

            out_rej = io.StringIO()
            err_rej = io.StringIO()
            rc_rej = CLI.main(
                ["--socket", str(self.admin_sock), "reject", "--reason", "owner cancelled", "--", hyphen_rej_id],
                out=out_rej,
                err=err_rej,
            )
            self.assertEqual(rc_rej, 0, err_rej.getvalue())
            self.assertIn("REJECTED:", out_rej.getvalue())
            st_rej = _send_sock(self.web_sock, {"action": "ssh_status", "request_id": hyphen_rej_id})
            self.assertEqual(st_rej["data"]["status"], "rejected")
        finally:
            os.environ.clear()
            os.environ.update(old_env)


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
