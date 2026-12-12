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


if __name__ == "__main__":
    unittest.main(verbosity=2)
