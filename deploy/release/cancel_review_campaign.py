#!/usr/bin/python3
"""Auditable, fail-closed, recoverable cancellation for the abandoned Lelefi REVIEW campaign.

Two-phase cancellation commit protocol:
  1. Holds .campaign.lock (root-owned, no symlinks) and deploy.lock (deploy-user-owned,
     no symlinks, inode preserved) throughout verification, cleanup, and commit.
  2. Never invokes rastisi_release.py status while holding deploy.lock (no recursive lock).
  3. Preserves original failed journal and original drop-in bytes idempotently before any
     mutation so retries after interruption or transient failure recover cleanly without
     overwriting historical evidence.
  4. Performs all critical final verifications (systemd active state, local HTTP with
     production Host header, public HTTPS availability without fence header, and on-disk
     canonical release state) BEFORE entering the commit phase.
  5. Prepare phase (armed still present): atomically writes cancelled.json with
     commit_state='prepared' and updates canonical result.json to phase='cancelling'
     (never 'cancelled').
  6. Commit phase: unlinks armed and calls fsync_dir(POLICY). If fsync_dir(POLICY) or
     final commit writes fail, immediately re-arms armed (fail-closed so no deployment
     can start) and leaves result.json non-cancelled. If a hard crash occurs after
     armed.unlink() before commit completes, retry recognizes the verified
     prepared/cancelling state, re-verifies health under both locks, ensures
     fsync_dir(POLICY), and completes commit to commit_state='committed' and
     phase='cancelled'.
  7. Permanently retains the started marker so the abandoned campaign cannot be restarted.
"""
import argparse
import configparser
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import sys
import tempfile

BASE = Path("/srv/rastisi")
CONFIG = Path("/etc/rastisi/deploy.conf")
POLICY = Path("/etc/rastisi/review-lelefi")
FENCE_ROOT = Path("/etc/rastisi/lelefi-fence")
APPROVAL_DIR = Path("/etc/rastisi/offline-approvals")
JOURNAL = Path("/var/lib/rastisi-review-lelefi/result.json")
VHOST = Path("/etc/nginx/sites-available/rastisi.conf")
VHOST_ENABLED = Path("/etc/nginx/sites-enabled/rastisi.conf")
ENV_FILE = Path("/etc/rastisi/rc-20261111.env")
SYSTEMD_DIR = Path("/etc/systemd/system")

RELEASE = "20261202T200658Z-174fc61665cd"
RUN = "20261203T044511Z-bc5ebc7d"
TARGET = "174fc61665cd441d15bead71a391a6da5e5cb0c5"
SOURCE = "df0d550979b200f5d83e05917a4b7c68593835e9"
ORIGINAL_VHOST_SHA256 = "fe1381dc03841472424ef4ab97334aebd71475b5b53600136eb60d6fea88b902"

WEB = "rastisi-rc-20261111.service"
WORKER = "rastisi-inbox-delivery.service"
CAMPAIGN_UNIT = "rastisi-review-lelefi.service"
DB = "rastisi_rc_20261111"
PORT = "18082"
DEFAULT_DEPLOY_USER = "rastisi-deploy"
DEFAULT_SMOKE_HOST = "rastisi.ir"

