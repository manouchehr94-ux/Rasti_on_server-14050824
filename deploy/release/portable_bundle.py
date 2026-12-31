#!/usr/bin/env python3
"""Cryptographically verified Portable Release Bundle producer and offline verifier.

Standard library only (Python 3.9+, Linux/Windows compatible for verification/packaging;
root-controlled trust checks enforced on POSIX servers).

Security model:
- Asymmetric Ed25519 SSH signatures (``ssh-keygen -Y sign`` / ``ssh-keygen -Y verify``)
  with strict namespace domain separation (``rastisi-ci-release-receipt-v1``) and
  optional KRL key revocation (``-r``).
- Trust policy and public keys live ONLY in a root-controlled directory on the server
  (default ``/etc/rastisi/portable-release-trust``), completely outside the Django app,
  writable DB, and uploaded bundle. Keys supplied inside a bundle are never trusted.
- HMAC shared secrets, laptop-signed receipts, and unsigned JSON+SHA256 are strictly
  refused as CI authenticity proof.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
RECEIPT_PURPOSE = "rastisi-portable-release-receipt-v1"
SSH_NAMESPACE = "rastisi-ci-release-receipt-v1"
SSH_PRINCIPAL = "rastisi-ci-release-signer"

DEFAULT_TRUST_DIR = Path("/etc/rastisi/portable-release-trust")
TRUST_POLICY_FILENAME = "trust_policy.json"
ALLOWED_SIGNERS_FILENAME = "ci_receipt_allowed_signers"
REVOKED_KEYS_FILENAME = "revoked_keys.krl"

ALLOWED_BUNDLE_MEMBERS = frozenset({
    "release.tar.gz",
    "final-receipt.json",
    "final-receipt.sig",
    "migration-report.json",
})
ALLOWED_ISSUER_PROVIDERS = frozenset({
    "github_actions_env_ed25519",
})

# Exact mandatory CI jobs matching .github/workflows/release-candidate.yml + .github/workflows/ci.yml (CI Policy Gate).
# No trust policy may drop any baseline job; a 2-job policy (Plan + Build only) is unconditionally rejected.
BASELINE_REQUIRED_CI_JOBS: tuple[str, ...] = (
    "Plan (validate input, show what would change)",
    "Build the artifact",
    "Tests for exactly this commit / Classify changes and check documentation",
    "Tests for exactly this commit / Complete source and test reference files",
    "Tests for exactly this commit / One production dependency lock for every job",
    "Tests for exactly this commit / Static checks, tooling tests, secret scan, dependency audit",
    "Tests for exactly this commit / Tests (fast tier, SQLite)",
    "Tests for exactly this commit / Tests (tenant and storefront tier, SQLite)",
    "Tests for exactly this commit / Tests (security + finance tiers, PostgreSQL 16 and Redis)",
    "Tests for exactly this commit / Migrations (classification, upgrade path from production, N-1 code on N schema)",
    "Tests for exactly this commit / Release system rehearsal (real app, Gunicorn, PostgreSQL, Redis, restic)",
    "Tests for exactly this commit / CI Policy Gate",
)
TOOLING_MAJOR_RE = re.compile(r"^(\d+)(?:-[A-Za-z0-9._-]+)?$")
FORBIDDEN_ISSUER_PROVIDERS = frozenset({
    "hmac",
    "laptop",
    "laptop_receipt",
    "unsigned",
    "local",
})

MAX_BUNDLE_BYTES = 512 * 1024 * 1024        # 512 MiB hard upper bound
MAX_RECEIPT_BYTES = 128 * 1024              # 128 KiB
MAX_SIG_BYTES = 16 * 1024                   # 16 KiB
MAX_MIGRATION_REPORT_BYTES = 512 * 1024     # 512 KiB
MAX_TRUST_POLICY_BYTES = 64 * 1024          # 64 KiB
MAX_EXPANSION_RATIO = 25                    # Guard against zip bombs
DEFAULT_MAX_RECEIPT_AGE_SECONDS = 72 * 3600
DEFAULT_MAX_CLOCK_SKEW_SECONDS = 300

SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
NONCE_RE = re.compile(r"^[0-9a-fA-F_-]{16,128}$")
KEY_ID_RE = re.compile(r"^[A-Za-z0-9._-]{4,80}$")
SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
ISO_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

RECEIPT_KEYS = frozenset({
    "schema_version",
    "purpose",
    "bundle_id",
    "issuer_provider",
    "key_id",
    "policy_id",
    "policy_version",
    "policy_epoch",
    "policy_digest",
    "repository_id",
    "repository_slug",
    "main_ref",
    "workflow_path",
    "workflow_ref",
    "workflow_sha",
    "source_sha",
    "target_sha",
    "tree_sha",
    "source_is_ancestor",
    "main_head_sha",
    "main_observed_at",
    "run_id",
    "run_attempt",
    "request_id",
    "artifact_id",
    "artifact_name",
    "artifact_sha256",
    "artifact_size_bytes",
    "manifest_sha256",
    "lock_sha256",
    "migration_report_sha256",
    "migration_level",
    "rollback_safe",
    "new_migrations",
    "tooling_version_required",
    "expected_jobs",
    "jobs",
    "issued_at",
    "expires_at",
    "nonce",
})

TRUST_POLICY_KEYS = frozenset({
    "schema_version",
    "policy_id",
    "policy_version",
    "policy_epoch",
    "trusted_repository_id",
    "allowed_workflow_paths",
    "allowed_issuer_providers",
    "allowed_key_ids",
    "revoked_key_ids",
    "required_jobs",
    "max_receipt_age_seconds",
    "max_clock_skew_seconds",
    "trust_snapshot_issued_at",
    "trust_snapshot_expires_at",
})


class PortableBundleRefused(ValueError):
    """Raised when a portable release bundle, receipt, or trust root fails verification."""


def _unique_json_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise PortableBundleRefused(f"duplicate JSON key rejected: {key!r}")
        result[key] = value
    return result


def loads_strict_json(raw: bytes, *, max_bytes: int, label: str) -> dict[str, Any]:
    if len(raw) > max_bytes:
        raise PortableBundleRefused(f"{label} exceeds maximum allowed size ({max_bytes} bytes)")
    try:
        text = raw.decode("utf-8")
        obj = json.loads(text, object_pairs_hook=_unique_json_pairs)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PortableBundleRefused(f"{label} is not valid UTF-8 JSON: {exc}") from None
    if not isinstance(obj, dict):
        raise PortableBundleRefused(f"{label} must be a JSON object")
    return obj


def canonical_json_bytes(obj: dict[str, Any]) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def compute_policy_digest(
    *,
    policy_id: str,
    policy_version: int,
    required_jobs: list[str],
    allowed_workflow_paths: list[str],
) -> str:
    payload = {
        "policy_id": str(policy_id),
        "policy_version": int(policy_version),
        "required_jobs": sorted(set(str(j).strip() for j in required_jobs if str(j).strip())),
        "allowed_workflow_paths": sorted(set(str(w).strip() for w in allowed_workflow_paths if str(w).strip())),
    }
    return sha256_bytes(canonical_json_bytes(payload))


def _is_test_trust_mode() -> bool:
    return (
        os.environ.get("RASTISI_PORTABLE_TRUST_TEST") == "1"
        and os.environ.get("RASTISI_ALLOW_ROOT_FOR_TESTS") == "1"
    )


def _read_regular_bounded(path: Path, *, max_bytes: int, label: str) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    if hasattr(os, "O_NONBLOCK"):
        flags |= os.O_NONBLOCK
    try:
        fd = os.open(str(path), flags)
    except OSError as exc:
        raise PortableBundleRefused(f"{label} cannot be opened safely: {exc}") from None
    with os.fdopen(fd, "rb") as fh:
        info = os.fstat(fh.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise PortableBundleRefused(f"{label} must be a regular file")
        data = fh.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise PortableBundleRefused(f"{label} exceeds size limit ({max_bytes} bytes)")
    return data


def _check_root_controlled_path(path: Path, *, test_mode: bool, label: str) -> None:
    if os.name != "posix":
        if not path.exists():
            raise PortableBundleRefused(f"{label} is missing")
        return
    if path.is_symlink() or not path.exists():
        raise PortableBundleRefused(f"{label} is missing or a symlink")
    if path.resolve() != path:
        raise PortableBundleRefused(f"{label} contains a symlinked ancestor")
    if test_mode:
        expected_uid = os.geteuid()
        for node in (path, path.parent):
            info = node.stat()
            if info.st_uid != expected_uid or (info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)):
                raise PortableBundleRefused(f"{label} test path {node} has unsafe ownership or permissions")
    else:
        for node in (path, *path.parents):
            info = node.stat()
            if info.st_uid != 0:
                raise PortableBundleRefused(f"{label} ancestor {node} is not root-owned")
            if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
                raise PortableBundleRefused(f"{label} ancestor {node} is group/world writable")


def load_trust_policy(
    trust_dir: Path | None = None,
    *,
    now: float | None = None,
) -> tuple[dict[str, Any], Path, Path | None]:
    """Load and validate the root-controlled trust policy and allowed_signers file."""
    tdir = Path(trust_dir) if trust_dir is not None else Path(os.environ.get("RASTISI_PORTABLE_TRUST_DIR") or DEFAULT_TRUST_DIR)
    test_mode = _is_test_trust_mode()
    if not test_mode and tdir != DEFAULT_TRUST_DIR and os.environ.get("RASTISI_PORTABLE_TRUST_DIR"):
        env_dir = Path(os.environ["RASTISI_PORTABLE_TRUST_DIR"])
        if tdir != env_dir:
            raise PortableBundleRefused("untrusted override of portable trust directory")

    _check_root_controlled_path(tdir, test_mode=test_mode, label="portable trust directory")
    policy_path = tdir / TRUST_POLICY_FILENAME
    signers_path = tdir / ALLOWED_SIGNERS_FILENAME
    krl_path = tdir / REVOKED_KEYS_FILENAME

    _check_root_controlled_path(policy_path, test_mode=test_mode, label="trust_policy.json")
    _check_root_controlled_path(signers_path, test_mode=test_mode, label="ci_receipt_allowed_signers")
    if krl_path.exists() or krl_path.is_symlink():
        _check_root_controlled_path(krl_path, test_mode=test_mode, label="revoked_keys.krl")
    else:
        krl_path = None

    raw = _read_regular_bounded(policy_path, max_bytes=MAX_TRUST_POLICY_BYTES, label="trust_policy.json")
    policy = loads_strict_json(raw, max_bytes=MAX_TRUST_POLICY_BYTES, label="trust_policy.json")
    if set(policy) != TRUST_POLICY_KEYS:
        raise PortableBundleRefused("trust_policy.json schema keys are invalid")
    if type(policy["schema_version"]) is not int or policy["schema_version"] != SCHEMA_VERSION:
        raise PortableBundleRefused("unsupported trust_policy.json schema_version")
    if type(policy["policy_version"]) is not int or policy["policy_version"] <= 0:
        raise PortableBundleRefused("invalid trust_policy policy_version")
    if type(policy["policy_epoch"]) is not int or policy["policy_epoch"] <= 0:
        raise PortableBundleRefused("invalid trust_policy policy_epoch")
    if type(policy["trusted_repository_id"]) is not int or policy["trusted_repository_id"] <= 0:
        raise PortableBundleRefused("invalid trusted_repository_id in trust_policy.json")
    if not isinstance(policy["policy_id"], str) or not policy["policy_id"].strip():
        raise PortableBundleRefused("invalid policy_id in trust_policy.json")

    for list_key in ("allowed_workflow_paths", "allowed_issuer_providers", "allowed_key_ids", "required_jobs"):
        val = policy[list_key]
        if not isinstance(val, list) or not val or not all(isinstance(x, str) and x.strip() for x in val):
            raise PortableBundleRefused(f"trust_policy.{list_key} must be a non-empty list of strings")
    if not isinstance(policy["revoked_key_ids"], list) or not all(isinstance(x, str) for x in policy["revoked_key_ids"]):
        raise PortableBundleRefused("trust_policy.revoked_key_ids must be a list of strings")

    missing_baseline = sorted(set(BASELINE_REQUIRED_CI_JOBS) - set(policy["required_jobs"]))
    if missing_baseline:
        raise PortableBundleRefused(
            f"trust_policy.required_jobs is missing mandatory CI Policy Gate jobs: {', '.join(missing_baseline[:6])}"
        )

    for provider in policy["allowed_issuer_providers"]:
        if provider in FORBIDDEN_ISSUER_PROVIDERS or provider not in ALLOWED_ISSUER_PROVIDERS:
            raise PortableBundleRefused(f"forbidden or unsupported issuer provider in trust policy: {provider!r}")

    max_age = policy["max_receipt_age_seconds"]
    skew = policy["max_clock_skew_seconds"]
    if type(max_age) is not int or not 60 <= max_age <= 30 * 86400:
        raise PortableBundleRefused("invalid max_receipt_age_seconds in trust policy")
    if type(skew) is not int or not 0 <= skew <= 900:
        raise PortableBundleRefused("invalid max_clock_skew_seconds in trust policy")

    snap_issued = policy["trust_snapshot_issued_at"]
    snap_expires = policy["trust_snapshot_expires_at"]
    moment = time.time() if now is None else float(now)
    if type(snap_issued) is not int or type(snap_expires) is not int or snap_expires <= snap_issued:
        raise PortableBundleRefused("invalid trust snapshot timestamps")
    if moment > snap_expires:
        raise PortableBundleRefused("portable trust snapshot has expired; refresh root trust policy before releasing")
    if snap_issued > moment + skew:
        raise PortableBundleRefused("portable trust snapshot is future-dated")

    signers_bytes = _read_regular_bounded(signers_path, max_bytes=32768, label="ci_receipt_allowed_signers")
    if not signers_bytes.strip():
        raise PortableBundleRefused("ci_receipt_allowed_signers is empty")

    return policy, signers_path, krl_path


def _inspect_release_tarball_digests(tar_source: bytes | Path | str | Any) -> dict[str, Any]:
    """Safely inspect release.tar.gz via streaming without loading the whole tarball into RAM.

    Verifies there are no path traversal entries or symlinks on critical metadata files,
    and returns the SHA-256 digests of ``release-manifest.json``, ``requirements.lock``,
    and ``migration-report.json`` (if present inside the tarball).
    """
    digests: dict[str, Any] = {}
    targets = {
        "release-manifest.json": "manifest_sha256",
        "requirements.lock": "lock_sha256",
        "migration-report.json": "tar_migration_report_sha256",
    }
    try:
        if isinstance(tar_source, (bytes, bytearray)):
            cm = tarfile.open(fileobj=io.BytesIO(tar_source), mode="r|gz")
        elif isinstance(tar_source, (str, Path)):
            cm = tarfile.open(name=str(tar_source), mode="r|gz")
        else:
            cm = tarfile.open(fileobj=tar_source, mode="r|gz")
        with cm as tf:
            for member in tf:
                name = member.name.lstrip("./")
                if member.name.startswith("/") or ".." in Path(member.name).parts:
                    raise PortableBundleRefused(f"unsafe path in release.tar.gz: {member.name!r}")
                if name in targets:
                    if not member.isfile():
                        raise PortableBundleRefused(f"expected regular file {name} in release.tar.gz")
                    if member.size > 16 * 1024 * 1024:
                        raise PortableBundleRefused(f"metadata file {name} inside release.tar.gz is oversized")
                    extracted = tf.extractfile(member)
                    if extracted is None:
                        raise PortableBundleRefused(f"could not read {name} from release.tar.gz")
                    raw_member = extracted.read()
                    digests[targets[name]] = sha256_bytes(raw_member)
                    if name == "release-manifest.json":
                        digests["_manifest_obj"] = loads_strict_json(
                            raw_member, max_bytes=16 * 1024 * 1024, label="release-manifest.json"
                        )
    except PortableBundleRefused:
        raise
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise PortableBundleRefused(f"release.tar.gz is corrupt or unreadable: {exc}") from None

    if "manifest_sha256" not in digests or "lock_sha256" not in digests:
        raise PortableBundleRefused("release.tar.gz is missing release-manifest.json or requirements.lock")
    return digests


def get_installed_tooling_version() -> str:
    """Return the installed host TOOLING_VERSION string (fail-closed if unreadable)."""
    env_override = (os.environ.get("RASTISI_HOST_TOOLING_VERSION") or "").strip()
    if env_override and _is_test_trust_mode():
        return env_override
    for candidate in (Path("/usr/local/lib/rastisi/TOOLING_VERSION"), Path(__file__).resolve().parent / "TOOLING_VERSION"):
        if candidate.is_file():
            val = candidate.read_text(encoding="utf-8").strip()
            if val:
                return val
    return ""


def parse_tooling_major(version_str: str) -> int:
    m = TOOLING_MAJOR_RE.fullmatch((version_str or "").strip())
    if not m:
        raise PortableBundleRefused(f"invalid tooling version format: {version_str!r}")
    return int(m.group(1))


def signer_principal_for_key(key_id: str) -> str:
    """Bind each key_id to a distinct OpenSSH allowed_signers principal."""
    return f"{SSH_PRINCIPAL}:{key_id}"


def _ssh_keygen_environment() -> dict[str, str] | None:
    """Keep the Windows runtime environment; retain the restricted POSIX environment."""
    if sys.platform == "win32":
        # Native OpenSSH requires Windows runtime variables (e.g. SystemRoot).
        # The laptop is not a trusted signer; production retains the POSIX allowlist.
        return None
    return {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}


def _verify_ssh_signature(
    payload_bytes: bytes,
    signature_bytes: bytes,
    *,
    signers_path: Path,
    krl_path: Path | None = None,
    key_id: str = "",
    principal: str = SSH_PRINCIPAL,
    namespace: str = SSH_NAMESPACE,
) -> None:
    effective_principal = signer_principal_for_key(key_id) if key_id else principal
    ssh_keygen = shutil.which("ssh-keygen") or "/usr/bin/ssh-keygen"
    with tempfile.TemporaryDirectory(prefix="rastisi-ci-verify-") as tmp:
        sig_path = Path(tmp) / "receipt.sig"
        sig_path.write_bytes(signature_bytes)
        cmd = [
            ssh_keygen, "-Y", "verify",
            "-f", str(signers_path),
            "-I", effective_principal,
            "-n", namespace,
            "-s", str(sig_path),
        ]
        if krl_path is not None:
            cmd += ["-r", str(krl_path)]
        try:
            proc = subprocess.run(
                cmd,
                input=payload_bytes,
                capture_output=True,
                timeout=15,
                env=_ssh_keygen_environment(),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise PortableBundleRefused(f"signature verification tool failed: {exc}") from None
        if proc.returncode != 0:
            raise PortableBundleRefused("cryptographic CI receipt signature is invalid or untrusted")


def sign_receipt_bytes(
    payload_bytes: bytes,
    *,
    private_key_path: Path,
    namespace: str = SSH_NAMESPACE,
) -> bytes:
    """Sign canonical receipt bytes using OpenSSH Ed25519 (for CI signer or isolated tests)."""
    ssh_keygen = shutil.which("ssh-keygen") or "/usr/bin/ssh-keygen"
    with tempfile.TemporaryDirectory(prefix="rastisi-ci-sign-") as tmp:
        data_file = Path(tmp) / "final-receipt.json"
        data_file.write_bytes(payload_bytes)
        proc = subprocess.run(
            [ssh_keygen, "-Y", "sign", "-f", str(private_key_path), "-n", namespace, str(data_file)],
            capture_output=True,
            timeout=15,
            env=_ssh_keygen_environment(),
        )
        if proc.returncode != 0:
            raise PortableBundleRefused(
                f"ssh-keygen sign failed: {(proc.stderr or proc.stdout).decode('utf-8', 'replace')[:200]}"
            )
        return Path(str(data_file) + ".sig").read_bytes()


def validate_receipt_payload(
    receipt: dict[str, Any],
    *,
    policy: dict[str, Any],
    expected_source_sha: str | None = None,
    expected_target_sha: str | None = None,
    host_tooling_version: str | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Strictly validate receipt schema, policy alignment, required jobs, and freshness."""
    if not isinstance(receipt, dict) or set(receipt) != RECEIPT_KEYS:
        extra = sorted(set(receipt) - RECEIPT_KEYS) if isinstance(receipt, dict) else []
        missing = sorted(RECEIPT_KEYS - set(receipt)) if isinstance(receipt, dict) else []
        raise PortableBundleRefused(
            f"receipt schema keys invalid (missing={missing[:5]}, extra={extra[:5]})"
        )

    if type(receipt["schema_version"]) is not int or receipt["schema_version"] != SCHEMA_VERSION:
        raise PortableBundleRefused("unsupported receipt schema_version")
    if receipt["purpose"] != RECEIPT_PURPOSE:
        raise PortableBundleRefused("receipt domain separation purpose mismatch")
    if not isinstance(receipt["bundle_id"], str) or not NONCE_RE.fullmatch(receipt["bundle_id"]):
        raise PortableBundleRefused("invalid receipt bundle_id")

    provider = receipt["issuer_provider"]
    if (
        not isinstance(provider, str)
        or provider in FORBIDDEN_ISSUER_PROVIDERS
        or provider not in policy["allowed_issuer_providers"]
    ):
        raise PortableBundleRefused(f"receipt issuer_provider is not trusted: {provider!r}")

    key_id = receipt["key_id"]
    if not isinstance(key_id, str) or not KEY_ID_RE.fullmatch(key_id):
        raise PortableBundleRefused("invalid receipt key_id")
    if key_id in set(policy["revoked_key_ids"]):
        raise PortableBundleRefused(f"receipt signing key {key_id!r} has been revoked")
    if key_id not in set(policy["allowed_key_ids"]):
        raise PortableBundleRefused(f"receipt signing key {key_id!r} is not in trusted key list")

    if receipt["policy_id"] != policy["policy_id"] or type(receipt["policy_version"]) is not int or receipt["policy_version"] < policy["policy_version"]:
        raise PortableBundleRefused("receipt policy_id or policy_version does not satisfy server trust policy (downgrade rejected)")
    if type(receipt["policy_epoch"]) is not int or receipt["policy_epoch"] < policy["policy_epoch"]:
        raise PortableBundleRefused("receipt policy_epoch is older than server trust policy_epoch (downgrade rejected)")
    missing_baseline = sorted(set(BASELINE_REQUIRED_CI_JOBS) - set(policy["required_jobs"]))
    if missing_baseline:
        raise PortableBundleRefused("policy required_jobs is incomplete against CI Policy Gate baseline")

    expected_policy_digest = compute_policy_digest(
        policy_id=policy["policy_id"],
        policy_version=receipt["policy_version"],
        required_jobs=policy["required_jobs"],
        allowed_workflow_paths=policy["allowed_workflow_paths"],
    )
    if receipt["policy_digest"] != expected_policy_digest:
        raise PortableBundleRefused("receipt policy_digest does not match server required-jobs policy")

    if type(receipt["repository_id"]) is not int or receipt["repository_id"] != policy["trusted_repository_id"]:
        raise PortableBundleRefused("receipt repository_id does not match server trusted_repository_id")
    if not isinstance(receipt["repository_slug"], str) or not SLUG_RE.fullmatch(receipt["repository_slug"]):
        raise PortableBundleRefused("invalid receipt repository_slug")
    if receipt["main_ref"] != "refs/heads/main":
        raise PortableBundleRefused("portable release receipt must originate from refs/heads/main")
    if receipt["workflow_path"] not in set(policy["allowed_workflow_paths"]):
        raise PortableBundleRefused(f"receipt workflow_path is not allowed: {receipt['workflow_path']!r}")
    expected_wf_ref = f"{receipt['repository_slug']}/{receipt['workflow_path']}@{receipt['main_ref']}"
    if not isinstance(receipt["workflow_ref"], str) or receipt["workflow_ref"] != expected_wf_ref:
        raise PortableBundleRefused(
            f"receipt workflow_ref mismatch (expected {expected_wf_ref!r}, got {receipt['workflow_ref']!r})"
        )
    if not isinstance(receipt["workflow_sha"], str) or not SHA40_RE.fullmatch(receipt["workflow_sha"]):
        raise PortableBundleRefused("invalid receipt workflow_sha")

    for sha_field in ("source_sha", "target_sha", "tree_sha", "main_head_sha"):
        if not isinstance(receipt[sha_field], str) or not SHA40_RE.fullmatch(receipt[sha_field]):
            raise PortableBundleRefused(f"invalid 40-hex {sha_field} in receipt")
    if receipt["main_head_sha"] != receipt["target_sha"]:
        raise PortableBundleRefused("receipt main_head_sha must exactly match target_sha")
    if receipt["workflow_sha"] != receipt["main_head_sha"]:
        raise PortableBundleRefused("receipt workflow_sha must match verified main_head_sha")
    if receipt["source_sha"] == receipt["target_sha"]:
        raise PortableBundleRefused("source_sha and target_sha must differ")
    if receipt["source_is_ancestor"] is not True:
        raise PortableBundleRefused("source_sha must be a verified ancestor of target_sha for online portable release")
    if not isinstance(receipt["main_observed_at"], str) or not ISO_UTC_RE.fullmatch(receipt["main_observed_at"]):
        raise PortableBundleRefused("invalid main_observed_at timestamp")

    if expected_source_sha and receipt["source_sha"] != expected_source_sha.strip().lower():
        raise PortableBundleRefused("receipt source_sha does not match active server release SHA")
    if expected_target_sha and receipt["target_sha"] != expected_target_sha.strip().lower():
        raise PortableBundleRefused("receipt target_sha does not match expected target SHA")

    if type(receipt["run_id"]) is not int or receipt["run_id"] <= 0:
        raise PortableBundleRefused("invalid receipt run_id")
    if type(receipt["run_attempt"]) is not int or receipt["run_attempt"] <= 0:
        raise PortableBundleRefused("invalid receipt run_attempt")
    if receipt["request_id"] != "" and (not isinstance(receipt["request_id"], str) or not UUID_RE.fullmatch(receipt["request_id"])):
        raise PortableBundleRefused("invalid receipt request_id")

    if type(receipt["artifact_id"]) is not int or receipt["artifact_id"] <= 0:
        raise PortableBundleRefused("invalid receipt artifact_id")
    if receipt["artifact_name"] != f"release-{receipt['target_sha']}":
        raise PortableBundleRefused("receipt artifact_name does not match target_sha")
    for digest_field in ("artifact_sha256", "manifest_sha256", "lock_sha256", "migration_report_sha256"):
        if not isinstance(receipt[digest_field], str) or not SHA256_RE.fullmatch(receipt[digest_field]):
            raise PortableBundleRefused(f"invalid 64-hex {digest_field} in receipt")
    if type(receipt["artifact_size_bytes"]) is not int or not 0 < receipt["artifact_size_bytes"] <= MAX_BUNDLE_BYTES:
        raise PortableBundleRefused("invalid artifact_size_bytes in receipt")

    if receipt["migration_level"] not in ("NONE", "ADDITIVE"):
        raise PortableBundleRefused(
            f"migration_level {receipt['migration_level']!r} is blocked from online portable release"
        )
    if type(receipt["rollback_safe"]) is not bool:
        raise PortableBundleRefused("invalid rollback_safe boolean in receipt")
    if not isinstance(receipt["new_migrations"], list) or not all(isinstance(m, str) for m in receipt["new_migrations"]):
        raise PortableBundleRefused("invalid new_migrations list in receipt")
    if not isinstance(receipt["tooling_version_required"], str) or not receipt["tooling_version_required"].strip():
        raise PortableBundleRefused("missing tooling_version_required in receipt")
    req_major = parse_tooling_major(receipt["tooling_version_required"])
    installed_ver = host_tooling_version if host_tooling_version is not None else get_installed_tooling_version()
    if not installed_ver:
        raise PortableBundleRefused("cannot determine installed host TOOLING_VERSION")
    installed_major = parse_tooling_major(installed_ver)
    if req_major > installed_major:
        raise PortableBundleRefused(
            f"release requires host tooling >= {req_major} ({receipt['tooling_version_required']}), "
            f"but host has {installed_ver}"
        )

    # Verify required CI jobs strictly (no missing, no duplicates, no failed/skipped/cancelled, exact attempt)
    required_jobs = list(policy["required_jobs"])
    if not isinstance(receipt["expected_jobs"], list) or set(receipt["expected_jobs"]) != set(required_jobs):
        raise PortableBundleRefused("receipt expected_jobs does not match server required_jobs policy")
    jobs = receipt["jobs"]
    if not isinstance(jobs, list) or not jobs:
        raise PortableBundleRefused("receipt contains no CI job results")

    seen_names: set[str] = set()
    for item in jobs:
        if not isinstance(item, dict) or set(item) != {"id", "run_id", "name", "status", "conclusion", "attempt"}:
            raise PortableBundleRefused("malformed CI job entry in receipt")
        if type(item["run_id"]) is not int or item["run_id"] != receipt["run_id"]:
            raise PortableBundleRefused(f"CI job run_id mismatch for {item.get('name')!r}")
        jname = item["name"]
        if not isinstance(jname, str) or not jname.strip():
            raise PortableBundleRefused("empty CI job name in receipt")
        if jname in seen_names:
            raise PortableBundleRefused(f"duplicate CI job entry rejected: {jname!r}")
        seen_names.add(jname)
        if type(item["id"]) is not int or item["id"] <= 0:
            raise PortableBundleRefused(f"invalid CI job id for {jname!r}")
        if type(item["attempt"]) is not int or item["attempt"] != receipt["run_attempt"]:
            raise PortableBundleRefused(f"CI job attempt mismatch for {jname!r}")
        if item["status"] != "completed" or item["conclusion"] != "success":
            raise PortableBundleRefused(
                f"CI job {jname!r} did not succeed (status={item['status']!r}, conclusion={item['conclusion']!r})"
            )

    missing_jobs = sorted(set(required_jobs) - seen_names)
    if missing_jobs:
        raise PortableBundleRefused(f"required CI jobs missing from receipt: {', '.join(missing_jobs[:8])}")

    # Freshness & clock skew
    issued_at = receipt["issued_at"]
    expires_at = receipt["expires_at"]
    moment = time.time() if now is None else float(now)
    skew = int(policy["max_clock_skew_seconds"])
    max_age = int(policy["max_receipt_age_seconds"])
    if type(issued_at) is not int or type(expires_at) is not int:
        raise PortableBundleRefused("invalid receipt issued_at or expires_at")
    if not 0 < (expires_at - issued_at) <= max_age:
        raise PortableBundleRefused("receipt validity window exceeds trust policy max_receipt_age_seconds")
    if issued_at > moment + skew:
        raise PortableBundleRefused("receipt issued_at is in the future")
    if moment > expires_at:
        raise PortableBundleRefused("portable release receipt has expired")
    if not isinstance(receipt["nonce"], str) or not NONCE_RE.fullmatch(receipt["nonce"]):
        raise PortableBundleRefused("invalid receipt nonce")

    return receipt


