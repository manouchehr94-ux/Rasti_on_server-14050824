"""Activate a staged REVIEW or explicitly authorized DESTRUCTIVE release under a separately established maintenance fence.

This local operator entry point is deliberately absent from the SSH forced command.
The host's trusted verifier checks the persistent site-specific fence, including writers
outside the release lock. The verifier never opens the fence.
"""

import base64
import calendar
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time

import laptop_receipt
import rastisi_common as C


class OfflineActivationError(ValueError):
    """Fixed diagnostic codes safe to retain in the engine journal."""


def timestamp(value):
    return calendar.timegm(time.strptime(value, "%Y-%m-%dT%H:%M:%SZ"))


def read_approval(cfg, run_id):
    directory = Path(cfg.get("offline_approval_dir", "/etc/rastisi/offline-approvals"))
    path = directory / (run_id + ".json")
    if not laptop_receipt.signers_trusted(Path(cfg.path)) or not laptop_receipt.signers_trusted(path):
        raise ValueError("configuration and approval must be root-owned with trusted parent directories")
    with path.open("rb") as stream:
        raw = stream.read(16385)
    if len(raw) > 16384:
        raise ValueError("approval is too large")
    approval = json.loads(raw)
    for field, pattern in (
        ("release", C.RELEASE_ID_RE), ("from_sha", C.SHA_RE), ("to_sha", C.SHA_RE),
        ("tree_sha", C.SHA_RE), ("artifact_sha256", C.SHA256_RE), ("lock_sha256", C.SHA256_RE),
        ("backup_record_sha256", C.SHA256_RE), ("inventory_sha256", C.SHA256_RE),
    ):
        if not pattern.fullmatch(approval[field]):
            raise ValueError("invalid approval field: " + field)
    if approval["run_id"] != run_id or approval["schema"] != 1:
        raise ValueError("approval does not match this run")
    if not 0 < timestamp(approval["expires_at"]) - time.time() <= 3600:
        raise ValueError("approval expired or exceeds one hour")
    for field in ("service", "backup_database", "base_dir"):
        if approval[field] != cfg.get(field):
            raise ValueError("approval does not match host configuration: " + field)
    plan = approval["migrations"]
    if not isinstance(plan, list) or not plan or len(plan) != len(set(plan)):
        raise ValueError("approval must list distinct migrations in execution order")
    if not approval["restore_drill_ref"] or not approval["artifact_ci_ref"]:
        raise ValueError("restore drill and exact artifact CI attestations are required")
    level = approval.get("migration_level", "REVIEW")
    if level not in ("REVIEW", "DESTRUCTIVE"):
        raise ValueError("unsupported approval migration_level")
    if level == "DESTRUCTIVE":
        manifest_sha = approval.get("manifest_sha256")
        if not isinstance(manifest_sha, str) or not C.SHA256_RE.fullmatch(manifest_sha):
            raise ValueError("destructive approval requires exact manifest_sha256")
        for req_field in ("destructive_ack_phrase", "recovery_point_ref", "owner_destructive_approval_ref"):
            val = approval.get(req_field)
            if not isinstance(val, str) or not val.strip():
                raise ValueError("destructive offline approval requires non-empty " + req_field)
    return approval, hashlib.sha256(raw).hexdigest()


def check_fence(cfg, approval, phase):
    verifier = Path(cfg.get("offline_fence_verifier", "/usr/local/lib/rastisi/verify-offline-fence"))
    if not laptop_receipt.signers_trusted(verifier) or not verifier.is_file():
        raise ValueError("offline fence verifier must be root-owned with trusted parent directories")
    result = subprocess.run(
        [str(verifier), approval["run_id"], approval["inventory_sha256"], phase],
        env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"},
        stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=True,
    )
    status = json.loads(result.stdout)
    expected = {
        "run_id": approval["run_id"], "inventory_sha256": approval["inventory_sha256"],
        "phase": phase, "edge_fenced": True, "other_writers_fenced": True,
    }
    if status != expected or status["edge_fenced"] is not True or status["other_writers_fenced"] is not True:
        raise ValueError("maintenance fence or writer inventory could not be verified")


def check_backup(cfg, state, approval, release):
    mode = cfg.get("backup_mode", "restic")
    record = (state.dir / "laptop-backup.json" if mode == "laptop" else
              Path(cfg.get("backup_record") or state.dir / "last_backup.json"))
    raw = record.read_bytes()
    if hashlib.sha256(raw).hexdigest() != approval["backup_record_sha256"]:
        raise ValueError("backup record does not match approval")
    ok, reason = release.backup_is_fresh(cfg, state, approval["from_sha"], approval["to_sha"],
                                         artifact_sha256=approval["artifact_sha256"])
    if not ok or record.read_bytes() != raw:
        raise ValueError("backup verification failed or the record changed: " + reason)
    info = json.loads(raw)
    if mode == "laptop":
        info = json.loads(base64.b64decode(info["payload"], validate=True))
    fenced_at = timestamp(approval["fenced_at"])
    started_at = timestamp(approval["backup_started_at"])
    finished_at = timestamp(info["finished_at"])
    if not fenced_at <= started_at <= finished_at <= time.time():
        raise ValueError("a final verified backup taken after fencing writers is required")


