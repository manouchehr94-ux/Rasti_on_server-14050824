"""Independent, single-use owner authorization for the local Ops release path.

The application and worker never hold the signing key. A separately trusted
issuer must sign the exact operation. This module only verifies and consumes
grants; it is not an issuer. All consumption occurs under the deployment lock.
"""
import base64
import json
import os
import re
import stat
import grp
import pwd
import subprocess
import tempfile
import time
from pathlib import Path

import backup_evidence
import laptop_receipt
import rastisi_common as C

REPOSITORY = "manouchehr94-ux/Rasti_on_server-14050824"
SIGNERS = Path("/etc/rastisi/owner_release_allowed_signers")
GRANTS = Path("/var/lib/rastisi-owner-grants")
NAMESPACE = "rastisi-ops-release"
PRINCIPAL = "rastisi-owner"
MAX_AGE = 900
MAX_FILE = 32768
KEYS = frozenset({
    "schema", "repository", "host_id", "operation", "run_id", "release_id",
    "source_sha", "target_sha", "artifact_sha256", "ci_run_id", "migration_level",
    "backup_set_id", "manifest_sha256", "evidence_sha256", "issued_at", "expires_at",
})
KEYS_V2 = KEYS | frozenset({
    "repository_id", "ci_run_attempt", "receipt_sha256", "policy_epoch", "release_source",
})


def _trusted_repo_id_for(cfg, *, portable=False):
    raw_values = [v for v in (cfg.get("trusted_repository_id"), os.environ.get("RASTISI_TRUSTED_GITHUB_REPO_ID")) if v not in (None, "")]
    try:
        ids = {int(v) for v in raw_values}
        if len(ids) > 1 or any(v <= 0 for v in ids):
            raise ValueError("conflicting repository identity")
        if portable or C.resolve_release_source(cfg) == "portable_bundle":
            import portable_bundle as PB
            tdir = Path(cfg.get("portable_trust_dir")) if cfg.get("portable_trust_dir") else None
            policy, _, _ = PB.load_trust_policy(tdir)
            rid = int(policy["trusted_repository_id"])
            if ids and ids != {rid}:
                raise ValueError("repository identity conflicts with portable trust policy")
            return rid
        return next(iter(ids), None)
    except Exception:
        return None


class GrantRefused(ValueError):
    pass


def host_id():
    value = Path("/etc/machine-id").read_text(encoding="ascii").strip()
    if not re.fullmatch(r"[0-9a-f]{32}", value) or value == "0" * 32:
        raise GrantRefused("invalid local machine identity")
    return value


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise GrantRefused("duplicate JSON key in owner grant")
        result[key] = value
    return result


