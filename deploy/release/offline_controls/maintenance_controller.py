#!/usr/bin/python3
"""Integrated review candidate for RastiSi maintenance operations.

The controller is NOT an installer. It assumes independently reviewed,
root-owned tooling and inventory, per-domain Nginx candidate with a run
marker, independent evidence and systemd guards already installed.
Each irreversible phase needs explicit owner authorization. On failure it
does not clear the maintenance marker or attempt code/schema rollback.
"""
from datetime import datetime, timezone, timedelta
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import maintenance_state as state
import nginx_generation as generation
import verify_host_fence as observe

ROOT, BASE, LIB, DB = observe.ROOT, observe.BASE, observe.LIB, observe.DB
LOCK = BASE / "state/deploy.lock"
CONFIG = Path("/etc/rastisi/deploy.conf")
WEB, WORKERS = observe.WEB, observe.WORKERS
APPROVALS = Path("/etc/rastisi/offline-approvals")
TOOLS = Path(__file__).resolve().parent
ENV = observe.ENV


class GatePreflightError(ValueError):
    """Safe diagnostic: no marker or service shutdown has been requested."""


def need(ok, message):
    if not ok:
        raise ValueError(message)


def stamp(now=None):
    return (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")


def migration_level(inv):
    level = inv.get("migration_level", "REVIEW")
    need(level in ("REVIEW", "DESTRUCTIVE"), "unsupported maintenance migration level")
    return level


def check_migration_report(inv, report):
    level = migration_level(inv)
    need(isinstance(report, dict), "invalid migration report")
    need(report.get("level") == level, "staged migration level differs")
    if level == "DESTRUCTIVE":
        plan = inv["migrations"]
        phrase = "I-ACCEPT-DESTRUCTIVE-MIGRATION-" + inv["target"][:12]
        need(report.get("from_sha") == inv["source"]
             and report.get("to_sha") == inv["target"]
             and report.get("rollback_safe") is False
             and report.get("requires_allow_migrations") is True
             and report.get("requires_destructive_ack") is True
             and inv.get("destructive_ack_phrase") == phrase
             and report.get("destructive_ack_phrase") == phrase
             and isinstance(plan, list) and bool(plan) and len(plan) == len(set(plan))
             and sorted(report.get("new_migrations", [])) == sorted(plan),
             "destructive report differs from independently reviewed inventory")
    return level


def command(*args, timeout=120, data=None):
    return subprocess.run(args, check=True, capture_output=True, timeout=timeout,
                          input=data, env=ENV).stdout


def load_json(path, trusted=True):
    raw = observe.read(path) if trusted else path.read_bytes()
    return json.loads(raw)


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_new(path, data, mode=0o600):
    observe.trusted(path.parent, directory=True)
    fd, temporary = tempfile.mkstemp(prefix=".maintenance-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), mode)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, path) # never overwrite an existing journal or approval
        sync_dir(path.parent)
    finally:
        os.unlink(temporary)


def save(path, obj, mode=0o600):
    write_new(path, (json.dumps(obj, sort_keys=True) + "\n").encode(), mode)


def file_digest(path):
    return hashlib.sha256(observe.read(path)).hexdigest()


def replace_live(path, expected, raw):
    observe.trusted(path)
    need(file_digest(path) == expected, "Nginx file changed since review")
    info = path.stat()
    fd, temp = tempfile.mkstemp(prefix=".rastisi-maintenance-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchown(stream.fileno(), info.st_uid, info.st_gid)
            os.fchmod(stream.fileno(), stat.S_IMODE(info.st_mode))
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
        sync_dir(path.parent)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


BACKUP_UNIT = "rastisi-backup.service"
BACKUP_TIMEOUT = 5 * 3600


def backup_unit_snapshot():
    fields = ("Type", "ActiveState", "SubState", "Result", "MainPID", "ExecMainCode",
              "ExecMainStatus", "ExecMainStartTimestampMonotonic", "ExecMainExitTimestampMonotonic",
              "Job", "ControlGroup")
    raw = command("/usr/bin/systemctl", "show", BACKUP_UNIT,
                  *(f"--property={f}" for f in fields)).decode()
    data = dict(line.split("=", 1) for line in raw.splitlines())
    need(set(data) == set(fields), "incomplete backup unit evidence")
    return data


def pin_backup_unit():
    from contextlib import contextmanager
    import ctypes as c
    @contextmanager
    def held():
        lib = c.CDLL("libsystemd.so.0")
        lib.sd_bus_open_system.argtypes = [c.POINTER(c.c_void_p)]
        lib.sd_bus_open_system.restype = c.c_int
        lib.sd_bus_call_method.argtypes = [
            c.c_void_p, c.c_char_p, c.c_char_p,
            c.c_char_p, c.c_char_p, c.c_void_p,
            c.POINTER(c.c_void_p), c.c_char_p
        ]
        lib.sd_bus_call_method.restype = c.c_int
        lib.sd_bus_message_unref.argtypes = [c.c_void_p]
        lib.sd_bus_message_unref.restype = c.c_void_p
        lib.sd_bus_flush_close_unref.argtypes = [c.c_void_p]
        lib.sd_bus_flush_close_unref.restype = c.c_void_p
        bus = c.c_void_p()
        rc = lib.sd_bus_open_system(c.byref(bus))
        need(rc >= 0 and bool(bus), "cannot open system bus for backup evidence")
        try:
            reply = c.c_void_p()
            rc = lib.sd_bus_call_method(
                bus,
                b"org.freedesktop.systemd1",
                b"/org/freedesktop/systemd1",
                b"org.freedesktop.systemd1.Manager",
                b"RefUnit",
                None,
                c.byref(reply),
                b"s",
                c.c_char_p(BACKUP_UNIT.encode("ascii"))
            )
            if reply:
                lib.sd_bus_message_unref(reply)
            need(rc >= 0, "cannot retain backup unit evidence")
            yield
        finally:
            lib.sd_bus_flush_close_unref(bus)
    return held()
def run_backup_service():
    with pin_backup_unit():
        return wait_for_backup_service()
def wait_for_backup_service():
    before = backup_unit_snapshot()
    need(before["Type"] == "exec" and before["ActiveState"] == "inactive"
         and before["MainPID"] == "0" and not before["Job"],
         "backup service already running or unexpected type")
    # --wait waits for termination, not merely successful execve.
    # A timeout is a refusal, not proof that the service was stopped.
    command("/usr/bin/systemctl", "start", "--wait", BACKUP_UNIT, timeout=BACKUP_TIMEOUT)
    after = backup_unit_snapshot()
    need(after["ActiveState"] == "inactive" and after["SubState"] == "dead"
         and after["Result"] == "success" and after["MainPID"] == "0"
         and not after["Job"] and after["ExecMainCode"] == "1"
         and after["ExecMainStatus"] == "0"
         and int(after["ExecMainStartTimestampMonotonic"]) > int(before["ExecMainStartTimestampMonotonic"])
         and int(after["ExecMainExitTimestampMonotonic"]) >= int(after["ExecMainStartTimestampMonotonic"]),
         "backup did not prove a new successful completed invocation")


class Controller:
    def __init__(self, inv, inventory_hash):
        self.inv, self.digest = inv, inventory_hash
        self.run = inv["run_id"]
        self.journal = ROOT / "runs" / self.run
        observe.trusted(self.journal, directory=True)
        self.lock_id = tuple(inv["lock_identity"])
        self.policy = {"run_id": self.run, "release": inv["release"], "target": inv["target"]}
        self.candidate = ROOT / "prepared" / self.run
        observe.trusted(self.candidate, directory=True)

    def lock(self):
        return state.existing_lock(LOCK, self.lock_id)

    def marker(self):
        need(load_json(ROOT / "closed.json") == self.policy, "wrong maintenance marker")

    def record(self, name, **details):
        save(self.journal / (name + ".json"), {"run_id": self.run, "at": stamp(), **details})

    def event(self, name):
        result = load_json(self.journal / (name + ".json"))
        need(result["run_id"] == self.run, "journal generation differs")
        return result

    def optional_event(self, name):
        p = self.journal / (name + ".json")
        if not p.exists() and not p.is_symlink():
            return None
        return self.event(name)

    def milestone(self, name):
        if self.optional_event(name) is None:
            self.record(name)

    def idle_state(self, sha, release=None, canonical_run=None):
        for name in ("INCIDENT", "in_progress.json"):
            p = BASE / "state" / name
            need(not p.exists() and not p.is_symlink(), "unresolved engine state")
        active = load_json(BASE / "state/active.json", False)
        current = (BASE / "current").resolve(strict=True)
        need(current.parent == BASE / "releases" and active["current"] == current.name
             and active["sha"] == sha and load_json(current / "release.json", False)["sha"] == sha,
             "canonical active release differs")
        if release is not None:
            need(current.name == release, "active release id differs")
        if canonical_run is not None:
            need(active["run_id"] == canonical_run, "activation run differs")
        return active

    def installed_guards(self):
        observe.trusted(CONFIG)
        need((LIB / "TOOLING_VERSION").read_text().strip() == self.inv["tooling_version"],
             "reviewed tooling version not installed")
        for name in ("rastisi_release.py", "run_current_job.sh", "offline_maintenance_guard.py",
                     "offline_service_gate.py"):
            need(file_digest(LIB / name) == self.inv["guard_digests"][name], "installed guard differs")
        for name in (WEB, *WORKERS):
            raw = command("/usr/bin/systemctl", "show", name,
               "-p", "ExecCondition", "-p", "NeedDaemonReload", "-p", "KillMode",
               "-p", "SuccessExitStatus").decode()
            values = dict(line.split("=", 1) for line in raw.splitlines())
            need(f"argv[]=/usr/bin/python3 -I {observe.GATE} {name} ;" in values["ExecCondition"]
                 and values["NeedDaemonReload"] == "no" and values["KillMode"] == "control-group"
                 and not values["SuccessExitStatus"], "unit start condition not loaded")

    def files(self, closing):
        pairs = []
        for name in observe.SITES:
            live = (Path("/etc/nginx/sites-enabled") / name).resolve(strict=True)
            need(live in (Path("/etc/nginx/sites-available") / name,
                          Path("/etc/nginx/sites-enabled") / name), "unexpected site file")
            original, candidate = [observe.read(self.candidate / (name + suffix))
                                   for suffix in (".original", ".candidate")]
            old, new = self.inv["nginx_original"][name], self.inv["nginx_sites"][name]
            need(observe.digest(original) == old and observe.digest(candidate) == new,
                 "prepared Nginx files changed")
            expected, before, after = (old, original, candidate) if closing else (new, candidate, original)
            need(file_digest(live) == expected, "live Nginx bytes differ")
            pairs.append((live, expected, before, after))
        return pairs

    def replace_edge(self, closing):
        pairs = self.files(closing)
        old_generation = generation.capture()
        if closing:
            expected = (tuple(self.inv["old_master"]), tuple(tuple(x) for x in self.inv["old_workers"]))
            need(old_generation == expected, "Nginx generation changed since inventory review")
        prior_key = "nginx_original_effective_sha256" if closing else "nginx_effective_sha256"
        next_key = "nginx_effective_sha256" if closing else "nginx_original_effective_sha256"
        need(observe.digest(command("/usr/sbin/nginx", "-T")) == self.inv[prior_key],
             "effective Nginx precondition differs")
        changed = []
        try:
            for live, expected, before, after in pairs:
                replace_live(live, expected, after)
                changed.append((live, observe.digest(after), before))
            command("/usr/sbin/nginx", "-t")
            effective = command("/usr/sbin/nginx", "-T")
            need(observe.digest(effective) == self.inv[next_key],
                 "effective Nginx target differs")
        except Exception:
            # No reload has been requested yet. Undo only files changed here.
            for live, expected, original in reversed(changed):
                replace_live(live, expected, original)
            raise
        # After reload starts, uncertainty is not a license to force-kill or undo.
        command("/usr/bin/systemctl", "reload", "nginx.service")
        generation.wait_drained(old_generation, timeout=90)

    def preflight_service_access(self, source_release):
        # The root journal remains non-listable and non-writable to service
        # users. The guard must traverse it to distinguish absent resume.json
        # from inaccessible resume.json. No journal file permissions change.
        observe.trusted(self.journal, directory=True)
        os.chmod(self.journal, 0o711)
        sync_dir(self.journal)
        for unit in (WEB, *WORKERS):
            try:
                user = command("/usr/bin/systemctl", "show", unit,
                               "--property=User", "--value").decode().strip() or "root"
                command("/usr/sbin/runuser", "-u", user, "--",
                        "/usr/bin/python3", "-I", str(observe.GATE), "--preflight",
                        self.run, self.inv["release"], self.inv["target"],
                        source_release, self.inv["source"])
            except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
                raise GatePreflightError("service start preflight refused: " + unit) from exc

    def verify_closed(self):
        # Retry only a read-only observation timeout, never a service stop,
        # migration, ACL change or Nginx reload. Other failures remain fatal.
        for attempt in range(2):
            try:
                return observe.verify(self.run, self.digest, "before-migration")
            except subprocess.TimeoutExpired:
                if attempt:
                    raise

    def recover_close(self):
        # A previous close may have completed all physical changes but timed
        # out observing them. Do not replay changes or infer completion.
        with self.lock():
            self.marker()
            self.require_no_resume()
            baseline = self.event("baseline")
            self.event("closing")
            self.idle_state(self.inv["source"], baseline["source_release"])
            self.installed_guards()
            need(self.optional_event("activation-requested") is None
                 and self.optional_event("backup-started") is None,
                 "close recovery forbidden after later phases")
            need(self.migration_fingerprint() == baseline["migration_sha256"],
                 "migration history changed")
            self.verify_closed()
            self.milestone("fenced")

    def preflight_close(self):
        source = self.idle_state(self.inv["source"])
        self.installed_guards()
        staged = BASE / "releases" / self.inv["release"]
        meta = load_json(staged / "release.json", False)
        statuses = load_json(BASE / "state/status.json", False)
        need(statuses[self.inv["release"]]["status"] == "staged"
             and meta["sha"] == self.inv["target"] and meta["from_sha"] == self.inv["source"]
             and meta["tree_sha"] == self.inv["tree_sha"]
             and meta["artifact_sha256"] == self.inv["artifact_sha256"]
             and meta["lock_sha256"] == self.inv["lock_sha256"], "staged release identity differs")
        if check_migration_report(self.inv, meta["migration_report"]) == "DESTRUCTIVE":
            need(observe.HEX64.fullmatch(self.inv["manifest_sha256"])
                 and meta.get("manifest_sha256") == self.inv["manifest_sha256"],
                 "staged manifest digest differs from reviewed inventory")
        self.preflight_service_access(source["current"])
        self.files(True)
        watcher = observe.Observer()
        for section in observe.SECTIONS:
            watcher.witness(self.inv, section)
        watcher.payments(self.inv, preflight=True)
        for unit in (WEB, *WORKERS):
            command("/usr/bin/systemctl", "is-active", "--quiet", unit)
        need(self.database_acl() == "original", "database ACL not at reviewed baseline")
        self.record("baseline", source_release=source["current"],
                    migration_sha256=self.migration_fingerprint())
        return True

    def close(self):
        # Marker is written under the same lock before the first live edit.
        with self.lock():
            state.publish_marker_locked(ROOT, run=self.run, release=self.inv["release"],
                target=self.inv["target"],
                preconditions=lambda payload: self.preflight_close())
            self.marker()
            self.idle_state(self.inv["source"])
            self.installed_guards()
            self.record("closing")
            self.replace_edge(True)
            command("/usr/bin/systemctl", "stop", *WORKERS, WEB, timeout=180)
            observe.Observer().services(self.inv, "before-migration")
            # Verify provider snapshot once ingress is really closed.
            observe.Observer().payments(self.inv)
            sql = observe.read(TOOLS / "close_database.sql")
            command("/usr/sbin/runuser", "-u", "postgres", "--", "/usr/bin/psql",
                    "-X", "-v", "ON_ERROR_STOP=1", "-d", DB, data=sql)
            self.verify_closed()
            self.record("fenced")

    def require_no_resume(self):
        p = self.journal / "resume.json"
        need(not p.exists() and not p.is_symlink(), "recovery/reopening already started")

    def backup(self):
        self.marker()
        self.require_no_resume()
        self.idle_state(self.inv["source"])
        self.event("fenced")
        observe.verify(self.run, self.digest, "before-migration")
        self.record("backup-started")
        # Do not hold exclusive deploy.lock; official backup acquires its own.
        run_backup_service()
        self.record("backup-command-complete")
        self.check_backup()
        observe.verify(self.run, self.digest, "before-migration")
        self.record("backup-verified")

    def check_backup(self):
        sys.path.insert(0, str(LIB))
        import rastisi_common as common
        import rastisi_release as release
        cfg = common.Config(str(CONFIG))
        need(cfg.get("backup_mode") == "restic", "unexpected backup mode")
        path = Path(cfg.get("backup_record") or str(BASE / "state/last_backup.json"))
        raw = path.read_bytes()
        record = json.loads(raw)
        drill_path = path.with_name("last_restore_drill.json")
        drill_raw = drill_path.read_bytes()
        drill = json.loads(drill_raw)
        fenced, started = self.event("fenced")["at"], self.event("backup-started")["at"]
        need(fenced <= started <= record["finished_at"] <= drill["finished_at"] <= stamp()
             and record["source_sha"] == self.inv["source"]
             and record["verified"] is True and record["release_eligible"] is True
             and drill["ok"] is True and record["backup_set_id"] == drill["backup_set_id"]
             and record["manifest_sha256"] == drill["manifest_sha256"], "backup or restore does not bind to closed run")
        ok, _ = release.backup_is_fresh(cfg, release.State(cfg), self.inv["source"], self.inv["target"],
                                         artifact_sha256=self.inv["artifact_sha256"])
        need(ok and path.read_bytes() == raw and drill_path.read_bytes() == drill_raw, "backup evidence not fresh or changed")
        return observe.digest(raw), observe.digest(drill_raw)

    def destructive_binding(self):
        return dict(run_id=self.run, source=self.inv["source"], target=self.inv["target"],
                    release=self.inv["release"], inventory_sha256=self.digest,
                    tree_sha=self.inv["tree_sha"], artifact_sha256=self.inv["artifact_sha256"],
                    lock_sha256=self.inv["lock_sha256"], manifest_sha256=self.inv["manifest_sha256"],
                    migrations=self.inv["migrations"],
                    destructive_ack_phrase=self.inv["destructive_ack_phrase"])

    def destructive_owner_approval(self, backup, drill):
        # The root operator writes this separate record only AFTER the final
        # backup and restore, after obtaining the owner's explicit decision.
        # Neither the inventory nor the generic controller review supplies it.
        raw = observe.read(self.journal / "owner-destructive-approval.json")
        approval = json.loads(raw)
        need(isinstance(approval, dict), "invalid owner approval")
        expected = dict(self.destructive_binding(), schema=1, approved=True,
                        backup_record_sha256=backup, restore_drill_sha256=drill)
        need(set(approval) == set(expected) | {"expires_at"}
             and type(approval.get("schema")) is int and approval.get("approved") is True
             and all(approval.get(k) == v for k, v in expected.items()),
             "owner destructive approval differs from exact run or backup")
        expires = datetime.strptime(approval["expires_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        now = datetime.now(timezone.utc)
        need(stamp(expires) == approval["expires_at"] and 0 < (expires - now).total_seconds() <= 3600,
             "owner destructive approval expired or exceeds one hour")
        return "sha256:" + observe.digest(raw), approval["expires_at"]

    def verify_destructive_reopen(self):
        # Independent post-migration review, not an automatically generated
        # success flag. The evidence must be kept alongside the exact run.
        raw = observe.read(self.journal / "post-migration-evidence.json")
        evidence = json.loads(raw)
        need(isinstance(evidence, dict), "invalid reconciliation evidence")
        checks = ("domain_records_reconciled", "ownership_history_reconciled",
                  "retired_hostname_preserved", "migration_plan_empty",
                  "cart_checkout_payment_verified", "existing_local_https_verified",
                  "edge_worker_fencing_verified", "media_verified")
        need(evidence.get("run_id") == self.run
             and evidence.get("target") == self.inv["target"]
             and all(evidence.get(k) is True for k in checks)
             and isinstance(evidence.get("evidence_refs"), list)
             and bool(evidence["evidence_refs"])
             and all(isinstance(ref, str) and bool(ref.strip()) for ref in evidence["evidence_refs"]),
             "post-migration reconciliation evidence incomplete")
        decision = load_json(self.journal / "owner-destructive-reopen.json")
        need(isinstance(decision, dict), "invalid reopen approval")
        expected = dict(self.destructive_binding(), schema=1, approved=True,
                        post_migration_evidence_sha256=observe.digest(raw))
        need(set(decision) == set(expected) and type(decision.get("schema")) is int and decision.get("approved") is True
             and all(decision.get(k) == v for k, v in expected.items())
             and bool(raw.strip()), "destructive reopen review missing or differs")

    def approval(self):
        self.marker()
        self.require_no_resume()
        self.idle_state(self.inv["source"])
        self.event("backup-verified")
        observe.verify(self.run, self.digest, "before-migration")
        backup, drill = self.check_backup()
        staged = load_json(BASE / "releases" / self.inv["release"] / "release.json", False)
        level = check_migration_report(self.inv, staged["migration_report"])
        if level == "DESTRUCTIVE":
            need(observe.HEX64.fullmatch(self.inv["manifest_sha256"])
                 and staged.get("manifest_sha256") == self.inv["manifest_sha256"],
                 "staged manifest digest differs from reviewed inventory")
            owner_ref, owner_expiry = self.destructive_owner_approval(backup, drill)
        plan = json.loads(command("/usr/sbin/runuser", "-u", "rastisi-deploy", "--",
             "/usr/bin/sudo", "-n", "-u", "rastisi", "/usr/bin/python3",
             str(LIB / "rastisi_app_task.py"), "migrate-plan", "--release", self.inv["release"]))
        need(plan["ok"] is True and plan["plan"] == self.inv["migrations"], "live migration plan differs")
        payload = dict(schema=1, run_id=self.run, release=self.inv["release"],
            from_sha=self.inv["source"], to_sha=self.inv["target"],
            tree_sha=self.inv["tree_sha"], artifact_sha256=self.inv["artifact_sha256"],
            lock_sha256=self.inv["lock_sha256"], backup_record_sha256=backup,
            inventory_sha256=self.digest, service=WEB, backup_database=DB,
            base_dir=str(BASE), migrations=plan["plan"], restore_drill_ref="sha256:"+drill,
            artifact_ci_ref=self.inv["artifact_ci_ref"], fenced_at=self.event("fenced")["at"],
            backup_started_at=self.event("backup-started")["at"],
            expires_at=stamp(datetime.now(timezone.utc)+timedelta(minutes=30)))
        if level == "DESTRUCTIVE":
            payload.update(migration_level=level,
                           manifest_sha256=self.inv["manifest_sha256"],
                           destructive_ack_phrase=self.inv["destructive_ack_phrase"],
                           recovery_point_ref="sha256:" + backup,
                           owner_destructive_approval_ref=owner_ref,
                           expires_at=min(payload["expires_at"], owner_expiry))
        observe.trusted(APPROVALS, directory=True)
        save(APPROVALS / (self.run + ".json"), payload, 0o644)
        self.record("approval-written")

    def activate(self):
        self.marker()
        self.require_no_resume()
        self.event("approval-written")
        self.idle_state(self.inv["source"])
        self.record("activation-requested")
        command("/usr/sbin/runuser", "-u", "rastisi-deploy", "--",
                "/usr/bin/python3", str(LIB / "rastisi_release.py"),
                "offline-activate", "--run-id", self.run, timeout=3600)
        self.idle_state(self.inv["target"], self.inv["release"], self.run)
        self.record("activated")

    def migration_fingerprint(self):
        rows = observe.Observer().sql("""SELECT COALESCE(json_agg(json_build_array(id, app, name, applied)
                     ORDER BY id), '[]'::json) FROM django_migrations;""")
        return observe.digest(json.dumps(rows, sort_keys=True).encode())

    def database_acl(self):
        rows = observe.Observer().sql("""SELECT jsonb_agg(jsonb_build_array(
              CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END,
              pg_get_userbyid(a.grantor),a.is_grantable) ORDER BY a.grantee)
              FROM pg_database d, LATERAL aclexplode(COALESCE(d.datacl,acldefault('d',d.datdba))) a
              WHERE d.datname=current_database() AND a.privilege_type='CONNECT';""")
        closed = [[DB, DB, False]]
        if rows == closed:
            return "closed"
        if rows == [["PUBLIC", DB, False]] + closed:
            return "original"
        raise ValueError("unrecognized database ACL; no recovery attempted")

    def abort_proof(self):
        baseline = self.event("baseline")
        source = self.idle_state(self.inv["source"], baseline["source_release"])
        need(self.migration_fingerprint() == baseline["migration_sha256"], "migration history changed")
        # Engine records offline-approved durably BEFORE it attempts migration.
        # If activation was requested, require definitive pre-migration refusal;
        # absent logs, timeouts, partial migration or any other result refuse.
        engine_dir = BASE / "state/runs" / self.run
        if self.optional_event("activation-requested") is not None or engine_dir.exists() or engine_dir.is_symlink():
            result = load_json(engine_dir / "result.json", False)
            need(result.get("run_id") == self.run and result.get("action") == "offline-activate"
                 and result.get("result") == "refused", "activation outcome not definitive pre-migration refusal")
            history = BASE / "state/history.jsonl"
            need(history.is_file(), "missing durable engine history")
            with history.open(encoding="utf-8") as stream:
                for line in stream:
                    row = json.loads(line)
                    need(not (row.get("run_id") == self.run and row.get("event") == "offline-approved"),
                         "engine approved migration; abort refused")
        return source

    def restore_edge(self):
        # Recovery accepts only original or candidate bytes for each managed
        # site. A mixed pair can occur when the controller is interrupted.
        # Never reload if any unrelated config byte differs from review.
        pairs = []
        for name in observe.SITES:
            live = (Path("/etc/nginx/sites-enabled") / name).resolve(strict=True)
            need(live in (Path("/etc/nginx/sites-available") / name,
                          Path("/etc/nginx/sites-enabled") / name), "unexpected site file")
            original = observe.read(self.candidate / (name + ".original"))
            old, new = self.inv["nginx_original"][name], self.inv["nginx_sites"][name]
            actual = file_digest(live)
            need(observe.digest(original) == old and actual in (old, new), "unreviewed site bytes")
            if actual != old:
                pairs.append((live, actual, observe.read(live), original))
        old_generation = generation.capture()
        changed = []
        try:
            for live, previous, prior_bytes, original in pairs:
                replace_live(live, previous, original)
                changed.append((live, observe.digest(original), prior_bytes))
            command("/usr/sbin/nginx", "-t")
            need(observe.digest(command("/usr/sbin/nginx", "-T")) == self.inv["nginx_original_effective_sha256"],
                 "original effective config differs")
        except Exception:
            for live, expected, prior_bytes in reversed(changed):
                replace_live(live, expected, prior_bytes)
            raise
        # Reload even if disk bytes were already restored: a prior controller
        # may have died between writing the files and reloading Nginx.
        command("/usr/bin/systemctl", "reload", "nginx.service")
        generation.wait_drained(old_generation, timeout=90)

    def probe_local(self, host):
        result = command("/usr/bin/curl", "--noproxy", "*", "--silent", "--show-error",
                         "--dump-header", "-", "--output", "/dev/null", "--max-time", "8", "--resolve", host+":443:127.0.0.1",
                         "https://" + host + "/", timeout=10)
        need(bool(__import__("re").match(rb"HTTP/\S+ [23]\d\d(?: |\r|\n)", result))
             and b"x-rastisi-fence:" not in result.lower(), "local reopen probe failed")

    def resume(self, kind, active):
        permit = {"run_id": self.run, "kind": kind, "release": active["current"], "sha": active["sha"]}
        path = self.journal / "resume.json"
        if path.exists() or path.is_symlink():
            need(load_json(path) == permit, "resume decision already exists and differs")
        else:
            if kind == "reopen":
                observe.verify(self.run, self.digest, "before-reopen")
                if self.inv.get("historical_payment_policy"):
                    # Preserve a durable, explicitly unresolved handoff before
                    # any service/edge reopening. No provider request, payment
                    # state transition, deletion or success assertion.
                    watcher = observe.Observer()
                    entries = watcher.payments(self.inv)
                    proof = watcher.witness(self.inv, "payment")
                    handoff = {
                        "payments": entries,
                        "recovery_plan_ref": proof["recovery_plan_ref"],
                        "provider_outcomes": "unknown",
                    }
                    prior = self.optional_event("historical-payment-recovery-pending")
                    if prior is None:
                        self.record("historical-payment-recovery-pending", **handoff)
                    else:
                        need(all(prior.get(k) == v for k, v in handoff.items()),
                             "historical payment handoff differs")
            # ACL state checked before granting service permission.
            self.database_acl()
            save(path, permit, 0o644)
        # The exact old/new release may now start, but the normal deployment
        # gate stays closed. No site ingress is opened by this step.
        command("/usr/bin/systemctl", "start", WEB)
        command("/usr/bin/systemctl", "is-active", "--quiet", WEB)
        self.probe_local("rastisi.ir")
        command("/usr/bin/systemctl", "start", *WORKERS)
        for unit in WORKERS:
            command("/usr/bin/systemctl", "is-active", "--quiet", unit)
        self.milestone("services-resumed")
        if self.database_acl() == "closed":
            sql = observe.read(TOOLS / "restore_database.sql")
            command("/usr/sbin/runuser", "-u", "postgres", "--", "/usr/bin/psql",
                    "-X", "-v", "ON_ERROR_STOP=1", "-d", DB, data=sql)
        need(self.database_acl() == "original", "database ACL not restored")
        self.milestone("acl-restored")
        self.restore_edge()
        for host in self.inv["public_hosts"]:
            self.probe_local(host)
        self.milestone("edge-open")
        for unit in (WEB, *WORKERS):
            command("/usr/bin/systemctl", "is-active", "--quiet", unit)
        self.marker()
        (ROOT / "closed.json").unlink()
        sync_dir(ROOT)
        self.milestone("reopened" if kind == "reopen" else "aborted")

    def reopen(self):
        self.marker()
        self.event("activated")
        with self.lock():
            active = self.idle_state(self.inv["target"], self.inv["release"], self.run)
            if migration_level(self.inv) == "DESTRUCTIVE":
                self.verify_destructive_reopen()
            self.resume("reopen", active)

    def abort(self):
        # No automatic schema rollback, no deletion of incident/approval
        # records. Every retry still demands the exact rollback-safe baseline.
        self.marker()
        with self.lock():
            active = self.abort_proof()
            self.resume("abort", active)


def main(argv):
    need(os.geteuid() == 0 and len(argv) == 4 and argv[2] == "--owner-approved-run", "explicit root action required")
    phase, run = argv[1], argv[3]
    need(phase in ("close", "recover-close", "backup", "approval", "activate", "reopen", "abort"), "unknown phase")
    raw = observe.read(ROOT / "inventory.json")
    inv = json.loads(raw)
    observe.validate_inventory(inv, run)
    # This file is a review candidate, not an installed controller. Require
    # installation and independent review manifest before any operation.
    review = load_json(ROOT / "controller-review.json")
    need(review["inventory_sha256"] == observe.digest(raw)
         and review["controller_sha256"] == file_digest(Path(__file__).resolve())
         and review["approved"] is True, "review manifest does not authorize exact controller and inventory")
    # Bind helpers and installed operational tools to the reviewed bytes.
    required = {TOOLS / name for name in ("maintenance_controller.py", "maintenance_state.py",
                    "nginx_generation.py", "verify_host_fence.py", "close_database.sql", "restore_database.sql")}
    required |= {LIB / name for name in ("rastisi_release.py", "offline_release.py",
                    "rastisi_common.py", "backup_evidence.py", "rastisi_app_task.py",
                    "offline_service_gate.py", "offline_maintenance_guard.py", "run_current_job.sh", "verify-offline-fence")}
    need(set(review["tool_sha256"]) == {str(p) for p in required}, "review tool inventory incomplete")
    for p in required:
        need(file_digest(p) == review["tool_sha256"][str(p)], "reviewed tool changed")
    with state.controller_lock(ROOT):
        # Re-read reviewed bytes while holding the host-wide controller lock.
        need(observe.read(ROOT / "inventory.json") == raw, "inventory changed before lock")
        c = Controller(inv, observe.digest(raw))
        getattr(c, phase.replace("-", "_"))()
    print(json.dumps({"ok": True, "run_id": run, "phase": phase}))


if __name__ == "__main__":
    try:
        main(sys.argv)
    except (OSError, RuntimeError, TypeError, KeyError, ValueError, subprocess.SubprocessError) as exc:
        detail = (": " + str(exc)) if isinstance(exc, GatePreflightError) else ""
        if isinstance(exc, subprocess.TimeoutExpired):
            detail = " (bounded subprocess observation or operation timed out)"
        print("Maintenance controller stopped: " + type(exc).__name__ + detail +
              ". Inspect durable journal and live state; never clear marker blindly.", file=sys.stderr)
        sys.exit(1)
