#!/usr/bin/env python3
"""RastiSi Package B verified backup sets, isolated restore verification, safe retention, and monitoring.

Standard library only (Python 3.8+) + pg_dump/pg_restore/psql + restic (0.14–0.16+ compatible, PG 15/16 compatible).

Subcommands:
    run            dump PostgreSQL, snapshot media + required encrypted config into restic, capture exact
                   64-hex snapshot IDs, detect concurrent media changes, verify, write versioned manifest,
                   and (with --with-restore-drill or run_restore_drill_on_run=yes) run isolated restore drill
    verify         re-verify a backup set by exact 64-hex snapshot IDs and manifest integrity (100% check)
    restore-drill  restore exact DB + media + config set to isolated scratch (independent scratch PG supported),
                   verify full private media inventory, all registered Django public/private FileFields,
                   schema/migrations, real post-hotfix ProductImage.upload_token semantics, and encrypted config
    status         report scheduled freshness (6h cadence) vs 90-minute release freshness, pins, disk, markers
    pin            pin a verified backup set so manifest-based retention preserves it
    unpin          remove a pin from a backup set
    retention      compute (default plan-only) or apply (--apply) manifest-based retention (3 newest verified+
                   restored sets + pins + all legacy/unclassified snapshots preserved; exact 64-hex IDs only)
    monitor        independent age, drill-age, disk-space (state/scratch/repo/PG, % + computed), timer,
                   alert-delivery, and failure-marker monitoring with alerts

Integrity vs. Authenticity:
  * manifest_sha256 and evidence_sha256 detect corruption and accidental swaps; they are NOT cryptographic
    authenticity signatures. Authenticity relies on OS privilege separation (app-user-owned state directory).
  * Detailed media file inventories are stored privately under state_dir/private/ (0700 dir, 0600 files).
    Public state files (0644) contain only minimal non-sensitive identifiers, counts, sizes, and digests.
"""

import argparse
import calendar
import configparser
import fcntl
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

# Source tree: deploy/release. Installed layout: /usr/local/lib/rastisi.
_lib = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_lib / ("rastisi" if (_lib / "rastisi" / "rastisi_common.py").is_file() else "release")))
import rastisi_common as C  # noqa: E402

DEFAULT_V5_CONF = "/etc/rastisi/backup-v5.conf"
LEGACY_CONF = "/etc/rastisi/backup.conf"
DEFAULT_CONF = DEFAULT_V5_CONF
CONF_ENV = "RASTISI_BACKUP_CONF"
DRILL_NAME_RE = re.compile(r"^[a-z0-9_]{1,40}_drill_\d{8}t\d{6}$")
FULL_SNAPSHOT_ID_RE = re.compile(r"^[0-9a-f]{64}$")
BACKUP_SET_ID_RE = re.compile(r"^\d{8}T\d{6}Z-[0-9a-f]{12}$")

MANIFEST_VERSION = 2
EVIDENCE_VERSION = 2
UNFINISHED_RETENTION_STATUSES = ("forgetting", "pruning", "prune_failed")

# Complete registered RastiSi Django FileField / ImageField inventory (no arbitrary SQL).
PUBLIC_MEDIA_REF_FIELDS = (
    ("blog_blogpost", "cover_image"),
    ("catalog_attributevalue", "swatch_image"),
    ("catalog_brand", "logo"),
    ("catalog_category", "image"),
    ("catalog_merchantcollection", "image"),
    ("catalog_productimage", "image"),
    ("catalog_productimage", "thumbnail"),
    ("catalog_vendor", "logo"),
    ("content_footerpaymentlogo", "image"),
    ("content_footertrustbadge", "image"),
    ("content_heroslide", "desktop_image"),
    ("content_heroslide", "mobile_image"),
    ("content_mediaasset", "image"),
    ("content_promotionalbanner", "desktop_image"),
    ("content_promotionalbanner", "mobile_image"),
    ("content_storyrailitem", "image"),
    ("core_shopsettings", "favicon"),
    ("core_shopsettings", "gift_wrap_image"),
    ("core_shopsettings", "logo"),
    ("portal_platformconfiguration", "logo"),
    ("portal_publicsitephoto", "image"),
)

PRIVATE_MEDIA_REF_FIELDS = (
    ("billing_platformmanualpaymentclaim", "receipt"),
    ("core_exportjob", "file"),
    ("core_importjob", "error_report_file"),
    ("core_importjob", "source_file"),
)


class BackupError(Exception):
    def __init__(self, message="", category="backup_error"):
        super().__init__(message)
        self.category = category


class BackupBusy(BackupError):
    """A competing invocation is not a failure of the backup already running."""