def read_bounded(path, limit=MAX_FILE, *, expected_uid=None, expected_gid=None):
    fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as fh:
        info = os.fstat(fh.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise GrantRefused("grant must be a regular file")
        if expected_uid is not None and expected_gid is not None:
            if (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (expected_uid, expected_gid, 0o640):
                raise GrantRefused("owner grant file ownership or permissions are unsafe")
        data = fh.read(limit + 1)
    if len(data) > limit:
        raise GrantRefused("owner grant is too large")
    return data


def paths_for(cfg):
    # The fake-sudo integration tests use real SSH signatures in a private
    # temporary sandbox. The production local bridge never forwards this
    # test-only environment variable or a caller-supplied config.
    if os.environ.get("RASTISI_OWNER_GRANT_TEST") == "1" and os.environ.get("RASTISI_ALLOW_ROOT_FOR_TESTS") == "1":
        root = cfg.base.parent.resolve()
        signers = root / "owner-allowed-signers"
        grants = root / "owner-grants"
        info = signers.lstat()
        parent = root.stat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o022 or parent.st_uid != os.geteuid()
                or parent.st_mode & 0o022 or signers.resolve() != signers):
            raise GrantRefused("unsafe test signer path")
        return signers, grants
    if not SIGNERS.is_file() or not laptop_receipt.signers_trusted(SIGNERS):
        raise GrantRefused("independent owner public key is not provisioned or trusted")
    if GRANTS.is_symlink() or not GRANTS.is_dir() or GRANTS.resolve() != GRANTS:
        raise GrantRefused("independent owner grant directory is missing or unsafe")
    try:
        signer_uid = pwd.getpwnam("rastisi-owner-signer").pw_uid
        deploy_gid = grp.getgrnam("rastisi-deploy").gr_gid
        info = GRANTS.stat()
        parent = GRANTS.parent.stat()
    except (OSError, KeyError):
        raise GrantRefused("owner grant directory ownership cannot be verified") from None
    if (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (signer_uid, deploy_gid, 0o2750) or not (info.st_mode & stat.S_ISGID):
        raise GrantRefused("owner grant directory ownership or permissions are unsafe")
    if parent.st_uid != 0 or parent.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise GrantRefused("owner grant directory parent is not root-controlled")
    return SIGNERS, GRANTS


def verified_payload(cfg, run_id, now=None):
    if not C.RUN_ID_RE.fullmatch(run_id or ""):
        raise GrantRefused("invalid owner grant run id")
    signers, grants = paths_for(cfg)
    test_mode = os.environ.get("RASTISI_OWNER_GRANT_TEST") == "1" and os.environ.get("RASTISI_ALLOW_ROOT_FOR_TESTS") == "1"
    try:
        if test_mode:
            grant_bytes = read_bounded(grants / (run_id + ".json"))
        else:
            expected_uid = pwd.getpwnam("rastisi-owner-signer").pw_uid
            expected_gid = grp.getgrnam("rastisi-deploy").gr_gid
            grant_bytes = read_bounded(grants / (run_id + ".json"), expected_uid=expected_uid, expected_gid=expected_gid)
        envelope = json.loads(grant_bytes, object_pairs_hook=unique_object)
        if not isinstance(envelope, dict) or set(envelope) != {"payload", "signature"}:
            raise GrantRefused("invalid owner grant envelope")
        payload = base64.b64decode(envelope["payload"], validate=True)
        signature = envelope["signature"].encode("ascii")
        if len(payload) > 16384 or len(signature) > 16384:
            raise GrantRefused("owner grant fields exceed size bounds")
        with tempfile.TemporaryDirectory(prefix="rastisi-owner-grant-") as tmp:
            sig = Path(tmp) / "grant.sig"
            sig.write_bytes(signature)
            result = subprocess.run(
                ["/usr/bin/ssh-keygen", "-Y", "verify", "-f", str(signers),
                 "-I", PRINCIPAL, "-n", NAMESPACE, "-s", str(sig)],
                input=payload, capture_output=True, timeout=15,
                env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
            )
        if result.returncode:
            raise GrantRefused("independent owner signature is invalid")
        grant = json.loads(payload, object_pairs_hook=unique_object)
        if not isinstance(grant, dict) or type(grant.get("schema")) is not int:
            raise GrantRefused("owner grant schema is invalid")
        schema = grant["schema"]
        try:
            release_source_cfg = C.resolve_release_source(cfg)
        except C.ConfigError as exc:
            raise GrantRefused(str(exc)) from None
        if schema == 1:
            if set(grant) != KEYS:
                raise GrantRefused("owner grant schema v1 keys are invalid")
            if release_source_cfg == "portable_bundle":
                raise GrantRefused("portable_bundle mode requires schema v2 owner grant bound to repository_id and receipt_sha256")
            expected_repo = (cfg.get("repository") or REPOSITORY).strip()
            if grant["repository"] != expected_repo or grant["host_id"] != host_id() or grant["run_id"] != run_id:
                raise GrantRefused("owner grant audience or run identity differs")
        elif schema == 2:
            if set(grant) != KEYS_V2:
                raise GrantRefused("owner grant schema v2 keys are invalid")
            if grant["host_id"] != host_id() or grant["run_id"] != run_id:
                raise GrantRefused("owner grant host or run identity differs")
            if type(grant["repository_id"]) is not int or grant["repository_id"] <= 0:
                raise GrantRefused("owner grant schema v2 requires a valid numeric repository_id")
            expected_repo_id = _trusted_repo_id_for(cfg, portable=grant["release_source"] == "portable_bundle")
            if (grant["release_source"] == "portable_bundle" and expected_repo_id is None) or (expected_repo_id is not None and grant["repository_id"] != expected_repo_id):
                raise GrantRefused("owner grant repository_id does not match trusted host anchor")
            if grant["release_source"] not in ("portable_bundle", "github_live"):
                raise GrantRefused("owner grant release_source is invalid")
            if release_source_cfg == "portable_bundle" and grant["release_source"] != "portable_bundle":
                raise GrantRefused("host requires portable_bundle release_source on owner grant")
        else:
            raise GrantRefused("unsupported owner grant schema version")
        issued, expires = grant["issued_at"], grant["expires_at"]
        moment = time.time() if now is None else now
        if (type(issued) is not int or type(expires) is not int
                or not 0 < expires - issued <= MAX_AGE
                or not issued <= moment <= expires):
            raise GrantRefused("independent owner authorization is expired or future-dated")
        return grant
    except GrantRefused:
        raise
    except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError) as exc:
        raise GrantRefused("independent owner grant missing or unreadable") from exc


def verify_and_consume(cfg, st, run_id, operation, release_id, *, source_sha="", target_sha="",
                       ci_run_id="", allow_migrations=False):
    """Verify the signed request against the real staged release and live state.

    The caller holds the same exclusive deployment lock used by backup and
    activation. A grant is consumed before any mutation, even on later failure.
    Neither the Django database nor its HMAC key is consulted.
    """
    grant = verified_payload(cfg, run_id)
    if operation not in ("activate", "rollback") or grant["operation"] != operation:
        raise GrantRefused("owner grant operation differs")
    if not C.RELEASE_ID_RE.fullmatch(release_id or "") or grant["release_id"] != release_id:
        raise GrantRefused("owner grant requires an exact release id")
    active = st.active()
    current_id = active.get("current", "")
    if not C.RELEASE_ID_RE.fullmatch(current_id or "") or current_id == release_id:
        raise GrantRefused("current or target release is invalid")
    if not cfg.current_link.is_symlink() or cfg.current_link.resolve() != (cfg.releases / current_id).resolve():
        raise GrantRefused("active state and current link differ")
    current = C.read_json(cfg.releases / current_id / "release.json", {})
    target = C.read_json(cfg.releases / release_id / "release.json", {})
    current_sha, desired_sha = current.get("sha", ""), target.get("sha", "")
    if (not C.SHA_RE.fullmatch(current_sha) or not C.SHA_RE.fullmatch(desired_sha)
            or active.get("sha") != current_sha or current_sha == desired_sha
            or grant["source_sha"] != current_sha or grant["target_sha"] != desired_sha):
        raise GrantRefused("owner grant source or target SHA differs from live release metadata")
    artifact = target.get("artifact_sha256", "")
    if grant["artifact_sha256"] != artifact:
        raise GrantRefused("owner grant artifact differs from the staged release")
    if operation == "activate":
        target_portable = target.get("release_source") == "portable_bundle"
        if target.get("release_source", "github_live") not in ("portable_bundle", "github_live"):
            raise GrantRefused("unknown staged release proof source")
        if target_portable and (grant["schema"] != 2 or grant.get("release_source") != "portable_bundle"):
            raise GrantRefused("portable staged release requires its own schema v2 grant")
        if not target_portable and grant.get("release_source") == "portable_bundle":
            raise GrantRefused("portable grant cannot authorize a direct staged release")
        level = (target.get("migration_report") or {}).get("level")
        if (source_sha != current_sha or target_sha != desired_sha
                or not C.SHA256_RE.fullmatch(artifact)
                or not re.fullmatch(r"[1-9][0-9]{0,19}", ci_run_id or "")
                or grant["ci_run_id"] != ci_run_id
                or level not in ("NONE", "ADDITIVE") or grant["migration_level"] != level
                or bool(allow_migrations) != (level == "ADDITIVE")):
            raise GrantRefused("owner grant CI, migration, artifact or requested SHAs differ")
        if cfg.get("backup_mode", "restic") != "restic":
            raise GrantRefused("local activation requires verified Restic evidence")
        record = Path(cfg.get("backup_record") or (cfg.state / "last_backup.json"))
        ok, why, binding = backup_evidence.verify_release_evidence(
            record.parent, from_sha=current_sha, target_sha=desired_sha,
            artifact_sha256=artifact, max_age_minutes=min(90, cfg.int("backup_max_age_minutes", 90)),
            require_restore=True,
        )
        if not ok or not binding:
            raise GrantRefused("verified backup/restore evidence is not eligible: " + why)
        for name in ("backup_set_id", "manifest_sha256", "evidence_sha256"):
            if grant[name] != binding[name]:
                raise GrantRefused("owner grant backup evidence differs")
        if grant["schema"] == 2:
            if type(grant["ci_run_attempt"]) is not int or grant["ci_run_attempt"] <= 0:
                raise GrantRefused("owner grant schema v2 requires positive ci_run_attempt")
            if grant["release_source"] == "portable_bundle":
                if not C.SHA256_RE.fullmatch(str(grant["receipt_sha256"] or "")):
                    raise GrantRefused("portable_bundle owner grant requires 64-hex receipt_sha256")
                if type(grant["policy_epoch"]) is not int or grant["policy_epoch"] <= 0:
                    raise GrantRefused("portable_bundle owner grant requires positive policy_epoch")
                if target.get("release_source") != "portable_bundle" or target.get("receipt_sha256") != grant["receipt_sha256"]:
                    raise GrantRefused("staged release metadata does not match portable_bundle receipt_sha256")
                if target.get("repository_id") != grant["repository_id"] or target.get("ci_run_attempt") != grant["ci_run_attempt"]:
                    raise GrantRefused("staged release repository_id or ci_run_attempt differs from owner grant")
                bundle_file = cfg.releases / release_id / "portable-bundle.zip"
                receipt_file = cfg.releases / release_id / "portable-receipt" / "final-receipt.json"
                sig_file = cfg.releases / release_id / "portable-receipt" / "final-receipt.sig"
                if bundle_file.is_symlink() or not bundle_file.is_file():
                    raise GrantRefused("missing immutable portable-bundle.zip in staged release directory")
                if receipt_file.is_symlink() or not receipt_file.is_file() or sig_file.is_symlink() or not sig_file.is_file():
                    raise GrantRefused("missing immutable portable-receipt files in staged release directory")
                import portable_bundle as PB
                tdir = Path(cfg.get("portable_trust_dir")) if cfg.get("portable_trust_dir") else None
                try:
                    verified = PB.verify_portable_bundle(
                        bundle_file,
                        trust_dir=tdir,
                        expected_source_sha=current_sha,
                        expected_target_sha=desired_sha,
                    )
                except PB.PortableBundleRefused as exc:
                    raise GrantRefused("independent portable bundle re-verification failed: " + str(exc)) from None
                if (
                    verified["receipt_sha256"] != grant["receipt_sha256"]
                    or verified["receipt"]["artifact_sha256"] != artifact
                    or verified["receipt"]["repository_id"] != grant["repository_id"]
                    or str(verified["receipt"]["run_id"]) != grant["ci_run_id"]
                    or verified["receipt"]["run_attempt"] != grant["ci_run_attempt"]
                    or verified["policy_epoch"] < grant["policy_epoch"]
                    or target.get("portable_bundle_sha256") != verified["bundle_sha256"]
                    or receipt_file.read_bytes() != verified["receipt_bytes"]
                    or sig_file.read_bytes() != verified["signature_bytes"]
                ):
                    raise GrantRefused("re-verified portable bundle conflicts with owner grant or staged metadata")
    else:
        if C.resolve_release_source(cfg) == "hybrid" and "portable_bundle" in (
                current.get("release_source"), target.get("release_source")):
            if grant["schema"] != 2 or grant.get("release_source") != "portable_bundle":
                raise GrantRefused("rollback involving a portable release requires schema v2")
        # Do not invent a new backup requirement for an emergency rollback.
        # Existing incident, migration compatibility and rollback target rules
        # remain mandatory; the owner signs the exact current and target SHAs.
        if artifact and not C.SHA256_RE.fullmatch(artifact):
            raise GrantRefused("invalid rollback artifact")
        if any(grant[name] != "" for name in ("ci_run_id", "migration_level", "backup_set_id", "manifest_sha256", "evidence_sha256")):
            raise GrantRefused("unexpected activation-only fields in rollback grant")
        if grant["schema"] == 2 and (grant["receipt_sha256"] != "" or grant["ci_run_attempt"] != 0 or grant["policy_epoch"] != 0):
            raise GrantRefused("unexpected activation-only v2 fields in rollback grant")

    ledger = cfg.state / "owner-grant-consumed"
    ledger.mkdir(mode=0o750, exist_ok=True)
    if ledger.is_symlink() or not ledger.is_dir():
        raise GrantRefused("invalid owner grant consumption ledger")
    try:
        fd = os.open(str(ledger / (run_id + ".json")), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o640)
    except FileExistsError:
        raise GrantRefused("independent owner authorization has already been consumed") from None
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(grant, fh, sort_keys=True)
        fh.write("\n")
        fh.flush()
        os.fsync(fh.fileno())
    C.fsync_directory(ledger)
    return grant
