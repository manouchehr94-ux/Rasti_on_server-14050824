"""Package B / Package D release-eligible backup evidence verification interface.

Standard library only (Python 3.8+). Installed root-owned alongside rastisi_release.py
in /usr/local/lib/rastisi/. Never prints or stores secrets.

Contract:
  - Binds release readiness to an exact backup_set_id, exact 64-hex Restic snapshot IDs
    (db, media, config), canonical manifest_sha256, and exact active source_sha.
  - Verifies manifest integrity (anti-tamper SHA256), verification status, isolated
    restore status, freshness against the 90-minute release window, and absence of
    BACKUP_FAILED / RETENTION_FAILED markers.
  - Exposes a structured binding object for Package D (target_sha, artifact_sha256,
    source_sha, backup_set_id, manifest_sha256, snapshot IDs).
"""

import calendar
import hashlib
import json
import re
import time
from pathlib import Path

import rastisi_common as C

MANIFEST_VERSION = 2
EVIDENCE_VERSION = 2
FULL_SNAPSHOT_ID_RE = re.compile(r"^[0-9a-f]{64}$")
BACKUP_SET_ID_RE = re.compile(r"^\d{8}T\d{6}Z-[0-9a-f]{12}$")


def canonical_sha256(data, exclude_keys=()):
    """Deterministic SHA-256 over a JSON object, excluding self-hash keys."""
    filtered = {k: v for k, v in data.items() if k not in exclude_keys}
    raw = json.dumps(filtered, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _parse_utc(ts):
    if not isinstance(ts, str) or not ts:
        return None
    try:
        return calendar.timegm(time.strptime(ts, "%Y-%m-%dT%H:%M:%SZ"))
    except ValueError:
        return None


def validate_manifest_integrity(manifest):
    """Verify a Package B backup-set manifest is well-formed and untampered."""
    if not isinstance(manifest, dict):
        return False, "backup manifest is unreadable"
    if manifest.get("manifest_version") != MANIFEST_VERSION:
        return False, "unsupported backup manifest version: %r" % (manifest.get("manifest_version"),)
    set_id = manifest.get("backup_set_id", "")
    if not BACKUP_SET_ID_RE.fullmatch(set_id):
        return False, "invalid backup_set_id in manifest"
    recorded_hash = manifest.get("manifest_sha256", "")
    if not C.SHA256_RE.fullmatch(recorded_hash):
        return False, "manifest is missing a valid manifest_sha256"
    computed = canonical_sha256(manifest, exclude_keys=("manifest_sha256",))
    if computed != recorded_hash:
        return False, "backup manifest integrity check failed (tampered or corrupted)"
    snaps = manifest.get("snapshots")
    if not isinstance(snaps, dict):
        return False, "manifest is missing snapshots section"
    for kind in ("db", "media", "config"):
        entry = snaps.get(kind)
        if not isinstance(entry, dict) or not FULL_SNAPSHOT_ID_RE.fullmatch(entry.get("id", "")):
            return False, "manifest is missing exact 64-hex %s snapshot id" % kind
    if not C.SHA256_RE.fullmatch(snaps["db"].get("sha256", "")):
        return False, "manifest is missing valid db dump sha256"
    return True, "ok"


def verify_release_evidence(
    state_dir,
    *,
    from_sha=None,
    target_sha=None,
    artifact_sha256=None,
    max_age_minutes=90,
    require_restore=True,
    now_ts=None,
):
    """Verify durable Package B release-eligible evidence in ``state_dir``.

    Returns ``(ok: bool, message: str, binding: dict | None)``.
    Fails closed on any missing, stale, tampered, partial, swapped, or failed state.
    """
    state = Path(state_dir)
    now = time.time() if now_ts is None else float(now_ts)

    if (state / "BACKUP_FAILED").exists():
        return False, "backup failure marker present; investigation required", None
    if (state / "RETENTION_FAILED").exists():
        return False, "retention/prune failure marker present; investigation required", None

    ev_path = state / "release_evidence.json"
    evidence = C.read_json(ev_path)
    if not isinstance(evidence, dict):
        return False, "no release-eligible backup evidence found", None

    if evidence.get("evidence_version") != EVIDENCE_VERSION:
        return False, "unsupported release evidence version", None
    if not evidence.get("release_eligible"):
        return False, "backup set is not marked release-eligible", None

    ev_hash = evidence.get("evidence_sha256", "")
    if not C.SHA256_RE.fullmatch(ev_hash):
        return False, "release evidence is missing a valid evidence_sha256", None
    if canonical_sha256(evidence, exclude_keys=("evidence_sha256",)) != ev_hash:
        return False, "release evidence integrity check failed (tampered)", None

    set_id = evidence.get("backup_set_id", "")
    if not BACKUP_SET_ID_RE.fullmatch(set_id):
        return False, "invalid backup_set_id in release evidence", None

    manifest_path = state / "manifests" / ("%s.json" % set_id)
    manifest = C.read_json(manifest_path)
    ok_m, why_m = validate_manifest_integrity(manifest)
    if not ok_m:
        return False, why_m, None

    if manifest.get("backup_set_id") != set_id:
        return False, "backup_set_id mismatch between release evidence and manifest", None
    if manifest.get("manifest_sha256") != evidence.get("manifest_sha256"):
        return False, "manifest_sha256 mismatch (swapped or tampered manifest)", None
    if not manifest.get("release_eligible"):
        return False, "backup manifest is not release-eligible", None

    ev_block = manifest.get("evidence") or {}
    if not ev_block.get("verify_ok"):
        return False, "backup manifest has not passed verification", None
    if require_restore and not ev_block.get("restore_drill_ok"):
        return False, "backup manifest has not passed isolated restore verification", None

    media_cons = manifest.get("media_consistency") or {}
    if media_cons.get("consistent") is False:
        return False, "backup media consistency check failed (concurrent changes detected)", None

    snaps = manifest["snapshots"]
    for kind, key in (("db", "db_snapshot_id"), ("media", "media_snapshot_id"), ("config", "config_snapshot_id")):
        if evidence.get(key) != snaps[kind]["id"]:
            return False, "%s mismatch between release evidence and manifest" % key, None

    # Check last_backup.json does not flag a newer failure
    last = C.read_json(state / "last_backup.json", {})
    if isinstance(last, dict):
        if last.get("verified_newer_failed_at") or last.get("verification_failed_at"):
            return False, "a newer backup or verification failure requires investigation", None
        if last.get("verified") is False:
            return False, "last backup state is not verified", None

    # Source SHA binding
    ev_source = evidence.get("source_sha")
    if from_sha:
        if not C.SHA_RE.fullmatch(from_sha):
            return False, "invalid source commit SHA for release binding", None
        if not ev_source:
            return False, "release evidence is missing active source_sha binding", None
        if ev_source != from_sha:
            return False, "backup source_sha (%s) does not match active release (%s)" % (ev_source[:12], from_sha[:12]), None

    # Optional Package D target SHA / artifact SHA256 validation
    if target_sha is not None and not C.SHA_RE.fullmatch(target_sha):
        return False, "invalid target_sha for Package D release binding", None
    if artifact_sha256 is not None and not C.SHA256_RE.fullmatch(artifact_sha256):
        return False, "invalid artifact_sha256 for Package D release binding", None

    # Freshness against the 90-minute release window (distinct from scheduled cadence)
    ts_str = evidence.get("finished_at") or manifest.get("finished_at")
    finished = _parse_utc(ts_str)
    if finished is None:
        return False, "release evidence timestamp is unreadable", None
    age = (now - finished) / 60.0
    if age < -5:
        return False, "release evidence timestamp is in the future", None
    if age > max_age_minutes:
        return False, "last verified backup set is %d min old (release limit %d)" % (int(age), max_age_minutes), None

    binding = {
        "evidence_version": EVIDENCE_VERSION,
        "backup_set_id": set_id,
        "manifest_sha256": manifest["manifest_sha256"],
        "evidence_sha256": ev_hash,
        "source_sha": ev_source,
        "target_sha": target_sha,
        "artifact_sha256": artifact_sha256,
        "db_snapshot_id": snaps["db"]["id"],
        "media_snapshot_id": snaps["media"]["id"],
        "config_snapshot_id": snaps["config"]["id"],
        "db_sha256": snaps["db"]["sha256"],
        "verified_at": manifest.get("verified_at"),
        "restored_at": manifest.get("restored_at"),
        "age_minutes": int(age),
    }
    return True, "verified backup set %s (%d min old)" % (set_id, int(age)), binding