def check_candidate(cfg, state, runner, approval, release):
    rid = approval["release"]
    current = release.current_release_id(cfg)
    active = state.active()
    if state.incident() or state.in_progress_file.exists():
        raise ValueError("unresolved incident or interrupted release")
    if not current or active.get("current") != current or active.get("sha") != approval["from_sha"]:
        raise ValueError("active record does not match the approved source release")
    source = release.read_release(cfg, current)
    target = release.read_release(cfg, rid)
    if source.get("sha") != approval["from_sha"] or current == rid:
        raise ValueError("current link does not match the approved source release")
    staged = state.statuses().get(rid, {})
    if staged.get("status") != "staged":
        raise ValueError("candidate is not staged")
    manifest_sha = staged.get("manifest_sha256")
    if not isinstance(manifest_sha, str) or not C.SHA256_RE.fullmatch(manifest_sha) or target.get("manifest_sha256") != manifest_sha:
        raise ValueError("staged manifest digest not pinned")
    if approval.get("migration_level") == "DESTRUCTIVE" and approval.get("manifest_sha256") != manifest_sha:
        raise ValueError("staged manifest digest differs from root approval")
    directory = cfg.releases / rid
    if release.verify_active_release_manifest(directory, target, expected_manifest_sha256=manifest_sha):
        raise ValueError("staged package integrity verification failed")
    manifest = C.read_json(directory / "release-manifest.json", {})
    for key in ("sha", "from_sha", "tree_sha", "lock_sha256", "migration_report"):
        if manifest.get(key) != target.get(key):
            raise ValueError("staged metadata differs from verified manifest: " + key)
    for key in ("from_sha", "tree_sha", "artifact_sha256", "lock_sha256"):
        if target.get(key) != approval[key]:
            raise ValueError("staged release does not match approval: " + key)
    if target.get("sha") != approval["to_sha"]:
        raise ValueError("staged commit does not match approval")
    release.preflight(cfg, state, runner, rid, target, None, maintenance=True)
    plan, report = release.plan_migrations(cfg, state, runner, rid, target, None)
    approved_level = approval.get("migration_level", "REVIEW")
    expected_destructive_ack = approved_level == "DESTRUCTIVE"
    if (
        report.get("level") != approved_level or report.get("rollback_safe") is not False
        or report.get("requires_allow_migrations") is not True
        or report.get("requires_destructive_ack") is not expected_destructive_ack
        or report.get("from_sha") != approval["from_sha"] or report.get("to_sha") != approval["to_sha"]
        or plan != approval["migrations"] or sorted(report.get("new_migrations", [])) != sorted(plan)
    ):
        raise ValueError("live plan or migration report differs from the approved migration set")
    if approved_level == "DESTRUCTIVE":
        expected_phrase = report.get("destructive_ack_phrase")
        if not isinstance(expected_phrase, str) or not expected_phrase.strip():
            raise ValueError("migration report missing destructive_ack_phrase")
        if approval.get("destructive_ack_phrase") != expected_phrase:
            raise ValueError("destructive_ack_phrase does not match live migration report")
    return current, plan, manifest_sha


