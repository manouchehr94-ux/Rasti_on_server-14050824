"""Regression tests for the standalone WebAuthn verifier."""
import hashlib
import json
import sys
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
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
        if number < 2 ** 32:
            return bytes([(major << 5) | 26]) + number.to_bytes(4, "big")
        return bytes([(major << 5) | 27]) + number.to_bytes(8, "big")

    if isinstance(value, bool):
        return b"\xf5" if value else b"\xf4"
    if value is None:
        return b"\xf6"
    if isinstance(value, int):
        return head(0, value) if value >= 0 else head(1, -1 - value)
    if isinstance(value, bytes):
        return head(2, len(value)) + value
    if isinstance(value, str):
        raw = value.encode("utf-8")
        return head(3, len(raw)) + raw
    if isinstance(value, list):
        return head(4, len(value)) + b"".join(cbor(item) for item in value)
    if isinstance(value, dict):
        return head(5, len(value)) + b"".join(cbor(k) + cbor(v) for k, v in value.items())
    raise TypeError(type(value))


def client_data(kind, challenge, origin=ORIGIN):
    return json.dumps(
        {"type": kind, "challenge": W.b64url_encode(challenge), "origin": origin},
        separators=(",", ":"),
    ).encode("utf-8")


class WebAuthnVerifierTests(unittest.TestCase):
    def setUp(self):
        self.private = ec.generate_private_key(ec.SECP256R1())
        self.credential_id = b"credential-id-012345"
        self.challenge = b"challenge-bytes-for-test-32!!"

    def credential_record(self, sign_count=0):
        public = self.private.public_key()
        numbers = public.public_numbers()
        cose = {
            1: 2,       # kty EC2
            3: -7,      # alg ES256
            -1: 1,      # crv P-256
            -2: numbers.x.to_bytes(32, "big"),
            -3: numbers.y.to_bytes(32, "big"),
        }
        pem = public.public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        ).decode("ascii")
        return {
            "credential_id": W.b64url_encode(self.credential_id),
            "public_key_pem": pem,
            "algorithm": -7,
            "sign_count": sign_count,
        }, cose

    def registration_response(self, *, fmt="none", origin=ORIGIN, flags=0x45):
        _credential, cose = self.credential_record()
        auth = (
            hashlib.sha256(RP_ID.encode()).digest()
            + bytes([flags])
            + (0).to_bytes(4, "big")
            + (b"\x00" * 16)
            + len(self.credential_id).to_bytes(2, "big")
            + self.credential_id
            + cbor(cose)
        )
        attestation = cbor({"fmt": fmt, "attStmt": {}, "authData": auth})
        return {
            "id": W.b64url_encode(self.credential_id),
            "rawId": W.b64url_encode(self.credential_id),
            "type": "public-key",
            "response": {
                "clientDataJSON": W.b64url_encode(client_data("webauthn.create", self.challenge, origin)),
                "attestationObject": W.b64url_encode(attestation),
            },
        }

    def assertion_response(self, *, sign_count=1, origin=ORIGIN, flags=0x05, signature_valid=True):
        auth = hashlib.sha256(RP_ID.encode()).digest() + bytes([flags]) + sign_count.to_bytes(4, "big")
        client = client_data("webauthn.get", self.challenge, origin)
        signed = auth + hashlib.sha256(client).digest()
        signature = self.private.sign(signed, ec.ECDSA(hashes.SHA256()))
        if not signature_valid:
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

    def test_registration_extracts_only_supported_none_attestation_key(self):
        result = W.parse_registration_response(
            self.registration_response(),
            challenge=self.challenge,
            origin=ORIGIN,
            rp_id=RP_ID,
        )
        self.assertEqual(result["credential_id"], W.b64url_encode(self.credential_id))
        self.assertEqual(result["algorithm"], -7)
        self.assertTrue(result["user_verified"])

    def test_registration_rejects_non_none_attestation_and_missing_user_verification(self):
        with self.assertRaises(W.WebAuthnError):
            W.parse_registration_response(
                self.registration_response(fmt="packed"),
                challenge=self.challenge,
                origin=ORIGIN,
                rp_id=RP_ID,
            )
        with self.assertRaises(W.WebAuthnError):
            W.parse_registration_response(
                self.registration_response(flags=0x41),
                challenge=self.challenge,
                origin=ORIGIN,
                rp_id=RP_ID,
            )

    def test_registration_rejects_wrong_challenge_origin_and_credential_id(self):
        response = self.registration_response()
        response["id"] = W.b64url_encode(b"other-credential-id")
        with self.assertRaises(W.WebAuthnError):
            W.parse_registration_response(response, challenge=self.challenge, origin=ORIGIN, rp_id=RP_ID)
        with self.assertRaises(W.WebAuthnError):
            W.parse_registration_response(self.registration_response(), challenge=b"wrong", origin=ORIGIN, rp_id=RP_ID)
        with self.assertRaises(W.WebAuthnError):
            W.parse_registration_response(self.registration_response(origin="https://evil.example"), challenge=self.challenge, origin=ORIGIN, rp_id=RP_ID)

    def test_valid_assertion_verifies_and_returns_new_counter(self):
        credential, _cose = self.credential_record(sign_count=3)
        result = W.verify_assertion_response(
            self.assertion_response(sign_count=4),
            credential,
            challenge=self.challenge,
            origin=ORIGIN,
            rp_id=RP_ID,
        )
        self.assertEqual(result["sign_count"], 4)
        self.assertTrue(result["user_verified"])

    def test_assertion_rejects_invalid_signature_wrong_origin_wrong_credential_and_counter_replay(self):
        credential, _cose = self.credential_record(sign_count=3)
        cases = (
            (self.assertion_response(signature_valid=False), credential, self.challenge, ORIGIN, RP_ID),
            (self.assertion_response(origin="https://evil.example"), credential, self.challenge, ORIGIN, RP_ID),
            (self.assertion_response(), {**credential, "credential_id": W.b64url_encode(b"other")}, self.challenge, ORIGIN, RP_ID),
            (self.assertion_response(sign_count=3), credential, self.challenge, ORIGIN, RP_ID),
            (self.assertion_response(), credential, b"wrong", ORIGIN, RP_ID),
        )
        for response, record, challenge, origin, rp_id in cases:
            with self.subTest(challenge=challenge, origin=origin, rp_id=rp_id):
                with self.assertRaises(W.WebAuthnError):
                    W.verify_assertion_response(
                        response, record, challenge=challenge, origin=origin, rp_id=rp_id
                    )

    def test_assertion_requires_user_verification_and_correct_rp_id_hash(self):
        credential, _cose = self.credential_record()
        with self.assertRaises(W.WebAuthnError):
            W.verify_assertion_response(
                self.assertion_response(flags=0x01),
                credential,
                challenge=self.challenge,
                origin=ORIGIN,
                rp_id=RP_ID,
            )
        with self.assertRaises(W.WebAuthnError):
            W.verify_assertion_response(
                self.assertion_response(),
                credential,
                challenge=self.challenge,
                origin=ORIGIN,
                rp_id="wrong.example",
            )

    def test_duplicate_client_data_properties_are_rejected(self):
        credential, _cose = self.credential_record()
        raw = json.dumps({
            "type": "webauthn.get",
            "challenge": W.b64url_encode(self.challenge),
            "origin": ORIGIN,
        }).replace('"type": "webauthn.get"', '"type": "webauthn.get", "type": "webauthn.create"').encode()
        response = self.assertion_response()
        response["response"]["clientDataJSON"] = W.b64url_encode(raw)
        with self.assertRaises(W.WebAuthnError):
            W.verify_assertion_response(
                response, credential, challenge=self.challenge, origin=ORIGIN, rp_id=RP_ID
            )

    def test_http_and_unrelated_rp_origins_are_rejected(self):
        with self.assertRaises(W.WebAuthnError):
            W.parse_registration_response(
                self.registration_response(), challenge=self.challenge,
                origin="http://platformadmins.rastisi.ir", rp_id=RP_ID
            )
        with self.assertRaises(W.WebAuthnError):
            W.parse_registration_response(
                self.registration_response(), challenge=self.challenge,
                origin=ORIGIN, rp_id="evil.example"
            )


    def test_malformed_cbor_and_unsupported_algorithm_are_rejected(self):
        with self.assertRaises(W.WebAuthnError):
            W._decode_cbor_document(b"\xff")
        with self.assertRaises(W.WebAuthnError):
            W._decode_cbor_document(b"\x01\x02")
        with self.assertRaises(W.WebAuthnError):
            W._cose_public_key({1: 2, 3: -35, -1: 2, -2: b"\x00" * 48, -3: b"\x00" * 48})

    def test_ed25519_and_rs256_registration_and_assertion_succeed(self):
        from cryptography.hazmat.primitives.asymmetric import ed25519, rsa

        # Ed25519 (-8)
        ed_priv = ed25519.Ed25519PrivateKey.generate()
        ed_raw = ed_priv.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        ed_cose = {1: 1, 3: -8, -1: 6, -2: ed_raw}
        ed_cred_id = b"ed25519-owner-key"
        ed_auth = hashlib.sha256(RP_ID.encode("utf-8")).digest() + bytes([0x45]) + (0).to_bytes(4, "big") + (b"\x00" * 16) + len(ed_cred_id).to_bytes(2, "big") + ed_cred_id + cbor(ed_cose)
        ed_chal = W.b64url_encode(b"ed25519-challenge-bytes-1234")
        ed_client = json.dumps({"type": "webauthn.create", "challenge": ed_chal, "origin": ORIGIN}).encode("utf-8")
        ed_att = cbor({"fmt": "none", "attStmt": {}, "authData": ed_auth})
        ed_rec = W.parse_registration_response(
            {"id": W.b64url_encode(ed_cred_id), "rawId": W.b64url_encode(ed_cred_id), "type": "public-key",
             "response": {"clientDataJSON": W.b64url_encode(ed_client), "attestationObject": W.b64url_encode(ed_att)}},
            challenge=W.b64url_decode(ed_chal), origin=ORIGIN, rp_id=RP_ID,
        )
        self.assertEqual(ed_rec["algorithm"], -8)

        ed_get_chal = W.b64url_encode(b"ed25519-assert-challenge-5678")
        ed_get_client = json.dumps({"type": "webauthn.get", "challenge": ed_get_chal, "origin": ORIGIN}).encode("utf-8")
        ed_get_auth = hashlib.sha256(RP_ID.encode("utf-8")).digest() + bytes([0x05]) + (1).to_bytes(4, "big")
        ed_sig = ed_priv.sign(ed_get_auth + hashlib.sha256(ed_get_client).digest())
        cnt = W.verify_assertion_response(
            {"id": W.b64url_encode(ed_cred_id), "rawId": W.b64url_encode(ed_cred_id), "type": "public-key",
             "response": {"clientDataJSON": W.b64url_encode(ed_get_client), "authenticatorData": W.b64url_encode(ed_get_auth), "signature": W.b64url_encode(ed_sig)}},
            challenge=W.b64url_decode(ed_get_chal), origin=ORIGIN, rp_id=RP_ID, credential=ed_rec,
        )
        self.assertEqual(cnt["sign_count"], 1)

        # RS256 (-257)
        rsa_priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        rsa_nums = rsa_priv.public_key().public_numbers()
        n_bytes = rsa_nums.n.to_bytes((rsa_nums.n.bit_length() + 7) // 8, "big")
        e_bytes = rsa_nums.e.to_bytes((rsa_nums.e.bit_length() + 7) // 8, "big")
        rsa_cose = {1: 3, 3: -257, -1: n_bytes, -2: e_bytes}
        rsa_cred_id = b"rs256-owner-key"
        rsa_auth = hashlib.sha256(RP_ID.encode("utf-8")).digest() + bytes([0x45]) + (0).to_bytes(4, "big") + (b"\x00" * 16) + len(rsa_cred_id).to_bytes(2, "big") + rsa_cred_id + cbor(rsa_cose)
        rsa_chal = W.b64url_encode(b"rs256-challenge-bytes-12345")
        rsa_client = json.dumps({"type": "webauthn.create", "challenge": rsa_chal, "origin": ORIGIN}).encode("utf-8")
        rsa_att = cbor({"fmt": "none", "attStmt": {}, "authData": rsa_auth})
        rsa_rec = W.parse_registration_response(
            {"id": W.b64url_encode(rsa_cred_id), "rawId": W.b64url_encode(rsa_cred_id), "type": "public-key",
             "response": {"clientDataJSON": W.b64url_encode(rsa_client), "attestationObject": W.b64url_encode(rsa_att)}},
            challenge=W.b64url_decode(rsa_chal), origin=ORIGIN, rp_id=RP_ID,
        )
        self.assertEqual(rsa_rec["algorithm"], -257)

        rsa_get_chal = W.b64url_encode(b"rs256-assert-challenge-56789")
        rsa_get_client = json.dumps({"type": "webauthn.get", "challenge": rsa_get_chal, "origin": ORIGIN}).encode("utf-8")
        rsa_get_auth = hashlib.sha256(RP_ID.encode("utf-8")).digest() + bytes([0x05]) + (2).to_bytes(4, "big")
        from cryptography.hazmat.primitives.asymmetric import padding as asym_padding
        rsa_sig = rsa_priv.sign(rsa_get_auth + hashlib.sha256(rsa_get_client).digest(), asym_padding.PKCS1v15(), hashes.SHA256())
        cnt2 = W.verify_assertion_response(
            {"id": W.b64url_encode(rsa_cred_id), "rawId": W.b64url_encode(rsa_cred_id), "type": "public-key",
             "response": {"clientDataJSON": W.b64url_encode(rsa_get_client), "authenticatorData": W.b64url_encode(rsa_get_auth), "signature": W.b64url_encode(rsa_sig)}},
            challenge=W.b64url_decode(rsa_get_chal), origin=ORIGIN, rp_id=RP_ID, credential=rsa_rec,
        )
        self.assertEqual(cnt2["sign_count"], 2)

if __name__ == "__main__":
    unittest.main(verbosity=2)