def _validate_zip_member_name(name: str) -> None:
    if not name or name.startswith("/") or name.startswith("\\") or "\\" in name or ":" in name:
        raise PortableBundleRefused(f"unsafe bundle member path: {name!r}")
    if ".." in Path(name).parts or "/" in name:
        raise PortableBundleRefused(f"nested or traversal path rejected in bundle: {name!r}")
    if name not in ALLOWED_BUNDLE_MEMBERS:
        raise PortableBundleRefused(f"unexpected file in portable bundle: {name!r}")


def verify_portable_bundle(
    bundle_path: Path,
    *,
    trust_dir: Path | None = None,
    expected_source_sha: str | None = None,
    expected_target_sha: str | None = None,
    host_tooling_version: str | None = None,
    now: float | None = None,
    extract_tar_to: Path | None = None,
) -> dict[str, Any]:
    """Independently verify a portable release bundle against root-controlled trust anchors.

    Never trusts filenames, DB fields, or keys inside the archive.
    If ``extract_tar_to`` is supplied, atomically writes the verified ``release.tar.gz`` bytes
    only AFTER every cryptographic and integrity check succeeds.
    """
    bpath = Path(bundle_path)
    policy, signers_path, krl_path = load_trust_policy(trust_dir, now=now)

    # Open bundle safely without following symlinks
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(str(bpath), flags)
    except OSError as exc:
        raise PortableBundleRefused(f"portable bundle cannot be opened: {exc}") from None

    with os.fdopen(fd, "rb") as fh, tempfile.TemporaryFile() as snapshot:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise PortableBundleRefused("portable bundle must be a regular file")
        if st.st_size <= 0 or st.st_size > MAX_BUNDLE_BYTES:
            raise PortableBundleRefused("portable bundle size is outside allowed bounds")
        if shutil.disk_usage(tempfile.gettempdir()).free < st.st_size + (16 << 20):
            raise PortableBundleRefused("insufficient free disk space for private verification snapshot")
        hasher = hashlib.sha256()
        copied = 0
        for block in iter(lambda: fh.read(1 << 20), b""):
            copied += len(block)
            if copied > MAX_BUNDLE_BYTES or copied > st.st_size:
                raise PortableBundleRefused("portable bundle exceeded declared size")
            snapshot.write(block)
            hasher.update(block)
        if copied != st.st_size:
            raise PortableBundleRefused("portable bundle size changed during snapshot")
        bundle_sha256 = hasher.hexdigest()
        snapshot.flush()

        try:
            zf = zipfile.ZipFile(snapshot, "r")
        except zipfile.BadZipFile as exc:
            raise PortableBundleRefused(f"portable bundle is not a valid ZIP archive: {exc}") from None

        with zf:
            infos = zf.infolist()
            if len(infos) != len(ALLOWED_BUNDLE_MEMBERS):
                raise PortableBundleRefused(
                    f"portable bundle must contain exactly {len(ALLOWED_BUNDLE_MEMBERS)} files (got {len(infos)})"
                )
            seen_exact: set[str] = set()
            seen_lower: set[str] = set()
            total_uncompressed = 0
            for info in infos:
                _validate_zip_member_name(info.filename)
                if info.filename in seen_exact or info.filename.lower() in seen_lower:
                    raise PortableBundleRefused(f"duplicate or colliding bundle entry: {info.filename!r}")
                seen_exact.add(info.filename)
                seen_lower.add(info.filename.lower())
                # Reject symlinks / special Unix file types encoded in external_attr
                unix_mode = (info.external_attr >> 16) & 0xFFFF
                if unix_mode and stat.S_IFMT(unix_mode) not in (0, stat.S_IFREG):
                    raise PortableBundleRefused(f"non-regular member type rejected in bundle: {info.filename!r}")
                if info.flag_bits & 1 or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    raise PortableBundleRefused("encrypted or unsupported ZIP member")
                if info.file_size < 0 or info.compress_size < 0:
                    raise PortableBundleRefused(f"invalid member size in bundle: {info.filename!r}")
                total_uncompressed += info.file_size
                if info.compress_size > 0 and info.file_size > info.compress_size * MAX_EXPANSION_RATIO and info.file_size > 1024 * 1024:
                    raise PortableBundleRefused(f"archive bomb expansion ratio rejected on {info.filename!r}")
            if seen_exact != ALLOWED_BUNDLE_MEMBERS:
                raise PortableBundleRefused("portable bundle is missing required allowlisted files")
            if total_uncompressed > MAX_BUNDLE_BYTES:
                raise PortableBundleRefused("portable bundle uncompressed total exceeds hard limit")

            for name, limit in (("final-receipt.json", MAX_RECEIPT_BYTES),
                                ("final-receipt.sig", MAX_SIG_BYTES),
                                ("migration-report.json", MAX_MIGRATION_REPORT_BYTES)):
                if zf.getinfo(name).file_size > limit:
                    raise PortableBundleRefused(f"{name} exceeds size limit")
            receipt_bytes = zf.read("final-receipt.json")
            sig_bytes = zf.read("final-receipt.sig")
            mig_bytes = zf.read("migration-report.json")
            # Stream-hash release.tar.gz to keep peak RAM bounded even for 400+ MiB bundles
            tar_hasher = hashlib.sha256()
            actual_tar_size = 0
            with zf.open("release.tar.gz", "r") as ztar:
                while True:
                    chunk = ztar.read(1 << 20)
                    if not chunk:
                        break
                    actual_tar_size += len(chunk)
                    if actual_tar_size > MAX_BUNDLE_BYTES:
                        raise PortableBundleRefused("release.tar.gz streamed size exceeds hard limit")
                    tar_hasher.update(chunk)
            actual_tar_sha = tar_hasher.hexdigest()

        if len(receipt_bytes) > MAX_RECEIPT_BYTES:
            raise PortableBundleRefused("final-receipt.json exceeds size limit")
        if len(sig_bytes) > MAX_SIG_BYTES or not sig_bytes.strip():
            raise PortableBundleRefused("final-receipt.sig is missing or oversized")
        if len(mig_bytes) > MAX_MIGRATION_REPORT_BYTES:
            raise PortableBundleRefused("migration-report.json exceeds size limit")

        # 1. Strictly parse canonical receipt to extract claimed key_id, then cryptographically verify
        #    that the signature was produced by THAT EXACT key_id principal (and not revoked in KRL/policy).
        receipt = loads_strict_json(receipt_bytes, max_bytes=MAX_RECEIPT_BYTES, label="final-receipt.json")
        if canonical_json_bytes(receipt) != receipt_bytes.rstrip(b"\n"):
            # Require canonical bytes to eliminate parser differential attacks
            raise PortableBundleRefused("final-receipt.json is not canonically serialized")
        claimed_key_id = receipt.get("key_id")
        if not isinstance(claimed_key_id, str) or not KEY_ID_RE.fullmatch(claimed_key_id):
            raise PortableBundleRefused("invalid receipt key_id")
        if claimed_key_id in set(policy["revoked_key_ids"]):
            raise PortableBundleRefused(f"receipt signing key {claimed_key_id!r} has been revoked")
        if claimed_key_id not in set(policy["allowed_key_ids"]):
            raise PortableBundleRefused(f"receipt signing key {claimed_key_id!r} is not in trusted key list")

        _verify_ssh_signature(
            receipt_bytes,
            sig_bytes,
            signers_path=signers_path,
            krl_path=krl_path,
            key_id=claimed_key_id,
        )

        # 2. Validate full receipt payload against root trust policy
        validate_receipt_payload(
            receipt,
            policy=policy,
            expected_source_sha=expected_source_sha,
            expected_target_sha=expected_target_sha,
            host_tooling_version=host_tooling_version,
            now=now,
        )

        # 3. Cross-bind migration-report.json
        actual_mig_sha = sha256_bytes(mig_bytes)
        if actual_mig_sha != receipt["migration_report_sha256"]:
            raise PortableBundleRefused("migration-report.json digest does not match signed receipt")
        mig_obj = loads_strict_json(mig_bytes, max_bytes=MAX_MIGRATION_REPORT_BYTES, label="migration-report.json")
        if (
            str(mig_obj.get("level") or "").upper() != receipt["migration_level"]
            or str(mig_obj.get("from_sha") or "").lower() != receipt["source_sha"]
            or str(mig_obj.get("to_sha") or "").lower() != receipt["target_sha"]
            or bool(mig_obj.get("rollback_safe", False)) != receipt["rollback_safe"]
        ):
            raise PortableBundleRefused("migration-report.json contents conflict with signed receipt")

        # 4. Cross-bind release.tar.gz + internal manifest & lock digests (streamed from ZIP)
        if actual_tar_size != receipt["artifact_size_bytes"]:
            raise PortableBundleRefused("release.tar.gz size does not match signed receipt")
        if actual_tar_sha != receipt["artifact_sha256"]:
            raise PortableBundleRefused("release.tar.gz SHA-256 does not match signed receipt")

        with zipfile.ZipFile(snapshot, "r") as zf_inspect:
            with zf_inspect.open("release.tar.gz", "r") as ztar_stream:
                inner_digests = _inspect_release_tarball_digests(ztar_stream)
        if inner_digests["manifest_sha256"] != receipt["manifest_sha256"]:
            raise PortableBundleRefused("release-manifest.json inside release.tar.gz does not match signed receipt")
        if inner_digests["lock_sha256"] != receipt["lock_sha256"]:
            raise PortableBundleRefused("requirements.lock inside release.tar.gz does not match signed receipt")
        if inner_digests.get("tar_migration_report_sha256") and inner_digests["tar_migration_report_sha256"] != actual_mig_sha:
            raise PortableBundleRefused("migration-report.json inside release.tar.gz differs from bundle migration-report.json")
        manifest_obj = inner_digests.get("_manifest_obj") or {}
        if str(manifest_obj.get("sha") or "").lower() != receipt["target_sha"]:
            raise PortableBundleRefused("release-manifest.json sha does not match signed receipt target_sha")
        if manifest_obj.get("tree_sha") and str(manifest_obj.get("tree_sha")).lower() != receipt["tree_sha"]:
            raise PortableBundleRefused("release-manifest.json tree_sha does not match signed receipt tree_sha")
        if manifest_obj.get("from_sha") and str(manifest_obj.get("from_sha")).lower() != receipt["source_sha"]:
            raise PortableBundleRefused("release-manifest.json from_sha does not match signed receipt source_sha")
        if manifest_obj.get("lock_sha256") and str(manifest_obj.get("lock_sha256")).lower() != receipt["lock_sha256"]:
            raise PortableBundleRefused("release-manifest.json lock_sha256 does not match signed receipt lock_sha256")
        m_mig = manifest_obj.get("migration_report")
        if isinstance(m_mig, dict):
            if (
                str(m_mig.get("level") or "").upper() != receipt["migration_level"]
                or bool(m_mig.get("rollback_safe", False)) != receipt["rollback_safe"]
                or list(m_mig.get("new_migrations") or []) != receipt["new_migrations"]
            ):
                raise PortableBundleRefused("release-manifest.json migration_report conflicts with signed receipt")

        if extract_tar_to is not None:
            dest = Path(extract_tar_to)
            dest.parent.mkdir(parents=True, exist_ok=True)
            free_bytes = shutil.disk_usage(dest.parent).free
            if free_bytes < actual_tar_size + (16 * 1024 * 1024):
                raise PortableBundleRefused("insufficient free disk space to extract verified release.tar.gz")
            fd_out, tmp_name = tempfile.mkstemp(prefix=".portable-tar-", dir=str(dest.parent))
            try:
                extract_hasher = hashlib.sha256()
                written = 0
                with os.fdopen(fd_out, "wb") as out_fh, zipfile.ZipFile(snapshot, "r") as zf_ext, zf_ext.open("release.tar.gz", "r") as src_fh:
                    while True:
                        chunk = src_fh.read(1 << 20)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > actual_tar_size:
                            raise PortableBundleRefused("release.tar.gz grew during extraction (TOCTOU)")
                        extract_hasher.update(chunk)
                        out_fh.write(chunk)
                    out_fh.flush()
                    os.fsync(out_fh.fileno())
                if written != actual_tar_size or extract_hasher.hexdigest() != actual_tar_sha:
                    raise PortableBundleRefused("release.tar.gz checksum changed during extraction (TOCTOU)")
                os.chmod(tmp_name, 0o440)
                os.replace(tmp_name, dest)
            except Exception:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise

        return {
            "ok": True,
            "bundle_sha256": bundle_sha256,
            "receipt_sha256": sha256_bytes(receipt_bytes),
            "policy_epoch": int(policy["policy_epoch"]),
            "trust_snapshot_issued_at": int(policy["trust_snapshot_issued_at"]),
            "trust_snapshot_expires_at": int(policy["trust_snapshot_expires_at"]),
            "receipt": receipt,
            "migration_report": mig_obj,
            "receipt_bytes": receipt_bytes,
            "signature_bytes": sig_bytes,
        }


