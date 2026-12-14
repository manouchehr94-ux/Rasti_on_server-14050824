#!/usr/bin/env python3
"""Independent WebAuthn-gated issuer for single-use RastiSi deployment grants.

The Django web process can relay challenges/assertions over a permission-restricted
Unix socket. This service owns the SSH grant-signing key and credential store. It is
not the deployment gate: the gate independently verifies and consumes every grant.
"""
from __future__ import annotations

import argparse
import base64
import grp
import hashlib
import json
import os
import pwd
import re
import secrets
import shutil
import socket
import socketserver
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import owner_webauthn as W


REPOSITORY = "manouchehr94-ux/Rasti_on_server-14050824"
PRINCIPAL = "rastisi-owner"
NAMESPACE = "rastisi-ops-release"
SCHEMA = 1
MAX_GRANT_AGE = 900
CHALLENGE_TTL = 300
MAX_PENDING = 128
MAX_REQUEST_BYTES = 131072
RUN_ID_RE = re.compile(r"^\d{8}T\d{6}Z-(?:[0-9a-f]{8}|[0-9a-f]{32})$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
RELEASE_ID_RE = re.compile(r"^(?:\d{8}T\d{6}Z-[0-9a-f]{12}|legacy-[0-9a-f]{12})$")
INTENT_KEYS = frozenset({
    "operation", "run_id", "release_id", "source_sha", "target_sha",
    "artifact_sha256", "ci_run_id", "migration_level", "backup_set_id",
    "manifest_sha256", "evidence_sha256",
})
GRANT_KEYS = frozenset({
    "schema", "repository", "host_id", "operation", "run_id", "release_id",
    "source_sha", "target_sha", "artifact_sha256", "ci_run_id", "migration_level",
    "backup_set_id", "manifest_sha256", "evidence_sha256", "issued_at", "expires_at",
})


class SignerRefused(ValueError):
    """The owner signer refused an unsafe, stale or invalid request."""


def _unique_json(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise SignerRefused("duplicate JSON key")
        result[key] = value
    return result


def _canonical_json(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def _atomic_json(path: Path, value: dict, *, mode: int, uid: int | None = None, gid: int | None = None):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix="." + path.name + "-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            if uid is not None or gid is not None:
                os.fchown(fh.fileno(), -1 if uid is None else uid, -1 if gid is None else gid)
            os.fchmod(fh.fileno(), mode)
            fh.write(_canonical_json(value) + b"\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
        dfd = os.open(str(path.parent), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _read_json_regular(path: Path, *, max_bytes: int = 131072) -> dict:
    fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as fh:
        info = os.fstat(fh.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise SignerRefused("signer state must be a regular file")
        raw = fh.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise SignerRefused("signer state file exceeds its size limit")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_json)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise SignerRefused("signer state file is invalid") from None
    if not isinstance(value, dict):
        raise SignerRefused("signer state must be a JSON object")
    return value


def _host_id(path: Path) -> str:
    try:
        value = path.read_text(encoding="ascii").strip()
    except OSError:
        raise SignerRefused("machine identity is unavailable") from None
    if not re.fullmatch(r"[0-9a-f]{32}", value) or value == "0" * 32:
        raise SignerRefused("machine identity is invalid")
    return value


def _safe_owner_file(path: Path, *, uid: int, mode: int) -> None:
    if path.is_symlink() or not path.is_file():
        raise SignerRefused("signer file is missing, not regular, or a symlink")
    info = path.stat()
    if info.st_uid != uid or stat.S_IMODE(info.st_mode) != mode:
        raise SignerRefused("signer file ownership or permissions are unsafe")


class OwnerSigner:
    def __init__(
        self,
        *,
        state_dir: Path,
        grant_dir: Path,
        signing_key: Path,
        allowed_signers: Path,
        machine_id_file: Path,
        origin: str,
        rp_id: str,
        repository: str = REPOSITORY,
        test_mode: bool = False,
        app_uid: int | None = None,
        deploy_gid: int | None = None,
    ):
        self.state_dir = Path(state_dir)
        self.grant_dir = Path(grant_dir)
        self.signing_key = Path(signing_key)
        self.allowed_signers = Path(allowed_signers)
        self.machine_id_file = Path(machine_id_file)
        self.origin = origin
        self.rp_id = rp_id
        self.repository = repository
        self.test_mode = test_mode
        self.app_uid = app_uid
        self.deploy_gid = deploy_gid
        self.credentials_file = self.state_dir / "credentials.json"
        self.enrollment_file = self.state_dir / "enrollment.json"
        self.pending = {}
        self.lock = threading.RLock()

    def _check_state_dir(self):
        if self.test_mode:
            return
        if self.state_dir.is_symlink() or not self.state_dir.is_dir():
            raise SignerRefused("owner signer state directory is missing or unsafe")
        info = self.state_dir.stat()
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise SignerRefused("owner signer state directory ownership or mode is unsafe")
        _safe_owner_file(self.signing_key, uid=os.geteuid(), mode=0o600)
        for path in (self.credentials_file, self.enrollment_file):
            if path.exists() or path.is_symlink():
                _safe_owner_file(path, uid=os.geteuid(), mode=0o600)

    def _check_grant_dir(self):
        if self.test_mode:
            self.grant_dir.mkdir(parents=True, exist_ok=True)
            return
        if self.grant_dir.is_symlink() or not self.grant_dir.is_dir() or self.grant_dir.resolve() != self.grant_dir:
            raise SignerRefused("owner grant directory is missing or unsafe")
        parent = self.grant_dir.parent
        if parent.is_symlink() or parent.resolve() != parent:
            raise SignerRefused("owner grant directory parent is unsafe")
        parent_info = parent.stat()
        if parent_info.st_uid != 0 or parent_info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            raise SignerRefused("owner grant directory parent is not root-controlled")
        info = self.grant_dir.stat()
        if (
            info.st_uid != os.geteuid()
            or self.deploy_gid is None
            or info.st_gid != self.deploy_gid
            or stat.S_IMODE(info.st_mode) != 0o2750
            or not (info.st_mode & stat.S_ISGID)
        ):
            raise SignerRefused("owner grant directory must be signer-owned, deploy-group-readable and setgid")

    def _verify_signing_key_trust(self):
        self._check_state_dir()
        W._validate_relying_party(self.origin, self.rp_id)
        if self.test_mode:
            return
        if self.allowed_signers.is_symlink() or not self.allowed_signers.is_file():
            raise SignerRefused("root-controlled owner signer trust file is missing")
        if self.allowed_signers.resolve() != self.allowed_signers:
            raise SignerRefused("owner signer trust path must not contain symlinks")
        for parent in (self.allowed_signers, *self.allowed_signers.parents):
            info = parent.stat()
            if info.st_uid != 0 or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
                raise SignerRefused("owner signer trust path is not root-controlled")
        proc = subprocess.run(
            ["/usr/bin/ssh-keygen", "-y", "-f", str(self.signing_key)],
            capture_output=True, text=True, timeout=15,
            env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
        )
        if proc.returncode:
            raise SignerRefused("owner grant signing key cannot be read")
        key_parts = proc.stdout.strip().split()
        if len(key_parts) < 2:
            raise SignerRefused("owner grant signing public key is malformed")
        entries = [
            line.strip().split()
            for line in self.allowed_signers.read_text(encoding="utf-8").splitlines()
            if line.strip().split() and line.strip().split()[0] == PRINCIPAL
        ]
        if len(entries) != 1 or len(entries[0]) < 3 or entries[0][1:3] != key_parts[:2]:
            raise SignerRefused("owner grant signing key is not in the root-controlled trusted signer list")

    def _load_credentials(self) -> list[dict]:
        if not self.credentials_file.exists():
            return []
        data = _read_json_regular(self.credentials_file, max_bytes=65536)
        if set(data) != {"schema", "credentials"} or data.get("schema") != 1 or not isinstance(data.get("credentials"), list):
            raise SignerRefused("owner credential store schema is invalid")
        credentials = data["credentials"]
        if len(credentials) > 10:
            raise SignerRefused("owner credential store exceeds its limit")
        seen = set()
        for item in credentials:
            if not isinstance(item, dict) or set(item) != {"credential_id", "public_key_pem", "algorithm", "sign_count", "created_at"}:
                raise SignerRefused("owner credential record is malformed")
            cid = item.get("credential_id")
            if not isinstance(cid, str) or cid in seen:
                raise SignerRefused("owner credential ID is invalid or duplicated")
            seen.add(cid)
            if item.get("algorithm") not in (-7, -8, -257) or type(item.get("sign_count")) is not int or item["sign_count"] < 0:
                raise SignerRefused("owner credential algorithm or counter is invalid")
            if not isinstance(item.get("public_key_pem"), str) or len(item["public_key_pem"]) > 8192:
                raise SignerRefused("owner credential public key is invalid")
        return credentials

    def _save_credentials(self, credentials: list[dict]):
        value = {"schema": 1, "credentials": credentials}
        if self.test_mode:
            _atomic_json(self.credentials_file, value, mode=0o600)
        else:
            owner_gid = pwd.getpwuid(os.geteuid()).pw_gid
            _atomic_json(self.credentials_file, value, mode=0o600, uid=os.geteuid(), gid=owner_gid)

    def _load_enrollment(self) -> dict:
        if not self.enrollment_file.exists():
            raise SignerRefused("no owner enrollment code has been provisioned")
        data = _read_json_regular(self.enrollment_file, max_bytes=4096)
        if set(data) != {"schema", "token_sha256", "expires_at", "used"} or data.get("schema") != 1:
            raise SignerRefused("owner enrollment record is invalid")
        if type(data.get("expires_at")) is not int or type(data.get("used")) is not bool:
            raise SignerRefused("owner enrollment record fields are invalid")
        if data["used"] or data["expires_at"] < int(time.time()):
            raise SignerRefused("owner enrollment code is expired or already used")
        if not SHA256_RE.fullmatch(str(data.get("token_sha256") or "")):
            raise SignerRefused("owner enrollment token digest is invalid")
        return data

    def create_enrollment_code(self, *, ttl_seconds: int = 600, replace: bool = False) -> str:
        if not self.test_mode and os.geteuid() != 0:
            raise SignerRefused("enrollment codes may only be provisioned by root")
        if not 60 <= ttl_seconds <= 1800:
            raise SignerRefused("enrollment code lifetime must be between 60 and 1800 seconds")
        if self.enrollment_file.exists() and not replace:
            try:
                current = self._load_enrollment()
                if not current["used"]:
                    raise SignerRefused("an unexpired enrollment code already exists; use --replace to rotate it")
            except SignerRefused as exc:
                if "no owner enrollment code" not in str(exc) and "expired or already used" not in str(exc):
                    raise
        token = secrets.token_urlsafe(32)
        record = {
            "schema": 1,
            "token_sha256": hashlib.sha256(token.encode("ascii")).hexdigest(),
            "expires_at": int(time.time()) + ttl_seconds,
            "used": False,
        }
        if self.test_mode:
            _atomic_json(self.enrollment_file, record, mode=0o600)
        else:
            signer = pwd.getpwnam("rastisi-owner-signer")
            _atomic_json(self.enrollment_file, record, mode=0o600, uid=signer.pw_uid, gid=signer.pw_gid)
        return token

    def _new_pending(self, entry: dict) -> tuple[str, bytes]:
        now = time.time()
        with self.lock:
            self.pending = {k: v for k, v in self.pending.items() if v["expires_at"] >= now}
            if len(self.pending) >= MAX_PENDING:
                raise SignerRefused("too many pending owner-authentication challenges")
            challenge_id = secrets.token_urlsafe(24)
            challenge = secrets.token_bytes(32)
            entry.update({"challenge": challenge, "expires_at": now + CHALLENGE_TTL})
            self.pending[challenge_id] = entry
        return challenge_id, challenge

    def begin(self, intent: dict) -> dict:
        self._verify_signing_key_trust()
        self._check_grant_dir()
        with self.lock:
            credentials = self._load_credentials()
        if not credentials:
            raise SignerRefused("owner authenticator has not been enrolled")
        if not isinstance(intent, dict) or set(intent) != INTENT_KEYS:
            raise SignerRefused("owner authorization intent schema is invalid")
        operation = intent.get("operation")
        run_id = intent.get("run_id")
        release_id = intent.get("release_id")
        source_sha = intent.get("source_sha")
        target_sha = intent.get("target_sha")
        artifact = intent.get("artifact_sha256")
        if (
            operation not in ("activate", "rollback")
            or not isinstance(run_id, str) or not RUN_ID_RE.fullmatch(run_id)
            or not isinstance(release_id, str) or not RELEASE_ID_RE.fullmatch(release_id)
            or not isinstance(source_sha, str) or not SHA_RE.fullmatch(source_sha)
            or not isinstance(target_sha, str) or not SHA_RE.fullmatch(target_sha)
            or source_sha == target_sha
            or not isinstance(artifact, str)
        ):
            raise SignerRefused("owner authorization operation, release ID, run ID or SHA is invalid")
        if operation == "activate":
            if (
                not SHA256_RE.fullmatch(artifact)
                or not isinstance(intent.get("ci_run_id"), str)
                or not re.fullmatch(r"[1-9][0-9]{0,19}", intent["ci_run_id"])
                or not isinstance(intent.get("migration_level"), str)
                or intent.get("migration_level") not in ("NONE", "ADDITIVE")
                or not isinstance(intent.get("backup_set_id"), str) or not 1 <= len(intent["backup_set_id"]) <= 48
                or not isinstance(intent.get("manifest_sha256"), str) or not SHA256_RE.fullmatch(intent["manifest_sha256"])
                or not isinstance(intent.get("evidence_sha256"), str) or not SHA256_RE.fullmatch(intent["evidence_sha256"])
            ):
                raise SignerRefused("activation intent lacks exact CI, migration or verified backup evidence")
        else:
            if artifact and not SHA256_RE.fullmatch(artifact):
                raise SignerRefused("rollback artifact digest is invalid")
            if any(not isinstance(intent.get(k), str) or intent.get(k) != "" for k in ("ci_run_id", "migration_level", "backup_set_id", "manifest_sha256", "evidence_sha256")):
                raise SignerRefused("rollback intent contains activation-only evidence")

        now = int(time.time())
        payload = {
            "schema": SCHEMA,
            "repository": self.repository,
            "host_id": _host_id(self.machine_id_file),
            "operation": operation,
            "run_id": run_id,
            "release_id": release_id,
            "source_sha": source_sha,
            "target_sha": target_sha,
            "artifact_sha256": artifact or "",
            "ci_run_id": intent.get("ci_run_id") or "",
            "migration_level": intent.get("migration_level") or "",
            "backup_set_id": intent.get("backup_set_id") or "",
            "manifest_sha256": intent.get("manifest_sha256") or "",
            "evidence_sha256": intent.get("evidence_sha256") or "",
            "issued_at": now,
            "expires_at": now + MAX_GRANT_AGE,
        }
        if set(payload) != GRANT_KEYS:
            raise SignerRefused("internal owner grant schema mismatch")
        challenge_id, challenge = self._new_pending({"kind": "authorize", "payload": _canonical_json(payload)})
        return {
            "challenge_id": challenge_id,
            "challenge": W.b64url_encode(challenge),
            "rp_id": self.rp_id,
            "timeout_ms": CHALLENGE_TTL * 1000,
            "allowCredentials": [
                {"type": "public-key", "id": item["credential_id"]}
                for item in credentials
            ],
            "userVerification": "required",
        }

    def enroll_begin(self, token: str) -> dict:
        self._verify_signing_key_trust()
        if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", token):
            raise SignerRefused("owner enrollment code is invalid")
        with self.lock:
            enrollment = self._load_enrollment()
            if not secrets.compare_digest(
                hashlib.sha256(token.encode("ascii")).hexdigest(),
                enrollment["token_sha256"],
            ):
                raise SignerRefused("owner enrollment code is invalid")
            challenge_id, challenge = self._new_pending({
                "kind": "enroll",
                "token_sha256": enrollment["token_sha256"],
            })
            user_id = secrets.token_bytes(32)
            return {
                "challenge_id": challenge_id,
                "challenge": W.b64url_encode(challenge),
                "rp_id": self.rp_id,
                "timeout_ms": CHALLENGE_TTL * 1000,
                "user": {
                    "id": W.b64url_encode(user_id),
                    "name": "rastisi-owner",
                    "displayName": "RastiSi Platform Owner",
                },
                "pubKeyCredParams": [
                    {"type": "public-key", "alg": -7},
                    {"type": "public-key", "alg": -8},
                    {"type": "public-key", "alg": -257},
                ],
                "authenticatorSelection": {
                    "userVerification": "required",
                    "residentKey": "discouraged",
                },
                "attestation": "none",
            }

    def _take_pending(self, challenge_id: str, expected_kind: str) -> dict:
        if not isinstance(challenge_id, str) or not challenge_id or len(challenge_id) > 128:
            raise SignerRefused("owner challenge ID is invalid")
        with self.lock:
            entry = self.pending.pop(challenge_id, None)
        if entry is None or entry.get("kind") != expected_kind or entry["expires_at"] < time.time():
            raise SignerRefused("owner challenge is unknown, expired or already consumed")
        return entry

    def enroll_complete(self, challenge_id: str, credential_response: dict) -> dict:
        entry = self._take_pending(challenge_id, "enroll")
        with self.lock:
            enrollment = self._load_enrollment()
            if not secrets.compare_digest(entry["token_sha256"], enrollment["token_sha256"]):
                raise SignerRefused("owner enrollment code changed during enrollment")
            credential = W.parse_registration_response(
                credential_response,
                challenge=entry["challenge"],
                origin=self.origin,
                rp_id=self.rp_id,
            )
            credentials = self._load_credentials()
            if any(c["credential_id"] == credential["credential_id"] for c in credentials):
                raise SignerRefused("this owner authenticator is already enrolled")
            if len(credentials) >= 10:
                raise SignerRefused("owner authenticator enrollment limit reached")
            credentials.append({
                "credential_id": credential["credential_id"],
                "public_key_pem": credential["public_key_pem"],
                "algorithm": credential["algorithm"],
                "sign_count": credential["sign_count"],
                "created_at": int(time.time()),
            })
            self._save_credentials(credentials)
            enrollment["used"] = True
            if self.test_mode:
                _atomic_json(self.enrollment_file, enrollment, mode=0o600)
            else:
                owner_gid = pwd.getpwuid(os.geteuid()).pw_gid
                _atomic_json(self.enrollment_file, enrollment, mode=0o600, uid=os.geteuid(), gid=owner_gid)
            return {"enrolled": True, "credential_count": len(credentials)}

    def _sign_payload(self, payload: bytes) -> str:
        with tempfile.TemporaryDirectory(prefix="owner-grant-", dir=str(self.state_dir)) as tmp:
            path = Path(tmp) / "grant.json"
            path.write_bytes(payload)
            path.chmod(0o600)
            proc = subprocess.run(
                ["/usr/bin/ssh-keygen", "-Y", "sign", "-f", str(self.signing_key), "-n", NAMESPACE, str(path)],
                capture_output=True, timeout=15,
                env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
            )
            if proc.returncode:
                raise SignerRefused("owner grant signing operation failed")
            signature_path = Path(str(path) + ".sig")
            if signature_path.is_symlink() or not signature_path.is_file():
                raise SignerRefused("owner grant signature file was not created")
            signature = signature_path.read_text(encoding="ascii")
            if not signature or len(signature) > 16384:
                raise SignerRefused("owner grant signature is invalid")
            return signature

    def _write_grant(self, run_id: str, payload: bytes, signature: str) -> None:
        self._check_grant_dir()
        if not RUN_ID_RE.fullmatch(run_id):
            raise SignerRefused("owner grant run ID is invalid")
        final = self.grant_dir / (run_id + ".json")
        if final.exists() or final.is_symlink():
            raise SignerRefused("owner grant for this run ID already exists")
        envelope = {
            "payload": base64.b64encode(payload).decode("ascii"),
            "signature": signature,
        }
        raw = _canonical_json(envelope) + b"\n"
        fd, tmp_name = tempfile.mkstemp(prefix=".grant-", dir=str(self.grant_dir))
        try:
            with os.fdopen(fd, "wb") as fh:
                if not self.test_mode:
                    os.fchown(fh.fileno(), os.geteuid(), self.deploy_gid)
                os.fchmod(fh.fileno(), 0o640)
                fh.write(raw)
                fh.flush()
                os.fsync(fh.fileno())
            # Hard-link is atomic and refuses to replace an existing grant.
            os.link(tmp_name, final, follow_symlinks=False)
            os.unlink(tmp_name)
            dfd = os.open(str(self.grant_dir), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        except FileExistsError:
            raise SignerRefused("owner grant for this run ID already exists") from None
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def complete(self, challenge_id: str, assertion: dict) -> dict:
        entry = self._take_pending(challenge_id, "authorize")
        with self.lock:
            credentials = self._load_credentials()
            supplied = W._response_credential_id(assertion)
            supplied_id = W.b64url_encode(supplied)
            credential = next((c for c in credentials if c["credential_id"] == supplied_id), None)
            if credential is None:
                raise SignerRefused("assertion credential is not enrolled")
            verified = W.verify_assertion_response(
                assertion,
                credential,
                challenge=entry["challenge"],
                origin=self.origin,
                rp_id=self.rp_id,
            )
            payload = entry["payload"]
            grant = json.loads(payload.decode("ascii"), object_pairs_hook=_unique_json)
            if not isinstance(grant, dict) or set(grant) != GRANT_KEYS:
                raise SignerRefused("pending owner grant payload is invalid")
            if grant["expires_at"] < int(time.time()):
                raise SignerRefused("pending owner grant has expired")
            final = self.grant_dir / (grant["run_id"] + ".json")
            if final.exists() or final.is_symlink():
                raise SignerRefused("owner grant for this run ID already exists")
            updated = []
            for item in credentials:
                if item["credential_id"] == verified["credential_id"]:
                    updated.append({**item, "sign_count": verified["sign_count"]})
                else:
                    updated.append(item)
            self._save_credentials(updated)
            signature = self._sign_payload(payload)
            self._write_grant(grant["run_id"], payload, signature)
            return {
                "authorized": True,
                "operation": grant["operation"],
                "run_id": grant["run_id"],
                "target_sha": grant["target_sha"],
                "expires_at": grant["expires_at"],
            }

    def status(self) -> dict:
        self._verify_signing_key_trust()
        self._check_grant_dir()
        credentials = self._load_credentials()
        return {
            "ready": bool(credentials),
            "credential_count": len(credentials),
            "rp_id": self.rp_id,
            "origin": self.origin,
            "signer_principal": PRINCIPAL,
        }

    def handle(self, request: dict) -> dict:
        if not isinstance(request, dict) or not isinstance(request.get("action"), str):
            raise SignerRefused("invalid owner signer request")
        action = request["action"]
        if action == "status" and set(request) == {"action"}:
            return self.status()
        if action == "begin" and set(request) == {"action", "intent"}:
            return self.begin(request["intent"])
        if action == "complete" and set(request) == {"action", "challenge_id", "assertion"}:
            return self.complete(request["challenge_id"], request["assertion"])
        if action == "enroll_begin" and set(request) == {"action", "code"}:
            return self.enroll_begin(request["code"])
        if action == "enroll_complete" and set(request) == {"action", "challenge_id", "credential"}:
            return self.enroll_complete(request["challenge_id"], request["credential"])
        raise SignerRefused("owner signer action or request fields are not allowed")


class _SignerRequestHandler(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(10)
        try:
            if not self.server.signer.test_mode:
                if not hasattr(socket, "SO_PEERCRED"):
                    raise SignerRefused("peer credential verification is unavailable")
                raw = self.request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
                _pid, uid, _gid = __import__("struct").unpack("3i", raw)
                if self.server.signer.app_uid is None or uid != self.server.signer.app_uid:
                    raise SignerRefused("only the Django application account may call the owner signer")
            raw = self.rfile.readline(MAX_REQUEST_BYTES + 1)
            if len(raw) > MAX_REQUEST_BYTES or not raw.endswith(b"\n"):
                raise SignerRefused("owner signer request is too large or incomplete")
            request = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_json)
            result = self.server.signer.handle(request)
            response = {"ok": True, "data": result}
        except Exception as exc:
            message = str(exc) if isinstance(exc, (SignerRefused, W.WebAuthnError)) else "owner signer request failed"
            response = {"ok": False, "error": message[:240]}
        self.wfile.write(_canonical_json(response) + b"\n")
        self.wfile.flush()


class _UnixServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, socket_path: str, signer: OwnerSigner):
        self.signer = signer
        super().__init__(socket_path, _SignerRequestHandler)


def _build_default_signer(test_mode: bool = False) -> OwnerSigner:
    return OwnerSigner(
        state_dir=Path(os.environ.get("RASTISI_OWNER_SIGNER_STATE_DIR", "/var/lib/rastisi-owner-signer")),
        grant_dir=Path(os.environ.get("RASTISI_OWNER_GRANT_DIR", "/var/lib/rastisi-owner-grants")),
        signing_key=Path(os.environ.get("RASTISI_OWNER_SIGNING_KEY", "/var/lib/rastisi-owner-signer/owner_grant_signing_key")),
        allowed_signers=Path(os.environ.get("RASTISI_OWNER_ALLOWED_SIGNERS", "/etc/rastisi/owner_release_allowed_signers")),
        machine_id_file=Path(os.environ.get("RASTISI_MACHINE_ID_FILE", "/etc/machine-id")),
        origin=os.environ.get("RASTISI_OWNER_AUTH_ORIGIN", ""),
        rp_id=os.environ.get("RASTISI_OWNER_AUTH_RP_ID", ""),
        test_mode=test_mode,
        app_uid=pwd.getpwnam("rastisi").pw_uid if not test_mode else os.getuid(),
        deploy_gid=grp.getgrnam("rastisi-deploy").gr_gid if not test_mode else os.getgid(),
    )


def provision() -> None:
    if os.geteuid() != 0:
        raise SignerRefused("provision must run as root")
    signer = pwd.getpwnam("rastisi-owner-signer")
    deploy = grp.getgrnam("rastisi-deploy")
    state = Path("/var/lib/rastisi-owner-signer")
    grants = Path("/var/lib/rastisi-owner-grants")
    trust = Path("/etc/rastisi/owner_release_allowed_signers")
    if state.is_symlink():
        raise SignerRefused("owner signer state directory must not be a symlink")
    state.mkdir(parents=True, exist_ok=True)
    os.chown(state, signer.pw_uid, signer.pw_gid)
    os.chmod(state, 0o700)
    key = state / "owner_grant_signing_key"
    if key.is_symlink():
        raise SignerRefused("owner grant signing key must not be a symlink")
    if not key.exists():
        subprocess.run(
            ["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)],
            check=True, capture_output=True, timeout=30,
        )
        os.chown(key, signer.pw_uid, signer.pw_gid)
        os.chmod(key, 0o600)
        os.chown(Path(str(key) + ".pub"), 0, 0)
        os.chmod(Path(str(key) + ".pub"), 0o644)
    else:
        _safe_owner_file(key, uid=signer.pw_uid, mode=0o600)
    pub = subprocess.run(
        ["/usr/bin/ssh-keygen", "-y", "-f", str(key)],
        capture_output=True, text=True, timeout=15,
        env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
    )
    if pub.returncode:
        raise SignerRefused("could not read owner signer public key")
    pub_parts = pub.stdout.strip().split()
    if len(pub_parts) < 2:
        raise SignerRefused("owner signer public key is malformed")
    trust.parent.mkdir(parents=True, exist_ok=True)
    if trust.is_symlink():
        raise SignerRefused("owner allowed-signers file must not be a symlink")
    if trust.exists():
        if trust.is_symlink() or trust.stat().st_uid != 0 or trust.stat().st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            raise SignerRefused("existing owner allowed-signers file is not root-controlled")
        lines = trust.read_text(encoding="utf-8").splitlines()
    else:
        lines = []
    matches = [line.split() for line in lines if line.split() and line.split()[0] == PRINCIPAL]
    if len(matches) > 1:
        raise SignerRefused("owner signer principal has duplicate trusted entries")
    if matches and not any(len(p) >= 3 and p[1:3] == pub_parts[:2] for p in matches):
        raise SignerRefused("a different owner signer principal is already provisioned; explicit rotation is required")
    if not matches:
        lines.append(PRINCIPAL + " " + " ".join(pub_parts[:2]))
        tmp = trust.with_name("." + trust.name + ".tmp")
        tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        os.chown(tmp, 0, 0)
        os.chmod(tmp, 0o644)
        os.replace(tmp, trust)
    if grants.parent.is_symlink() or grants.parent.resolve() != grants.parent:
        raise SignerRefused("owner grants parent directory must not be a symlink")
    parent_info = grants.parent.stat()
    if parent_info.st_uid != 0 or parent_info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise SignerRefused("owner grants parent directory must be root-controlled")
    if grants.exists():
        info = grants.stat()
        if grants.is_symlink() or not grants.is_dir() or (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (signer.pw_uid, deploy.gr_gid, 0o2750):
            raise SignerRefused("existing owner-grants directory has unsafe ownership or mode")
    else:
        grants.mkdir(parents=True)
        os.chown(grants, signer.pw_uid, deploy.gr_gid)
        os.chmod(grants, 0o2750)
    print("Owner signer provisioned. Private key remains readable only by rastisi-owner-signer.")


def create_enrollment_code(replace: bool = False) -> None:
    if os.geteuid() != 0:
        raise SignerRefused("enrollment code creation must run as root")
    signer = _build_default_signer()
    code = signer.create_enrollment_code(replace=replace)
    print("One-time owner enrollment code (valid for 10 minutes):")
    print(code)
    print("Show it only to the owner; do not put it in chat, tickets, logs or shell history.")


def serve() -> None:
    signer = _build_default_signer()
    signer._verify_signing_key_trust()
    signer._check_grant_dir()
    if not signer._load_credentials():
        print("Owner signer is running but no owner authenticator is enrolled; release authorization remains unavailable.", file=sys.stderr)
    socket_path = Path(os.environ.get("RASTISI_OWNER_SIGNER_SOCKET", "/run/rastisi-owner-signer/control.sock"))
    if socket_path.parent.is_symlink() or not socket_path.parent.is_dir():
        raise SignerRefused("systemd runtime directory for the owner signer is missing or unsafe")
    if not signer.test_mode:
        parent_info = socket_path.parent.stat()
        if parent_info.st_uid != os.geteuid() or stat.S_IMODE(parent_info.st_mode) != 0o750:
            raise SignerRefused("owner signer runtime directory ownership or mode is unsafe")
    if socket_path.exists() or socket_path.is_symlink():
        if socket_path.is_symlink() or not stat.S_ISSOCK(socket_path.lstat().st_mode):
            raise SignerRefused("refusing to replace a non-socket signer path")
        socket_path.unlink()
    server = _UnixServer(str(socket_path), signer)
    app_gid = grp.getgrnam("rastisi").gr_gid
    os.chown(socket_path, os.geteuid(), app_gid)
    os.chmod(socket_path, 0o660)
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        server.server_close()
        try:
            socket_path.unlink()
        except FileNotFoundError:
            pass


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("provision")
    p = sub.add_parser("enrollment-code")
    p.add_argument("--replace", action="store_true")
    sub.add_parser("serve")
    args = parser.parse_args(argv)
    try:
        if args.command == "provision":
            provision()
        elif args.command == "enrollment-code":
            create_enrollment_code(replace=args.replace)
        else:
            serve()
        return 0
    except (SignerRefused, OSError, KeyError, ValueError, subprocess.SubprocessError) as exc:
        print("REFUSED: " + str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
