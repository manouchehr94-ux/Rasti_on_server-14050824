#!/usr/bin/env python3
"""Independent multi-method issuer for single-use RastiSi deployment grants.

Supports two independent owner authorization methods governed by root-controlled policy:
1. Server-administrator SSH approval over a dedicated root-only Unix socket
   (/run/rastisi-owner-signer-admin/admin.sock, mode 0600 inside 0700 directory,
   kernel SO_PEERCRED uid == 0). Combined with the authenticated platform-owner web
   session, this establishes independent server-administrator approval for the exact
   server-derived release intent (explicitly distinct from personal hardware identity).
2. WebAuthn / FIDO2 hardware or platform authenticator (Windows Hello / security key)
   with userVerification=required over the web-facing Unix socket.

Security boundaries:
- The Django web process (rastisi) can reach ONLY the web-facing Unix socket
  (/run/rastisi-owner-signer/control.sock, SO_PEERCRED uid == rastisi). It may create
  pending SSH approval requests, poll safe status, cancel pending requests, or consume
  already-approved requests, and run WebAuthn ceremonies, but can NEVER approve an SSH
  request.
- Only root (SO_PEERCRED uid == 0) may connect to the admin socket to inspect, approve,
  or reject pending SSH requests.
- Neither the web process, the worker (rastisi-ops), nor the deploy user (rastisi-deploy)
  holds the signing key or can reach the admin socket.
- This service is not the deployment gate: the gate independently verifies the signature,
  live state, backup evidence, and single-use consumption under the deployment lock.
"""
from __future__ import annotations

import argparse
import base64
import grp
import hashlib
import hmac
import json
import os
import pwd
import re
import secrets
import signal
import socket
import socketserver
import stat
import struct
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
SSH_REQUEST_TTL = 300
SSH_CODE_TTL = 300
SSH_CODE_MAX_ATTEMPTS = 5
SSH_FINALIZED_RETENTION = 1800
MAX_PENDING = 128
MAX_REQUEST_BYTES = 131072
SUPPORTED_AUTH_METHODS = ("ssh", "webauthn")
DEFAULT_WEB_SOCKET = "/run/rastisi-owner-signer/control.sock"
DEFAULT_ADMIN_SOCKET = "/run/rastisi-owner-signer-admin/admin.sock"

