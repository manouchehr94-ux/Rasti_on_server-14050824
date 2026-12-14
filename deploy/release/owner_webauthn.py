"""Strict WebAuthn ceremony parsing for the independent RastiSi owner signer.

Only the WebAuthn none attestation format and common ES256, Ed25519 and RS256
credential keys are accepted. This module has no Django dependency and never stores
credentials or issues deployment grants; the signer service owns those responsibilities.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa


class WebAuthnError(ValueError):
    """A WebAuthn ceremony did not satisfy the configured relying-party policy."""


_B64URL_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_MAX_CLIENT_DATA = 16384
_MAX_ATTESTATION = 65536
_MAX_AUTH_DATA = 16384
_FLAG_UP = 0x01
_FLAG_UV = 0x04
_FLAG_AT = 0x40
_FLAG_ED = 0x80


def b64url_encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def b64url_decode(value: str, *, limit: int = _MAX_ATTESTATION) -> bytes:
    if not isinstance(value, str) or not value or len(value) > limit * 2 or not _B64URL_RE.fullmatch(value):
        raise WebAuthnError("invalid base64url field")
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except (ValueError, TypeError):
        raise WebAuthnError("invalid base64url field") from None
    if len(raw) > limit:
        raise WebAuthnError("WebAuthn field exceeds its size limit")
    return raw


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise WebAuthnError("duplicate JSON property")
        result[key] = value
    return result


def _decode_cbor(data: bytes, offset: int = 0, depth: int = 0):
    """Decode the bounded, definite-length CBOR subset used by WebAuthn/COSE."""
    if depth > 16 or offset >= len(data):
        raise WebAuthnError("truncated or excessively nested CBOR")
    first = data[offset]
    offset += 1
    major, additional = first >> 5, first & 31
    if additional < 24:
        size = additional
    elif additional in (24, 25, 26, 27):
        width = {24: 1, 25: 2, 26: 4, 27: 8}[additional]
        if offset + width > len(data):
            raise WebAuthnError("truncated CBOR length")
        size = int.from_bytes(data[offset:offset + width], "big")
        offset += width
    else:
        raise WebAuthnError("indefinite or reserved CBOR encoding is not accepted")

    if major == 0:
        return size, offset
    if major == 1:
        return -1 - size, offset
    if major in (2, 3):
        end = offset + size
        if end > len(data):
            raise WebAuthnError("truncated CBOR string")
        raw = data[offset:end]
        if major == 2:
            return raw, end
        try:
            return raw.decode("utf-8"), end
        except UnicodeDecodeError:
            raise WebAuthnError("invalid CBOR UTF-8") from None
    if major == 4:
        if size > 4096:
            raise WebAuthnError("CBOR array exceeds its size limit")
        values = []
        for _ in range(size):
            value, offset = _decode_cbor(data, offset, depth + 1)
            values.append(value)
        return values, offset
    if major == 5:
        if size > 4096:
            raise WebAuthnError("CBOR map exceeds its size limit")
        values = {}
        for _ in range(size):
            key, offset = _decode_cbor(data, offset, depth + 1)
            value, offset = _decode_cbor(data, offset, depth + 1)
            try:
                if key in values:
                    raise WebAuthnError("duplicate CBOR map key")
                values[key] = value
            except TypeError:
                raise WebAuthnError("CBOR map key is not hashable") from None
        return values, offset
    if major == 6:
        raise WebAuthnError("CBOR tags are not accepted in WebAuthn objects")
    if major == 7:
        if additional == 20:
            return False, offset
        if additional == 21:
            return True, offset
        if additional == 22:
            return None, offset
        raise WebAuthnError("unsupported CBOR simple or floating-point value")
    raise WebAuthnError("unsupported CBOR major type")


def _decode_cbor_document(data: bytes):
    value, offset = _decode_cbor(data, 0)
    if offset != len(data):
        raise WebAuthnError("trailing bytes after CBOR document")
    return value


def _validate_relying_party(origin: str, rp_id: str) -> None:
    if not isinstance(origin, str) or not isinstance(rp_id, str) or not rp_id:
        raise WebAuthnError("WebAuthn origin and RP ID must be configured")
    try:
        parsed = urlsplit(origin)
        _port = parsed.port
    except ValueError:
        raise WebAuthnError("WebAuthn origin is malformed") from None
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise WebAuthnError("WebAuthn origin must be an explicit HTTPS origin")
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise WebAuthnError("WebAuthn origin must not contain a path, query or fragment")
    host = parsed.hostname.rstrip(".").lower()
    rp = rp_id.rstrip(".").lower()
    if host != rp and not host.endswith("." + rp):
        raise WebAuthnError("configured RP ID is not a suffix of the configured origin host")


def _client_data(raw: bytes, *, expected_type: str, challenge: bytes, origin: str) -> dict:
    if not isinstance(raw, bytes) or not raw or len(raw) > _MAX_CLIENT_DATA:
        raise WebAuthnError("clientDataJSON is missing or too large")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise WebAuthnError("clientDataJSON is invalid") from None
    if not isinstance(value, dict):
        raise WebAuthnError("clientDataJSON must be a JSON object")
    if value.get("type") != expected_type:
        raise WebAuthnError("WebAuthn ceremony type does not match")
    supplied = b64url_decode(value.get("challenge", ""), limit=128)
    if supplied != challenge:
        raise WebAuthnError("WebAuthn challenge does not match")
    if value.get("origin") != origin:
        raise WebAuthnError("WebAuthn origin does not match the configured origin")
    if "crossOrigin" in value and value["crossOrigin"] is not False:
        raise WebAuthnError("cross-origin WebAuthn ceremonies are not accepted")
    if "topOrigin" in value and value["topOrigin"] != origin:
        raise WebAuthnError("top-level origin does not match")
    return value


def _authenticator_data(raw: bytes, *, rp_id: str, require_attested: bool = False):
    if not isinstance(raw, bytes) or len(raw) < 37 or len(raw) > _MAX_AUTH_DATA:
        raise WebAuthnError("authenticatorData has an invalid size")
    expected_hash = hashlib.sha256(rp_id.encode("utf-8")).digest()
    if raw[:32] != expected_hash:
        raise WebAuthnError("authenticator RP ID hash does not match")
    flags = raw[32]
    if not flags & _FLAG_UP:
        raise WebAuthnError("authenticator did not confirm user presence")
    if not flags & _FLAG_UV:
        raise WebAuthnError("authenticator did not verify the user")
    if require_attested and not flags & _FLAG_AT:
        raise WebAuthnError("registration has no attested credential data")
    return flags, int.from_bytes(raw[33:37], "big")


def _validate_extensions(auth_data: bytes, offset: int, flags: int) -> None:
    if flags & _FLAG_ED:
        _extensions, end = _decode_cbor(auth_data, offset)
        if end != len(auth_data):
            raise WebAuthnError("trailing bytes after authenticator extensions")
    elif offset != len(auth_data):
        raise WebAuthnError("unexpected trailing authenticator data")


def _cose_public_key(cose: dict):
    if not isinstance(cose, dict):
        raise WebAuthnError("credential public key is not a COSE map")
    kty, alg = cose.get(1), cose.get(3)
    try:
        if kty == 2 and alg == -7 and cose.get(-1) == 1:
            x, y = cose[-2], cose[-3]
            if not isinstance(x, bytes) or not isinstance(y, bytes) or len(x) != 32 or len(y) != 32:
                raise WebAuthnError("invalid ES256 credential coordinates")
            key = ec.EllipticCurvePublicNumbers(
                int.from_bytes(x, "big"), int.from_bytes(y, "big"), ec.SECP256R1()
            ).public_key()
        elif kty == 1 and alg == -8 and cose.get(-1) == 6:
            raw = cose.get(-2)
            if not isinstance(raw, bytes) or len(raw) != 32:
                raise WebAuthnError("invalid Ed25519 credential key")
            key = ed25519.Ed25519PublicKey.from_public_bytes(raw)
        elif kty == 3 and alg == -257:
            modulus, exponent = cose.get(-1), cose.get(-2)
            if not isinstance(modulus, bytes) or not isinstance(exponent, bytes) or not 128 <= len(modulus) <= 1024 or not 1 <= len(exponent) <= 8:
                raise WebAuthnError("invalid RSA credential parameters")
            key = rsa.RSAPublicNumbers(
                int.from_bytes(exponent, "big"), int.from_bytes(modulus, "big")
            ).public_key()
        else:
            raise WebAuthnError("credential key algorithm is not supported")
    except (KeyError, ValueError, TypeError):
        raise WebAuthnError("credential public key is invalid") from None
    return key, alg


def _response_credential_id(response: dict) -> bytes:
    raw_id = response.get("rawId")
    text_id = response.get("id")
    if not raw_id and not text_id:
        raise WebAuthnError("credential ID is missing")
    raw = b64url_decode(raw_id or text_id, limit=1024)
    if raw_id and text_id and b64url_decode(text_id, limit=1024) != raw:
        raise WebAuthnError("credential ID fields do not match")
    return raw


def parse_registration_response(
    response: dict, *, challenge: bytes, origin: str, rp_id: str
) -> dict:
    """Validate a navigator.credentials.create response with attestation='none'."""
    _validate_relying_party(origin, rp_id)
    if not isinstance(response, dict) or response.get("type") != "public-key":
        raise WebAuthnError("registration response is not a public-key credential")
    body = response.get("response")
    if not isinstance(body, dict):
        raise WebAuthnError("registration response body is missing")
    client_raw = b64url_decode(body.get("clientDataJSON", ""), limit=_MAX_CLIENT_DATA)
    _client_data(client_raw, expected_type="webauthn.create", challenge=challenge, origin=origin)
    attestation_raw = b64url_decode(body.get("attestationObject", ""), limit=_MAX_ATTESTATION)
    attestation = _decode_cbor_document(attestation_raw)
    if not isinstance(attestation, dict) or attestation.get("fmt") != "none" or attestation.get("attStmt") != {}:
        raise WebAuthnError("only the WebAuthn none attestation format is accepted")
    auth_data = attestation.get("authData")
    flags, sign_count = _authenticator_data(auth_data, rp_id=rp_id, require_attested=True)
    # authenticatorData: rpIdHash(32), flags(1), counter(4), AAGUID(16),
    # credentialIdLength(2), credentialId, credentialPublicKey(CBOR).
    offset = 37
    if len(auth_data) < offset + 18:
        raise WebAuthnError("attested credential data is truncated")
    offset += 16  # AAGUID
    credential_length = int.from_bytes(auth_data[offset:offset + 2], "big")
    offset += 2
    if not 1 <= credential_length <= 1024 or len(auth_data) < offset + credential_length + 1:
        raise WebAuthnError("credential ID length is invalid")
    credential_id = auth_data[offset:offset + credential_length]
    offset += credential_length
    cose, consumed = _decode_cbor(auth_data, offset)
    _validate_extensions(auth_data, consumed, flags)
    key, algorithm = _cose_public_key(cose)
    public_pem = key.public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("ascii")
    supplied_id = _response_credential_id(response)
    if supplied_id != credential_id:
        raise WebAuthnError("registration credential ID does not match attested data")
    return {
        "credential_id": b64url_encode(credential_id),
        "public_key_pem": public_pem,
        "algorithm": algorithm,
        "sign_count": sign_count,
        "user_present": bool(flags & _FLAG_UP),
        "user_verified": bool(flags & _FLAG_UV),
    }


def verify_assertion_response(
    response: dict,
    credential: dict,
    *,
    challenge: bytes,
    origin: str,
    rp_id: str,
) -> dict:
    """Verify a navigator.credentials.get response against a provisioned credential."""
    _validate_relying_party(origin, rp_id)
    if not isinstance(response, dict) or response.get("type") != "public-key":
        raise WebAuthnError("assertion is not a public-key credential")
    body = response.get("response")
    if not isinstance(body, dict):
        raise WebAuthnError("assertion response body is missing")
    expected_id = credential.get("credential_id", "")
    if not expected_id or _response_credential_id(response) != b64url_decode(expected_id, limit=1024):
        raise WebAuthnError("assertion credential ID is not enrolled")
    client_raw = b64url_decode(body.get("clientDataJSON", ""), limit=_MAX_CLIENT_DATA)
    _client_data(client_raw, expected_type="webauthn.get", challenge=challenge, origin=origin)
    auth_raw = b64url_decode(body.get("authenticatorData", ""), limit=_MAX_AUTH_DATA)
    flags, new_count = _authenticator_data(auth_raw, rp_id=rp_id)
    _validate_extensions(auth_raw, 37, flags)
    old_count = credential.get("sign_count", 0)
    if type(old_count) is not int or old_count < 0:
        raise WebAuthnError("stored authenticator counter is invalid")
    if old_count > 0 and new_count <= old_count:
        raise WebAuthnError("authenticator counter did not increase")
    signature = b64url_decode(body.get("signature", ""), limit=4096)
    signed = auth_raw + hashlib.sha256(client_raw).digest()
    try:
        key = serialization.load_pem_public_key(credential["public_key_pem"].encode("ascii"))
        algorithm = credential.get("algorithm")
        if algorithm == -7 and isinstance(key, ec.EllipticCurvePublicKey):
            key.verify(signature, signed, ec.ECDSA(hashes.SHA256()))
        elif algorithm == -8 and isinstance(key, ed25519.Ed25519PublicKey):
            key.verify(signature, signed)
        elif algorithm == -257 and isinstance(key, rsa.RSAPublicKey):
            key.verify(signature, signed, padding.PKCS1v15(), hashes.SHA256())
        else:
            raise WebAuthnError("stored credential key and algorithm do not match")
    except WebAuthnError:
        raise
    except Exception:
        raise WebAuthnError("authenticator signature is invalid") from None
    return {
        "credential_id": expected_id,
        "sign_count": new_count,
        "user_present": True,
        "user_verified": True,
    }
