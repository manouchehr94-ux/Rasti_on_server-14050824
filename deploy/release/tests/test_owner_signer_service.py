"""Integration tests for the isolated WebAuthn owner grant signer."""
import base64
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import owner_signer_service as S  # noqa: E402
import owner_webauthn as W  # noqa: E402


ORIGIN = "https://platformadmins.rastisi.ir"
RP_ID = "rastisi.ir"


def cbor(value):
    def head(major, number):
        if number < 24:
            return bytes([(major << 5) | number])
        if number < 256:
            return bytes([(major << 5) | 24, number])
        if number < 65536:
            return bytes([(major << 5) | 25]) + number.to_bytes(2, "big")
        return bytes([(major << 5) | 26]) + number.to_bytes(4, "big")

    if isinstance(value, int):
        return head(0, value) if value >= 0 else head(1, -1 - value)
    if isinstance(value, bytes):
        return head(2, len(value)) + value
    if isinstance(value, str):
        raw = value.encode()
        return head(3, len(raw)) + raw
    if isinstance(value, dict):
        return head(5, len(value)) + b"".join(cbor(k) + cbor(v) for k, v in value.items())
    raise TypeError(type(value))


def client_data(kind, challenge):
    return json.dumps(
        {"type": kind, "challenge": W.b64url_encode(challenge), "origin": ORIGIN},
        separators=(",", ":"),
    ).encode()


class OwnerSignerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.state = root / "state"
        self.state.mkdir(mode=0o700)
        self.grants = root / "owner-grants"
        self.grants.mkdir(mode=0o700)
        self.key = self.state / "grant-signing-key"
        subprocess.run(
            ["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(self.key)],
            check=True, capture_output=True,
        )
        self.allowed = root / "allowed_signers"
        self.allowed.write_text("rastisi-owner " + self.key.with_suffix(".pub").read_text())
        self.machine_id = root / "machine-id"
        self.machine_id.write_text("1234567890abcdef1234567890abcdef")
        self.private = ec.generate_private_key(ec.SECP256R1())
        self.credential_id = b"owner-webauthn-credential-001"
        self.signer = S.OwnerSigner(
            state_dir=self.state,
            grant_dir=self.grants,
            signing_key=self.key,
            allowed_signers=self.allowed,
            machine_id_file=self.machine_id,
            origin=ORIGIN,
            rp_id=RP_ID,
            test_mode=True,
        )
        self.enrollment_code = self.signer.create_enrollment_code()
        registration = self.registration_response()
        begin = self.signer.enroll_begin(self.enrollment_code)
        registration["response"]["clientDataJSON"] = W.b64url_encode(
            client_data("webauthn.create", W.b64url_decode(begin["challenge"]))
        )
        self.signer.enroll_complete(begin["challenge_id"], registration)

    def registration_response(self):
        public = self.private.public_key().public_numbers()
        cose = {
            1: 2, 3: -7, -1: 1,
            -2: public.x.to_bytes(32, "big"),
            -3: public.y.to_bytes(32, "big"),
        }
        auth = (
            hashlib.sha256(RP_ID.encode()).digest()
            + b"\x45"
            + (0).to_bytes(4, "big")
            + (b"\x00" * 16)
            + len(self.credential_id).to_bytes(2, "big")
            + self.credential_id
            + cbor(cose)
        )
        attestation = cbor({"fmt": "none", "attStmt": {}, "authData": auth})
        return {
            "id": W.b64url_encode(self.credential_id),
            "rawId": W.b64url_encode(self.credential_id),
            "type": "public-key",
            "response": {
                "clientDataJSON": W.b64url_encode(client_data("webauthn.create", b"placeholder")),
                "attestationObject": W.b64url_encode(attestation),
            },
        }

    def assertion(self, challenge, *, valid=True, sign_count=1):
        auth = hashlib.sha256(RP_ID.encode()).digest() + b"\x05" + sign_count.to_bytes(4, "big")
        client = client_data("webauthn.get", challenge)
        signed = auth + hashlib.sha256(client).digest()
        signature = self.private.sign(signed, ec.ECDSA(hashes.SHA256()))
        if not valid:
            signature = signature[:-1] + bytes([signature[-1] ^ 1])
        return {
            "id": W.b64url_encode(self.credential_id),
            "rawId": W.b64url_encode(self.credential_id),
            "type": "public-key",
            "response": {
                "clientDataJSON": W.b64url_encode(client),
                "authenticatorData": W.b64url_encode(auth),
                "signature": W.b64url_encode(signature),
                "userHandle": None,
            },
        }

    def intent(self, *, operation="activate", run_id=None):
        return {
            "operation": operation,
            "run_id": run_id or "19700101T000000Z-" + os.urandom(16).hex(),
            "release_id": "20261212T000000Z-abcdef123456",
            "source_sha": "a" * 40,
            "target_sha": "b" * 40,
            "artifact_sha256": "c" * 64 if operation == "activate" else "",
            "ci_run_id": "48961135683" if operation == "activate" else "",
            "migration_level": "ADDITIVE" if operation == "activate" else "",
            "backup_set_id": "backup-set-20261212" if operation == "activate" else "",
            "manifest_sha256": "d" * 64 if operation == "activate" else "",
            "evidence_sha256": "e" * 64 if operation == "activate" else "",
        }

    def test_owner_enrollment_is_single_use_and_stores_only_public_credential(self):
        data = json.loads((self.state / "credentials.json").read_text())
        self.assertEqual(len(data["credentials"]), 1)
        self.assertNotIn("private_key", data["credentials"][0])
        self.assertTrue(self.signer.status()["ready"])
        with self.assertRaises(S.SignerRefused):
            self.signer.enroll_begin(self.enrollment_code)

    def test_webauthn_confirmation_issues_exact_ssh_signed_single_use_grant(self):
        intent = self.intent()
        begin = self.signer.begin(intent)
        challenge = W.b64url_decode(begin["challenge"])
        result = self.signer.complete(begin["challenge_id"], self.assertion(challenge))
        self.assertTrue(result["authorized"])
        self.assertEqual(result["run_id"], intent["run_id"])
        path = self.grants / (intent["run_id"] + ".json")
        self.assertTrue(path.is_file())
        envelope = json.loads(path.read_text())
        payload = base64.b64decode(envelope["payload"], validate=True)
        grant = json.loads(payload)
        self.assertEqual(grant["repository"], S.REPOSITORY)
        self.assertEqual(grant["host_id"], "1234567890abcdef1234567890abcdef")
        self.assertEqual(grant["target_sha"], intent["target_sha"])
        signature = self.state / "verify.sig"
        signature.write_text(envelope["signature"])
        verified = subprocess.run(
            [
                "/usr/bin/ssh-keygen", "-Y", "verify", "-f", str(self.allowed),
                "-I", S.PRINCIPAL, "-n", S.NAMESPACE, "-s", str(signature),
            ],
            input=payload, capture_output=True, timeout=15,
        )
        self.assertEqual(verified.returncode, 0, verified.stderr.decode("utf-8", "replace"))
        with self.assertRaises(S.SignerRefused):
            self.signer.complete(begin["challenge_id"], self.assertion(challenge))

    def test_invalid_assertion_never_creates_a_grant(self):
        intent = self.intent()
        begin = self.signer.begin(intent)
        challenge = W.b64url_decode(begin["challenge"])
        with self.assertRaises(W.WebAuthnError):
            self.signer.complete(begin["challenge_id"], self.assertion(challenge, valid=False))
        self.assertFalse((self.grants / (intent["run_id"] + ".json")).exists())

    def test_existing_grant_is_never_overwritten(self):
        intent = self.intent()
        begin = self.signer.begin(intent)
        challenge = W.b64url_decode(begin["challenge"])
        self.signer.complete(begin["challenge_id"], self.assertion(challenge))
        path = self.grants / (intent["run_id"] + ".json")
        original = path.read_bytes()
        another = self.signer.begin(intent)
        with self.assertRaises(S.SignerRefused):
            self.signer.complete(another["challenge_id"], self.assertion(W.b64url_decode(another["challenge"]), sign_count=2))
        self.assertEqual(path.read_bytes(), original)

    def test_bad_intent_types_and_activation_evidence_are_refused(self):
        intent = self.intent()
        intent["run_id"] = 12345
        with self.assertRaises(S.SignerRefused):
            self.signer.begin(intent)
        intent = self.intent()
        intent["manifest_sha256"] = ""
        with self.assertRaises(S.SignerRefused):
            self.signer.begin(intent)

    def test_rollback_intent_uses_same_authenticator_and_blank_activation_fields(self):
        intent = self.intent(operation="rollback")
        begin = self.signer.begin(intent)
        challenge = W.b64url_decode(begin["challenge"])
        result = self.signer.complete(begin["challenge_id"], self.assertion(challenge))
        self.assertEqual(result["operation"], "rollback")
        envelope = json.loads((self.grants / (intent["run_id"] + ".json")).read_text())
        grant = json.loads(base64.b64decode(envelope["payload"]))
        self.assertEqual(grant["ci_run_id"], "")
        self.assertEqual(grant["backup_set_id"], "")


    def test_unix_socket_protocol_and_gate_verify_and_consume_mismatch_matrix(self):
        import socket as sockmod
        import threading
        from unittest import mock
        import owner_authorization as OA
        import rastisi_common as C
        import rastisi_release as ST

        # Prepare real Config + State + staged releases + Package B evidence for OA.verify_and_consume
        sandbox_root = Path(self.tmp.name) / "gate_sandbox"
        sandbox_root.mkdir(mode=0o700)
        base_dir = sandbox_root / "app"
        releases_dir = base_dir / "releases"
        state_dir = base_dir / "state"
        bk_dir = base_dir / "backup_state"
        cur_rel_id = "20261211T080000Z-111111111111"
        tgt_rel_id = "20261212T080000Z-222222222222"
        (releases_dir / cur_rel_id).mkdir(parents=True)
        (releases_dir / tgt_rel_id).mkdir(parents=True)
        state_dir.mkdir(parents=True)
        bk_dir.mkdir(parents=True)
        (base_dir / "current").symlink_to(releases_dir / cur_rel_id)

        intent = self.intent()
        intent["run_id"] = "20261212T081000Z-aabbccdd"
        intent["release_id"] = tgt_rel_id
        (releases_dir / cur_rel_id / "release.json").write_text(json.dumps({
            "release_id": cur_rel_id, "sha": intent["source_sha"], "artifact_sha256": "1" * 64,
        }), encoding="utf-8")
        (releases_dir / tgt_rel_id / "release.json").write_text(json.dumps({
            "release_id": tgt_rel_id, "sha": intent["target_sha"],
            "artifact_sha256": intent["artifact_sha256"],
            "migration_report": {"level": intent["migration_level"]},
        }), encoding="utf-8")
        (state_dir / "active.json").write_text(json.dumps({
            "current": cur_rel_id, "sha": intent["source_sha"],
        }), encoding="utf-8")

        # Point test signer's allowed_signers and grants into sandbox_root as expected by OA.paths_for
        test_allowed = sandbox_root / "owner-allowed-signers"
        test_allowed.write_bytes(self.allowed.read_bytes())
        test_allowed.chmod(0o644)
        test_grants = sandbox_root / "owner-grants"
        test_grants.mkdir(mode=0o750)
        self.signer.allowed_signers = test_allowed
        self.signer.grant_dir = test_grants

        sock_path = Path(self.tmp.name) / "control.sock"
        server = S._UnixServer(str(sock_path), self.signer)
        t = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        t.start()
        try:
            def rpc(req):
                with sockmod.socket(sockmod.AF_UNIX, sockmod.SOCK_STREAM) as s:
                    s.settimeout(5.0)
                    s.connect(str(sock_path))
                    s.sendall((json.dumps(req) + "\n").encode("utf-8"))
                    data = b""
                    while not data.endswith(b"\n"):
                        chunk = s.recv(4096)
                        if not chunk:
                            break
                        data += chunk
                    return json.loads(data.decode("utf-8"))

            st_resp = rpc({"action": "status"})
            self.assertTrue(st_resp["ok"])
            self.assertTrue(st_resp["data"]["ready"])

            ab = rpc({"action": "begin", "intent": intent})
            self.assertTrue(ab["ok"], ab)
            assertion = self.assertion(W.b64url_decode(ab["data"]["challenge"]), sign_count=1)
            ac = rpc({"action": "complete", "challenge_id": ab["data"]["challenge_id"], "assertion": assertion})
            self.assertTrue(ac["ok"], ac)
            self.assertEqual(ac["data"]["run_id"], intent["run_id"])

            cfg_file = sandbox_root / "deploy.conf"
            cfg_file.write_text(
                "[rastisi]\n"
                f"base_dir = {base_dir}\n"
                "app_user = rastisi\n"
                "service = rastisi\n"
                f"env_file = {sandbox_root / 'app.env'}\n"
                "port = 8000\n"
                "backup_mode = restic\n"
                f"backup_record = {bk_dir / 'last_backup.json'}\n",
                encoding="utf-8",
            )
            cfg = C.Config(str(cfg_file))
            st = ST.State(cfg)
            binding = {
                "backup_set_id": intent["backup_set_id"],
                "manifest_sha256": intent["manifest_sha256"],
                "evidence_sha256": intent["evidence_sha256"],
            }
            env_patch = {"RASTISI_OWNER_GRANT_TEST": "1", "RASTISI_ALLOW_ROOT_FOR_TESTS": "1"}
            with mock.patch.dict(os.environ, env_patch, clear=False), \
                 mock.patch.object(OA, "host_id", return_value="1234567890abcdef1234567890abcdef"), \
                 mock.patch.object(OA.backup_evidence, "verify_release_evidence", return_value=(True, "ok", binding)):
                # Mismatch matrix: every mutated field must fail closed without consuming the grant
                for kw in (
                    dict(run_id="20261212T010101Z-00000000", operation="activate", release_id=tgt_rel_id,
                         source_sha=intent["source_sha"], target_sha=intent["target_sha"], ci_run_id=intent["ci_run_id"], allow_migrations=True),
                    dict(run_id=intent["run_id"], operation="rollback", release_id=tgt_rel_id),
                    dict(run_id=intent["run_id"], operation="activate", release_id="20261212T000000Z-ffffffffffff",
                         source_sha=intent["source_sha"], target_sha=intent["target_sha"], ci_run_id=intent["ci_run_id"], allow_migrations=True),
                    dict(run_id=intent["run_id"], operation="activate", release_id=tgt_rel_id,
                         source_sha="f" * 40, target_sha=intent["target_sha"], ci_run_id=intent["ci_run_id"], allow_migrations=True),
                    dict(run_id=intent["run_id"], operation="activate", release_id=tgt_rel_id,
                         source_sha=intent["source_sha"], target_sha="e" * 40, ci_run_id=intent["ci_run_id"], allow_migrations=True),
                    dict(run_id=intent["run_id"], operation="activate", release_id=tgt_rel_id,
                         source_sha=intent["source_sha"], target_sha=intent["target_sha"], ci_run_id="999999", allow_migrations=True),
                    dict(run_id=intent["run_id"], operation="activate", release_id=tgt_rel_id,
                         source_sha=intent["source_sha"], target_sha=intent["target_sha"], ci_run_id=intent["ci_run_id"], allow_migrations=False),
                ):
                    with self.assertRaises(OA.GrantRefused, msg=f"Mutation {kw} must fail closed"):
                        OA.verify_and_consume(cfg, st, **kw)

                # Mismatched backup evidence must fail closed
                bad_binding = dict(binding, evidence_sha256="f" * 64)
                with mock.patch.object(OA.backup_evidence, "verify_release_evidence", return_value=(True, "ok", bad_binding)):
                    with self.assertRaises(OA.GrantRefused):
                        OA.verify_and_consume(
                            cfg, st, intent["run_id"], "activate", tgt_rel_id,
                            source_sha=intent["source_sha"], target_sha=intent["target_sha"],
                            ci_run_id=intent["ci_run_id"], allow_migrations=True,
                        )

                # Exact match verifies and consumes the single-use grant
                verified = OA.verify_and_consume(
                    cfg, st, intent["run_id"], "activate", tgt_rel_id,
                    source_sha=intent["source_sha"], target_sha=intent["target_sha"],
                    ci_run_id=intent["ci_run_id"], allow_migrations=True,
                )
                self.assertEqual(verified["run_id"], intent["run_id"])

                # Replay of the consumed grant is refused
                with self.assertRaises(OA.GrantRefused):
                    OA.verify_and_consume(
                        cfg, st, intent["run_id"], "activate", tgt_rel_id,
                        source_sha=intent["source_sha"], target_sha=intent["target_sha"],
                        ci_run_id=intent["ci_run_id"], allow_migrations=True,
                    )
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