def run_activation(cfg, state, runner, approval, approval_sha, release):
    rid = approval["release"]
    check_fence(cfg, approval, "before-migration")
    if runner.tool.systemctl("is-active")[1] not in ("inactive", "failed"):
        raise ValueError("the application service must be stopped before migration")
    current, plan, manifest_sha = check_candidate(cfg, state, runner, approval, release)
    check_fence(cfg, approval, "before-migration")
    check_backup(cfg, state, approval, release)
    idle, _ = runner.tool.app("offline-db-idle", "--release", rid, timeout=45)
    if not idle:
        raise ValueError("the approved PostgreSQL database has other sessions or prepared transactions")
    if timestamp(approval["expires_at"]) <= time.time():
        raise ValueError("approval expired during preflight")
    approved_level = approval.get("migration_level", "REVIEW")
    history_extra = {}
    if approved_level == "DESTRUCTIVE":
        history_extra = {
            "recovery_point_ref": approval["recovery_point_ref"],
            "owner_destructive_approval_ref": approval["owner_destructive_approval_ref"],
            "destructive_ack_sha256": hashlib.sha256(
                approval["destructive_ack_phrase"].encode("utf-8")
            ).hexdigest(),
        }
    state.history(
        event="offline-approved", run_id=runner.run_id, release=rid, approval_sha256=approval_sha,
        artifact_sha256=approval["artifact_sha256"], backup_record_sha256=approval["backup_record_sha256"],
        inventory_sha256=approval["inventory_sha256"], restore_drill_ref=approval["restore_drill_ref"],
        artifact_ci_ref=approval["artifact_ci_ref"], migrations=plan, migration_level=approved_level,
        **history_extra,
    )
    state.mark_in_progress(runner.run_id, rid, "offline-migrate")
    ok, _ = runner.tool.app("migrate", "--release", rid, timeout=cfg.int("migrate_timeout", 1800) + 60)
    if not ok:
        raise ValueError("migration failed; schema state must be investigated")
    ok, remaining = runner.tool.app("migrate-plan", "--release", rid, timeout=300)
    if not ok or remaining.get("plan") != []:
        raise ValueError("post-migration plan did not verify as empty")
    check_fence(cfg, approval, "before-migration")
    idle, _ = runner.tool.app("offline-db-idle", "--release", rid, timeout=45)
    if not idle:
        raise ValueError("unexpected PostgreSQL session after migration")
    state.mark_in_progress(runner.run_id, rid, "offline-switch")
    release.switch_to(cfg, state, runner, rid, current)
    state.mark_in_progress(runner.run_id, rid, "offline-verify")
    # systemd ExecCondition may skip a start with exit status zero. Do not
    # spend the health timeout testing a service that never started.
    if not runner.tool.service_active():
        raise OfflineActivationError("web-service-not-active-after-switch")
    ok, _ = release.verify_release(cfg, runner, rid, cfg.int("health_timeout", 90))
    if not ok:
        raise OfflineActivationError("health-or-smoke-check-failed")
    check_fence(cfg, approval, "before-reopen")
    state.set_status(rid, "active", sha=approval["to_sha"])
    state.set_status(current, "superseded", sha=approval["from_sha"])
    state.set_active(
        current=rid, previous=current, sha=approval["to_sha"], activated_at=C.utc_stamp(),
        migrations_applied=plan, rollback_safe_to_previous=False, run_id=runner.run_id,
        manifest_sha256=manifest_sha,
    )
    state.clear_in_progress()
    return runner.finish(C.EXIT_OK, "activated-under-maintenance", release=rid, previous=current,
                         sha=approval["to_sha"], migrations_applied=plan, approval_sha256=approval_sha)


def activate(cfg, run_id, release):
    if not C.RUN_ID_RE.fullmatch(run_id) or os.geteuid() == 0:
        raise release.Abort(C.EXIT_POLICY, "offline activation requires a valid run ID and the non-root deploy account")
    try:
        approval, approval_sha = read_approval(cfg, run_id)
    except (OSError, ValueError, KeyError, TypeError):
        raise release.Abort(C.EXIT_POLICY, "missing or invalid offline approval")
    state = release.State(cfg)
    lock = release.Lock(state.lock_file)
    if not lock.acquire():
        raise release.Abort(C.EXIT_BUSY, "another release, job, or backup holds the deployment lock")
    try:
        run_dir = state.dir / "runs" / run_id
        try:
            run_dir.mkdir()
        except FileExistsError:
            raise release.Abort(C.EXIT_POLICY, "run ID already used; inspect the original result")
        runner = release.Runner(cfg, state, run_id, "offline-activate")
        try:
            return run_activation(cfg, state, runner, approval, approval_sha, release)
        except BaseException as exc:
            marker = C.read_json(state.in_progress_file, {})
            if marker.get("run_id") != run_id and state.active().get("run_id") == run_id:
                state.mark_in_progress(run_id, approval["release"], "offline-verify")
                marker = C.read_json(state.in_progress_file, {})
            if marker.get("run_id") == run_id:
                state.raise_incident("offline release interrupted; keep maintenance fence closed", run_id=run_id,
                                     phase=marker.get("phase"), release=approval["release"])
                extra = {"phase": marker.get("phase")}
                if isinstance(exc, OfflineActivationError):
                    extra["failure_reason"] = str(exc)
                    runner.say("Offline verification stopped: " + str(exc))
                return runner.finish(C.EXIT_NEEDS_HUMAN, "investigate-under-maintenance", error=type(exc).__name__, **extra)
            message = str(exc) if isinstance(exc, (ValueError, release.Abort)) else type(exc).__name__
            return runner.finish(C.EXIT_POLICY, "refused", message=C.redact(message))
    finally:
        lock.release()