def build_and_package_portable_bundle(
    *,
    tar_path: Path,
    migration_report_path: Path,
    jobs: list[dict[str, Any]],
    required_jobs: list[str],
    allowed_workflow_paths: list[str],
    private_key_path: Path,
    output_path: Path,
    repository_id: int,
    repository_slug: str,
    source_sha: str,
    target_sha: str,
    tree_sha: str,
    main_head_sha: str,
    main_observed_at: str,
    source_is_ancestor: bool,
    workflow_path: str,
    workflow_ref: str,
    workflow_sha: str,
    run_id: int,
    run_attempt: int,
    tooling_version_required: str,
    key_id: str,
    artifact_id: int = 1,
    policy_id: str = "rastisi-online-release-policy",
    policy_version: int = 1,
    policy_epoch: int = 1,
    issuer_provider: str = "github_actions_env_ed25519",
    request_id: str = "",
    ttl_seconds: int = DEFAULT_MAX_RECEIPT_AGE_SECONDS,
    now: int | None = None,
    skip_pre_sign_validation: bool = False,
) -> dict[str, Any]:
    """Construct canonical receipt, sign it with Ed25519, and write a strict allowlisted ZIP bundle."""
    tar_p = Path(tar_path)
    tar_size = tar_p.stat().st_size
    if tar_size <= 0 or tar_size > MAX_BUNDLE_BYTES:
        raise PortableBundleRefused(f"release.tar.gz size out of bounds: {tar_size}")
    tar_sha256 = sha256_file(tar_p)
    mig_bytes = Path(migration_report_path).read_bytes()
    mig_obj = loads_strict_json(mig_bytes, max_bytes=MAX_MIGRATION_REPORT_BYTES, label="migration-report.json")
    inner_digests = _inspect_release_tarball_digests(tar_p)

    issued = int(time.time()) if now is None else int(now)
    expires = issued + int(ttl_seconds)
    policy_digest = compute_policy_digest(
        policy_id=policy_id,
        policy_version=policy_version,
        required_jobs=required_jobs,
        allowed_workflow_paths=allowed_workflow_paths,
    )
    receipt = {
        "schema_version": SCHEMA_VERSION,
        "purpose": RECEIPT_PURPOSE,
        "bundle_id": str(uuid.uuid4()),
        "issuer_provider": issuer_provider,
        "key_id": key_id,
        "policy_id": policy_id,
        "policy_version": int(policy_version),
        "policy_epoch": int(policy_epoch),
        "policy_digest": policy_digest,
        "repository_id": int(repository_id),
        "repository_slug": repository_slug.strip(),
        "main_ref": "refs/heads/main",
        "workflow_path": workflow_path.strip(),
        "workflow_ref": workflow_ref.strip(),
        "workflow_sha": workflow_sha.strip().lower(),
        "source_sha": source_sha.strip().lower(),
        "target_sha": target_sha.strip().lower(),
        "tree_sha": tree_sha.strip().lower(),
        "source_is_ancestor": bool(source_is_ancestor),
        "main_head_sha": main_head_sha.strip().lower(),
        "main_observed_at": main_observed_at.strip(),
        "run_id": int(run_id),
        "run_attempt": int(run_attempt),
        "request_id": request_id.strip(),
        "artifact_id": int(artifact_id),
        "artifact_name": f"release-{target_sha.strip().lower()}",
        "artifact_sha256": tar_sha256,
        "artifact_size_bytes": tar_size,
        "manifest_sha256": inner_digests["manifest_sha256"],
        "lock_sha256": inner_digests["lock_sha256"],
        "migration_report_sha256": sha256_bytes(mig_bytes),
        "migration_level": str(mig_obj.get("level") or "").upper(),
        "rollback_safe": bool(mig_obj.get("rollback_safe", False)),
        "new_migrations": list(mig_obj.get("new_migrations") or []),
        "tooling_version_required": tooling_version_required.strip(),
        "expected_jobs": sorted(set(required_jobs)),
        "jobs": sorted(
            [
                {
                    "id": int(j["id"]),
                    "run_id": int(j.get("run_id", run_id)),
                    "name": str(j["name"]),
                    "status": str(j["status"]),
                    "conclusion": str(j["conclusion"]),
                    "attempt": int(j["attempt"]),
                }
                for j in jobs
            ],
            key=lambda x: x["name"],
        ),
        "issued_at": issued,
        "expires_at": expires,
        "nonce": uuid.uuid4().hex + uuid.uuid4().hex,
    }
    if not skip_pre_sign_validation:
        pre_policy = {
            "schema_version": SCHEMA_VERSION,
            "policy_id": policy_id,
            "policy_version": int(policy_version),
            "policy_epoch": int(policy_epoch),
            "trusted_repository_id": int(repository_id),
            "allowed_workflow_paths": list(allowed_workflow_paths),
            "allowed_issuer_providers": [issuer_provider],
            "allowed_key_ids": [key_id],
            "revoked_key_ids": [],
            "required_jobs": list(required_jobs),
            "max_receipt_age_seconds": max(int(ttl_seconds), 60),
            "max_clock_skew_seconds": DEFAULT_MAX_CLOCK_SKEW_SECONDS,
            "trust_snapshot_issued_at": issued - 60,
            "trust_snapshot_expires_at": expires + 3600,
        }
        validate_receipt_payload(
            receipt,
            policy=pre_policy,
            host_tooling_version=tooling_version_required.strip(),
            now=float(issued),
        )
    receipt_bytes = canonical_json_bytes(receipt)
    sig_bytes = sign_receipt_bytes(receipt_bytes, private_key_path=private_key_path)

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = out.with_suffix(out.suffix + ".tmp")
    with zipfile.ZipFile(tmp_out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(str(tar_p), arcname="release.tar.gz", compress_type=zipfile.ZIP_STORED)
        zf.writestr("final-receipt.json", receipt_bytes)
        zf.writestr("final-receipt.sig", sig_bytes)
        zf.writestr("migration-report.json", mig_bytes)
    os.replace(tmp_out, out)
    return {
        "ok": True,
        "output": str(out),
        "bundle_sha256": sha256_file(out),
        "receipt_sha256": sha256_bytes(receipt_bytes),
        "artifact_sha256": receipt["artifact_sha256"],
        "bundle_id": receipt["bundle_id"],
    }


def _cli_verify(args: argparse.Namespace) -> int:
    try:
        res = verify_portable_bundle(
            Path(args.bundle),
            trust_dir=Path(args.trust_dir) if args.trust_dir else None,
            expected_source_sha=args.expected_source_sha or None,
            expected_target_sha=args.expected_target_sha or None,
            extract_tar_to=Path(args.extract_tar) if args.extract_tar else None,
        )
    except PortableBundleRefused as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 2
    out = {
        "ok": True,
        "bundle_sha256": res["bundle_sha256"],
        "receipt_sha256": res["receipt_sha256"],
        "policy_epoch": res["policy_epoch"],
        "repository_id": res["receipt"]["repository_id"],
        "source_sha": res["receipt"]["source_sha"],
        "target_sha": res["receipt"]["target_sha"],
        "run_id": res["receipt"]["run_id"],
        "run_attempt": res["receipt"]["run_attempt"],
        "artifact_sha256": res["receipt"]["artifact_sha256"],
        "migration_level": res["receipt"]["migration_level"],
    }
    print(json.dumps(out, ensure_ascii=False, sort_keys=True))
    return 0


def _cli_package(args: argparse.Namespace) -> int:
    if args.policy_epoch <= 0 or args.artifact_id <= 0:
        raise PortableBundleRefused("--policy-epoch and --artifact-id must be positive integers")
    jobs = json.loads(Path(args.jobs_json).read_text(encoding="utf-8"))
    # The workflow passes an optional JSON array. Exact job names contain
    # commas, so splitting on commas corrupts the required policy.
    if not args.required_jobs.strip():
        required_jobs = list(BASELINE_REQUIRED_CI_JOBS)
    else:
        try:
            required_jobs = json.loads(args.required_jobs)
        except json.JSONDecodeError as exc:
            raise PortableBundleRefused("--required-jobs must be a JSON array of exact job names") from exc
        if (not isinstance(required_jobs, list) or not required_jobs
                or any(not isinstance(name, str) or not name or name != name.strip()
                       for name in required_jobs)
                or len(set(required_jobs)) != len(required_jobs)):
            raise PortableBundleRefused("--required-jobs must be a non-empty JSON array of unique exact job names")
    allowed_workflows = [s.strip() for s in args.allowed_workflows.split(",") if s.strip()]
    res = build_and_package_portable_bundle(
        tar_path=Path(args.tar),
        migration_report_path=Path(args.migration_report),
        jobs=jobs,
        required_jobs=required_jobs,
        allowed_workflow_paths=allowed_workflows,
        private_key_path=Path(args.signing_key),
        output_path=Path(args.output),
        repository_id=args.repo_id,
        repository_slug=args.repo_slug,
        source_sha=args.source_sha,
        target_sha=args.target_sha,
        tree_sha=args.tree_sha,
        main_head_sha=args.main_head_sha,
        main_observed_at=args.main_observed_at,
        source_is_ancestor=args.source_is_ancestor == "true",
        workflow_path=args.workflow_path,
        workflow_ref=args.workflow_ref,
        workflow_sha=args.workflow_sha,
        run_id=args.run_id,
        run_attempt=args.run_attempt,
        tooling_version_required=args.tooling_version,
        key_id=args.key_id,
        artifact_id=args.artifact_id,
        policy_id=args.policy_id,
        policy_version=args.policy_version,
        policy_epoch=args.policy_epoch,
        issuer_provider=args.issuer_provider,
        request_id=args.request_id,
        ttl_seconds=args.ttl_seconds,
    )
    print(json.dumps(res, ensure_ascii=False, sort_keys=True))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="RastiSi Portable Verified Release Bundle tool.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    pv = sub.add_parser("verify", help="Verify a portable release bundle offline.")
    pv.add_argument("--bundle", required=True)
    pv.add_argument("--trust-dir", default="")
    pv.add_argument("--expected-source-sha", default="")
    pv.add_argument("--expected-target-sha", default="")
    pv.add_argument("--extract-tar", default="")
    pv.set_defaults(func=_cli_verify)

    pp = sub.add_parser("package", help="Build and sign a portable release bundle (CI finalizer).")
    pp.add_argument("--tar", required=True)
    pp.add_argument("--migration-report", required=True)
    pp.add_argument("--jobs-json", required=True)
    pp.add_argument("--required-jobs", default="", help="JSON list of exact required job names; empty uses the mandatory baseline")
    pp.add_argument("--allowed-workflows", default=".github/workflows/release-candidate.yml")
    pp.add_argument("--signing-key", required=True)
    pp.add_argument("--output", required=True)
    pp.add_argument("--repo-id", type=int, required=True)
    pp.add_argument("--repo-slug", required=True)
    pp.add_argument("--source-sha", required=True)
    pp.add_argument("--target-sha", required=True)
    pp.add_argument("--tree-sha", required=True)
    pp.add_argument("--main-head-sha", required=True)
    pp.add_argument("--main-observed-at", required=True)
    pp.add_argument("--source-is-ancestor", choices=("true", "false"), required=True)
    pp.add_argument("--workflow-path", default=".github/workflows/release-candidate.yml")
    pp.add_argument("--workflow-ref", required=True)
    pp.add_argument("--workflow-sha", required=True)
    pp.add_argument("--run-id", type=int, required=True)
    pp.add_argument("--run-attempt", type=int, required=True)
    pp.add_argument("--tooling-version", required=True)
    pp.add_argument("--key-id", required=True)
    pp.add_argument("--policy-id", default="rastisi-online-release-policy")
    pp.add_argument("--policy-version", type=int, default=1)
    pp.add_argument("--policy-epoch", type=int, required=True)
    pp.add_argument("--artifact-id", type=int, required=True)
    pp.add_argument("--issuer-provider", default="github_actions_env_ed25519")
    pp.add_argument("--request-id", default="")
    pp.add_argument("--ttl-seconds", type=int, default=DEFAULT_MAX_RECEIPT_AGE_SECONDS)
    pp.set_defaults(func=_cli_package)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