FORBIDDEN_MIGRATIONS = (
    ("catalog", "0045_product_subtitle"),
    ("catalog", "0046_stock_alert_requests"),
    ("catalog", "0047_productimage_upload_token"),
    ("content", "0028_store_contact_messages"),
    ("storefront_builder", "0023_resource_page_composition"),
)
FORBIDDEN_TABLES = (
    "catalog_stockalertrequest",
    "content_storecontactmessage",
)
FORBIDDEN_COLUMNS = (
    ("catalog_product", "subtitle"),
    ("catalog_productimage", "upload_token"),
    ("content_contentpage", "contact_form_enabled"),
    ("storefront_builder_storefrontpage", "resource_key"),
)
REQUIRED_CONSTRAINTS = (
    ("storefront_builder_storefrontpage", "storefront_page_unique_type_per_version"),
)
FORBIDDEN_CONSTRAINTS = (
    ("storefront_builder_storefrontpage", "storefront_page_unique_resource_per_version"),
)
EXPECTED_BASELINE_ACL = [
    {"grantable": False, "grantor": DB, "role": "PUBLIC"},
]
EXPECTED_CONNECT_ROLES = ("rasti_user", "rastisi_v6_app", DB)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def utc_now():
    return datetime.now(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def fsync_dir(directory: Path):
    dirfd = os.open(directory, os.O_DIRECTORY)
    try:
        os.fsync(dirfd)
    finally:
        os.close(dirfd)


def trusted(path: Path, *, expect_dir=False):
    for node in (path, *path.parents):
        st = node.lstat()
        is_ok = stat.S_ISDIR(st.st_mode) if (node != path or expect_dir) else stat.S_ISREG(st.st_mode)
        require(is_ok and st.st_uid == 0 and not (st.st_mode & 0o022), f"Untrusted path: {node}")


def ensure_no_symlink_ancestry(path: Path):
    for node in (path, *path.parents):
        st = node.lstat()
        require(not stat.S_ISLNK(st.st_mode), f"Symlink rejected in lock path: {node}")


def resolve_uid(username: str) -> int:
    return pwd.getpwnam(username).pw_uid


def open_and_lock_campaign() -> int:
    trusted(POLICY, expect_dir=True)
    lock_path = POLICY / ".campaign.lock"
    if lock_path.exists() or lock_path.is_symlink():
        st = lock_path.lstat()
        require(stat.S_ISREG(st.st_mode) and st.st_uid == 0 and not (st.st_mode & 0o022),
                f"Untrusted campaign lock: {lock_path}")
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        st = os.fstat(fd)
        require(stat.S_ISREG(st.st_mode) and st.st_uid == 0 and not (st.st_mode & 0o022),
                f"Invalid campaign lock file: {lock_path}")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except Exception:
        os.close(fd)
        raise


def open_and_lock_deploy(deploy_user: str) -> int:
    lock_path = BASE / "state/deploy.lock"
    ensure_no_symlink_ancestry(lock_path)
    expected_uid = resolve_uid(deploy_user)
    fd = os.open(lock_path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        st = os.fstat(fd)
        require(stat.S_ISREG(st.st_mode), "Invalid deploy.lock: not a regular file")
        require(st.st_uid == expected_uid, f"Unexpected deploy.lock owner uid {st.st_uid} (expected {expected_uid})")
        require(not (st.st_mode & 0o002), "Unsafe world-writable deploy.lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except Exception:
        os.close(fd)
        raise


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json_atomic(path: Path, payload: dict, mode: int = 0o644):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8") as stream:
        tmp = Path(stream.name)
        os.fchmod(stream.fileno(), mode)
        json.dump(payload, stream, indent=2, sort_keys=True)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    try:
        os.replace(tmp, path)
    except Exception:
        if tmp.exists():
            tmp.unlink()
        raise
    fsync_dir(path.parent)


def preserve_bytes_idempotent(dest: Path, expected_bytes: bytes, mode: int = 0o644) -> Path:
    """Persist evidence bytes once with O_EXCL; on retry, verify existing bytes match."""
    if dest.exists() or dest.is_symlink():
        trusted(dest)
        require(dest.read_bytes() == expected_bytes, f"Preserved evidence mismatch: {dest}")
        return dest
    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(expected_bytes)
            stream.flush()
            os.fsync(stream.fileno())
    except Exception:
        if dest.exists():
            dest.unlink()
        raise
    fsync_dir(dest.parent)
    return dest


def restore_armed_marker(armed_path: Path, run_id: str) -> None:
    """Best-effort fail-closed restoration of the armed marker on commit failure."""
    if armed_path.exists() or armed_path.is_symlink():
        return
    fd = os.open(armed_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(run_id + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    try:
        fsync_dir(armed_path.parent)
    except OSError:
        # Directory fsync itself may be the failing syscall; the restored file is already visible.
        pass


def run_cmd(args, timeout=30, stdin=None, check=True):
    return subprocess.run(
        args,
        check=check,
        timeout=timeout,
        text=True,
        input=stdin,
        capture_output=True,
        env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"},
    )


def sql(query: str) -> str:
    return run_cmd(
        [
            "/usr/sbin/runuser", "-u", "postgres", "--",
            "/usr/bin/psql", "-XAtq", "-v", "ON_ERROR_STOP=1",
            "-h", "/var/run/postgresql", "-d", DB,
        ],
        timeout=30,
        stdin=query,
    ).stdout.strip()


def check_service_active(unit: str) -> str:
    res = run_cmd(["/usr/bin/systemctl", "is-active", unit], timeout=15, check=False)
    return res.stdout.strip()


def check_local_health(smoke_host: str) -> int:
    require(bool(re.fullmatch(r"[a-z0-9.-]+", smoke_host)), f"Invalid smoke_host: {smoke_host}")
    res = run_cmd(
        [
            "/usr/bin/curl", "--noproxy", "*", "-sS", "-o", "/dev/null",
            "-H", f"Host: {smoke_host}",
            "-w", "%{http_code}", "--max-time", "8", f"http://127.0.0.1:{PORT}/",
        ],
        timeout=15,
    )
    return int(res.stdout.strip())


def check_public_https(hosts: list[str]) -> dict[str, int]:
    require(isinstance(hosts, list) and bool(hosts) and len(hosts) <= 32, "Missing public hosts for HTTPS verification")
    results = {}
    for host in hosts:
        require(bool(re.fullmatch(r"[a-z0-9.-]+", host)), f"Invalid public hostname: {host}")
        res = run_cmd(
            [
                "/usr/bin/curl", "--noproxy", "*", "-sS", "-D", "-", "-o", "/dev/null",
                "-w", "\n%{http_code}", "--max-time", "10", f"https://{host}/",
            ],
            timeout=15,
        )
        lines = res.stdout.splitlines()
        require(bool(lines) and lines[-1].strip().isdecimal(), f"Invalid HTTPS response for {host}")
        code = int(lines[-1].strip())
        headers = "\n".join(lines[:-1])
        require(200 <= code < 400, f"Public HTTPS check failed for {host}: HTTP {code}")
        require(not re.search(r"(?im)^x-rastisi-fence:", headers), f"Fence header still visible on {host}")
        results[host] = code
    return results


def load_public_hosts(smoke_host: str) -> list[str]:
    ingress_path = FENCE_ROOT / "evidence/ingress.json"
    if ingress_path.exists():
        trusted(ingress_path)
        ingress = read_json(ingress_path)
        hosts = ingress.get("public_hosts")
        if isinstance(hosts, list) and hosts:
            return hosts
    return [smoke_host]


def verify_canonical_on_disk() -> dict:
    """Verify canonical release state directly on disk without re-acquiring deploy.lock."""
    active_path = BASE / "state/active.json"
    current_link = BASE / "current"
    require(active_path.is_file() and not active_path.is_symlink(), "active.json missing")
    active = read_json(active_path)
    resolved_current = current_link.resolve(strict=True)
    require(resolved_current.parent == BASE / "releases", "Unexpected current symlink target")
    current_meta = read_json(resolved_current / "release.json")
    require(active.get("sha") == SOURCE and current_meta.get("sha") == SOURCE,
            "Active or current commit differs from verified production SHA")
    require(active.get("current") == resolved_current.name,
            "active.json current release disagrees with current symlink")
    require(not (BASE / "state/in_progress.json").exists(), "in_progress.json marker present")
    require(not (BASE / "state/INCIDENT").exists(), "INCIDENT marker present")
    return {"current": resolved_current.name, "sha": SOURCE}


def query_db_state() -> dict:
    mig_count = int(sql("SELECT count(*) FROM django_migrations;"))
    forbidden_migs = sql(
        "SELECT app || '.' || name FROM django_migrations WHERE (app, name) IN ("
        + ", ".join(f"('{a}','{n}')" for a, n in FORBIDDEN_MIGRATIONS)
        + ");"
    )
    forbidden_tables = sql(
        "SELECT table_name FROM information_schema.tables WHERE table_schema='public' AND table_name IN ("
        + ", ".join(f"'{t}'" for t in FORBIDDEN_TABLES)
        + ");"
    )
    forbidden_cols = sql(
        "SELECT table_name || '.' || column_name FROM information_schema.columns WHERE ("
        + " OR ".join(f"(table_name='{t}' AND column_name='{c}')" for t, c in FORBIDDEN_COLUMNS)
        + ");"
    )
    present_constraints = sql(
        """SELECT c.relname || '.' || con.conname
           FROM pg_constraint con
           JOIN pg_class c ON c.oid = con.conrelid
           JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE n.nspname = 'public' AND c.relname = 'storefront_builder_storefrontpage';"""
    )
    # Inspect ALL non-owner CONNECT grants on the database (complete relevant ACL)
    acl_raw = sql(
        """SELECT COALESCE(json_agg(json_build_object(
            'role', CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END,
            'grantor', pg_get_userbyid(a.grantor), 'grantable', a.is_grantable)
            ORDER BY a.grantee, a.grantor), '[]')
           FROM pg_database d, LATERAL aclexplode(COALESCE(d.datacl, acldefault('d', d.datdba))) a
           WHERE d.datname = current_database() AND a.privilege_type = 'CONNECT'
           AND a.grantee <> d.datdba;"""
    )
    role_connect = {}
    for role in EXPECTED_CONNECT_ROLES:
        ans = sql(f"SELECT has_database_privilege('{role}', '{DB}', 'CONNECT');")
        role_connect[role] = (ans == "t")
    return {
        "migration_count": mig_count,
        "forbidden_migrations": [x for x in forbidden_migs.splitlines() if x],
        "forbidden_tables": [x for x in forbidden_tables.splitlines() if x],
        "forbidden_columns": [x for x in forbidden_cols.splitlines() if x],
        "constraints": [x for x in present_constraints.splitlines() if x],
        "connect_acl": json.loads(acl_raw),
        "role_connect": role_connect,
    }


def expected_dropin_bytes(unit: str) -> bytes:
    return f"[Service]\nExecCondition={FENCE_ROOT}/web-start-gate {unit}\n".encode("utf-8")


def read_deploy_config() -> dict:
    trusted(CONFIG)
    parser = configparser.ConfigParser(interpolation=None)
    with CONFIG.open(encoding="utf-8") as stream:
        parser.read_file(stream)
    cfg = parser["rastisi"]
    require(
        (cfg["base_dir"], cfg["service"], cfg["backup_database"], cfg["port"])
        == (str(BASE), WEB, DB, PORT),
        "Wrong deployment scope in deploy.conf",
    )
    return {
        "deploy_user": cfg.get("deploy_user", DEFAULT_DEPLOY_USER).strip() or DEFAULT_DEPLOY_USER,
        "smoke_host": cfg.get("smoke_host", DEFAULT_SMOKE_HOST).strip() or DEFAULT_SMOKE_HOST,
    }


def verify_prerequisites(run_id: str, cfg: dict) -> dict:
    require(run_id == RUN, f"Unexpected campaign run_id: {run_id}")

    # 1. Verify campaign unit is not running
    campaign_state = check_service_active(CAMPAIGN_UNIT)
    require(campaign_state not in ("active", "activating", "reloading"),
            f"Campaign service still running: {campaign_state}")

    # 2. Verify journal (supports idempotent retry from failed or interrupted cancelling state)
    require(JOURNAL.is_file() and not JOURNAL.is_symlink(), "Campaign journal missing")
    preserved_journal = JOURNAL.parent / f"result.{RUN}.failed.json"
    cancel_record_path = POLICY / "cancelled.json"
    journal_bytes = JOURNAL.read_bytes()
    journal_data = json.loads(journal_bytes.decode("utf-8"))
    resuming_commit = False
    if preserved_journal.exists() or preserved_journal.is_symlink():
        trusted(preserved_journal)
        orig_bytes = preserved_journal.read_bytes()
        orig_data = json.loads(orig_bytes.decode("utf-8"))
        require(orig_data.get("release") == RELEASE and orig_data.get("phase") == "failed",
                f"Preserved failed journal has unexpected state: {orig_data}")
        require(journal_data.get("release") == RELEASE and journal_data.get("phase") in ("failed", "cancelling", "cancelled"),
                f"Unexpected campaign journal state during retry: {journal_data}")
        original_journal_bytes = orig_bytes
        if journal_data.get("phase") in ("cancelling", "cancelled"):
            require(cancel_record_path.exists(), "Missing prepared cancelled.json for interrupted commit recovery")
            trusted(cancel_record_path)
            prepared = read_json(cancel_record_path)
            require(
                prepared.get("run_id") == RUN
                and prepared.get("release") == RELEASE
                and prepared.get("commit_state") in ("prepared", "committed"),
                f"Invalid prepared cancellation record: {prepared}",
            )
            resuming_commit = True
    else:
        require(journal_data.get("release") == RELEASE and journal_data.get("phase") == "failed",
                f"Unexpected campaign journal state: {journal_data}")
        original_journal_bytes = journal_bytes

    # 3. Verify markers: started is always required; armed is required unless resuming a verified prepared/cancelling commit
    armed = POLICY / "armed"
    started = POLICY / "started"
    trusted(started)
    require(started.read_text(encoding="utf-8").strip() == RUN, "Started marker does not match campaign run")
    if armed.exists() or armed.is_symlink():
        trusted(armed)
        require(armed.read_text(encoding="utf-8").strip() == RUN, "Armed marker does not match campaign run")
        armed_present = True
    else:
        require(resuming_commit, "Armed marker missing without a verified prepared/cancelling commit record")
        armed_present = False

    # 4. Verify staged release exists and matches expected Lelefi identity (preserved, never deleted)
    staged = BASE / "releases" / RELEASE / "release.json"
    require(staged.is_file() and read_json(staged).get("sha") == TARGET,
            "Staged Lelefi release identity mismatch")

    # 5. Verify canonical on-disk release state (no recursive deploy.lock)
    verify_canonical_on_disk()

    # 6. Verify no active maintenance fence, offline approval, or Lelefi env flag
    require(not (FENCE_ROOT / "closed.json").exists(), "Maintenance marker closed.json still exists")
    require(not (APPROVAL_DIR / f"{RUN}.json").exists(), "Offline approval file still exists")
    if ENV_FILE.exists():
        trusted(ENV_FILE)
        env_text = ENV_FILE.read_text(encoding="utf-8")
        require("RASTISI_ENABLE_CRAFT_TEMPLATE=1" not in env_text,
                "Lelefi feature flag is enabled in env file")

    # 7. Verify Nginx vhost hash and syntax
    trusted(VHOST)
    require(VHOST_ENABLED.resolve(strict=True) == VHOST, "Unexpected Nginx sites-enabled symlink target")
    vhost_sha = digest(VHOST.read_bytes())
    require(vhost_sha == ORIGINAL_VHOST_SHA256, f"Nginx vhost hash mismatch: {vhost_sha}")
    run_cmd(["/usr/sbin/nginx", "-t"], timeout=15)

    # 8. Verify complete PostgreSQL migration count, tables, columns, constraints, and CONNECT ACL
    db_state = query_db_state()
    require(db_state["migration_count"] == 267, f"Unexpected migration count: {db_state['migration_count']}")
    require(not db_state["forbidden_migrations"], f"Unexpected migrations applied: {db_state['forbidden_migrations']}")
    require(not db_state["forbidden_tables"], f"Unexpected tables present: {db_state['forbidden_tables']}")
    require(not db_state["forbidden_columns"], f"Unexpected schema columns present: {db_state['forbidden_columns']}")
    constraint_set = set(db_state["constraints"])
    for tbl, con in REQUIRED_CONSTRAINTS:
        require(f"{tbl}.{con}" in constraint_set, f"Required baseline constraint missing: {tbl}.{con}")
    for tbl, con in FORBIDDEN_CONSTRAINTS:
        require(f"{tbl}.{con}" not in constraint_set, f"Unexpected unpublished constraint present: {tbl}.{con}")
    baseline_acl_path = POLICY / "baseline-connect.json"
    expected_acl = read_json(baseline_acl_path) if baseline_acl_path.exists() else EXPECTED_BASELINE_ACL
    require(db_state["connect_acl"] == expected_acl,
            f"Database CONNECT ACL differs from baseline: {db_state['connect_acl']}")
    require(all(db_state["role_connect"].values()),
            f"Missing role CONNECT permission: {db_state['role_connect']}")

    # 9. Verify services active, local Host-header health OK, and public HTTPS OK
    smoke_host = cfg["smoke_host"]
    public_hosts = load_public_hosts(smoke_host)
    require(check_service_active(WEB) == "active", f"{WEB} is not active")
    require(check_service_active(WORKER) == "active", f"{WORKER} is not active")
    http_code = check_local_health(smoke_host)
    require(200 <= http_code < 400, f"Local health probe failed with HTTP {http_code}")
    public_results = check_public_https(public_hosts)

    # 10. Inspect drop-ins (supports idempotent retry if already archived and removed)
    dropins_to_remove = []
    for unit in (WEB, WORKER):
        dropin = SYSTEMD_DIR / f"{unit}.d" / "98-lelefi-fence.conf"
        archive = POLICY / f"preserved-{unit}-98-lelefi-fence.conf"
        expected = expected_dropin_bytes(unit)
        if dropin.exists() or dropin.is_symlink():
            trusted(dropin)
            require(dropin.read_bytes() == expected, f"Drop-in content differs from expected fence: {dropin}")
            dropins_to_remove.append((unit, dropin, archive, expected))
        elif archive.exists() or archive.is_symlink():
            trusted(archive)
            require(archive.read_bytes() == expected, f"Preserved drop-in evidence mismatch: {archive}")

    return {
        "original_journal_bytes": original_journal_bytes,
        "preserved_journal": preserved_journal,
        "armed_present": armed_present,
        "resuming_commit": resuming_commit,
        "vhost_sha256": vhost_sha,
        "db_state": db_state,
        "smoke_host": smoke_host,
        "public_hosts": public_hosts,
        "http_code_before": http_code,
        "public_https_before": public_results,
        "dropins_to_remove": dropins_to_remove,
    }


def cancel_campaign(*, run_id: str, reason: str, dry_run: bool = False) -> dict:
    require(os.geteuid() == 0, "Cancellation must run as root")
    cfg = read_deploy_config()

    camp_fd = open_and_lock_campaign()
    try:
        deploy_fd = open_and_lock_deploy(cfg["deploy_user"])
        try:
            evidence = verify_prerequisites(run_id, cfg)
            if dry_run:
                return {
                    "ok": True,
                    "dry_run": True,
                    "run_id": run_id,
                    "resuming_commit": evidence["resuming_commit"],
                    "dropins_to_remove": [str(d[1]) for d in evidence["dropins_to_remove"]],
                    "vhost_sha256": evidence["vhost_sha256"],
                    "migration_count": evidence["db_state"]["migration_count"],
                    "smoke_host": evidence["smoke_host"],
                    "public_https": evidence["public_https_before"],
                }

            # 1. Preserve original failed journal idempotently (before any mutation)
            preserved_journal = preserve_bytes_idempotent(
                evidence["preserved_journal"], evidence["original_journal_bytes"], mode=0o644
            )

            # 2. Preserve original drop-in bytes idempotently, then remove verified drop-ins
            removed_dropins = []
            for unit, dropin, archive, expected in evidence["dropins_to_remove"]:
                preserve_bytes_idempotent(archive, expected, mode=0o644)
                dropin.unlink()
                removed_dropins.append(str(dropin))

            # Always run daemon-reload if drop-ins were removed OR if retrying after an earlier removal
            need_reload = bool(removed_dropins) or any(
                (POLICY / f"preserved-{u}-98-lelefi-fence.conf").exists() for u in (WEB, WORKER)
            )
            if need_reload:
                run_cmd(["/usr/bin/systemctl", "daemon-reload"], timeout=30)

            # 3. CRITICAL FINAL VERIFICATION WHILE HOLDING BOTH LOCKS AND BEFORE COMMIT PHASE
            require(check_service_active(WEB) == "active", f"{WEB} unhealthy after drop-in removal")
            require(check_service_active(WORKER) == "active", f"{WORKER} unhealthy after drop-in removal")
            http_after = check_local_health(evidence["smoke_host"])
            require(200 <= http_after < 400, f"Final local health probe failed: HTTP {http_after}")
            public_after = check_public_https(evidence["public_hosts"])
            verify_canonical_on_disk()

            # 4. PREPARE PHASE (armed still present if not resuming interrupted commit; journal NOT yet 'cancelled')
            cancelled_at = utc_now()
            cancel_record_path = POLICY / "cancelled.json"
            armed_path = POLICY / "armed"
            all_preserved_dropins = sorted(
                str(POLICY / f"preserved-{u}-98-lelefi-fence.conf")
                for u in (WEB, WORKER)
                if (POLICY / f"preserved-{u}-98-lelefi-fence.conf").exists()
            )
            base_audit = {
                "action": "owner-approved-cancellation",
                "cancelled_at": cancelled_at,
                "reason": reason,
                "release": RELEASE,
                "run_id": RUN,
                "source_sha": SOURCE,
                "target_sha": TARGET,
                "preserved_failed_journal": str(preserved_journal),
                "preserved_dropins": all_preserved_dropins,
                "started_marker_retained": str(POLICY / "started"),
                "removed_dropins": removed_dropins,
                "armed_marker_removed": str(armed_path),
                "verified_vhost_sha256": evidence["vhost_sha256"],
                "verified_migration_count": evidence["db_state"]["migration_count"],
                "verified_smoke_host": evidence["smoke_host"],
                "verified_local_http": http_after,
                "verified_public_https": public_after,
            }
            write_json_atomic(cancel_record_path, {**base_audit, "commit_state": "prepared"}, mode=0o644)
            write_json_atomic(
                JOURNAL,
                {
                    "release": RELEASE,
                    "run_id": RUN,
                    "phase": "cancelling",
                    "prepared_at": cancelled_at,
                    "preserved_failed_journal": str(preserved_journal),
                    "cancellation_record": str(cancel_record_path),
                },
                mode=0o644,
            )

            # 5. COMMIT PHASE: unlink armed + fsync_dir(POLICY) + commit records.
            #    On ANY failure before canonical journal is durably 'cancelled',
            #    restore armed immediately so no deployment can begin after failure.
            unlinked_armed = False
            try:
                if armed_path.exists():
                    armed_path.unlink()
                    unlinked_armed = True
                fsync_dir(POLICY)
                write_json_atomic(cancel_record_path, {**base_audit, "commit_state": "committed"}, mode=0o644)
                write_json_atomic(
                    JOURNAL,
                    {
                        "release": RELEASE,
                        "run_id": RUN,
                        "phase": "cancelled",
                        "cancelled_at": cancelled_at,
                        "preserved_failed_journal": str(preserved_journal),
                        "cancellation_record": str(cancel_record_path),
                    },
                    mode=0o644,
                )
            except Exception:
                if unlinked_armed or not armed_path.exists():
                    restore_armed_marker(armed_path, RUN)
                try:
                    write_json_atomic(cancel_record_path, {**base_audit, "commit_state": "prepared"}, mode=0o644)
                except OSError:
                    pass
                raise
        finally:
            os.close(deploy_fd)
    finally:
        os.close(camp_fd)

    return {
        "ok": True,
        "dry_run": False,
        "run_id": RUN,
        "cancelled_at": cancelled_at,
        "removed_dropins": removed_dropins,
        "preserved_dropins": all_preserved_dropins,
        "http_code_after": http_after,
        "public_https_after": public_after,
        "active_sha": SOURCE,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="Fail-closed cancellation for the abandoned Lelefi REVIEW campaign.")
    ap.add_argument("--owner-approved", action="store_true", required=True)
    ap.add_argument("--campaign-run", required=True)
    ap.add_argument("--reason", default="Owner abandoned Lelefi REVIEW campaign to prepare independent product-media hotfix")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    result = cancel_campaign(run_id=args.campaign_run, reason=args.reason, dry_run=args.dry_run)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"Cancellation refused: {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(1)