def canonical_sha256(data, exclude_keys=()):
    filtered = {k: v for k, v in data.items() if k not in exclude_keys}
    raw = json.dumps(filtered, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def parse_bool(val, default=False):
    if val is None:
        return default
    return str(val).strip().lower() in ("1", "true", "yes", "on")


def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def parse_utc(ts):
    if not isinstance(ts, str) or not ts:
        return None
    try:
        return calendar.timegm(time.strptime(ts, "%Y-%m-%dT%H:%M:%SZ"))
    except ValueError:
        return None


def read_tooling_version():
    for path in (_lib / "rastisi" / "TOOLING_VERSION", _lib / "release" / "TOOLING_VERSION"):
        try:
            if path.is_file():
                return path.read_text(encoding="utf-8").strip()
        except OSError:
            continue
    return "unknown"


def resolve_config_path(path=None, v5_path=DEFAULT_V5_CONF, legacy_path=LEGACY_CONF):
    explicit = path or os.environ.get(CONF_ENV)
    if explicit:
        if not Path(explicit).is_file():
            raise BackupError("backup config not found: %s" % Path(explicit).name, category="config_not_found")
        return str(explicit)
    v5_exists = Path(v5_path).is_file()
    legacy_exists = Path(legacy_path).is_file()
    if v5_exists and legacy_exists:
        raise BackupError(
            "ambiguous backup config: both backup-v5.conf and backup.conf exist; set RASTISI_BACKUP_CONF",
            category="config_ambiguous",
        )
    if v5_exists:
        return str(v5_path)
    if legacy_exists:
        return str(legacy_path)
    raise BackupError("backup config not found (checked backup-v5.conf and backup.conf)", category="config_not_found")


class Conf:
    def __init__(self, path=None):
        resolved = resolve_config_path(path)
        self.path = resolved
        parser = configparser.ConfigParser(interpolation=None)
        parser.read(resolved, encoding="utf-8")
        if not parser.has_section("backup"):
            raise BackupError("backup config has no [backup] section", category="config_invalid")
        self.v = dict(parser.items("backup"))
        for key in ("env_file", "state_dir", "restic_repository", "restic_password_file", "media_root"):
            if not self.v.get(key):
                raise BackupError("backup config is missing %s" % key, category="config_invalid")

    def get(self, key, default=None):
        val = self.v.get(key)
        return val if val not in (None, "") else default

    def int(self, key, default):
        return int(self.get(key, default))

    def float(self, key, default):
        return float(self.get(key, default))

    def bool(self, key, default=False):
        return parse_bool(self.get(key), default)

    @property
    def state(self):
        return Path(self.v["state_dir"])

    @property
    def manifests_dir(self):
        return self.state / "manifests"

    @property
    def private_manifests_dir(self):
        return self.state / "private" / "manifests"


def say(msg, secrets=()):
    sys.stdout.write("%s %s\n" % (now_iso(), C.redact(msg, secrets)))
    sys.stdout.flush()


def report_progress(phase):
    # Fixed observational event; never include command output, config or data.
    try:
        print("RASTISI_PROGRESS_V1 backup." + phase, file=sys.stderr, flush=True)
    except (OSError, ValueError):
        # Observation must never abort the privileged operation.
        pass


class Tools:
    def __init__(self, conf):
        self.conf = conf
        self.app_env = C.parse_env_file(conf.get("env_file"))
        self.secrets = C.secret_values(self.app_env)
        url = self.app_env.get("DATABASE_URL", "")
        parsed = urlparse(url)
        if parsed.scheme not in ("postgres", "postgresql") or not parsed.path.strip("/"):
            raise BackupError("DATABASE_URL in the environment file is not a postgres:// URL")
        self.db = unquote(parsed.path.strip("/"))
        self.pg_env = {
            "PGHOST": parsed.hostname or "",
            "PGPORT": str(parsed.port or 5432),
            "PGUSER": unquote(parsed.username or ""),
            "PGPASSWORD": unquote(parsed.password or ""),
            "PGDATABASE": self.db,
            "PGCONNECT_TIMEOUT": "15",
        }
        for key, values in parse_qs(parsed.query, keep_blank_values=True).items():
            if key not in ("sslmode", "sslrootcert", "sslcert", "sslkey", "sslcrl", "sslpassword") or len(values) != 1:
                raise BackupError("unsupported DATABASE_URL query parameter: %s" % key)
            self.pg_env["PG" + key.upper()] = values[0]
            if key == "sslpassword":
                self.secrets.add(values[0])
        self.pg_bin = conf.get("pg_bin_dir") or ""
        restic_env = C.parse_env_file(conf.get("restic_env_file")) if conf.get("restic_env_file") else {}
        self.restic_env = dict(
            restic_env,
            RESTIC_REPOSITORY=conf.get("restic_repository"),
            RESTIC_PASSWORD_FILE=conf.get("restic_password_file"),
        )
        self.secrets |= C.secret_values(restic_env)
        self.restic = conf.get("restic_cmd", "restic").split()

    def pg(self, name):
        return os.path.join(self.pg_bin, name) if self.pg_bin else name

    def base_env(self):
        return {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "LC_ALL", "HOME", "TMPDIR")}

    def run(self, cmd, env_extra=None, timeout=3600, stdin=None, stdout=None, check=True, what=""):
        env = self.base_env()
        env.update(env_extra or {})
        try:
            proc = subprocess.run(
                cmd,
                env=env,
                capture_output=stdout is None,
                text=stdout is None,
                timeout=timeout,
                stdin=stdin,
                stdout=stdout,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise BackupError("%s failed (%s)" % (what or Path(cmd[0]).name, exc.__class__.__name__)) from exc
        if check and proc.returncode != 0:
            err = C.redact(((proc.stderr or "") if stdout is None else "")[-800:], self.secrets)
            raise BackupError("%s failed (exit %d): %s" % (what or Path(cmd[0]).name, proc.returncode, err.strip()))
        return proc

    def restic_run(self, *args, **kw):
        return self.run(self.restic + list(args), env_extra=self.restic_env, what="restic " + (args[0] if args else ""), **kw)


# ============================================================================================================ locks & state
def lock_file(conf):
    conf.state.mkdir(parents=True, exist_ok=True)
    fh = open(str(conf.state / "backup.lock"), "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        raise BackupBusy("another backup/drill is running")
    deploy = None
    path = conf.get("deploy_lock_file")
    if path:
        try:
            deploy = open(path, "r")
            fcntl.flock(deploy, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            fh.close()
            if deploy:
                deploy.close()
            raise BackupBusy("deployment in progress; backup/drill not started")
        except OSError:
            fh.close()
            if deploy:
                deploy.close()
            raise BackupError("deployment lock is missing or unreadable")

    class HeldLocks:
        def close(self):
            if deploy:
                deploy.close()
            fh.close()

    return HeldLocks()


def write_state(conf, name, data):
    # Minimal non-sensitive public state readable by deploy user without secret access.
    conf.state.mkdir(parents=True, exist_ok=True)
    C.atomic_write_json(conf.state / name, data, mode=0o644)


def write_private_json(path, data):
    """Write sensitive inventory data readable only by the application user (0700 dir, 0600 file)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(str(path.parent.parent), 0o700)
    os.chmod(str(path.parent), 0o700)
    C.atomic_write_json(path, data, mode=0o600)


def mark_in_progress(conf, operation, backup_set_id=None):
    write_state(
        conf,
        "IN_PROGRESS.json",
        {"operation": operation, "backup_set_id": backup_set_id, "pid": os.getpid(), "started_at": now_iso()},
    )


def clear_in_progress(conf):
    try:
        (conf.state / "IN_PROGRESS.json").unlink()
    except FileNotFoundError:
        pass


def write_manifest(conf, manifest):
    conf.manifests_dir.mkdir(parents=True, exist_ok=True)
    set_id = manifest["backup_set_id"]
    if not BACKUP_SET_ID_RE.fullmatch(set_id):
        raise BackupError("invalid backup_set_id")
    signed = dict(manifest)
    signed["manifest_sha256"] = canonical_sha256(signed, exclude_keys=("manifest_sha256",))
    C.atomic_write_json(conf.manifests_dir / ("%s.json" % set_id), signed, mode=0o644)
    return signed


def load_manifest(conf, set_id):
    if not BACKUP_SET_ID_RE.fullmatch(set_id or ""):
        raise BackupError("invalid backup_set_id")
    path = conf.manifests_dir / ("%s.json" % set_id)
    data = C.read_json(path)
    if not isinstance(data, dict):
        raise BackupError("backup manifest not found or unreadable: %s" % set_id)
    verify_manifest_integrity(data)
    return data


def verify_manifest_integrity(manifest):
    if not isinstance(manifest, dict):
        raise BackupError("manifest is not a JSON object")
    if manifest.get("manifest_version") != MANIFEST_VERSION:
        raise BackupError("unsupported manifest_version: %r" % (manifest.get("manifest_version"),))
    recorded = manifest.get("manifest_sha256", "")
    if not C.SHA256_RE.fullmatch(recorded):
        raise BackupError("manifest missing valid manifest_sha256")
    computed = canonical_sha256(manifest, exclude_keys=("manifest_sha256",))
    if computed != recorded:
        raise BackupError("manifest integrity check failed (corrupted or modified): %s" % manifest.get("backup_set_id", "?"))
    snaps = manifest.get("snapshots") or {}
    for kind in ("db", "media", "config"):
        sid = (snaps.get(kind) or {}).get("id", "")
        if not FULL_SNAPSHOT_ID_RE.fullmatch(sid):
            raise BackupError("manifest missing exact 64-hex %s snapshot id" % kind)


def list_manifests(conf):
    if not conf.manifests_dir.is_dir():
        return []
    out = []
    for p in sorted(conf.manifests_dir.glob("*.json")):
        if p.name.endswith(".media.json"):
            continue
        data = C.read_json(p)
        if isinstance(data, dict) and data.get("manifest_version") == MANIFEST_VERSION:
            out.append((p, data))
    return out


def _local_repo_path(conf):
    repo = (conf.get("restic_repository") or "").strip()
    if repo.startswith("/") or repo.startswith("./"):
        return Path(repo)
    return None


def disk_metrics(path):
    target = Path(path)
    while not target.exists() and target != target.parent:
        target = target.parent
    usage = shutil.disk_usage(str(target))
    free_mb = round(usage.free / (1024.0 * 1024.0), 1)
    free_pct = round((usage.free / float(usage.total)) * 100.0, 2) if usage.total else 0.0
    return {"free_bytes": usage.free, "total_bytes": usage.total, "free_mb": free_mb, "free_percent": free_pct}


def check_disk_space(conf, path, required_bytes=0, label="storage"):
    m = disk_metrics(path)
    min_mb = conf.int("min_free_mb", 64)
    min_pct = conf.float("min_free_percent", 15.0)
    min_bytes = max(min_mb * 1024 * 1024, int(required_bytes))
    if m["free_bytes"] < min_bytes:
        raise BackupError(
            "insufficient free disk space on %s: %.1f MB available, need %.1f MB"
            % (label, m["free_mb"], min_bytes / (1024.0 * 1024.0)),
            category="disk_space",
        )
    if m["free_percent"] < min_pct:
        raise BackupError(
            "insufficient free disk space percent on %s: %.1f%% available, need %.1f%%"
            % (label, m["free_percent"], min_pct),
            category="disk_space",
        )
    return m["free_bytes"]


def resolve_source_sha(conf):
    explicit = conf.get("source_sha")
    if explicit:
        if not C.SHA_RE.fullmatch(explicit):
            raise BackupError("configured source_sha is not a valid 40-hex commit SHA")
        return explicit
    active_file = conf.get("active_release_file")
    if active_file and Path(active_file).is_file():
        active = C.read_json(active_file, {})
        sha = (active or {}).get("sha")
        if sha and C.SHA_RE.fullmatch(sha):
            return sha
    return None


def publish_release_evidence(conf, manifest):
    """Write durable minimal release_evidence.json ONLY when manifest is release-eligible."""
    verify_manifest_integrity(manifest)
    if not manifest.get("release_eligible"):
        raise BackupError("cannot publish release evidence for non-eligible backup set")
    snaps = manifest["snapshots"]
    ev = {
        "evidence_version": EVIDENCE_VERSION,
        "backup_set_id": manifest["backup_set_id"],
        "manifest_sha256": manifest["manifest_sha256"],
        "source_sha": manifest.get("source_sha"),
        "tooling_version": manifest.get("tooling_version"),
        "finished_at": manifest.get("finished_at"),
        "verified_at": manifest.get("verified_at"),
        "restored_at": manifest.get("restored_at"),
        "db_snapshot_id": snaps["db"]["id"],
        "media_snapshot_id": snaps["media"]["id"],
        "config_snapshot_id": snaps["config"]["id"],
        "db_sha256": snaps["db"]["sha256"],
        "db_bytes": snaps["db"]["bytes"],
        "media_inventory_sha256": snaps["media"]["inventory_sha256"],
        "config_inventory_sha256": snaps["config"]["inventory_sha256"],
        "release_eligible": True,
    }
    ev["evidence_sha256"] = canonical_sha256(ev, exclude_keys=("evidence_sha256",))
    write_state(conf, "release_evidence.json", ev)
    return ev


def invalidate_release_evidence(conf, reason, affected_set_id=None):
    """Durably invalidate release_evidence.json so a failed restore/verify can never authorize deployment."""
    ev = C.read_json(conf.state / "release_evidence.json")
    if not isinstance(ev, dict):
        return
    if affected_set_id and ev.get("backup_set_id") not in (affected_set_id, None):
        # Even if a different set failed, mark release_eligible False so stale evidence cannot bypass failure
        pass
    ev["release_eligible"] = False
    ev["invalidated_at"] = now_iso()
    ev["invalidation_reason"] = reason
    ev["evidence_sha256"] = canonical_sha256(ev, exclude_keys=("evidence_sha256",))
    write_state(conf, "release_evidence.json", ev)


# ====================================================================================================== restic & inventory
def restic_backup_exact(tools, path, tags, host_label, timeout):
    """Run ``restic backup --json`` and return the exact 64-hex snapshot_id (Restic 0.14–0.16+ compatible)."""
    cmd = ["backup", "--json", "--host", host_label]
    for tag in tags:
        cmd.extend(["--tag", tag])
    cmd.append(str(path))
    proc = tools.restic_run(*cmd, timeout=timeout)
    snap_id = None
    summary = {}
    for line in (proc.stdout or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if obj.get("message_type") == "summary" and obj.get("snapshot_id"):
            snap_id = obj["snapshot_id"]
            summary = obj
    if not snap_id:
        raise BackupError("restic backup did not return a snapshot_id")
    if not FULL_SNAPSHOT_ID_RE.fullmatch(snap_id):
        # Restic 0.14/0.15 emits the 8-hex short_id; resolve that exact ID (never 'latest' or tag recency).
        if not re.fullmatch(r"[0-9a-f]{8,64}", snap_id):
            raise BackupError("restic backup returned malformed snapshot_id")
        resolved = json.loads(tools.restic_run("snapshots", "--json", snap_id).stdout or "[]")
        matches = [
            s["id"]
            for s in resolved
            if isinstance(s, dict)
            and FULL_SNAPSHOT_ID_RE.fullmatch(s.get("id", ""))
            and s["id"].startswith(snap_id)
            and all(t in (s.get("tags") or []) for t in tags)
        ]
        if len(matches) != 1:
            raise BackupError("could not uniquely resolve exact 64-hex snapshot_id for %s" % snap_id)
        snap_id = matches[0]
    return snap_id, summary


def scan_directory_inventory(root):
    """Return sorted list of {path, size, mtime_ns, sha256} for all regular files under root."""
    root = Path(root)
    items = []
    total_bytes = 0
    for p in sorted(root.rglob("*")):
        if p.is_symlink() or not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        st = p.stat()
        digest = C.sha256_file(p)
        items.append({"path": rel, "size": st.st_size, "mtime_ns": st.st_mtime_ns, "sha256": digest})
        total_bytes += st.st_size
    stable = [{"path": i["path"], "size": i["size"], "sha256": i["sha256"]} for i in items]
    inv_sha = hashlib.sha256(
        json.dumps(stable, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    ).hexdigest()
    return items, stable, total_bytes, inv_sha


def diff_inventories(pre_items, post_items):
    pre_map = {i["path"]: i for i in pre_items}
    post_map = {i["path"]: i for i in post_items}
    added = len(set(post_map) - set(pre_map))
    deleted = len(set(pre_map) - set(post_map))
    modified = sum(
        1
        for p in (set(pre_map) & set(post_map))
        if pre_map[p]["sha256"] != post_map[p]["sha256"] or pre_map[p]["size"] != post_map[p]["size"]
    )
    # Return counts only (no private filenames in public manifests or error messages)
    return {"added_count": added, "deleted_count": deleted, "modified_count": modified}


def find_dump_path_in_snapshot(tools, snapshot_id):
    if not FULL_SNAPSHOT_ID_RE.fullmatch(snapshot_id or ""):
        raise BackupError("refusing to inspect non-exact snapshot id")
    ls = tools.restic_run("ls", snapshot_id, "--json").stdout
    path = None
    for line in ls.splitlines():
        try:
            node = json.loads(line)
        except ValueError:
            continue
        if node.get("type") == "file" and node.get("path", "").endswith("/rastisi.dump"):
            path = node["path"]
    if not path:
        raise BackupError("rastisi.dump is missing from snapshot %s" % snapshot_id[:12])
    return path


def fetch_stored_dump(tools, dest, snapshot_id=None, dump_path=None):
    if not snapshot_id or not FULL_SNAPSHOT_ID_RE.fullmatch(snapshot_id):
        raise BackupError("exact 64-hex db snapshot_id is required to fetch stored dump")
    path = dump_path or find_dump_path_in_snapshot(tools, snapshot_id)
    with open(str(dest), "wb") as out:
        tools.run(
            tools.restic + ["dump", snapshot_id, path],
            env_extra=tools.restic_env,
            stdout=out,
            what="restic dump",
        )


def verify_stored_dump(tools, conf, expected_sha, snapshot_id=None, dump_path=None):
    tmp = Path(tempfile.mkdtemp(prefix="rastisi-verify-", dir=conf.get("tmp_dir") or None))
    try:
        os.chmod(str(tmp), 0o700)
        fetch_stored_dump(tools, tmp / "d.dump", snapshot_id=snapshot_id, dump_path=dump_path)
        if C.sha256_file(tmp / "d.dump") != expected_sha:
            raise BackupError("the dump read back from the repository does not match what was dumped")
        tools.run([tools.pg("pg_restore"), "--list", str(tmp / "d.dump")], what="pg_restore --list (stored dump)")
    finally:
        shutil.rmtree(str(tmp), ignore_errors=True)


def list_repo_snapshots(tools):
    proc = tools.restic_run("snapshots", "--json")
    snaps = json.loads(proc.stdout or "[]")
    return {s["id"]: s for s in snaps if isinstance(s, dict) and FULL_SNAPSHOT_ID_RE.fullmatch(s.get("id", ""))}


def psql(tools, db, sql, admin_env=None):
    env = dict(admin_env or tools.pg_env, PGDATABASE=db)
    proc = tools.run([tools.pg("psql"), "-X", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-c", sql], env_extra=env, what="psql")
    return proc.stdout.strip()


def query_migrations_digest(tools, db, admin_env=None):
    has_tbl = psql(
        tools,
        db,
        "SELECT 1 FROM information_schema.tables WHERE table_schema='public' AND table_name='django_migrations'",
        admin_env=admin_env,
    )
    if has_tbl != "1":
        return 0, None
    rows = [
        line
        for line in psql(
            tools,
            db,
            "SELECT app || '.' || name FROM django_migrations ORDER BY app, name",
            admin_env=admin_env,
        ).splitlines()
        if line
    ]
    digest = hashlib.sha256("\n".join(rows).encode("utf-8")).hexdigest()
    return len(rows), digest


# ================================================================================================================= alert
def alert(conf, subject, body, secrets=()):
    cmd, to = conf.get("alert_cmd"), conf.get("alert_to")
    marker = conf.state / "ALERT_DELIVERY_FAILED"
    try:
        if not cmd or not to or "CHANGE_ME" in to:
            raise BackupError("alert path is not configured")
        proc = subprocess.run(
            shlex.split(cmd) + [subject, to],
            input=C.redact(body, secrets),
            text=True,
            timeout=60,
            capture_output=True,
        )
        if proc.returncode != 0:
            raise BackupError("alert command exited %d" % proc.returncode)
    except (BackupError, OSError, subprocess.TimeoutExpired):
        sys.stderr.write("ALERT DELIVERY FAILED\n")
        conf.state.mkdir(parents=True, exist_ok=True)
        marker.write_text(now_iso() + " alert delivery failed\n", encoding="utf-8")
        return False
    if marker.exists():
        marker.unlink()
    return True


# =================================================================================================================== run
def cmd_run(conf, args):
    lock = lock_file(conf)
    tools = Tools(conf)
    started = time.time()
    failure_marker = conf.state / "BACKUP_FAILED"
    tmp_parent = conf.get("tmp_dir") or None
    if tmp_parent:
        Path(tmp_parent).mkdir(parents=True, exist_ok=True)

    avail_bytes = check_disk_space(conf, tmp_parent or tempfile.gettempdir(), label="scratch")
    check_disk_space(conf, conf.state, label="state")
    repo_local = _local_repo_path(conf)
    if repo_local is not None:
        check_disk_space(conf, repo_local, label="repository")
    if conf.get("pg_data_dir"):
        check_disk_space(conf, conf.get("pg_data_dir"), label="pg_data")

    work = Path(tempfile.mkdtemp(prefix="rastisi-backup-", dir=tmp_parent))
    os.chmod(str(work), 0o700)

    backup_set_id = "%s-%s" % (C.utc_stamp(), os.urandom(6).hex())
    host_label = conf.get("host_label", "rastisi")
    set_tag = "set:%s" % backup_set_id
    timings = {}
    mark_in_progress(conf, "run", backup_set_id=backup_set_id)
    try:
        say("backup started (set %s, database %s)" % (backup_set_id, tools.db), tools.secrets)
        media = Path(conf.get("media_root"))
        if not media.is_dir():
            raise BackupError("configured media_root does not exist")

        report_progress("inventory")
        # 0. Pre-snapshot media inventory (for concurrent write/delete/replacement detection)
        pre_media_items, pre_media_stable, media_bytes, pre_media_inv_sha = scan_directory_inventory(media)

        report_progress("dump")
        # 1. Database dump
        t0 = time.time()
        dump = work / "db" / "rastisi.dump"
        dump.parent.mkdir()
        tools.run(
            [tools.pg("pg_dump"), "--format=custom", "--no-owner", "--no-privileges", "--file", str(dump)],
            env_extra=tools.pg_env,
            what="pg_dump",
        )
        size = dump.stat().st_size
        if size < conf.int("min_dump_bytes", 2048):
            raise BackupError("the dump is suspiciously small (%d bytes)" % size)
        toc = tools.run([tools.pg("pg_restore"), "--list", str(dump)], what="pg_restore --list").stdout
        tables = len(re.findall(r"\bTABLE DATA\b", toc))
        if tables < conf.int("min_tables", 1):
            raise BackupError("the dump contains only %d tables" % tables)
        digest = C.sha256_file(dump)
        toc_sha = hashlib.sha256(toc.encode("utf-8")).hexdigest()
        mig_count, mig_sha = query_migrations_digest(tools, tools.db)
        (work / "db" / "MANIFEST.json").write_text(
            json.dumps(
                {
                    "backup_set_id": backup_set_id,
                    "database": tools.db,
                    "taken_at": now_iso(),
                    "bytes": size,
                    "sha256": digest,
                    "tables_with_data": tables,
                    "schema_toc_sha256": toc_sha,
                    "migrations_count": mig_count,
                    "migrations_sha256": mig_sha,
                },
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        timings["db_dump"] = round(time.time() - t0, 3)
        say("database dumped: %d bytes, %d tables with data, sha256 %s" % (size, tables, digest[:12]))

        # Check computed scratch/repo space against actual DB + media sizes
        computed_req = int((size * 2) + media_bytes + (32 * 1024 * 1024))
        check_disk_space(conf, tmp_parent or tempfile.gettempdir(), required_bytes=computed_req, label="scratch")
        if repo_local is not None:
            check_disk_space(conf, repo_local, required_bytes=int(size + media_bytes), label="repository")

        report_progress("config")
        # 2. Required encrypted config staging (fail closed if any required file missing)
        t0 = time.time()
        cfgdir = work / "config"
        cfgdir.mkdir()
        raw_cfg_list = [x.strip() for x in (conf.get("config_files") or "").split(",") if x.strip()]
        if not raw_cfg_list:
            raise BackupError("config_files is empty; required encrypted config snapshot cannot be omitted")
        cfg_count = 0
        missing_count = 0
        seen_names = set()
        for label in raw_cfg_list:
            src = Path(label)
            if not src.is_file():
                missing_count += 1
                continue
            if src.name in seen_names:
                raise BackupError("duplicate config filename in config_files")
            seen_names.add(src.name)
            shutil.copy2(str(src), str(cfgdir / src.name))
            cfg_count += 1
        if missing_count:
            raise BackupError("required config file(s) missing (%d missing)" % missing_count)
        _, cfg_stable, cfg_bytes, cfg_inv_sha = scan_directory_inventory(cfgdir)
        timings["config_stage"] = round(time.time() - t0, 3)

        report_progress("snapshots")
        # 3. Snapshots with exact 64-hex ID capture (never reconstruct by tag recency)
        t0 = time.time()
        db_snap_id, _ = restic_backup_exact(tools, work / "db", ["db", set_tag], host_label, timeout=7200)
        timings["db_snapshot"] = round(time.time() - t0, 3)

        t0 = time.time()
        cfg_snap_id, _ = restic_backup_exact(tools, cfgdir, ["config", set_tag], host_label, timeout=1800)
        timings["config_snapshot"] = round(time.time() - t0, 3)

        t0 = time.time()
        media_snap_id, _ = restic_backup_exact(tools, media, ["media", set_tag], host_label, timeout=14400)
        timings["media_snapshot"] = round(time.time() - t0, 3)

        # 3b. Post-snapshot media consistency check (counts only, no private filenames leaked)
        post_media_items, post_media_stable, post_media_bytes, post_media_inv_sha = scan_directory_inventory(media)
        changes = diff_inventories(pre_media_items, post_media_items)
        consistent = (changes["added_count"] + changes["deleted_count"] + changes["modified_count"]) == 0
        if not consistent:
            if conf.bool("reconcile_concurrent_media", False):
                say("concurrent media change detected; attempting one-shot media snapshot reconciliation")
                media_snap_id, _ = restic_backup_exact(tools, media, ["media", set_tag], host_label, timeout=14400)
                recheck_items, recheck_stable, recheck_bytes, recheck_inv_sha = scan_directory_inventory(media)
                recheck_diff = diff_inventories(post_media_items, recheck_items)
                if (recheck_diff["added_count"] + recheck_diff["deleted_count"] + recheck_diff["modified_count"]) > 0:
                    raise BackupError("concurrent media writes persisted during reconciliation; backup aborted")
                post_media_stable, media_bytes, pre_media_inv_sha = recheck_stable, recheck_bytes, recheck_inv_sha
                consistent = True
            elif conf.bool("fail_on_concurrent_media_change", True):
                raise BackupError(
                    "concurrent media write/delete/replacement detected during backup (added=%d, deleted=%d, modified=%d)"
                    % (changes["added_count"], changes["deleted_count"], changes["modified_count"])
                )
            else:
                pre_media_stable, media_bytes, pre_media_inv_sha = post_media_stable, post_media_bytes, post_media_inv_sha

        report_progress("verify")
        # 4. Exact-ID verification BEFORE publishing state or planning retention
        t0 = time.time()
        dump_path = find_dump_path_in_snapshot(tools, db_snap_id)
        verify_stored_dump(tools, conf, digest, snapshot_id=db_snap_id, dump_path=dump_path)
        subset = conf.get("check_read_data_subset", "100%")
        tools.restic_run("check", "--read-data-subset", subset, timeout=7200)
        timings["verify"] = round(time.time() - t0, 3)
        say("verification passed (exact dump %s + restic integrity subset %s)" % (db_snap_id[:12], subset))

        # Store detailed media & config inventories PRIVATELY (0700 dir, 0600 files)
        media_inv_rel = "private/manifests/%s.media.json" % backup_set_id
        write_private_json(conf.state / media_inv_rel, {"backup_set_id": backup_set_id, "files": pre_media_stable})
        cfg_inv_rel = "private/manifests/%s.config.json" % backup_set_id
        write_private_json(conf.state / cfg_inv_rel, {"backup_set_id": backup_set_id, "files": cfg_stable})

        verified_at = now_iso()
        source_sha = resolve_source_sha(conf)
        tooling_ver = read_tooling_version()
        scratch_required = int((size * 2) + media_bytes + cfg_bytes + (32 * 1024 * 1024))
        # Fail-closed default: isolated restore verification is REQUIRED before release eligibility!
        require_restore = conf.bool("require_restore_for_release", True)

        timings["total"] = round(time.time() - started, 3)
        manifest = {
            "manifest_version": MANIFEST_VERSION,
            "backup_set_id": backup_set_id,
            "status": "verified",
            "release_eligible": (not require_restore) and consistent,
            "created_at": verified_at,
            "verified_at": verified_at,
            "restored_at": None,
            "finished_at": verified_at,
            "source_sha": source_sha,
            "tooling_version": tooling_ver,
            "host_label": host_label,
            "database": tools.db,
            "snapshots": {
                "db": {
                    "id": db_snap_id,
                    "short_id": db_snap_id[:8],
                    "bytes": size,
                    "sha256": digest,
                    "dump_path": dump_path,
                    "tables_with_data": tables,
                    "schema_toc_sha256": toc_sha,
                    "migrations_count": mig_count,
                    "migrations_sha256": mig_sha,
                },
                "media": {
                    "id": media_snap_id,
                    "short_id": media_snap_id[:8],
                    "file_count": len(pre_media_stable),
                    "total_bytes": media_bytes,
                    "inventory_sha256": pre_media_inv_sha,
                },
                "config": {
                    "id": cfg_snap_id,
                    "short_id": cfg_snap_id[:8],
                    "file_count": cfg_count,
                    "inventory_sha256": cfg_inv_sha,
                },
            },
            "media_inventory_file": media_inv_rel,
            "config_inventory_file": cfg_inv_rel,
            "media_consistency": {"consistent": consistent, "concurrent_changes": changes},
            "timings_seconds": timings,
            "disk_requirements": {
                "dump_bytes": size,
                "media_bytes": media_bytes,
                "config_bytes": cfg_bytes,
                "scratch_required_bytes": scratch_required,
                "available_bytes_at_run": avail_bytes,
            },
            "evidence": {
                "verify_subset": subset,
                "verify_ok": True,
                "restore_drill_ok": False,
                "restore_report": None,
            },
        }
        manifest = write_manifest(conf, manifest)

        # Integrated isolated restore drill (default in scheduled service via --with-restore-drill)
        if getattr(args, "with_restore_drill", False) or conf.bool("run_restore_drill_on_run", False):
            manifest = _perform_restore_drill(conf, tools, manifest)

        report_progress("evidence")
        if manifest.get("release_eligible"):
            publish_release_evidence(conf, manifest)
            for m_name in ("RESTORE_DRILL_FAILED",):
                mp = conf.state / m_name
                if mp.exists():
                    mp.unlink()

        write_state(
            conf,
            "last_backup.json",
            {
                "manifest_version": MANIFEST_VERSION,
                "backup_set_id": backup_set_id,
                "manifest_sha256": manifest["manifest_sha256"],
                "finished_at": manifest["finished_at"],
                "verified": True,
                "release_eligible": manifest["release_eligible"],
                "source_sha": source_sha,
                "db_snapshot": db_snap_id[:8],
                "db_snapshot_id": db_snap_id,
                "media_snapshot": media_snap_id[:8],
                "media_snapshot_id": media_snap_id,
                "config_snapshot": cfg_snap_id[:8],
                "config_snapshot_id": cfg_snap_id,
                "db_bytes": size,
                "db_sha256": digest,
                "seconds": int(time.time() - started),
            },
        )
        if failure_marker.exists():
            failure_marker.unlink()

        # 5. Manifest-based retention (default plan-only; never overwrites unfinished plan)
        ret_mode = (conf.get("retention_mode") or "plan-only").strip().lower()
        if ret_mode in ("plan-only", "apply") and conf.get("retention", "yes") != "no":
            apply_ret = ret_mode == "apply"
            _run_retention_locked(conf, tools, apply_plan=apply_ret, keep_sets=conf.int("keep_sets", 3), manage_in_progress=False)
            if apply_ret:
                say("retention applied")
            else:
                say("retention plan recorded (non-destructive plan-only mode)")

        clear_in_progress(conf)
        say("backup finished OK in %.2fs (set %s)" % (time.time() - started, backup_set_id))
        return 0
    except BackupError as exc:
        conf.state.mkdir(parents=True, exist_ok=True)
        failure_marker.write_text("%s %s\n" % (now_iso(), C.redact(str(exc), tools.secrets)), encoding="utf-8")
        info = C.read_json(conf.state / "last_backup.json", {})
        if isinstance(info, dict) and info:
            info["verified_newer_failed_at"] = now_iso()
            write_state(conf, "last_backup.json", info)
        invalidate_release_evidence(conf, "backup run failed", affected_set_id=backup_set_id)
        clear_in_progress(conf)
        say("BACKUP FAILED: %s (the previous good backup was not touched)" % exc, tools.secrets)
        alert(conf, "RastiSi backup FAILED", str(exc), tools.secrets)
        return 1
    finally:
        shutil.rmtree(str(work), ignore_errors=True)
        lock.close()


# ================================================================================================================ verify
def cmd_verify(conf, args):
    report_progress("verify")
    lock = lock_file(conf)
    tools = Tools(conf)
    mark_in_progress(conf, "verify", backup_set_id=getattr(args, "set_id", None))
    try:
        set_id = getattr(args, "set_id", None)
        info = C.read_json(conf.state / "last_backup.json", {})
        if not set_id and isinstance(info, dict):
            set_id = info.get("backup_set_id")

        if set_id:
            manifest = load_manifest(conf, set_id)
            snaps = manifest["snapshots"]
            repo_snaps = list_repo_snapshots(tools)
            for kind in ("db", "media", "config"):
                sid = snaps[kind]["id"]
                if sid not in repo_snaps:
                    raise BackupError("exact %s snapshot %s missing from repository" % (kind, sid[:12]))
            verify_stored_dump(
                tools,
                conf,
                snaps["db"]["sha256"],
                snapshot_id=snaps["db"]["id"],
                dump_path=snaps["db"].get("dump_path"),
            )
            tools.restic_run("check", "--read-data-subset", "100%", timeout=21600)
            manifest["verified_at"] = now_iso()
            manifest["evidence"]["verify_ok"] = True
            manifest = write_manifest(conf, manifest)
            if manifest.get("release_eligible"):
                publish_release_evidence(conf, manifest)
            clear_in_progress(conf)
            say("stored backup set %s re-verified" % set_id)
            return 0

        if not isinstance(info, dict) or not info.get("db_sha256"):
            raise BackupError("no verified backup is recorded")
        verify_stored_dump(tools, conf, info["db_sha256"])
        tools.restic_run("check", "--read-data-subset", "100%", timeout=21600)
        clear_in_progress(conf)
        say("stored backup re-verified")
        return 0
    except BackupError as exc:
        conf.state.mkdir(parents=True, exist_ok=True)
        (conf.state / "BACKUP_FAILED").write_text(now_iso() + " verification failed\n", encoding="utf-8")
        info = C.read_json(conf.state / "last_backup.json", {})
        if isinstance(info, dict):
            info.update(verified=False, verification_failed_at=now_iso())
            write_state(conf, "last_backup.json", info)
        invalidate_release_evidence(conf, "verification failed")
        clear_in_progress(conf)
        say("VERIFY FAILED: %s" % exc, tools.secrets)
        alert(conf, "RastiSi backup verification FAILED", str(exc), tools.secrets)
        return 1
    finally:
        lock.close()


# ========================================================================================================= restore-drill
def _resolve_admin_env(conf, tools):
    """Resolve scratch PostgreSQL admin environment (supports dedicated scratch PostgreSQL instance)."""
    admin_env = dict(tools.pg_env)
    admin_file = conf.get("drill_admin_env_file")
    if admin_file:
        values = C.parse_env_file(admin_file)
        if not all(values.get(k) for k in ("PGHOST", "PGUSER", "PGPASSWORD")):
            raise BackupError("drill_admin_env_file must configure PGHOST, PGUSER and PGPASSWORD")
        admin_env.update({k: v for k, v in values.items() if k in ("PGHOST", "PGPORT", "PGUSER", "PGPASSWORD")})
        tools.secrets |= C.secret_values(values)
    admin_url = conf.get("drill_admin_url")
    if admin_url:
        p = urlparse(admin_url)
        admin_env.update(
            PGHOST=p.hostname or "",
            PGPORT=str(p.port or 5432),
            PGUSER=unquote(p.username or ""),
            PGPASSWORD=unquote(p.password or ""),
        )
        tools.secrets.add(unquote(p.password or ""))
    if conf.bool("require_independent_scratch", False):
        _assert_independent_scratch(conf, tools, admin_env, bool(admin_file or admin_url))
    return admin_env


_LOCAL_HOSTS = frozenset({"", "localhost", "127.0.0.1", "::1", "[::1]"})


def _same_pg_endpoint(host_a, port_a, host_b, port_b):
    def norm(host):
        host = (host or "").strip().lower()
        return "local" if host in _LOCAL_HOSTS else host
    return norm(host_a) == norm(host_b) and str(port_a or "5432") == str(port_b or "5432")


def _assert_independent_scratch(conf, tools, admin_env, configured):
    """Never restore next to production data. With ``require_independent_scratch = yes`` the drill must target a PostgreSQL
    server that is demonstrably not the live one, with its own role (not the application role).

    Without a dedicated ``drill_admin_env_file`` or ``drill_admin_url`` the drill would silently reuse the live cluster and
    the application's credentials; an env file that leaves ``PGPORT`` out would silently keep the live port.
    """
    def refuse(reason):
        raise BackupError("independent scratch PostgreSQL required: %s" % reason, category="scratch_not_independent")

    if not configured:
        refuse("neither drill_admin_env_file nor drill_admin_url is configured")
    admin_file = conf.get("drill_admin_env_file")
    if admin_file and not conf.get("drill_admin_url"):
        explicit = C.parse_env_file(admin_file)
        if not explicit.get("PGPORT"):
            refuse("drill_admin_env_file must set PGPORT explicitly")
    if _same_pg_endpoint(admin_env.get("PGHOST"), admin_env.get("PGPORT"), tools.pg_env.get("PGHOST"), tools.pg_env.get("PGPORT")):
        refuse("the scratch server is the live server (same host and port)")
    if admin_env.get("PGUSER") and admin_env.get("PGUSER") == tools.pg_env.get("PGUSER"):
        refuse("the drill role must differ from the application role")


def _find_restored_subtree(restore_root, expected_rel_files):
    restore_root = Path(restore_root)
    if not expected_rel_files:
        return restore_root
    sample_rel = expected_rel_files[0]
    sample_name = Path(sample_rel).name
    for candidate in restore_root.rglob(sample_name):
        if not candidate.is_file():
            continue
        rel_parts = Path(sample_rel).parts
        base = candidate
        for _ in rel_parts:
            base = base.parent
        if (base / sample_rel).is_file():
            return base
    return None


def _resolve_media_ref_in_set(rel, restored_rel_set, *, is_private, public_subdir, private_subdir):
    """Resolve a Django FileField relative path against the restored media snapshot tree."""
    rel = rel.strip().lstrip("/")
    candidates = []
    if is_private:
        if private_subdir:
            candidates.append("%s/%s" % (private_subdir.strip("/"), rel))
        candidates.append(rel)
    else:
        if public_subdir:
            candidates.append("%s/%s" % (public_subdir.strip("/"), rel))
        candidates.append(rel)
    return any(c in restored_rel_set for c in candidates)


def _verify_restored_media_and_refs(conf, tools, manifest, scratch_db, admin_env, tmp):
    snaps = manifest["snapshots"]
    media_id = snaps["media"]["id"]
    inv_rel = manifest.get("media_inventory_file")
    if not inv_rel:
        raise BackupError("manifest is missing media_inventory_file")
    inv_doc = C.read_json(conf.state / inv_rel)
    if not isinstance(inv_doc, dict) or not isinstance(inv_doc.get("files"), list):
        raise BackupError("private media inventory file is missing or unreadable")
    expected_files = inv_doc["files"]
    computed_inv_sha = hashlib.sha256(
        json.dumps(expected_files, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    ).hexdigest()
    if computed_inv_sha != snaps["media"]["inventory_sha256"]:
        raise BackupError("private media inventory hash does not match manifest")

    media_restore_dir = tmp / "media_restore"
    media_restore_dir.mkdir(mode=0o700)
    tools.restic_run("restore", media_id, "--target", str(media_restore_dir), timeout=7200)

    expected_paths = [f["path"] for f in expected_files]
    restored_base = _find_restored_subtree(media_restore_dir, expected_paths)
    if expected_paths and restored_base is None:
        raise BackupError("restored media snapshot %s is missing expected media tree" % media_id[:12])

    checked = 0
    missing_count = 0
    mismatched_count = 0
    restored_rel_set = set()
    if restored_base is not None:
        for entry in expected_files:
            rel = entry["path"]
            fpath = restored_base / rel
            if not fpath.is_file():
                missing_count += 1
                continue
            if fpath.stat().st_size != entry["size"] or C.sha256_file(fpath) != entry["sha256"]:
                mismatched_count += 1
                continue
            checked += 1
            restored_rel_set.add(rel)

    if missing_count:
        raise BackupError("restored media missing %d expected file(s)" % missing_count)
    if mismatched_count:
        raise BackupError("restored media hash/size mismatch on %d file(s)" % mismatched_count)

    # Determine public/private subdirs (handles both /srv/rastisi/shared and flat /media layouts)
    media_root_path = Path(conf.get("media_root"))
    public_subdir = conf.get("public_media_subdir")
    private_subdir = conf.get("private_media_subdir")
    if public_subdir is None and (media_root_path / "media").is_dir():
        public_subdir = "media"
    if private_subdir is None and (media_root_path / "private_media").is_dir():
        private_subdir = "private_media"

    # Query ALL registered RastiSi FileField / ImageField columns present in scratch DB (no arbitrary SQL)
    table_cols = {}
    col_rows = psql(
        tools,
        scratch_db,
        "SELECT table_name || '.' || column_name FROM information_schema.columns WHERE table_schema='public'",
        admin_env,
    ).splitlines()
    for tc in col_rows:
        if "." in tc:
            t, c = tc.split(".", 1)
            table_cols.setdefault(t, set()).add(c)

    pub_checked, pub_missing = 0, 0
    priv_checked, priv_missing = 0, 0
    fields_checked = 0

    for tbl, col in PUBLIC_MEDIA_REF_FIELDS:
        if col not in table_cols.get(tbl, ()):
            continue
        fields_checked += 1
        rows = [
            r.strip()
            for r in psql(
                tools,
                scratch_db,
                'SELECT "%s" FROM "%s" WHERE "%s" IS NOT NULL AND "%s" <> \'\'' % (col, tbl, col, col),
                admin_env,
            ).splitlines()
            if r.strip()
        ]
        for rel in rows:
            pub_checked += 1
            if not _resolve_media_ref_in_set(
                rel, restored_rel_set, is_private=False, public_subdir=public_subdir, private_subdir=private_subdir
            ):
                pub_missing += 1

    for tbl, col in PRIVATE_MEDIA_REF_FIELDS:
        if col not in table_cols.get(tbl, ()):
            continue
        fields_checked += 1
        rows = [
            r.strip()
            for r in psql(
                tools,
                scratch_db,
                'SELECT "%s" FROM "%s" WHERE "%s" IS NOT NULL AND "%s" <> \'\'' % (col, tbl, col, col),
                admin_env,
            ).splitlines()
            if r.strip()
        ]
        for rel in rows:
            priv_checked += 1
            if not _resolve_media_ref_in_set(
                rel, restored_rel_set, is_private=True, public_subdir=public_subdir, private_subdir=private_subdir
            ):
                priv_missing += 1

    if pub_missing or priv_missing:
        raise BackupError(
            "DB references media file(s) absent from restored media snapshot (public_missing=%d, private_missing=%d)"
            % (pub_missing, priv_missing)
        )

    return {
        "checked": checked,
        "expected": len(expected_files),
        "mismatched": 0,
        "registered_fields_checked": fields_checked,
        "db_media_refs_checked": pub_checked + priv_checked,
        "public_refs_checked": pub_checked,
        "private_refs_checked": priv_checked,
        "db_media_refs_missing": 0,
    }


def _verify_restored_config(conf, tools, manifest, tmp):
    snaps = manifest["snapshots"]
    cfg_id = snaps["config"]["id"]
    inv_rel = manifest.get("config_inventory_file")
    inv_doc = C.read_json(conf.state / inv_rel) if inv_rel else None
    if not isinstance(inv_doc, dict) or not isinstance(inv_doc.get("files"), list) or not inv_doc["files"]:
        raise BackupError("private config inventory is missing or empty")
    expected_names = [f["path"] for f in inv_doc["files"]]

    cfg_restore_dir = tmp / "config_restore"
    cfg_restore_dir.mkdir(mode=0o700)
    tools.restic_run("restore", cfg_id, "--target", str(cfg_restore_dir), timeout=1800)

    restored_base = _find_restored_subtree(cfg_restore_dir, expected_names)
    if restored_base is None:
        raise BackupError("restored config snapshot %s is missing expected config files" % cfg_id[:12])
    _, restored_stable, _, restored_inv_sha = scan_directory_inventory(restored_base)
    if len(restored_stable) != len(expected_names):
        raise BackupError("restored config file count mismatch (%d != %d)" % (len(restored_stable), len(expected_names)))
    if restored_inv_sha != snaps["config"]["inventory_sha256"]:
        raise BackupError("restored config inventory hash does not match manifest")
    return {"file_count": len(restored_stable), "inventory_verified": True}


def _verify_app_invariants(conf, tools, scratch_db, tables, admin_env):
    """Verify real RastiSi schema and post-hotfix ORM invariants in scratch DB."""
    checks = {}
    if "catalog_productimage" in tables:
        # Actual Production ProductImage.upload_token is a nullable, indexed UUIDField (NOT globally unique).
        meta = psql(
            tools,
            scratch_db,
            "SELECT data_type || '|' || is_nullable FROM information_schema.columns "
            "WHERE table_schema='public' AND table_name='catalog_productimage' AND column_name='upload_token'",
            admin_env,
        )
        if meta:
            dtype, nullable = meta.split("|", 1)
            if dtype != "uuid" or nullable != "YES":
                raise BackupError("schema invariant failed: catalog_productimage.upload_token expected nullable uuid")
            idx_count = int(
                psql(
                    tools,
                    scratch_db,
                    "SELECT count(*) FROM pg_indexes WHERE schemaname='public' "
                    "AND tablename='catalog_productimage' AND indexdef ILIKE '%upload_token%'",
                    admin_env,
                )
                or "0"
            )
            if idx_count < 1:
                raise BackupError("schema invariant failed: catalog_productimage.upload_token index missing")
            checks["productimage_upload_token_nullable_indexed_uuid"] = True
    if "orders_order" in tables:
        has_total = int(
            psql(
                tools,
                scratch_db,
                "SELECT count(*) FROM information_schema.columns WHERE table_schema='public' "
                "AND table_name='orders_order' AND column_name='total'",
                admin_env,
            )
            or "0"
        )
        if has_total == 1:
            bad = int(psql(tools, scratch_db, "SELECT count(*) FROM orders_order WHERE total < 0", admin_env) or "0")
            if bad > 0:
                raise BackupError("ORM invariant failed: %d orders with negative total" % bad)
            checks["orders_non_negative_total"] = True
    return checks


def _perform_restore_drill(conf, tools, manifest):
    report_progress("restore")
    verify_manifest_integrity(manifest)
    snaps = manifest["snapshots"]
    set_id = manifest["backup_set_id"]

    scratch = "%s_drill_%s" % (tools.db[:30].lower(), time.strftime("%Y%m%dt%H%M%S", time.gmtime()))
    if scratch == tools.db or not DRILL_NAME_RE.match(scratch):
        raise BackupError("refusing: invalid scratch database name")

    req_bytes = (manifest.get("disk_requirements") or {}).get("scratch_required_bytes", 0)
    tmp_parent = conf.get("tmp_dir") or None
    check_disk_space(conf, tmp_parent or tempfile.gettempdir(), required_bytes=req_bytes, label="scratch")

    admin_env = _resolve_admin_env(conf, tools)
    tmp = Path(tempfile.mkdtemp(prefix="rastisi-drill-", dir=tmp_parent))
    os.chmod(str(tmp), 0o700)
    created = False
    started = time.time()
    try:
        say("restore drill: restoring exact set %s into isolated scratch %s" % (set_id, scratch))
        dump_file = tmp / "d.dump"
        fetch_stored_dump(tools, dump_file, snapshot_id=snaps["db"]["id"], dump_path=snaps["db"].get("dump_path"))
        if C.sha256_file(dump_file) != snaps["db"]["sha256"]:
            raise BackupError("restored dump sha256 does not match manifest")
        toc = tools.run([tools.pg("pg_restore"), "--list", str(dump_file)], what="pg_restore --list").stdout
        if hashlib.sha256(toc.encode("utf-8")).hexdigest() != snaps["db"]["schema_toc_sha256"]:
            raise BackupError("restored dump catalog digest does not match manifest")

        psql(tools, "postgres", 'CREATE DATABASE "%s"' % scratch, admin_env)
        created = True
        tools.run(
            [tools.pg("pg_restore"), "--no-owner", "--no-privileges", "--exit-on-error", "--dbname", scratch, str(dump_file)],
            env_extra=dict(admin_env, PGDATABASE=scratch),
            timeout=7200,
            what="pg_restore",
        )

        tables = [
            t
            for t in psql(
                tools,
                scratch,
                "SELECT table_name FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE' ORDER BY 1",
                admin_env,
            ).splitlines()
            if t
        ]
        live_tables = [
            t
            for t in psql(
                tools,
                tools.db,
                "SELECT table_name FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE' ORDER BY 1",
            ).splitlines()
            if t
        ]
        missing = sorted(set(live_tables) - set(tables))
        if missing:
            raise BackupError("tables missing from the restored copy: %s" % ", ".join(missing[:10]))

        mig_count, mig_sha = query_migrations_digest(tools, scratch, admin_env=admin_env)
        if snaps["db"].get("migrations_sha256") is not None and mig_sha != snaps["db"]["migrations_sha256"]:
            raise BackupError("restored django_migrations digest does not match manifest")

        critical = [
            t.strip()
            for t in (
                conf.get("critical_tables")
                or "stores_store,orders_order,auth_user,subscriptions_storesubscription,billing_subscriptioninvoice"
            ).split(",")
            if t.strip() in tables
        ]
        report = {}
        for table in critical:
            live = int(psql(tools, tools.db, 'SELECT count(*) FROM "%s"' % table))
            restored = int(psql(tools, scratch, 'SELECT count(*) FROM "%s"' % table, admin_env))
            report[table] = {"live_now": live, "restored": restored}
            if restored == 0 and live > 0 and live > conf.int("drill_empty_tolerance_rows", 0):
                raise BackupError("critical table %s is empty in the restored copy but has %d rows live" % (table, live))

        invariants = _verify_app_invariants(conf, tools, scratch, set(tables), admin_env)
        media_report = _verify_restored_media_and_refs(conf, tools, manifest, scratch, admin_env, tmp)
        config_report = _verify_restored_config(conf, tools, manifest, tmp)

        elapsed = round(time.time() - started, 3)
        restored_at = now_iso()
        manifest["restored_at"] = restored_at
        manifest["status"] = "verified_and_restored"
        manifest["timings_seconds"]["restore_drill"] = elapsed
        manifest["evidence"]["restore_drill_ok"] = True
        manifest["evidence"]["restore_report"] = {
            "scratch_db": scratch,
            "tables": len(tables),
            "migrations_count": mig_count,
            "critical": report,
            "invariants": invariants,
            "media": media_report,
            "config": config_report,
            "seconds": elapsed,
        }
        consistent = (manifest.get("media_consistency") or {}).get("consistent", True)
        manifest["release_eligible"] = bool(manifest["evidence"]["verify_ok"] and consistent)
        manifest = write_manifest(conf, manifest)

        write_state(
            conf,
            "last_restore_drill.json",
            {
                "finished_at": restored_at,
                "ok": True,
                "backup_set_id": set_id,
                "manifest_sha256": manifest["manifest_sha256"],
                "scratch_db": scratch,
                "tables": len(tables),
                "migrations_count": mig_count,
                "critical": report,
                "invariants": invariants,
                "media_sample": media_report,
                "config": config_report,
                "seconds": int(elapsed),
                "elapsed_seconds": elapsed,
            },
        )
        say(
            "restore drill OK (set %s): %d tables, critical counts %s, media %s"
            % (set_id, len(tables), json.dumps(report), json.dumps(media_report))
        )
        return manifest
    finally:
        if created:
            try:
                assert DRILL_NAME_RE.match(scratch) and scratch != tools.db
                psql(tools, "postgres", 'DROP DATABASE IF EXISTS "%s"' % scratch, admin_env)
                say("scratch database dropped")
            except Exception as exc:  # noqa: BLE001
                say("WARNING: could not drop %s: %s" % (scratch, exc.__class__.__name__))
        shutil.rmtree(str(tmp), ignore_errors=True)


def cmd_restore_drill(conf, args):
    lock = lock_file(conf)
    tools = Tools(conf)
    set_id = getattr(args, "set_id", None)
    if not set_id:
        info = C.read_json(conf.state / "last_backup.json", {})
        set_id = (info or {}).get("backup_set_id")
    mark_in_progress(conf, "restore-drill", backup_set_id=set_id)
    manifest = None
    try:
        if not set_id:
            raise BackupError("no backup_set_id recorded; refusing to guess snapshot by tag recency")
        manifest = load_manifest(conf, set_id)
        manifest = _perform_restore_drill(conf, tools, manifest)
        if manifest.get("release_eligible"):
            publish_release_evidence(conf, manifest)
            for m_name in ("RESTORE_DRILL_FAILED",):
                mp = conf.state / m_name
                if mp.exists():
                    mp.unlink()
            info = C.read_json(conf.state / "last_backup.json", {})
            if isinstance(info, dict) and info.get("backup_set_id") == set_id:
                info["release_eligible"] = True
                info["manifest_sha256"] = manifest["manifest_sha256"]
                info.pop("restore_drill_failed_at", None)
                write_state(conf, "last_backup.json", info)
        clear_in_progress(conf)
        return 0
    except BackupError as exc:
        failed_at = now_iso()
        redacted = C.redact(str(exc), tools.secrets)
        # Durably invalidate affected manifest and release readiness!
        if isinstance(manifest, dict):
            manifest["release_eligible"] = False
            manifest["status"] = "restore_failed"
            manifest["restore_failed_at"] = failed_at
            manifest["evidence"]["restore_drill_ok"] = False
            write_manifest(conf, manifest)
        conf.state.mkdir(parents=True, exist_ok=True)
        (conf.state / "RESTORE_DRILL_FAILED").write_text("%s %s\n" % (failed_at, redacted), encoding="utf-8")
        invalidate_release_evidence(conf, "restore drill failed", affected_set_id=set_id)
        info = C.read_json(conf.state / "last_backup.json", {})
        if isinstance(info, dict) and info:
            info["release_eligible"] = False
            info["restore_drill_failed_at"] = failed_at
            write_state(conf, "last_backup.json", info)
        write_state(
            conf,
            "last_restore_drill.json",
            {"finished_at": failed_at, "ok": False, "backup_set_id": set_id, "error": redacted},
        )
        clear_in_progress(conf)
        say("RESTORE DRILL FAILED: %s" % exc, tools.secrets)
        alert(conf, "RastiSi restore drill FAILED", str(exc), tools.secrets)
        return 1
    finally:
        lock.close()


# =================================================================================================== pin / unpin / retention
def load_pins(conf):
    data = C.read_json(conf.state / "pins.json", {})
    return data if isinstance(data, dict) else {}


def cmd_pin(conf, args):
    lock = lock_file(conf)
    try:
        manifest = load_manifest(conf, args.set_id)
        pins = load_pins(conf)
        pins[args.set_id] = {
            "pinned_at": now_iso(),
            "reason": (args.reason or "operator pin").strip()[:200],
            "manifest_sha256": manifest["manifest_sha256"],
        }
        write_state(conf, "pins.json", pins)
        say("pinned backup set %s" % args.set_id)
        return 0
    finally:
        lock.close()


def cmd_unpin(conf, args):
    lock = lock_file(conf)
    try:
        pins = load_pins(conf)
        if args.set_id not in pins:
            raise BackupError("backup set %s is not pinned" % args.set_id)
        del pins[args.set_id]
        write_state(conf, "pins.json", pins)
        say("unpinned backup set %s" % args.set_id)
        return 0
    finally:
        lock.close()


def _snapshot_belongs_to_set(repo_snap, set_id):
    """Verify exact snapshot ownership via per-set tag before any destructive forget."""
    tags = repo_snap.get("tags") or []
    return ("set:%s" % set_id) in tags


def _build_retention_plan(conf, tools, keep_sets):
    if (conf.state / "BACKUP_FAILED").exists():
        raise BackupError("refusing retention while BACKUP_FAILED marker is present")
    if (conf.state / "RESTORE_DRILL_FAILED").exists():
        raise BackupError("refusing retention while RESTORE_DRILL_FAILED marker is present")
    if keep_sets < 1:
        raise BackupError("keep_sets must be >= 1")

    repo_snaps = list_repo_snapshots(tools)
    pins = load_pins(conf)
    all_manifests = list_manifests(conf)

    managed_snap_ids = set()
    complete_sets = []
    incomplete_snap_ids = set()
    incomplete_set_ids = []
    # Fail-closed default: every counted set MUST be both verified AND restored!
    require_restore = conf.bool("require_restore_for_release", True)

    for _path, m in all_manifests:
        if m.get("pruned_at"):
            continue
        try:
            verify_manifest_integrity(m)
        except BackupError:
            for kind in ("db", "media", "config"):
                sid = ((m.get("snapshots") or {}).get(kind) or {}).get("id", "")
                if FULL_SNAPSHOT_ID_RE.fullmatch(sid):
                    incomplete_snap_ids.add(sid)
            incomplete_set_ids.append(m.get("backup_set_id", "unknown"))
            continue

        sids = [m["snapshots"][k]["id"] for k in ("db", "media", "config")]
        managed_snap_ids.update(sids)
        present_in_repo = all(sid in repo_snaps for sid in sids)
        ev = m.get("evidence") or {}
        is_complete = bool(
            present_in_repo
            and ev.get("verify_ok")
            and (ev.get("restore_drill_ok") if require_restore else True)
            and (m.get("media_consistency") or {}).get("consistent", True)
        )
        if is_complete:
            complete_sets.append(m)
        else:
            incomplete_snap_ids.update(sids)
            incomplete_set_ids.append(m["backup_set_id"])

    complete_sets.sort(key=lambda m: (m.get("finished_at") or "", m["backup_set_id"]), reverse=True)

    retained_sets = complete_sets[:keep_sets]
    retained_ids = {m["backup_set_id"] for m in retained_sets}
    pinned_ids = {m["backup_set_id"] for m in complete_sets if m["backup_set_id"] in pins}
    # Also protect any pinned incomplete set
    for _path, m in all_manifests:
        sid_set = m.get("backup_set_id")
        if sid_set in pins:
            pinned_ids.add(sid_set)
            for k in ("db", "media", "config"):
                sid = ((m.get("snapshots") or {}).get(k) or {}).get("id", "")
                if FULL_SNAPSHOT_ID_RE.fullmatch(sid):
                    incomplete_snap_ids.add(sid)

    keep_all_ids = retained_ids | pinned_ids

    protected_snaps = set(incomplete_snap_ids)
    for m in complete_sets:
        if m["backup_set_id"] in keep_all_ids:
            for k in ("db", "media", "config"):
                protected_snaps.add(m["snapshots"][k]["id"])

    # Every snapshot in repo NOT owned by a managed manifest is legacy/unclassified -> ALWAYS PROTECTED
    legacy_snaps = sorted(sid for sid in repo_snaps if sid not in managed_snap_ids)
    protected_snaps.update(legacy_snaps)

    expired_sets = []
    forget_snap_ids = []
    forget_owner_map = {}
    for m in complete_sets:
        sid_set = m["backup_set_id"]
        if sid_set in keep_all_ids:
            continue
        snaps_for_set = [m["snapshots"][k]["id"] for k in ("db", "media", "config")]
        safe_to_forget = []
        for s in snaps_for_set:
            if (
                FULL_SNAPSHOT_ID_RE.fullmatch(s)
                and s in repo_snaps
                and s not in protected_snaps
                and _snapshot_belongs_to_set(repo_snaps[s], sid_set)
            ):
                safe_to_forget.append(s)
                forget_owner_map[s] = sid_set
        expired_sets.append(sid_set)
        forget_snap_ids.extend(safe_to_forget)

    forget_snap_ids = list(dict.fromkeys(forget_snap_ids))
    plan = {
        "plan_version": 2,
        "plan_id": "%s-%s" % (C.utc_stamp(), os.urandom(4).hex()),
        "created_at": now_iso(),
        "status": "planned",
        "keep_sets": keep_sets,
        "retained_set_ids": [m["backup_set_id"] for m in retained_sets],
        "pinned_set_ids": sorted(pinned_ids),
        "incomplete_set_ids": sorted(incomplete_set_ids),
        "legacy_snapshot_ids": legacy_snaps,
        "expired_set_ids": expired_sets,
        "forget_snapshot_ids": forget_snap_ids,
        "forget_owner_map": forget_owner_map,
    }
    return plan, protected_snaps, repo_snaps


def _run_retention_locked(conf, tools, apply_plan=False, keep_sets=3, manage_in_progress=True):
    plan_path = conf.state / "retention_plan.json"
    fail_marker = conf.state / "RETENTION_FAILED"
    check_disk_space(conf, conf.state, label="state")
    repo_local = _local_repo_path(conf)
    if repo_local is not None:
        check_disk_space(conf, repo_local, label="repository")

    existing = C.read_json(plan_path)
    is_unfinished = isinstance(existing, dict) and existing.get("status") in UNFINISHED_RETENTION_STATUSES

    # Never overwrite an unfinished plan in plan-only mode!
    if not apply_plan and is_unfinished:
        raise BackupError(
            "unfinished retention plan %s (status=%s) exists; resolve with `retention --apply` before replanning"
            % (existing.get("plan_id", "?"), existing.get("status"))
        )

    # Always revalidate CURRENT failure markers, pins, verified sets, and snapshot ownership under lock!
    fresh_plan, protected_snaps, repo_snaps = _build_retention_plan(conf, tools, keep_sets)

    if not apply_plan:
        write_state(conf, "retention_plan.json", fresh_plan)
        return fresh_plan

    if manage_in_progress:
        mark_in_progress(conf, "retention")

    try:
        if is_unfinished:
            sys.stderr.write(
                "%s resuming unfinished retention plan %s (status=%s) with live pin/state revalidation\n"
                % (now_iso(), existing.get("plan_id"), existing.get("status"))
            )
            plan = dict(existing)
            # Reconcile against CURRENT pins, CURRENT protected snapshots, and CURRENT repo ownership!
            old_owner_map = existing.get("forget_owner_map") or {}
            safe_remaining = []
            for sid in existing.get("forget_snapshot_ids", []):
                if not FULL_SNAPSHOT_ID_RE.fullmatch(sid):
                    continue
                if sid not in repo_snaps:
                    continue
                if sid in protected_snaps:
                    # Newly pinned or newly protected after failure: MUST NOT be forgotten!
                    continue
                owner_set = old_owner_map.get(sid) or fresh_plan["forget_owner_map"].get(sid)
                if not owner_set or not _snapshot_belongs_to_set(repo_snaps[sid], owner_set):
                    raise BackupError("snapshot %s failed ownership/tag verification during retention resume" % sid[:12])
                safe_remaining.append(sid)

            plan["retained_set_ids"] = fresh_plan["retained_set_ids"]
            plan["pinned_set_ids"] = fresh_plan["pinned_set_ids"]
            plan["forget_snapshot_ids"] = safe_remaining
            plan["expired_set_ids"] = [s for s in existing.get("expired_set_ids", []) if s not in set(fresh_plan["pinned_set_ids"]) and s not in set(fresh_plan["retained_set_ids"])]
        else:
            plan = fresh_plan
            write_state(conf, "retention_plan.json", plan)

        to_forget = plan["forget_snapshot_ids"]
        if not to_forget and not is_unfinished:
            plan["status"] = "completed"
            plan["completed_at"] = now_iso()
            write_state(conf, "retention_plan.json", plan)
            if manage_in_progress:
                clear_in_progress(conf)
            return plan

        # Final fail-closed validation before destructive forget
        for sid in to_forget:
            if not FULL_SNAPSHOT_ID_RE.fullmatch(sid) or sid in protected_snaps:
                raise BackupError("refusing to forget invalid or protected snapshot id")
            if sid not in repo_snaps:
                continue

        if to_forget:
            plan["status"] = "forgetting"
            write_state(conf, "retention_plan.json", plan)
            tools.restic_run("forget", *to_forget, timeout=7200)

        # Re-check failure markers and retained set presence right before prune
        if (conf.state / "BACKUP_FAILED").exists() or (conf.state / "RESTORE_DRILL_FAILED").exists():
            raise BackupError("failure marker appeared before prune; aborting")
        post_forget_snaps = list_repo_snapshots(tools)
        for rset in set(plan.get("retained_set_ids", []) + plan.get("pinned_set_ids", [])):
            m = load_manifest(conf, rset)
            for k in ("db", "media", "config"):
                if m["snapshots"][k]["id"] not in post_forget_snaps:
                    raise BackupError("retained/pinned snapshot missing before prune; aborting")

        plan["status"] = "pruning"
        write_state(conf, "retention_plan.json", plan)
        tools.restic_run("prune", timeout=7200)

        plan["status"] = "completed"
        plan["completed_at"] = now_iso()
        write_state(conf, "retention_plan.json", plan)
        for exp_id in plan.get("expired_set_ids", []):
            try:
                m = load_manifest(conf, exp_id)
                m["pruned_at"] = plan["completed_at"]
                write_manifest(conf, m)
            except BackupError:
                pass
        if fail_marker.exists():
            fail_marker.unlink()
        if manage_in_progress:
            clear_in_progress(conf)
        return plan
    except BackupError as exc:
        if "plan" in locals():
            plan["status"] = "prune_failed"
            plan["error"] = C.redact(str(exc), tools.secrets)
            write_state(conf, "retention_plan.json", plan)
        fail_marker.write_text("%s %s\n" % (now_iso(), C.redact(str(exc), tools.secrets)), encoding="utf-8")
        if manage_in_progress:
            clear_in_progress(conf)
        alert(conf, "RastiSi backup retention/prune FAILED", str(exc), tools.secrets)
        raise


def cmd_retention(conf, args):
    lock = lock_file(conf)
    tools = Tools(conf)
    try:
        keep = args.keep_sets if args.keep_sets is not None else conf.int("keep_sets", 3)
        plan = _run_retention_locked(conf, tools, apply_plan=bool(args.apply), keep_sets=keep, manage_in_progress=True)
        print(json.dumps(plan, indent=2, sort_keys=True))
        return 0
    except BackupError as exc:
        sys.stderr.write("%s RETENTION FAILED: %s\n" % (now_iso(), C.redact(str(exc), tools.secrets)))
        return 1
    finally:
        lock.close()


# ====================================================================================================== status & monitor
def _collect_status(conf):
    last = C.read_json(conf.state / "last_backup.json", {})
    drill = C.read_json(conf.state / "last_restore_drill.json", {})
    ev = C.read_json(conf.state / "release_evidence.json", {})
    plan = C.read_json(conf.state / "retention_plan.json", {})
    pins = load_pins(conf)

    now = time.time()
    age = None
    if isinstance(last, dict) and last.get("finished_at"):
        ts = parse_utc(last["finished_at"])
        if ts is not None:
            age = int((now - ts) / 60)

    drill_age = None
    if isinstance(drill, dict) and drill.get("finished_at"):
        ts = parse_utc(drill["finished_at"])
        if ts is not None:
            drill_age = int((now - ts) / 60)

    scheduled_limit = conf.int("scheduled_max_age_minutes", conf.int("max_age_minutes", 480))
    release_limit = conf.int("release_max_age_minutes", 90)
    backup_failed = (conf.state / "BACKUP_FAILED").exists()
    restore_failed = (conf.state / "RESTORE_DRILL_FAILED").exists()
    retention_failed = (conf.state / "RETENTION_FAILED").exists()
    alert_failed = (conf.state / "ALERT_DELIVERY_FAILED").exists()
    in_progress = (conf.state / "IN_PROGRESS.json").exists()
    unfinished_plan = isinstance(plan, dict) and plan.get("status") in UNFINISHED_RETENTION_STATUSES

    disk = {"state": disk_metrics(conf.state)}
    tmp_dir = conf.get("tmp_dir")
    if tmp_dir:
        disk["scratch"] = disk_metrics(tmp_dir)
    repo_local = _local_repo_path(conf)
    if repo_local is not None:
        disk["repository"] = disk_metrics(repo_local)
    if conf.get("pg_data_dir"):
        disk["pg_data"] = disk_metrics(conf.get("pg_data_dir"))

    scheduled_fresh = bool(
        isinstance(last, dict)
        and last.get("verified")
        and age is not None
        and 0 <= age <= scheduled_limit
        and not backup_failed
        and not restore_failed
        and not retention_failed
        and not in_progress
        and not unfinished_plan
    )
    release_fresh = bool(
        isinstance(ev, dict)
        and ev.get("release_eligible")
        and age is not None
        and 0 <= age <= release_limit
        and not backup_failed
        and not restore_failed
        and not retention_failed
        and not in_progress
        and not unfinished_plan
    )
    return {
        "last_backup": last,
        "release_evidence": ev,
        "backup_age_minutes": age,
        "scheduled_max_age_minutes": scheduled_limit,
        "release_max_age_minutes": release_limit,
        "scheduled_fresh": scheduled_fresh,
        "release_fresh": release_fresh,
        "last_restore_drill": drill,
        "restore_drill_age_minutes": drill_age,
        "pins": sorted(pins.keys()),
        "retention_plan_status": (plan or {}).get("status"),
        "disk": disk,
        "disk_free_mb": disk["state"]["free_mb"],
        "backup_failed_marker": backup_failed,
        "restore_drill_failed_marker": restore_failed,
        "retention_failed_marker": retention_failed,
        "alert_delivery_failed_marker": alert_failed,
        "in_progress_marker": in_progress,
    }


def cmd_status(conf, args):
    st = _collect_status(conf)
    print(json.dumps(st, indent=2, sort_keys=True))
    return 0 if st["scheduled_fresh"] else 1


def cmd_monitor(conf, args):
    st = _collect_status(conf)
    problems = []
    if st["in_progress_marker"]:
        problems.append("IN_PROGRESS marker present (operation active or crashed)")
    if st["backup_failed_marker"]:
        problems.append("BACKUP_FAILED marker present")
    if st["restore_drill_failed_marker"]:
        problems.append("RESTORE_DRILL_FAILED marker present")
    if st["retention_failed_marker"]:
        problems.append("RETENTION_FAILED marker present")
    if st["alert_delivery_failed_marker"]:
        problems.append("ALERT_DELIVERY_FAILED marker present")
    if st["retention_plan_status"] in UNFINISHED_RETENTION_STATUSES:
        problems.append("unfinished retention plan (status=%s)" % st["retention_plan_status"])
    if not st["scheduled_fresh"]:
        problems.append(
            "scheduled backup stale or unverified (age=%s min, limit=%s min)"
            % (st["backup_age_minutes"], st["scheduled_max_age_minutes"])
        )
    drill_limit = conf.int("drill_max_age_minutes", 10080)
    drill = st.get("last_restore_drill") or {}
    if conf.bool("monitor_require_drill", True):
        if not drill.get("ok") or st["restore_drill_age_minutes"] is None or st["restore_drill_age_minutes"] > drill_limit:
            problems.append(
                "restore drill missing, failed, or stale (age=%s min, limit=%s min)"
                % (st["restore_drill_age_minutes"], drill_limit)
            )

    min_mb = conf.int("min_free_mb", 64)
    min_pct = conf.float("min_free_percent", 15.0)
    alert_pct = conf.float("alert_free_percent", 25.0)
    # Compute dynamic threshold from latest backup DB + media size if available
    computed_mb = min_mb
    last_set = (st.get("last_backup") or {}).get("backup_set_id")
    if last_set:
        m = C.read_json(conf.manifests_dir / ("%s.json" % last_set))
        if isinstance(m, dict):
            req = (m.get("disk_requirements") or {}).get("scratch_required_bytes", 0)
            computed_mb = max(min_mb, int(req / (1024 * 1024)))

    for label, dm in st["disk"].items():
        thresh = computed_mb if label in ("scratch", "repository") else min_mb
        if dm["free_mb"] < thresh:
            problems.append("low disk space on %s: %.1f MB free < %d MB" % (label, dm["free_mb"], thresh))
        if dm["free_percent"] < min_pct:
            problems.append("low disk stop-threshold on %s: %.1f%% free < %.1f%%" % (label, dm["free_percent"], min_pct))
        elif dm["free_percent"] < alert_pct:
            problems.append("low disk alert-threshold on %s: %.1f%% free < %.1f%%" % (label, dm["free_percent"], alert_pct))

    if conf.bool("check_timer", False):
        timer_unit = conf.get("timer_unit", "rastisi-backup.timer")
        proc = subprocess.run(["systemctl", "is-active", timer_unit], capture_output=True, text=True, timeout=15)
        if proc.returncode != 0 or proc.stdout.strip() != "active":
            problems.append("systemd timer %s is not active" % timer_unit)

    report = {"ok": not problems, "problems": problems, "status": st}
    print(json.dumps(report, indent=2, sort_keys=True))
    if problems:
        alert(conf, "RastiSi backup monitor ALERT", "\n".join(problems))
        return 1
    return 0


# ================================================================================================================== main
def main(argv=None):
    ap = argparse.ArgumentParser(prog="rastisi_backup")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run")
    p_run.add_argument("--with-restore-drill", action="store_true", help="run isolated restore drill before finishing")

    p_ver = sub.add_parser("verify")
    p_ver.add_argument("--set-id", default=None, help="exact backup_set_id to verify")

    p_drill = sub.add_parser("restore-drill")
    p_drill.add_argument("--set-id", default=None, help="exact backup_set_id to restore-verify")

    sub.add_parser("status")

    p_pin = sub.add_parser("pin")
    p_pin.add_argument("set_id")
    p_pin.add_argument("--reason", default="")

    p_unpin = sub.add_parser("unpin")
    p_unpin.add_argument("set_id")

    p_ret = sub.add_parser("retention")
    p_ret.add_argument("--apply", action="store_true", help="apply planned manifest-based forget + prune")
    p_ret.add_argument("--keep-sets", type=int, default=None, help="number of newest complete sets to keep (default 3)")

    sub.add_parser("monitor")

    args = ap.parse_args(argv)
    try:
        conf = Conf()
        dispatch = {
            "run": cmd_run,
            "verify": cmd_verify,
            "restore-drill": cmd_restore_drill,
            "status": cmd_status,
            "pin": cmd_pin,
            "unpin": cmd_unpin,
            "retention": cmd_retention,
            "monitor": cmd_monitor,
        }
        return dispatch[args.cmd](conf, args)
    except BackupBusy:
        sys.stderr.write("another backup/drill is running\n")
        return 75
    except (BackupError, OSError, subprocess.TimeoutExpired, ValueError) as exc:
        detail = "%s:%s" % (exc.__class__.__name__, exc.category) if isinstance(exc, BackupError) else exc.__class__.__name__
        message = "backup %s failed (%s)" % (args.cmd, detail)
        sys.stderr.write(message + "\n")
        if "conf" in locals():
            conf.state.mkdir(parents=True, exist_ok=True)
            (conf.state / "BACKUP_FAILED").write_text(now_iso() + " " + message + "\n", encoding="utf-8")
            alert(conf, "RastiSi backup operation FAILED", message)
        return 2


if __name__ == "__main__":
    sys.exit(main())