RUN_ID_RE = re.compile(r"^\d{8}T\d{6}Z-(?:[0-9a-f]{8}|[0-9a-f]{32})$")
REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{24,64}$")
SSH_CODE_RE = re.compile(r"^[0-9]{8}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
RELEASE_ID_RE = re.compile(r"^(?:\d{8}T\d{6}Z-[0-9a-f]{12}|legacy-[0-9a-f]{12})$")
INTENT_KEYS = frozenset({
    "operation", "run_id", "release_id", "source_sha", "target_sha",
    "artifact_sha256", "ci_run_id", "migration_level", "backup_set_id",
    "manifest_sha256", "evidence_sha256",
})
INTENT_KEYS_V2 = INTENT_KEYS | frozenset({
    "repository_id", "ci_run_attempt", "receipt_sha256", "policy_epoch", "release_source",
})
GRANT_KEYS = frozenset({
    "schema", "repository", "host_id", "operation", "run_id", "release_id",
    "source_sha", "target_sha", "artifact_sha256", "ci_run_id", "migration_level",
    "backup_set_id", "manifest_sha256", "evidence_sha256", "issued_at", "expires_at",
})
GRANT_KEYS_V2 = GRANT_KEYS | frozenset({
    "repository_id", "ci_run_attempt", "receipt_sha256", "policy_epoch", "release_source",
})
ADMIN_ONLY_ACTIONS = frozenset({"admin_status", "ssh_list", "ssh_inspect", "ssh_issue_code", "ssh_approve", "ssh_reject"})


class SignerRefused(ValueError):
    """The owner signer refused an unsafe, stale or invalid request."""


def parse_auth_policy(methods_raw: str | None, default_raw: str | None = None) -> tuple[tuple[str, ...], str]:
    """Parse root-controlled RASTISI_OWNER_AUTH_METHODS and default method (fail closed)."""
    if methods_raw is None or not str(methods_raw).strip():
        # Backward-compatible fail-closed default: SSH is never enabled unless root configures it.
        methods: tuple[str, ...] = ("webauthn",)
    else:
        parsed: list[str] = []
        for token in str(methods_raw).split(","):
            name = token.strip().lower()
            if not name or name not in SUPPORTED_AUTH_METHODS or name in parsed:
                raise SignerRefused("invalid RASTISI_OWNER_AUTH_METHODS policy")
            parsed.append(name)
        if not parsed:
            raise SignerRefused("RASTISI_OWNER_AUTH_METHODS must enable at least one method")
        methods = tuple(parsed)

    if default_raw is None or not str(default_raw).strip():
        default_method = "ssh" if "ssh" in methods else methods[0]
    else:
        default_method = str(default_raw).strip().lower()
        if default_method not in methods:
            raise SignerRefused("RASTISI_OWNER_AUTH_DEFAULT_METHOD must be one of RASTISI_OWNER_AUTH_METHODS")
    return methods, default_method


def _unique_json(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise SignerRefused("duplicate JSON key")
        result[key] = value
    return result


def _canonical_json(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def _sanitize_text(value: str, limit: int = 240) -> str:
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", str(value or "")).strip()
    return cleaned[:limit]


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
        repository_id: int | None = None,
        test_mode: bool = False,
        app_uid: int | None = None,
        worker_uid: int | None = None,
        deploy_gid: int | None = None,
        admin_uid: int = 0,
        enabled_methods: tuple[str, ...] | list[str] | None = None,
        default_method: str | None = None,
        admin_socket_active: bool = False,
        require_ssh_otp: bool = True,
    ):
        self.state_dir = Path(state_dir)
        self.grant_dir = Path(grant_dir)
        self.signing_key = Path(signing_key)
        self.allowed_signers = Path(allowed_signers)
        self.machine_id_file = Path(machine_id_file)
        self.origin = origin
        self.rp_id = rp_id
        self.repository = repository
        if repository_id is not None:
            self.repository_id: int | None = int(repository_id)
        else:
            env_rid = (os.environ.get("RASTISI_TRUSTED_GITHUB_REPO_ID") or "").strip()
            self.repository_id = int(env_rid) if env_rid.isdigit() and int(env_rid) > 0 else None
        self.test_mode = test_mode
        self.app_uid = app_uid
        self.worker_uid = worker_uid
        self.deploy_gid = deploy_gid
        self.admin_uid = admin_uid
        self.require_ssh_otp = bool(require_ssh_otp)
        if enabled_methods is None:
            methods, resolved_default = parse_auth_policy("webauthn", default_method)
        else:
            methods, resolved_default = parse_auth_policy(",".join(enabled_methods), default_method)
        self.enabled_methods = methods
        self.default_method = resolved_default
        self.admin_socket_active = bool(admin_socket_active)
        self.credentials_file = self.state_dir / "credentials.json"
        self.enrollment_file = self.state_dir / "enrollment.json"
        self.audit_file = self.state_dir / "audit.jsonl"
        self.pending: dict[str, dict] = {}
        self.ssh_pending: dict[str, dict] = {}
        self._otp_hmac_key = secrets.token_bytes(32)
        self.lock = threading.RLock()

    def _append_audit(self, event: str, **fields) -> None:
        record = {
            "ts": int(time.time()),
            "event": event,
            **fields,
        }
        line = _canonical_json(record) + b"\n"
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            fd = os.open(
                str(self.audit_file),
                os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW,
                0o600,
            )
            with os.fdopen(fd, "ab") as fh:
                os.fchmod(fh.fileno(), 0o600)
                fh.write(line)
                fh.flush()
                os.fsync(fh.fileno())
        except OSError:
            # Audit failure must fail closed rather than silently dropping records.
            raise SignerRefused("owner signer audit log is unavailable") from None

    def _check_state_dir(self):
        if self.test_mode:
            return
        if self.state_dir.is_symlink() or not self.state_dir.is_dir():
            raise SignerRefused("owner signer state directory is missing or unsafe")
        info = self.state_dir.stat()
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise SignerRefused("owner signer state directory ownership or mode is unsafe")
        _safe_owner_file(self.signing_key, uid=os.geteuid(), mode=0o600)
        for path in (self.credentials_file, self.enrollment_file, self.audit_file):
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
        if "webauthn" in self.enabled_methods or self.origin or self.rp_id:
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

    def _valid_grant_dict(self, grant: dict) -> bool:
        if not isinstance(grant, dict):
            return False
        schema = grant.get("schema")
        if schema == 1:
            return set(grant) == GRANT_KEYS
        if schema == 2:
            return set(grant) == GRANT_KEYS_V2
        return False

    def _grant_identity_matches(self, grant: dict) -> bool:
        if grant.get("host_id") != _host_id(self.machine_id_file):
            return False
        if grant.get("schema") == 2:
            if type(grant.get("repository_id")) is not int or grant["repository_id"] <= 0:
                return False
            if self.repository_id is not None and grant["repository_id"] != self.repository_id:
                return False
            return True
        return grant.get("repository") == self.repository

    def _validate_and_build_grant_payload(self, intent: dict) -> tuple[dict, bytes]:
        if not isinstance(intent, dict):
            raise SignerRefused("owner authorization intent schema is invalid")
        keys = set(intent)
        if keys == INTENT_KEYS:
            schema = 1
        elif keys == INTENT_KEYS_V2:
            schema = 2
        else:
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
            "schema": schema,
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
        if schema == 2:
            def _parse_v2_int(val, field_name):
                if type(val) is int:
                    return val
                if isinstance(val, str) and re.fullmatch(r"[0-9]{1,20}", val):
                    return int(val)
                raise SignerRefused(f"schema v2 intent {field_name} must be an integer")

            repo_id = _parse_v2_int(intent.get("repository_id"), "repository_id")
            ci_attempt = _parse_v2_int(intent.get("ci_run_attempt"), "ci_run_attempt")
            receipt_sha = intent.get("receipt_sha256")
            policy_epoch = _parse_v2_int(intent.get("policy_epoch"), "policy_epoch")
            rel_source = intent.get("release_source")
            if repo_id <= 0:
                raise SignerRefused("schema v2 intent requires positive integer repository_id")
            if self.repository_id is not None and repo_id != self.repository_id:
                raise SignerRefused("schema v2 intent repository_id does not match trusted host anchor")
            if rel_source not in ("portable_bundle", "github_live"):
                raise SignerRefused("schema v2 intent release_source is invalid")
            if operation == "activate":
                if type(ci_attempt) is not int or ci_attempt <= 0:
                    raise SignerRefused("schema v2 activation intent requires positive ci_run_attempt")
                if rel_source == "portable_bundle":
                    if not isinstance(receipt_sha, str) or not SHA256_RE.fullmatch(receipt_sha):
                        raise SignerRefused("portable_bundle activation intent requires 64-hex receipt_sha256")
                    if type(policy_epoch) is not int or policy_epoch <= 0:
                        raise SignerRefused("portable_bundle activation intent requires positive policy_epoch")
                else:
                    if receipt_sha != "" or type(policy_epoch) is not int or policy_epoch < 0:
                        raise SignerRefused("github_live v2 intent has invalid receipt_sha256 or policy_epoch")
            else:
                if ci_attempt != 0 or receipt_sha != "" or policy_epoch != 0:
                    raise SignerRefused("rollback v2 intent contains activation-only fields")
            payload.update({
                "repository_id": repo_id,
                "ci_run_attempt": ci_attempt,
                "receipt_sha256": receipt_sha,
                "policy_epoch": policy_epoch,
                "release_source": rel_source,
            })
        if not self._valid_grant_dict(payload):
            raise SignerRefused("internal owner grant schema mismatch")
        return payload, _canonical_json(payload)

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
        if "webauthn" not in self.enabled_methods:
            raise SignerRefused("WebAuthn owner authorization is disabled by root policy")
        self._verify_signing_key_trust()
        self._check_grant_dir()
        with self.lock:
            credentials = self._load_credentials()
        if not credentials:
            raise SignerRefused("owner authenticator has not been enrolled")
        _payload_dict, payload_bytes = self._validate_and_build_grant_payload(intent)
        challenge_id, challenge = self._new_pending({"kind": "authorize", "payload": payload_bytes})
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
            self._append_audit("webauthn_enrolled", credential_count=len(credentials))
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
        if "webauthn" not in self.enabled_methods:
            raise SignerRefused("WebAuthn owner authorization is disabled by root policy")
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
            if not self._valid_grant_dict(grant):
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
            self._append_audit(
                "webauthn_grant_issued",
                operation=grant["operation"],
                run_id=grant["run_id"],
                release_id=grant["release_id"],
                target_sha=grant["target_sha"],
            )
            return {
                "authorized": True,
                "approval_method": "webauthn",
                "operation": grant["operation"],
                "run_id": grant["run_id"],
                "target_sha": grant["target_sha"],
                "expires_at": grant["expires_at"],
            }

    # ------------------------------------------------------------------ SSH Approval (Web + Root Admin)

    def _prune_ssh_pending_locked(self, now: int) -> None:
        remove_ids: list[str] = []
        for req_id, entry in self.ssh_pending.items():
            if entry["status"] == "pending" and entry["request_expires_at"] < now:
                entry["status"] = "expired"
                entry["finalized_at"] = now
                entry["otp_verifier"] = None
                entry["otp_salt"] = None
                entry["otp_used"] = True
                self._append_audit(
                    "ssh_request_expired",
                    request_id=req_id,
                    run_id=entry["grant"]["run_id"],
                    operation=entry["grant"]["operation"],
                )
            elif entry["status"] != "pending":
                fin = int(entry.get("finalized_at") or entry["request_expires_at"])
                if now - fin > SSH_FINALIZED_RETENTION:
                    remove_ids.append(req_id)
        for req_id in remove_ids:
            self.ssh_pending.pop(req_id, None)

    def ssh_begin(self, intent: dict, *, actor: str = "", note: str = "") -> dict:
        """Web-socket action: create an immutable, short-lived pending SSH approval request."""
        if "ssh" not in self.enabled_methods:
            raise SignerRefused("SSH server-administrator approval is disabled by root policy")
        if not self.admin_socket_active and not self.test_mode:
            raise SignerRefused("SSH approval admin socket is not active")
        self._verify_signing_key_trust()
        self._check_grant_dir()
        grant, payload_bytes = self._validate_and_build_grant_payload(intent)
        payload_sha256 = hashlib.sha256(payload_bytes).hexdigest()
        now = int(time.time())
        req_expires = min(now + SSH_REQUEST_TTL, int(grant["expires_at"]))
        actor_clean = _sanitize_text(actor, 120)
        note_clean = _sanitize_text(note, 240)

        with self.lock:
            self._prune_ssh_pending_locked(now)
            active_pending = [e for e in self.ssh_pending.values() if e["status"] == "pending"]
            if len(active_pending) >= MAX_PENDING:
                raise SignerRefused("too many pending SSH owner-approval requests")
            if any(e["grant"]["run_id"] == grant["run_id"] for e in self.ssh_pending.values()):
                raise SignerRefused("an SSH approval request for this run ID already exists")
            final = self.grant_dir / (grant["run_id"] + ".json")
            if final.exists() or final.is_symlink():
                raise SignerRefused("owner grant for this run ID already exists")
            # 18 random bytes = 144 bits of entropy, hex-encoded (36 chars) so it never starts with '-'
            # and cannot be misinterpreted as an option flag by argparse/CLI.
            request_id = secrets.token_hex(18)
            while request_id in self.ssh_pending or not REQUEST_ID_RE.fullmatch(request_id):
                request_id = secrets.token_hex(18)
            self.ssh_pending[request_id] = {
                "request_id": request_id,
                "status": "pending",
                "grant": grant,
                "payload": payload_bytes,
                "payload_sha256": payload_sha256,
                "actor": actor_clean,
                "note": note_clean,
                "created_at": now,
                "request_expires_at": req_expires,
                "approved_at": None,
                "finalized_at": None,
                "approver": "",
                "peer_uid": None,
                "peer_pid": None,
                "reject_reason": "",
                "otp_verifier": None,
                "otp_salt": None,
                "otp_issued_at": None,
                "otp_expires_at": None,
                "otp_attempts": 0,
                "otp_used": False,
            }
            self._append_audit(
                "ssh_request_created",
                request_id=request_id,
                operation=grant["operation"],
                run_id=grant["run_id"],
                release_id=grant["release_id"],
                source_sha=grant["source_sha"],
                target_sha=grant["target_sha"],
                actor=actor_clean,
                expires_at=req_expires,
            )

        return {
            "request_id": request_id,
            "status": "pending",
            "operation": grant["operation"],
            "run_id": grant["run_id"],
            "release_id": grant["release_id"],
            "source_sha": grant["source_sha"],
            "target_sha": grant["target_sha"],
            "expires_at": req_expires,
            "grant_expires_at": grant["expires_at"],
            "ttl_seconds": max(0, req_expires - now),
            "command": f"sudo rastisi-ops issue-code {request_id}",
        }

    def ssh_status(self, request_id: str) -> dict:
        """Web-socket action: inspect safe status of an SSH approval request."""
        if not isinstance(request_id, str) or not REQUEST_ID_RE.fullmatch(request_id):
            raise SignerRefused("SSH approval request ID is invalid")
        now = int(time.time())
        with self.lock:
            self._prune_ssh_pending_locked(now)
            entry = self.ssh_pending.get(request_id)
            if entry is None:
                raise SignerRefused("SSH approval request was not found or has expired")
            grant = entry["grant"]
            status = entry["status"]
            if status == "approved" and int(grant["expires_at"]) < now:
                status = "expired"
                entry["status"] = "expired"
                entry["finalized_at"] = now
            return {
                "request_id": request_id,
                "status": status,
                "approval_method": "ssh",
                "operation": grant["operation"],
                "run_id": grant["run_id"],
                "release_id": grant["release_id"],
                "target_sha": grant["target_sha"],
                "expires_at": entry["request_expires_at"],
                "grant_expires_at": grant["expires_at"],
                "remaining_seconds": max(0, int(entry["request_expires_at"]) - now),
                "approved_at": entry["approved_at"],
                "reject_reason": entry["reject_reason"],
            }

    def ssh_cancel(self, request_id: str) -> dict:
        """Web-socket action: cancel a still-pending SSH approval request."""
        if not isinstance(request_id, str) or not REQUEST_ID_RE.fullmatch(request_id):
            raise SignerRefused("SSH approval request ID is invalid")
        now = int(time.time())
        with self.lock:
            self._prune_ssh_pending_locked(now)
            entry = self.ssh_pending.get(request_id)
            if entry is None:
                raise SignerRefused("SSH approval request was not found or has expired")
            if entry["status"] != "pending":
                raise SignerRefused(f"SSH approval request cannot be cancelled in state '{entry['status']}'")
            entry["status"] = "cancelled"
            entry["finalized_at"] = now
            entry["otp_verifier"] = None
            entry["otp_salt"] = None
            entry["otp_used"] = True
            self._append_audit(
                "ssh_request_cancelled",
                request_id=request_id,
                run_id=entry["grant"]["run_id"],
                operation=entry["grant"]["operation"],
            )
            return {"request_id": request_id, "status": "cancelled"}

    def ssh_consume(self, request_id: str) -> dict:
        """Web-socket action: atomically consume an approved SSH request once before queueing."""
        if "ssh" not in self.enabled_methods:
            raise SignerRefused("SSH server-administrator approval is disabled by root policy")
        if not isinstance(request_id, str) or not REQUEST_ID_RE.fullmatch(request_id):
            raise SignerRefused("SSH approval request ID is invalid")
        now = int(time.time())
        with self.lock:
            self._prune_ssh_pending_locked(now)
            entry = self.ssh_pending.get(request_id)
            if entry is None:
                raise SignerRefused("SSH approval request was not found or has expired")
            if entry["status"] != "approved":
                raise SignerRefused(f"SSH approval request is not approved (status={entry['status']})")
            grant = entry["grant"]
            if int(grant["expires_at"]) < now:
                entry["status"] = "expired"
                entry["finalized_at"] = now
                raise SignerRefused("approved SSH owner grant has expired")
            final = self.grant_dir / (grant["run_id"] + ".json")
            if final.is_symlink() or not final.is_file():
                raise SignerRefused("signed owner grant file is missing")
            entry["status"] = "consumed"
            entry["finalized_at"] = now
            self._append_audit(
                "ssh_grant_consumed_by_web",
                request_id=request_id,
                run_id=grant["run_id"],
                operation=grant["operation"],
                release_id=grant["release_id"],
                target_sha=grant["target_sha"],
            )
            return {
                "authorized": True,
                "approval_method": "ssh",
                "request_id": request_id,
                "operation": grant["operation"],
                "run_id": grant["run_id"],
                "release_id": grant["release_id"],
                "target_sha": grant["target_sha"],
                "expires_at": grant["expires_at"],
                "approved_at": entry["approved_at"],
            }

    def ssh_list(self) -> dict:
        """Root-admin-socket action: list pending unexpired SSH approval requests."""
        now = int(time.time())
        with self.lock:
            self._prune_ssh_pending_locked(now)
            items = []
            for req_id, entry in sorted(self.ssh_pending.items(), key=lambda kv: kv[1]["created_at"]):
                if entry["status"] != "pending":
                    continue
                grant = entry["grant"]
                items.append({
                    "request_id": req_id,
                    "operation": grant["operation"],
                    "release_id": grant["release_id"],
                    "source_sha": grant["source_sha"],
                    "target_sha": grant["target_sha"],
                    "actor": entry["actor"],
                    "expires_at": entry["request_expires_at"],
                    "remaining_seconds": max(0, int(entry["request_expires_at"]) - now),
                })
            return {"pending": items, "count": len(items)}

    def ssh_inspect(self, request_id: str) -> dict:
        """Root-admin-socket action: retrieve the exact immutable intent for interactive approval."""
        if not isinstance(request_id, str) or not REQUEST_ID_RE.fullmatch(request_id):
            raise SignerRefused("SSH approval request ID is invalid")
        now = int(time.time())
        with self.lock:
            self._prune_ssh_pending_locked(now)
            entry = self.ssh_pending.get(request_id)
            if entry is None:
                raise SignerRefused("SSH approval request was not found or has expired")
            grant = dict(entry["grant"])
            return {
                "request_id": request_id,
                "status": entry["status"],
                "payload_sha256": entry["payload_sha256"],
                "actor": entry["actor"],
                "note": entry["note"],
                "created_at": entry["created_at"],
                "expires_at": entry["request_expires_at"],
                "remaining_seconds": max(0, int(entry["request_expires_at"]) - now),
                "intent": grant,
            }

    def _otp_hmac(self, request_id: str, payload_sha256: str, salt: bytes, code: str) -> bytes:
        msg = f"{request_id}:{payload_sha256}:".encode("ascii") + salt + b":" + code.encode("ascii")
        return hmac.new(self._otp_hmac_key, msg, hashlib.sha256).digest()

    def ssh_issue_code(
        self,
        request_id: str,
        *,
        expected_digest: str,
        issuer: str = "",
        peer_uid: int = 0,
        peer_pid: int = 0,
    ) -> dict:
        """Root-admin-socket action: issue a single-use 8-digit approval code (no grant minted yet)."""
        if "ssh" not in self.enabled_methods:
            raise SignerRefused("SSH server-administrator approval is disabled by root policy")
        if peer_uid != self.admin_uid:
            raise SignerRefused("only root may issue SSH owner approval codes")
        if not isinstance(request_id, str) or not REQUEST_ID_RE.fullmatch(request_id):
            raise SignerRefused("SSH approval request ID is invalid")
        if not isinstance(expected_digest, str) or not SHA256_RE.fullmatch(expected_digest):
            raise SignerRefused("expected_digest must be the exact SHA-256 of the inspected intent")
        now = int(time.time())
        issuer_clean = _sanitize_text(issuer, 120) or f"uid:{peer_uid}"

        with self.lock:
            self._prune_ssh_pending_locked(now)
            entry = self.ssh_pending.get(request_id)
            if entry is None:
                raise SignerRefused("SSH approval request was not found or has expired")
            if entry["status"] != "pending":
                raise SignerRefused(f"SSH approval request is already finalized (status={entry['status']})")
            if int(entry["request_expires_at"]) < now:
                entry["status"] = "expired"
                entry["finalized_at"] = now
                entry["otp_verifier"] = None
                entry["otp_salt"] = None
                entry["otp_used"] = True
                raise SignerRefused("SSH approval request has expired")
            if not secrets.compare_digest(entry["payload_sha256"], expected_digest):
                raise SignerRefused("SSH approval digest does not match the immutable pending intent")
            if entry.get("otp_verifier") is not None or entry.get("otp_used"):
                raise SignerRefused("an approval code has already been issued for this request")

            code = f"{secrets.randbelow(100_000_000):08d}"
            salt = secrets.token_bytes(16)
            code_expires = min(now + SSH_CODE_TTL, int(entry["request_expires_at"]))
            entry["otp_salt"] = salt
            entry["otp_verifier"] = self._otp_hmac(request_id, entry["payload_sha256"], salt, code)
            entry["otp_issued_at"] = now
            entry["otp_expires_at"] = code_expires
            entry["otp_attempts"] = 0
            entry["otp_used"] = False
            entry["approver"] = issuer_clean
            entry["peer_uid"] = int(peer_uid)
            entry["peer_pid"] = int(peer_pid)
            grant = entry["grant"]
            self._append_audit(
                "ssh_code_issued",
                request_id=request_id,
                operation=grant["operation"],
                run_id=grant["run_id"],
                release_id=grant["release_id"],
                issuer=issuer_clean,
                peer_uid=int(peer_uid),
                peer_pid=int(peer_pid),
                code_expires_at=code_expires,
            )
            return {
                "issued": True,
                "request_id": request_id,
                "code": code,
                "operation": grant["operation"],
                "release_id": grant["release_id"],
                "run_id": grant["run_id"],
                "expires_at": code_expires,
                "ttl_seconds": max(0, code_expires - now),
            }

    def ssh_submit_code(self, request_id: str, code: str) -> dict:
        """Web-socket action: verify 8-digit OTP, approve request, and mint single-use signed grant."""
        if "ssh" not in self.enabled_methods:
            raise SignerRefused("SSH server-administrator approval is disabled by root policy")
        if not self.admin_socket_active and not self.test_mode:
            raise SignerRefused("SSH approval admin socket is not active")
        if not isinstance(request_id, str) or not REQUEST_ID_RE.fullmatch(request_id):
            raise SignerRefused("SSH approval request ID is invalid")
        clean_code = str(code or "").strip()
        if not SSH_CODE_RE.fullmatch(clean_code):
            raise SignerRefused("approval code must be an 8-digit numeric string")
        now = int(time.time())

        with self.lock:
            self._prune_ssh_pending_locked(now)
            entry = self.ssh_pending.get(request_id)
            if entry is None:
                raise SignerRefused("SSH approval request was not found or has expired")
            if entry["status"] != "pending":
                raise SignerRefused(f"SSH approval request is not pending (status={entry['status']})")
            if int(entry["request_expires_at"]) < now:
                entry["status"] = "expired"
                entry["finalized_at"] = now
                entry["otp_verifier"] = None
                entry["otp_salt"] = None
                entry["otp_used"] = True
                raise SignerRefused("SSH approval request has expired")
            if entry.get("otp_verifier") is None or entry.get("otp_salt") is None:
                raise SignerRefused("no approval code has been issued for this request yet")
            if entry.get("otp_used"):
                raise SignerRefused("approval code has already been used or invalidated")
            if int(entry.get("otp_expires_at") or 0) < now:
                entry["status"] = "expired"
                entry["finalized_at"] = now
                entry["otp_verifier"] = None
                entry["otp_salt"] = None
                entry["otp_used"] = True
                raise SignerRefused("approval code has expired")
            if int(entry.get("otp_attempts") or 0) >= SSH_CODE_MAX_ATTEMPTS:
                entry["status"] = "rejected"
                entry["finalized_at"] = now
                entry["reject_reason"] = "maximum approval code attempts exceeded"
                entry["otp_verifier"] = None
                entry["otp_salt"] = None
                entry["otp_used"] = True
                raise SignerRefused("maximum approval code attempts exceeded; create a new request")

            expected_verifier = self._otp_hmac(request_id, entry["payload_sha256"], entry["otp_salt"], clean_code)
            if not hmac.compare_digest(expected_verifier, entry["otp_verifier"]):
                entry["otp_attempts"] = int(entry.get("otp_attempts") or 0) + 1
                remaining = max(0, SSH_CODE_MAX_ATTEMPTS - entry["otp_attempts"])
                if remaining == 0:
                    entry["status"] = "rejected"
                    entry["finalized_at"] = now
                    entry["reject_reason"] = "maximum approval code attempts exceeded"
                    entry["otp_verifier"] = None
                    entry["otp_salt"] = None
                    entry["otp_used"] = True
                    self._append_audit(
                        "ssh_code_locked",
                        request_id=request_id,
                        run_id=entry["grant"]["run_id"],
                        operation=entry["grant"]["operation"],
                        attempts=entry["otp_attempts"],
                    )
                    raise SignerRefused("maximum approval code attempts exceeded; create a new request")
                self._append_audit(
                    "ssh_code_rejected",
                    request_id=request_id,
                    run_id=entry["grant"]["run_id"],
                    operation=entry["grant"]["operation"],
                    attempts=entry["otp_attempts"],
                )
                raise SignerRefused(f"invalid approval code ({remaining} attempts remaining)")

            # Verified: atomically consume OTP and mint single-use signed grant
            entry["otp_used"] = True
            entry["otp_verifier"] = None
            entry["otp_salt"] = None

            self._verify_signing_key_trust()
            self._check_grant_dir()
            payload = entry["payload"]
            grant = json.loads(payload.decode("ascii"), object_pairs_hook=_unique_json)
            if not self._valid_grant_dict(grant):
                raise SignerRefused("pending owner grant payload is invalid")
            if not self._grant_identity_matches(grant):
                raise SignerRefused("pending owner grant host or repository identity differs")
            if int(grant["expires_at"]) < now or not 0 < int(grant["expires_at"]) - int(grant["issued_at"]) <= MAX_GRANT_AGE:
                entry["status"] = "expired"
                entry["finalized_at"] = now
                raise SignerRefused("pending owner grant has expired")

            final = self.grant_dir / (grant["run_id"] + ".json")
            if final.exists() or final.is_symlink():
                raise SignerRefused("owner grant for this run ID already exists")

            signature = self._sign_payload(payload)
            self._write_grant(grant["run_id"], payload, signature)
            try:
                self._append_audit(
                    "ssh_code_verified",
                    request_id=request_id,
                    operation=grant["operation"],
                    run_id=grant["run_id"],
                    release_id=grant["release_id"],
                    target_sha=grant["target_sha"],
                )
            except Exception:
                try:
                    final.unlink()
                except OSError:
                    pass
                raise
            entry["status"] = "approved"
            entry["approved_at"] = now
            return {
                "approved": True,
                "approval_method": "ssh",
                "request_id": request_id,
                "operation": grant["operation"],
                "run_id": grant["run_id"],
                "release_id": grant["release_id"],
                "target_sha": grant["target_sha"],
                "expires_at": grant["expires_at"],
                "approved_at": now,
            }

    def ssh_approve(
        self,
        request_id: str,
        *,
        expected_digest: str,
        approver: str = "",
        peer_uid: int = 0,
        peer_pid: int = 0,
    ) -> dict:
        """Root-admin-socket action: approve a pending SSH request and mint the signed grant."""
        if "ssh" not in self.enabled_methods:
            raise SignerRefused("SSH server-administrator approval is disabled by root policy")
        if self.require_ssh_otp:
            raise SignerRefused("legacy direct SSH approval is disabled when one-time code (OTP) approval is required; use issue-code")
        if peer_uid != self.admin_uid:
            raise SignerRefused("only root may approve SSH owner authorization requests")
        if not isinstance(request_id, str) or not REQUEST_ID_RE.fullmatch(request_id):
            raise SignerRefused("SSH approval request ID is invalid")
        if not isinstance(expected_digest, str) or not SHA256_RE.fullmatch(expected_digest):
            raise SignerRefused("expected_digest must be the exact SHA-256 of the inspected intent")
        now = int(time.time())
        approver_clean = _sanitize_text(approver, 120) or f"uid:{peer_uid}"

        with self.lock:
            self._prune_ssh_pending_locked(now)
            entry = self.ssh_pending.get(request_id)
            if entry is None:
                raise SignerRefused("SSH approval request was not found or has expired")
            if entry["status"] != "pending":
                raise SignerRefused(f"SSH approval request is already finalized (status={entry['status']})")
            if int(entry["request_expires_at"]) < now:
                entry["status"] = "expired"
                entry["finalized_at"] = now
                raise SignerRefused("SSH approval request has expired")
            if not secrets.compare_digest(entry["payload_sha256"], expected_digest):
                raise SignerRefused("SSH approval digest does not match the immutable pending intent")

            self._verify_signing_key_trust()
            self._check_grant_dir()
            payload = entry["payload"]
            grant = json.loads(payload.decode("ascii"), object_pairs_hook=_unique_json)
            if not self._valid_grant_dict(grant):
                raise SignerRefused("pending owner grant payload is invalid")
            if not self._grant_identity_matches(grant):
                raise SignerRefused("pending owner grant host or repository identity differs")
            if int(grant["expires_at"]) < now or not 0 < int(grant["expires_at"]) - int(grant["issued_at"]) <= MAX_GRANT_AGE:
                entry["status"] = "expired"
                entry["finalized_at"] = now
                raise SignerRefused("pending owner grant has expired")

            final = self.grant_dir / (grant["run_id"] + ".json")
            if final.exists() or final.is_symlink():
                raise SignerRefused("owner grant for this run ID already exists")

            signature = self._sign_payload(payload)
            self._write_grant(grant["run_id"], payload, signature)
            try:
                self._append_audit(
                    "ssh_request_approved",
                    request_id=request_id,
                    operation=grant["operation"],
                    run_id=grant["run_id"],
                    release_id=grant["release_id"],
                    source_sha=grant["source_sha"],
                    target_sha=grant["target_sha"],
                    approver=approver_clean,
                    peer_uid=int(peer_uid),
                    peer_pid=int(peer_pid),
                )
            except Exception:
                try:
                    final.unlink()
                except OSError:
                    pass
                raise
            entry["status"] = "approved"
            entry["approved_at"] = now
            entry["approver"] = approver_clean
            entry["peer_uid"] = int(peer_uid)
            entry["peer_pid"] = int(peer_pid)
            return {
                "approved": True,
                "approval_method": "ssh",
                "request_id": request_id,
                "operation": grant["operation"],
                "run_id": grant["run_id"],
                "release_id": grant["release_id"],
                "target_sha": grant["target_sha"],
                "expires_at": grant["expires_at"],
                "approved_at": now,
            }

    def ssh_reject(self, request_id: str, *, reason: str = "", approver: str = "", peer_uid: int = 0, peer_pid: int = 0) -> dict:
        """Root-admin-socket action: explicitly reject a pending SSH approval request."""
        if peer_uid != self.admin_uid:
            raise SignerRefused("only root may reject SSH owner authorization requests")
        if not isinstance(request_id, str) or not REQUEST_ID_RE.fullmatch(request_id):
            raise SignerRefused("SSH approval request ID is invalid")
        now = int(time.time())
        reason_clean = _sanitize_text(reason, 200) or "rejected by server administrator"
        approver_clean = _sanitize_text(approver, 120) or f"uid:{peer_uid}"

        with self.lock:
            self._prune_ssh_pending_locked(now)
            entry = self.ssh_pending.get(request_id)
            if entry is None:
                raise SignerRefused("SSH approval request was not found or has expired")
            if entry["status"] != "pending":
                raise SignerRefused(f"SSH approval request is already finalized (status={entry['status']})")
            entry["status"] = "rejected"
            entry["finalized_at"] = now
            entry["reject_reason"] = reason_clean
            entry["otp_verifier"] = None
            entry["otp_salt"] = None
            entry["otp_used"] = True
            entry["approver"] = approver_clean
            self._append_audit(
                "ssh_request_rejected",
                request_id=request_id,
                run_id=entry["grant"]["run_id"],
                operation=entry["grant"]["operation"],
                approver=approver_clean,
                peer_uid=int(peer_uid),
                reason=reason_clean,
            )
            return {"rejected": True, "request_id": request_id, "status": "rejected"}

    def status(self) -> dict:
        self._verify_signing_key_trust()
        self._check_grant_dir()
        credentials = self._load_credentials()
        webauthn_enabled = "webauthn" in self.enabled_methods
        webauthn_ready = webauthn_enabled and bool(credentials)
        ssh_enabled = "ssh" in self.enabled_methods
        ssh_ready = ssh_enabled and (self.admin_socket_active or self.test_mode)
        return {
            "ready": bool(ssh_ready or webauthn_ready),
            "credential_count": len(credentials),
            "rp_id": self.rp_id,
            "origin": self.origin,
            "signer_principal": PRINCIPAL,
            "enabled_methods": list(self.enabled_methods),
            "default_method": self.default_method,
            "ssh_enabled": ssh_enabled,
            "ssh_ready": ssh_ready,
            "require_ssh_otp": self.require_ssh_otp,
            "webauthn_enabled": webauthn_enabled,
            "webauthn_ready": webauthn_ready,
        }

    def handle(self, request: dict) -> dict:
        """Web-socket dispatcher: strictly refuses all root-admin approval actions."""
        if not isinstance(request, dict) or not isinstance(request.get("action"), str):
            raise SignerRefused("invalid owner signer request")
        action = request["action"]
        if action in ADMIN_ONLY_ACTIONS:
            raise SignerRefused("action is only permitted on the root-privileged admin socket")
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
        if action == "ssh_begin" and set(request).issubset({"action", "intent", "actor", "note"}) and "intent" in request:
            return self.ssh_begin(
                request["intent"],
                actor=str(request.get("actor") or ""),
                note=str(request.get("note") or ""),
            )
        if action == "ssh_status" and set(request) == {"action", "request_id"}:
            return self.ssh_status(request["request_id"])
        if action == "ssh_cancel" and set(request) == {"action", "request_id"}:
            return self.ssh_cancel(request["request_id"])
        if action == "ssh_submit_code" and set(request) == {"action", "request_id", "code"}:
            return self.ssh_submit_code(request["request_id"], request["code"])
        if action == "ssh_consume" and set(request) == {"action", "request_id"}:
            return self.ssh_consume(request["request_id"])
        raise SignerRefused("owner signer action or request fields are not allowed")

    def handle_admin(self, request: dict, *, peer_uid: int, peer_pid: int) -> dict:
        """Root-admin-socket dispatcher: requires kernel-verified root peer identity."""
        if not self.test_mode and peer_uid != self.admin_uid:
            raise SignerRefused("only root may call the owner signer admin socket")
        if not isinstance(request, dict) or not isinstance(request.get("action"), str):
            raise SignerRefused("invalid owner signer admin request")
        action = request["action"]
        if action == "admin_status" and set(request) == {"action"}:
            data = self.status()
            data["pending_ssh_count"] = self.ssh_list()["count"]
            data["admin_socket_active"] = bool(self.admin_socket_active or self.test_mode)
            return data
        if action == "ssh_list" and set(request) == {"action"}:
            return self.ssh_list()
        if action == "ssh_inspect" and set(request) == {"action", "request_id"}:
            return self.ssh_inspect(request["request_id"])
        if action == "ssh_issue_code" and set(request).issubset({"action", "request_id", "expected_digest", "issuer"}) and {"request_id", "expected_digest"}.issubset(set(request)):
            return self.ssh_issue_code(
                request["request_id"],
                expected_digest=request["expected_digest"],
                issuer=str(request.get("issuer") or ""),
                peer_uid=peer_uid,
                peer_pid=peer_pid,
            )
        if action == "ssh_approve" and set(request).issubset({"action", "request_id", "expected_digest", "approver"}) and {"request_id", "expected_digest"}.issubset(set(request)):
            return self.ssh_approve(
                request["request_id"],
                expected_digest=request["expected_digest"],
                approver=str(request.get("approver") or ""),
                peer_uid=peer_uid,
                peer_pid=peer_pid,
            )
        if action == "ssh_reject" and set(request).issubset({"action", "request_id", "reason", "approver"}) and "request_id" in request:
            return self.ssh_reject(
                request["request_id"],
                reason=str(request.get("reason") or ""),
                approver=str(request.get("approver") or ""),
                peer_uid=peer_uid,
                peer_pid=peer_pid,
            )
        raise SignerRefused("owner signer admin action or request fields are not allowed")


def _read_peercred(sock: socket.socket) -> tuple[int, int, int]:
    if not hasattr(socket, "SO_PEERCRED"):
        raise SignerRefused("peer credential verification is unavailable")
    raw = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
    pid, uid, gid = struct.unpack("3i", raw)
    return pid, uid, gid


class _SignerRequestHandler(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(10)
        try:
            is_worker_peer = False
            if not self.server.signer.test_mode or self.server.enforce_peercred:
                _pid, uid, _gid = _read_peercred(self.request)
                expected_uid = self.server.expected_uid if self.server.expected_uid is not None else self.server.signer.app_uid
                worker_uid = self.server.worker_uid if self.server.worker_uid is not None else self.server.signer.worker_uid
                if expected_uid is not None and uid == expected_uid:
                    is_worker_peer = False
                elif worker_uid is not None and uid == worker_uid:
                    is_worker_peer = True
                else:
                    raise SignerRefused("only the Django application account may call the owner signer")
            raw = self.rfile.readline(MAX_REQUEST_BYTES + 1)
            if len(raw) > MAX_REQUEST_BYTES or not raw.endswith(b"\n"):
                raise SignerRefused("owner signer request is too large or incomplete")
            request = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_json)
            if is_worker_peer and (not isinstance(request, dict) or set(request) != {"action"} or request.get("action") != "status"):
                raise SignerRefused("worker account may only query owner signer status")
            result = self.server.signer.handle(request)
            response = {"ok": True, "data": result}
        except Exception as exc:
            message = str(exc) if isinstance(exc, (SignerRefused, W.WebAuthnError)) else "owner signer request failed"
            response = {"ok": False, "error": message[:240]}
        self.wfile.write(_canonical_json(response) + b"\n")
        self.wfile.flush()


class _AdminRequestHandler(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(10)
        try:
            pid, uid = 0, self.server.signer.admin_uid
            if not self.server.signer.test_mode or self.server.enforce_peercred:
                pid, uid, _gid = _read_peercred(self.request)
                expected_uid = self.server.expected_uid if self.server.expected_uid is not None else self.server.signer.admin_uid
                if uid != expected_uid:
                    raise SignerRefused("only root may call the owner signer admin socket")
            raw = self.rfile.readline(MAX_REQUEST_BYTES + 1)
            if len(raw) > MAX_REQUEST_BYTES or not raw.endswith(b"\n"):
                raise SignerRefused("owner signer admin request is too large or incomplete")
            request = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_json)
            result = self.server.signer.handle_admin(request, peer_uid=uid, peer_pid=pid)
            response = {"ok": True, "data": result}
        except Exception as exc:
            message = str(exc) if isinstance(exc, (SignerRefused, W.WebAuthnError)) else "owner signer admin request failed"
            response = {"ok": False, "error": message[:240]}
        self.wfile.write(_canonical_json(response) + b"\n")
        self.wfile.flush()


class _UnixServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64

    def __init__(
        self,
        socket_path: str,
        signer: OwnerSigner,
        *,
        enforce_peercred: bool = False,
        expected_uid: int | None = None,
        worker_uid: int | None = None,
    ):
        self.signer = signer
        self.enforce_peercred = enforce_peercred
        self.expected_uid = expected_uid
        self.worker_uid = worker_uid
        super().__init__(socket_path, _SignerRequestHandler)


class _AdminUnixServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64

    def __init__(self, socket_path: str, signer: OwnerSigner, *, enforce_peercred: bool = False, expected_uid: int | None = None):
        self.signer = signer
        self.enforce_peercred = enforce_peercred
        self.expected_uid = expected_uid
        super().__init__(socket_path, _AdminRequestHandler)


def _build_default_signer(test_mode: bool = False) -> OwnerSigner:
    methods, default_method = parse_auth_policy(
        os.environ.get("RASTISI_OWNER_AUTH_METHODS"),
        os.environ.get("RASTISI_OWNER_AUTH_DEFAULT_METHOD"),
    )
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
        worker_uid=pwd.getpwnam("rastisi-ops").pw_uid if not test_mode else None,
        deploy_gid=grp.getgrnam("rastisi-deploy").gr_gid if not test_mode else os.getgid(),
        admin_uid=0,
        enabled_methods=methods,
        default_method=default_method,
        require_ssh_otp=os.environ.get("RASTISI_OWNER_SSH_REQUIRE_OTP", "1").strip().lower() not in ("0", "false", "no", "off"),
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


def _prepare_socket_path(socket_path: Path, *, expected_dir_mode: int, tighten_dir_mode: int | None = None, test_mode: bool = False) -> None:
    if socket_path.parent.is_symlink() or not socket_path.parent.is_dir():
        raise SignerRefused(f"systemd runtime directory for {socket_path} is missing or unsafe")
    if not test_mode:
        parent_info = socket_path.parent.stat()
        if parent_info.st_uid != os.geteuid():
            raise SignerRefused(f"owner signer runtime directory {socket_path.parent} ownership is unsafe")
        if tighten_dir_mode is not None:
            os.chmod(socket_path.parent, tighten_dir_mode)
            parent_info = socket_path.parent.stat()
        if stat.S_IMODE(parent_info.st_mode) != expected_dir_mode:
            raise SignerRefused(f"owner signer runtime directory {socket_path.parent} mode is unsafe")
    if socket_path.exists() or socket_path.is_symlink():
        if socket_path.is_symlink() or not stat.S_ISSOCK(socket_path.lstat().st_mode):
            raise SignerRefused(f"refusing to replace a non-socket signer path: {socket_path}")
        socket_path.unlink()


def serve() -> None:
    signer = _build_default_signer()
    signer._verify_signing_key_trust()
    signer._check_grant_dir()

    socket_path = Path(os.environ.get("RASTISI_OWNER_SIGNER_SOCKET", DEFAULT_WEB_SOCKET))
    admin_socket_path = Path(os.environ.get("RASTISI_OWNER_SIGNER_ADMIN_SOCKET", DEFAULT_ADMIN_SOCKET))

    _prepare_socket_path(socket_path, expected_dir_mode=0o750, test_mode=signer.test_mode)
    web_server = _UnixServer(str(socket_path), signer)
    app_gid = grp.getgrnam("rastisi").gr_gid
    os.chown(socket_path, os.geteuid(), app_gid)
    os.chmod(socket_path, 0o660)

    admin_server: _AdminUnixServer | None = None
    admin_thread: threading.Thread | None = None
    if "ssh" in signer.enabled_methods:
        # Tighten admin runtime dir to 0700 BEFORE binding so web/worker/deploy can never traverse it.
        _prepare_socket_path(admin_socket_path, expected_dir_mode=0o700, tighten_dir_mode=0o700, test_mode=signer.test_mode)
        admin_server = _AdminUnixServer(str(admin_socket_path), signer)
        os.chmod(admin_socket_path, 0o600)
        signer.admin_socket_active = True
        admin_thread = threading.Thread(
            target=admin_server.serve_forever,
            kwargs={"poll_interval": 0.5},
            name="owner-signer-admin",
            daemon=True,
        )
        admin_thread.start()

    if not signer._load_credentials() and "ssh" not in signer.enabled_methods:
        print(
            "Owner signer is running with WebAuthn-only policy and no enrolled authenticator; "
            "release authorization remains unavailable.",
            file=sys.stderr,
        )

    def _shutdown(_signum, _frame):
        threading.Thread(target=web_server.shutdown, daemon=True).start()
        if admin_server is not None:
            threading.Thread(target=admin_server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    try:
        web_server.serve_forever(poll_interval=0.5)
    finally:
        if admin_server is not None:
            admin_server.shutdown()
            admin_server.server_close()
            if admin_thread is not None:
                admin_thread.join(timeout=3)
            try:
                admin_socket_path.unlink()
            except FileNotFoundError:
                pass
        web_server.server_close()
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
