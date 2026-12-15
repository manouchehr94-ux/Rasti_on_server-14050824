#!/usr/bin/env python3
"""Consolidated, READ-ONLY, sanitized preflight for installing the Operations Center on the production host.

    sudo -u rastisi python3 preflight.py --stage pre  [--source /path/to/exact/checkout] [--json out.json]
    sudo python3 preflight.py --stage post

Run it as the application user (``rastisi``): the question that matters is what that user, which will run the worker, can
actually read and execute. It never writes to the system, never restarts anything, never takes a lock it keeps, never restores,
never prints a secret (only file names, modes, numbers and PASS/WARN/FAIL words) and never touches RASTISERVICE.

Verdict: READY (exit 0), READY_WITH_WARNINGS (exit 1) or BLOCKED (exit 2). A BLOCKED host must not be changed.

What it deliberately does NOT repeat: the already verified PostgreSQL/Restic/Python versions are only compared with the expected
values, nothing is re-derived from them.
"""

from __future__ import annotations

import argparse
import base64
import fcntl
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlparse, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bootstrap_common as K  # noqa: E402

PASS, WARN, FAIL, SKIP = "PASS", "WARN", "FAIL", "SKIP"
EXPECTED = {"postgres_major": "16", "restic_min": (0, 16), "python_min": (3, 9)}
ENGINE_PATTERNS = ("rastisi_release.py", "rastisi_gate.py", "rastisi_backup.py", "rastisi_app_task.py", "cancel_review_campaign.py")
MIB = 1024 * 1024
RESERVE_PERCENT = 15.0      # the backup tool refuses to run below this free percentage
DEFAULT_OWNER_AUTH_ORIGIN = "https://platformadmins.rastisi.ir"
DEFAULT_OWNER_AUTH_RP_ID = "platformadmins.rastisi.ir"
DEFAULT_HEARTBEAT_MAX_AGE_SECONDS = 120
OWNER_RELEASE_PRINCIPAL = "rastisi-owner"


def _valid_https_relying_party(origin: str, rp_id: str) -> bool:
    if not isinstance(origin, str) or not isinstance(rp_id, str) or not origin or not rp_id:
        return False
    try:
        parsed = urlsplit(origin)
        _ = parsed.port
    except ValueError:
        return False
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        return False
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        return False
    host = parsed.hostname.rstrip(".").lower()
    rp = rp_id.rstrip(".").lower()
    return host == rp or host.endswith("." + rp)


def _is_isolated_staging_host(c: Ctx) -> bool:
    if c.p("/etc/rastisi/PRODUCTION_HOST").exists() or c.p("/srv/rastisi/PRODUCTION_HOST").exists():
        return False
    marker_env = c.p("/etc/rastisi/rc-20261111.env")
    if marker_env.is_symlink() or not marker_env.is_file():
        return False
    info = K.describe(marker_env)
    mode_int = int(info["mode"], 0)  # K.describe() returns octal strings such as "0o640".
    if (mode_int & 0o022) != 0:
        return False
    if not c.root and info["owner"] != "root":
        return False
    return parse_env(marker_env).get("RASTISI_STAGING_ISOLATED", "") == "1"






_B64URL_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_CRED_REQUIRED_KEYS = frozenset({"credential_id", "public_key_pem", "algorithm", "sign_count", "created_at"})


def _unique_json_pairs(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise ValueError("duplicate JSON key")
        out[k] = v
    return out


def _validate_b64url_cred_id(value: object) -> bool:
    if not isinstance(value, str) or not value or not _B64URL_RE.fullmatch(value):
        return False
    pad = "=" * ((4 - (len(value) % 4)) % 4)
    try:
        raw = base64.urlsafe_b64decode((value + pad).encode("ascii"))
    except (ValueError, UnicodeEncodeError):
        return False
    if not (1 <= len(raw) <= 1024):
        return False
    canonical = base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")
    return canonical == value


def _validate_enrolled_credentials_file(creds_file: Path) -> tuple[bool, int, str]:
    """Cryptographically validate credentials.json using the exact Owner Signer / WebAuthn contract."""
    try:
        raw_bytes = creds_file.read_bytes()
    except OSError:
        return False, 0, "unreadable"
    if len(raw_bytes) > 65536:
        return False, 0, "file exceeds 64 KiB limit"
    try:
        cdata = json.loads(raw_bytes.decode("utf-8"), object_pairs_hook=_unique_json_pairs)
    except (UnicodeDecodeError, ValueError, TypeError):
        return False, 0, "invalid JSON or duplicate keys"
    if (
        not isinstance(cdata, dict)
        or set(cdata) != {"schema", "credentials"}
        or type(cdata.get("schema")) is not int
        or cdata.get("schema") != 1
        or not isinstance(cdata.get("credentials"), list)
    ):
        return False, 0, "invalid credential store schema"
    credentials = cdata["credentials"]
    if not (1 <= len(credentials) <= 10):
        return False, 0, "must contain between 1 and 10 enrolled credentials"

    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
    except Exception:
        return False, 0, "cryptography library unavailable for public key validation"

    seen: set[str] = set()
    for item in credentials:
        if not isinstance(item, dict) or set(item) != _CRED_REQUIRED_KEYS:
            return False, 0, "credential record has missing or unexpected fields"
        cid = item.get("credential_id")
        if not _validate_b64url_cred_id(cid) or cid in seen:
            return False, 0, "invalid or duplicate credential_id format"
        seen.add(cid)
        alg = item.get("algorithm")
        if type(alg) is not int or alg not in (-7, -8, -257):
            return False, 0, "unsupported credential algorithm"
        sign_count = item.get("sign_count")
        if type(sign_count) is not int or sign_count < 0:
            return False, 0, "invalid credential sign_count"
        created_at = item.get("created_at")
        if not isinstance(created_at, str) or not created_at.strip():
            return False, 0, "missing credential created_at"
        try:
            datetime.fromisoformat(created_at.replace("Z", "+00:00"))
        except ValueError:
            return False, 0, "invalid credential created_at timestamp"
        pem = item.get("public_key_pem")
        if not isinstance(pem, str) or not pem or len(pem) > 8192:
            return False, 0, "invalid public_key_pem length"
        try:
            key = serialization.load_pem_public_key(pem.encode("ascii"))
        except Exception:
            return False, 0, "malformed or unparseable public_key_pem"
        if alg == -7:
            if not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(key.curve, ec.SECP256R1):
                return False, 0, "ES256 (-7) requires an EC P-256 public key"
        elif alg == -8:
            if not isinstance(key, ed25519.Ed25519PublicKey):
                return False, 0, "EdDSA (-8) requires an Ed25519 public key"
        elif alg == -257:
            if not isinstance(key, rsa.RSAPublicKey) or not (1024 <= key.key_size <= 8192):
                return False, 0, "RS256 (-257) requires a valid RSA public key (1024-8192 bits)"
    return True, len(seen), "ok"


class Ctx:
    def __init__(self, args):
        self.args = args
        self.root = args.root.rstrip("/")
        self.results: list[dict] = []
        self.facts: dict = {}

    def p(self, path: str) -> Path:
        return Path(self.root + path)

    def add(self, cid: str, status: str, message: str, **data):
        self.results.append({"id": cid, "status": status, "message": K.redact(message), "data": data})

    def which(self, name: str, extra_dir: str = "") -> str | None:
        if extra_dir:
            candidate = Path(self.root + extra_dir) / name
            if candidate.is_file() and os.access(str(candidate), os.X_OK):
                return str(candidate)
        return shutil.which(name)

    def run(self, argv, *, env=None, timeout=20):
        base = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "LC_ALL", "HOME", "TMPDIR")}
        base.update(env or {})
        try:
            proc = subprocess.run(argv, capture_output=True, text=True, env=base, timeout=timeout, stdin=subprocess.DEVNULL)
            return proc.returncode, proc.stdout, proc.stderr
        except (OSError, subprocess.TimeoutExpired) as exc:
            return 127, "", type(exc).__name__


# ------------------------------------------------------------------------------------------------------------------ helpers
def read_ini(path: Path, section: str):
    text = path.read_text(encoding="utf-8")
    keys = K.read_keys(text, section)
    return {k: v["value"] for k, v in keys.items()}


def parse_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.replace("export ", "", 1).strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key] = value
    return values


def pg_env_from_url(url: str) -> dict[str, str] | None:
    parsed = urlparse(url or "")
    if parsed.scheme not in ("postgres", "postgresql") or not parsed.path.strip("/"):
        return None
    return {"PGHOST": parsed.hostname or "", "PGPORT": str(parsed.port or 5432), "PGUSER": unquote(parsed.username or ""),
            "PGPASSWORD": unquote(parsed.password or ""), "PGDATABASE": unquote(parsed.path.strip("/")), "PGCONNECT_TIMEOUT": "10"}


def tree_size(path: Path, deadline: float) -> tuple[int, int, bool]:
    """(bytes, files, complete). Never follows symlinks; stops at the deadline and says so."""
    total = files = 0
    stack = [str(path)]
    while stack:
        if time.monotonic() > deadline:
            return total, files, False
        try:
            with os.scandir(stack.pop()) as it:
                for entry in it:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                            files += 1
                    except OSError:
                        continue
        except OSError:
            continue
    return total, files, True


def fs_info(path: Path) -> dict | None:
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        usage = shutil.disk_usage(str(probe))
        st = os.statvfs(str(probe))
        dev = os.stat(str(probe)).st_dev
    except OSError:
        return None
    return {"path": str(path), "device": dev, "total": usage.total, "free": usage.free,
            "free_percent": round(100.0 * usage.free / usage.total, 1) if usage.total else 0.0,
            "inodes_free": st.f_favail, "inodes_total": st.f_files}


def mib(n: int) -> str:
    return "%.0f MiB" % (n / MIB) if n < 1024 * MIB else "%.1f GiB" % (n / (1024 * MIB))


# ------------------------------------------------------------------------------------------------------------------- checks
def check_identity(c: Ctx):
    user = os.environ.get("USER") or str(os.getuid())
    expected = c.args.app_user
    try:
        import pwd

        user = pwd.getpwuid(os.geteuid()).pw_name
    except (ImportError, KeyError):
        pass
    if os.geteuid() == 0:
        c.add("identity", WARN, "running as root; run as '%s' to see what the worker can see" % expected, user=user)
    elif user != expected:
        c.add("identity", WARN, "running as '%s', not the application user '%s'" % (user, expected), user=user)
    else:
        c.add("identity", PASS, "running as the application user '%s'" % user, user=user)
    version = tuple(sys.version_info[:3])
    c.add("python", PASS if version >= tuple(EXPECTED["python_min"]) else FAIL, "python %d.%d.%d" % version)


def check_tools(c: Ctx):
    pg_dir = c.facts.get("pg_bin_dir") or "/usr/lib/postgresql/%s/bin" % EXPECTED["postgres_major"]
    for name in ("pg_dump", "pg_restore", "psql"):
        exe = c.which(name, pg_dir)
        if not exe:
            c.add("tool." + name, FAIL, "%s not found in %s or PATH" % (name, pg_dir))
            continue
        rc, out, _ = c.run([exe, "--version"])
        match = re.search(r"(\d+)(?:\.(\d+))?", out)
        major = match.group(1) if match else "?"
        ok = rc == 0 and major == EXPECTED["postgres_major"]
        c.add("tool." + name, PASS if ok else FAIL, "%s %s" % (name, out.strip() or "unknown"), path=exe)
    restic = c.which("restic")
    if not restic:
        c.add("tool.restic", FAIL, "restic not found in PATH")
    else:
        rc, out, _ = c.run([restic, "version"])
        match = re.search(r"restic (\d+)\.(\d+)", out)
        ok = match is not None and (int(match.group(1)), int(match.group(2))) >= tuple(EXPECTED["restic_min"])
        c.add("tool.restic", PASS if ok else FAIL, out.strip()[:60] or "unknown", path=restic)
    c.add("tool.systemd", PASS if c.which("systemctl") else FAIL, "systemctl %s" % ("found" if c.which("systemctl") else "not found"))


def check_active_release(c: Ctx):
    state = c.p(c.args.state_dir)
    active = state / "active.json"
    if not active.is_file():
        c.add("active.json", FAIL, "%s is missing" % active)
        return
    ok, why = K.readable_by(active, c.args.app_user)
    if not ok and os.geteuid() != 0:
        c.add("active.json", FAIL, "not readable by %s: %s" % (c.args.app_user, why))
        return
    try:
        data = json.loads(active.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        c.add("active.json", FAIL, "unreadable or not JSON")
        return
    sha = str(data.get("sha") or "")
    if not K.SHA40_RE.fullmatch(sha):
        c.add("active.json", FAIL, "no valid 40-hex 'sha' (the active source SHA must come from here, never from a candidate)")
        return
    c.facts["active_sha"] = sha
    c.facts["active_release"] = data.get("current")
    expect = c.args.expect_active_prefix
    if expect and not sha.startswith(expect):
        c.add("active.json", FAIL, "active sha %s does not start with the expected %s" % (sha[:12], expect))
        return
    c.add("active.json", PASS, "active release %s (sha %s)" % (data.get("current"), sha[:12]),
          previous=data.get("previous"), rollback_safe_to_previous=data.get("rollback_safe_to_previous"))
    current_link = state.parent / "current"
    if current_link.is_symlink():
        target = Path(os.path.realpath(str(current_link)))
        agrees = target.name == str(data.get("current"))
        c.add("current-link", PASS if agrees else FAIL,
              ("current -> %s (agrees with active.json)" % target.name) if agrees else "the 'current' symlink points at %s but active.json says %s" % (target.name, data.get("current")))
    else:
        c.add("current-link", WARN, "%s is not a symlink" % current_link)
    for marker in ("INCIDENT", "in_progress.json"):
        present = (state / marker).exists()
        c.add("marker." + marker, FAIL if present else PASS, "%s %s" % (marker, "PRESENT: an earlier deployment needs a human" if present else "absent"))
    history = state / "history.jsonl"
    ok, why = K.readable_by(history, c.args.app_user) if history.exists() else (False, "missing")
    c.add("history.jsonl", PASS if ok else WARN, "history.jsonl %s" % ("readable" if ok else why))


def check_lock(c: Ctx):
    path = c.p(c.args.state_dir) / "deploy.lock"
    try:
        fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError as exc:
        c.add("deploy.lock", FAIL, "cannot open %s read-only (%s)" % (path, type(exc).__name__))
        return
    try:
        info = os.fstat(fd)
        c.facts["lock_identity"] = [info.st_dev, info.st_ino]
        regular = (info.st_mode & 0o170000) == 0o100000
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            busy = False
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            busy = True
    finally:
        os.close(fd)
    if not regular:
        c.add("deploy.lock", FAIL, "not a regular file")
    elif busy:
        c.add("deploy.lock", FAIL, "a deployment holds the lock right now; do not install", device=info.st_dev, inode=info.st_ino)
    else:
        c.add("deploy.lock", PASS, "regular file, currently free; device:inode %d:%d (must be identical after installation)" % (info.st_dev, info.st_ino),
              device=info.st_dev, inode=info.st_ino)


def check_running_engines(c: Ctx):
    proc = Path(c.args.proc_root)
    found = []
    try:
        for entry in proc.iterdir():
            if not entry.name.isdigit() or int(entry.name) == os.getpid():
                continue
            try:
                cmd = (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
            except OSError:
                continue
            if any(p in cmd for p in ENGINE_PATTERNS) and "preflight.py" not in cmd:
                found.append(entry.name)
    except OSError:
        c.add("running-engines", SKIP, "/proc is not readable")
        return
    c.add("running-engines", FAIL if found else PASS, ("release/backup engine running (pids %s)" % ", ".join(found[:5])) if found else "no release, gate or backup engine process is running")


def check_tooling(c: Ctx):
    lib = c.p("/usr/local/lib/rastisi")
    version_file = lib / "TOOLING_VERSION"
    installed = version_file.read_text(encoding="utf-8").strip() if version_file.is_file() else ""
    c.facts["tooling_installed"] = installed
    gate = lib / "rastisi_gate.py"
    if not installed or not gate.is_file():
        c.add("tooling.installed", FAIL, "release tooling not found in %s" % lib)
        return
    c.add("tooling.installed", PASS, "installed release tooling version %s" % installed, version=installed)
    if c.args.source:
        src_version = (Path(c.args.source) / "deploy/release/TOOLING_VERSION").read_text(encoding="utf-8").strip()
        c.facts["tooling_candidate"] = src_version
        if src_version == installed:
            c.add("tooling.candidate", PASS if c.args.stage == "post" else WARN, "candidate tooling %s equals the installed one" % src_version)
        else:
            c.add("tooling.candidate", PASS if c.args.stage == "pre" else WARN, "candidate tooling %s (installed %s): an exchange is needed" % (src_version, installed))
    bridge = lib / "rastisi_gate_local.py"
    if c.args.stage == "post":
        for name in ("rastisi_gate_local.py", "local_gate_ssh.py", "remote_client.py", "backup_evidence.py"):
            f = lib / name
            if not f.is_file():
                c.add("tooling.file." + name, FAIL, "%s missing from installed tooling" % name)
                continue
            info = f.stat()
            safe = info.st_uid == 0 and not info.st_mode & 0o022
            c.add("tooling.file." + name, PASS if safe else FAIL, "%s installed, %s" % (name, "root-owned and not group/world writable" if safe else "NOT root-owned or writable by others"))
    elif bridge.is_file():
        c.add("tooling.bridge", PASS, "bridge already present")
    backup_script = c.p("/usr/local/lib/rastisi-backup/rastisi_backup.py")
    if backup_script.is_file():
        c.facts["backup_script_sha256"] = K.sha256_file(backup_script)
        c.add("backup-script", PASS, "rastisi_backup.py present (sha256 %s)" % c.facts["backup_script_sha256"][:16])
    else:
        c.add("backup-script", FAIL, "rastisi_backup.py not installed")


def check_deploy_conf(c: Ctx):
    path = c.p("/etc/rastisi/deploy.conf")
    ok, why = K.readable_by(path, c.args.app_user) if path.exists() else (False, "missing")
    if not ok:
        c.add("deploy.conf", FAIL, "deploy.conf not readable by %s: %s" % (c.args.app_user, why))
        return
    try:
        conf = read_ini(path, "rastisi")
    except (K.ConfError, OSError) as exc:
        c.add("deploy.conf", FAIL, "unusable: %s" % exc)
        return
    mode = conf.get("backup_mode", "restic")
    c.facts["deploy_backup_mode"] = mode
    c.facts["deploy_conf"] = conf
    detail = {k: conf.get(k) for k in ("backup_mode", "backup_record", "backup_require_manifest", "backup_require_restore", "backup_max_age_minutes")}
    if mode == "laptop":
        c.add("deploy.conf", PASS, "backup_mode=laptop: the BOOTSTRAP release uses the owner's signed laptop receipt (existing proven path). "
              "Switch to restic only after the Operations Center is accepted.", **detail)
    elif mode == "restic":
        manifest_required = conf.get("backup_require_manifest", "false").lower() in ("1", "true", "yes")
        record = conf.get("backup_record", "")
        v5 = c.args.backup_state_dir
        good = manifest_required and record.startswith(v5)
        c.add("deploy.conf", PASS if good else FAIL,
              "backup_mode=restic with " + ("manifest evidence required" if good else "backup_record/backup_require_manifest NOT pointing at the verified-backup state (silent fall-back to legacy checks)"), **detail)
    else:
        c.add("deploy.conf", FAIL, "unknown backup_mode %r" % mode)
    c.add("deploy.conf.service", PASS if conf.get("service") else FAIL, "service = %s" % conf.get("service"), base_dir=conf.get("base_dir"))


def check_backup_conf(c: Ctx):
    v5 = c.p(c.args.backup_conf)
    legacy = c.p("/etc/rastisi/backup.conf")
    if v5.exists() and legacy.exists():
        c.add("backup.conf.ambiguity", FAIL, "both backup-v5.conf and backup.conf exist: rastisi_backup.py would stop with config_ambiguous unless RASTISI_BACKUP_CONF is set")
    ok, why = K.readable_by(v5, c.args.app_user) if v5.exists() else (False, "missing")
    if not ok:
        c.add("backup-v5.conf", FAIL, "not readable by %s: %s" % (c.args.app_user, why))
        return
    info = K.describe(v5)
    mode_ok = info["mode"] in ("0o640", "0o600", "0o644") and info["owner"] == "root"
    try:
        conf = read_ini(v5, "backup")
    except (K.ConfError, OSError) as exc:
        c.add("backup-v5.conf", FAIL, "unusable: %s" % exc)
        return
    c.facts["backup_conf"] = conf
    c.add("backup-v5.conf", PASS if mode_ok else WARN, "%s %s:%s, %d keys" % (info["mode"], info["owner"], info["group"], len(conf)))
    required = ("env_file", "state_dir", "restic_repository", "restic_password_file", "media_root")
    missing = [k for k in required if not conf.get(k)]
    c.add("backup-v5.conf.required", FAIL if missing else PASS, "missing required keys: %s" % ", ".join(missing) if missing else "all required keys present")
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import upgrade_backup_conf as U

        planned = U.plan(v5.read_text(encoding="utf-8"), app_user=c.args.app_user, root=c.root)
        rep = planned["report"]
        c.add("backup-v5.conf.upgrade", PASS if not planned["changed"] else WARN,
              "up to date" if not planned["changed"] else "upgrade pending: +%d keys, +%d config_files entries" % (len(rep["added_keys"]), len(rep["config_files_added"])),
              added_keys=rep["added_keys"], config_files_added=rep["config_files_added"], kept_different=rep["kept_different"])
        for problem in rep["problems"]:
            c.add("backup-v5.conf.note", WARN, problem)
    except Exception as exc:  # noqa: BLE001
        c.add("backup-v5.conf.upgrade", WARN, "could not plan the upgrade (%s)" % type(exc).__name__)
    subset = conf.get("check_read_data_subset", "100%")
    c.add("restic.integrity", PASS if subset == "100%" else FAIL, "check_read_data_subset = %s" % subset)
    c.facts["pg_bin_dir"] = conf.get("pg_bin_dir", "")
    c.facts["backup_state"] = conf.get("state_dir", c.args.backup_state_dir)


def check_restic_and_secrets(c: Ctx):
    conf = c.facts.get("backup_conf") or {}
    if not conf:
        return
    repo = c.p(conf.get("restic_repository", ""))
    pw = c.p(conf.get("restic_password_file", ""))
    if repo.is_dir() and (repo / "config").is_file() and (repo / "keys").is_dir():
        c.add("restic.repository", PASS, "repository present (not re-initialised, not touched)")
    else:
        c.add("restic.repository", FAIL, "no initialised restic repository at the configured path")
    if pw.is_file():
        info = K.describe(pw)
        ok = info["mode"] == "0o600" and info["owner"] == c.args.app_user
        c.add("restic.password-file", PASS if ok else FAIL, "password file %s %s:%s (content never read)" % (info["mode"], info["owner"], info["group"]))
    else:
        c.add("restic.password-file", FAIL, "password file missing")
    env_file = c.p(conf.get("env_file", ""))
    ok, why = K.readable_by(env_file, c.args.app_user) if env_file.exists() else (False, "missing")
    c.add("app-env-file", PASS if ok else FAIL, "application env file %s" % ("readable by %s" % c.args.app_user if ok else why))


def check_backup_state(c: Ctx):
    state = c.p(c.facts.get("backup_state", c.args.backup_state_dir))
    if not state.is_dir():
        c.add("backup.state", FAIL, "state directory missing")
        return
    markers = [m for m in ("IN_PROGRESS.json", "BACKUP_FAILED", "RESTORE_DRILL_FAILED", "RETENTION_FAILED", "ALERT_DELIVERY_FAILED") if (state / m).exists()]
    c.add("backup.markers", FAIL if markers else PASS, ("failure markers present: %s" % ", ".join(markers)) if markers else "no failure markers")
    legacy = {}
    try:
        legacy = json.loads((state / "last_backup.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    finished = legacy.get("finished_at")
    age = None
    if finished:
        try:
            import calendar

            age = (time.time() - calendar.timegm(time.strptime(finished, "%Y-%m-%dT%H:%M:%SZ"))) / 60.0
        except ValueError:
            age = None
    c.add("backup.last", PASS if (legacy.get("verified") and age is not None) else WARN,
          "last backup %s, verified=%s" % (("%.0f min ago" % age) if age is not None else "unknown", bool(legacy.get("verified"))),
          age_minutes=None if age is None else round(age), verified=bool(legacy.get("verified")))
    drill = {}
    try:
        drill = json.loads((state / "last_restore_drill.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    c.add("backup.restore-drill", PASS if drill.get("ok") or drill.get("verified") else WARN,
          "last isolated restore drill: %s" % ("recorded" if drill else "none recorded"))

    sha = c.facts.get("active_sha")
    tool_dirs = [c.p("/usr/local/lib/rastisi")] + ([Path(c.args.source) / "deploy/release"] if c.args.source else [])
    evidence = None
    for d in tool_dirs:
        if (d / "backup_evidence.py").is_file() and (d / "rastisi_common.py").is_file():
            sys.path.insert(0, str(d))
            try:
                import importlib

                for name in ("backup_evidence", "rastisi_common"):
                    sys.modules.pop(name, None)
                evidence = importlib.import_module("backup_evidence")
            finally:
                sys.path.remove(str(d))
            break
    if evidence is None or not sha:
        c.add("backup.release-evidence", SKIP, "no backup_evidence module available yet (expected before the tooling exchange) or no active sha")
        return
    try:
        ok, why, binding = evidence.verify_release_evidence(state, from_sha=sha, max_age_minutes=90, require_restore=True)
    except Exception as exc:  # noqa: BLE001
        c.add("backup.release-evidence", WARN, "verifier raised %s" % type(exc).__name__)
        return
    # Before the first v5 backup there is, by design, no eligible evidence: that is a finding, not a defect of the host.
    c.add("backup.release-evidence", PASS if ok else WARN,
          ("release-eligible evidence for the ACTIVE sha: set %s" % (binding or {}).get("backup_set_id")) if ok else "no release-eligible evidence for the active sha: %s" % why,
          eligible=bool(ok))


def check_storage(c: Ctx):
    conf = c.facts.get("backup_conf") or {}
    if not conf:
        return
    paths = {"repository": c.p(conf.get("restic_repository", "")), "state": c.p(conf.get("state_dir", "")),
             "tmp": c.p(conf.get("tmp_dir", "/var/lib/rastisi-backup-v5/tmp")), "media": c.p(conf.get("media_root", "")),
             "releases": c.p(c.args.state_dir).parent, "tooling": c.p("/usr/local/lib")}
    infos = {k: fs_info(v) for k, v in paths.items()}
    deadline = time.monotonic() + c.args.size_budget_seconds
    media_bytes, media_files, media_done = tree_size(paths["media"], deadline)
    repo_bytes, repo_files, repo_done = tree_size(paths["repository"], deadline)
    db_bytes = c.facts.get("db_bytes")
    c.facts["sizes"] = {"media": media_bytes, "repository": repo_bytes, "db": db_bytes}
    note = "" if (media_done and repo_done) else " (size scan hit its time budget: numbers are lower bounds)"
    c.add("storage.sizes", PASS if (media_done and repo_done) else WARN,
          "media %s (%d files), restic repository %s, database %s%s" % (mib(media_bytes), media_files, mib(repo_bytes), mib(db_bytes) if db_bytes else "unknown", note))
    if not db_bytes:
        c.add("storage.requirement", WARN, "database size unknown; capacity cannot be proven")
        return
    # Worst case, no deduplication: the repository grows by dump+media; the scratch restore needs 2*dump+media+32MiB.
    dump_estimate = db_bytes
    need_repo = dump_estimate + media_bytes
    need_tmp = 2 * dump_estimate + media_bytes + 32 * MIB
    # PostgreSQL scratch data directory is often on the same filesystem as the temp dir: count another database-sized copy.
    need_scratch_data = db_bytes
    by_device: dict[int, dict] = {}
    for label, need in (("repository", need_repo), ("tmp", need_tmp + need_scratch_data), ("state", 64 * MIB)):
        info = infos.get(label)
        if not info:
            continue
        slot = by_device.setdefault(info["device"], {"labels": [], "need": 0, "info": info})
        slot["labels"].append(label)
        slot["need"] += need
    worst_ok = True
    for slot in by_device.values():
        info = slot["info"]
        reserve = info["total"] * RESERVE_PERCENT / 100.0
        headroom = info["free"] - slot["need"] - reserve
        ok = headroom >= 0
        worst_ok &= ok
        c.add("storage.requirement." + "+".join(slot["labels"]), PASS if ok else FAIL,
              "%s: worst-case need %s, free %s of %s (%.1f%% free), stop reserve %s => headroom %s" % (
                  "+".join(slot["labels"]), mib(slot["need"]), mib(info["free"]), mib(info["total"]), info["free_percent"], mib(int(reserve)), mib(int(headroom)) if headroom >= 0 else "-" + mib(int(-headroom))),
              need=slot["need"], free=info["free"], headroom=int(headroom))
    inode_low = [k for k, v in infos.items() if v and v["inodes_total"] and v["inodes_free"] < 0.05 * v["inodes_total"]]
    c.add("storage.inodes", FAIL if inode_low else PASS, ("inodes below 5%% free on: %s" % ", ".join(inode_low)) if inode_low else "inode headroom is fine")
    c.facts["storage_ok"] = worst_ok


def check_database(c: Ctx):
    conf = c.facts.get("backup_conf") or {}
    env_path = c.p(conf.get("env_file", ""))
    if not conf or not env_path.is_file() or not c.args.probe_db:
        c.add("database.size", SKIP, "database probe skipped")
        return
    pg = pg_env_from_url(parse_env(env_path).get("DATABASE_URL", ""))
    if not pg:
        c.add("database.size", FAIL, "DATABASE_URL is not a postgres:// URL")
        return
    c.facts["live_pg"] = {"host": pg["PGHOST"], "port": pg["PGPORT"], "user": pg["PGUSER"]}
    psql = c.which("psql", c.facts.get("pg_bin_dir") or "/usr/lib/postgresql/16/bin")
    if not psql:
        c.add("database.size", FAIL, "psql not available")
        return
    rc, out, err = c.run([psql, "-X", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-c",
                          "select pg_database_size(current_database()) || '|' || current_setting('server_version') || '|' || pg_postmaster_start_time()::text || '|' || coalesce(inet_server_port(),0)"],
                         env=pg)
    if rc != 0:
        c.add("database.size", FAIL, "read-only size query failed (%s)" % K.redact(err.strip()[:120]))
        return
    parts = out.strip().split("|")
    try:
        size, version, started, port = int(parts[0]), parts[1], parts[2], parts[3]
    except (IndexError, ValueError):
        c.add("database.size", FAIL, "unexpected answer from the size query")
        return
    c.facts["db_bytes"] = size
    c.facts["live_fingerprint"] = (version, started, port)
    ok = version.split(".")[0] == EXPECTED["postgres_major"]
    c.add("database.size", PASS if ok else FAIL, "live database %s, server %s" % (mib(size), version), bytes=size)


def check_scratch(c: Ctx):
    conf = c.facts.get("backup_conf") or {}
    env_name = conf.get("drill_admin_env_file")
    if not conf:
        return
    if not env_name:
        c.add("scratch.config", FAIL, "drill_admin_env_file is not configured: without it the restore drill would run on the LIVE cluster")
        return
    path = c.p(env_name)
    if not path.is_file():
        c.add("scratch.config", FAIL, "scratch env file %s does not exist (the independent scratch PostgreSQL has not been provisioned)" % env_name)
        return
    info = K.describe(path)
    if info["mode"] != "0o600" or info["owner"] != c.args.app_user:
        c.add("scratch.config", FAIL, "scratch env file is %s %s:%s; it must be 0600 and owned by %s" % (info["mode"], info["owner"], info["group"], c.args.app_user))
        return
    values = parse_env(path)
    missing = [k for k in ("PGHOST", "PGPORT", "PGUSER", "PGPASSWORD") if not values.get(k)]
    if missing:
        c.add("scratch.config", FAIL, "scratch env file lacks: %s (PGPORT must be explicit)" % ", ".join(missing))
        return
    live = c.facts.get("live_pg") or {}
    same_endpoint = values["PGPORT"] == live.get("port") and (values["PGHOST"] in ("127.0.0.1", "localhost", "::1")) == (live.get("host") in ("127.0.0.1", "localhost", "::1", "")) \
        if live else False
    if values["PGUSER"] == live.get("user"):
        c.add("scratch.independence", FAIL, "the drill role equals the application role")
        return
    if same_endpoint:
        c.add("scratch.independence", FAIL, "scratch host:port equals the live database host:port")
        return
    c.add("scratch.config", PASS, "scratch env file 0600 %s, port %s, role %s (values not printed)" % (info["owner"], values["PGPORT"], values["PGUSER"]))
    if not c.args.probe_db:
        return
    psql = c.which("psql", c.facts.get("pg_bin_dir") or "/usr/lib/postgresql/16/bin")
    env = {"PGHOST": values["PGHOST"], "PGPORT": values["PGPORT"], "PGUSER": values["PGUSER"], "PGPASSWORD": values["PGPASSWORD"], "PGDATABASE": "postgres", "PGCONNECT_TIMEOUT": "10"}
    rc, out, err = c.run([psql, "-X", "-A", "-t", "-c",
                          "select current_setting('server_version') || '|' || pg_postmaster_start_time()::text || '|' || coalesce(inet_server_port(),0) || '|' || "
                          "(select rolsuper::text || ',' || rolcreatedb::text from pg_roles where rolname = current_user)"], env=env)
    if rc != 0:
        c.add("scratch.connect", FAIL, "cannot connect to the scratch server (%s)" % K.redact(err.strip()[:120]))
        return
    try:
        version, started, port, flags = out.strip().split("|")
        is_super, can_create = flags.split(",")
    except ValueError:
        c.add("scratch.connect", FAIL, "unexpected answer from the scratch server")
        return
    fingerprint = c.facts.get("live_fingerprint")
    same_cluster = fingerprint is not None and (version, started, port) == tuple(fingerprint)
    c.add("scratch.connect", PASS, "connected; server %s" % version)
    c.add("scratch.independence", FAIL if same_cluster else PASS,
          "the scratch server IS the live cluster (same start time and port)" if same_cluster else "scratch server is a different PostgreSQL instance from the live one")
    c.add("scratch.role", PASS if (is_super == "false" and can_create == "true") else FAIL,
          "drill role: superuser=%s createdb=%s (must be false/true)" % (is_super, can_create))
    pg_data = conf.get("pg_data_dir")
    if pg_data:
        data_fs = fs_info(c.p(pg_data))
        if data_fs:
            ok = data_fs["free_percent"] >= RESERVE_PERCENT
            c.add("scratch.disk", PASS if ok else FAIL, "scratch data filesystem %s free (%.1f%%)" % (mib(data_fs["free"]), data_fs["free_percent"]))


def check_services(c: Ctx):
    conf = c.facts.get("deploy_conf") or {}
    service = conf.get("service") or "rastisi-rc-20261111.service"
    rc, out, _ = c.run(["systemctl", "is-active", service])
    c.add("service.app", PASS if out.strip() == "active" else FAIL, "%s is %s" % (service, out.strip() or "unknown"))
    for unit in ("rastisi-backup.timer", "rastisi-backup-monitor.timer", "rastisi-backup-verify.timer", "rastisi-restore-drill.timer"):
        rc, out, _ = c.run(["systemctl", "is-enabled", unit])
        state = out.strip() or "not-found"
        # the installer never enables timers; if one is enabled/active the owner (or an earlier operator) did it on purpose
        c.add("timer." + unit, WARN if state == "enabled" else PASS, "%s: %s" % (unit, state))
    if c.args.stage == "post":
        for unit in ("rastisi-ops-worker.service",):
            rc, out, _ = c.run(["systemctl", "is-enabled", unit])
            rc2, out2, _ = c.run(["systemctl", "is-active", unit])
            en_state = out.strip() or "unknown"
            ac_state = out2.strip() or "unknown"
            ok = (rc == 0 and en_state == "enabled" and rc2 == 0 and ac_state == "active")
            c.add("service.worker", PASS if ok else FAIL,
                  "%s: enabled=%s active=%s (must be enabled and active)" % (unit, en_state, ac_state))


def check_worker_prereqs(c: Ctx):
    runtime = c.p(c.args.runtime_dir)
    if c.args.stage == "pre":
        c.add("worker.runtime-dir", PASS if not runtime.exists() else WARN, "%s %s" % (runtime, "will be created by the installer" if not runtime.exists() else "already exists"))
        return
    worker, app, deploy = "rastisi-ops", c.args.app_user, "rastisi-deploy"
    if not c.root and os.geteuid() != 0:
        c.add("worker.identity-audit", FAIL, "post-install worker isolation checks must run as root")
        return
    if not c.root:
        import pwd
        import grp
        try:
            w, a, d = (pwd.getpwnam(name) for name in (worker, app, deploy))
            group = grp.getgrnam(worker).gr_gid
            ok = (w.pw_uid not in (0, a.pw_uid, d.pw_uid) and w.pw_gid == group
                  and group not in (0, a.pw_gid, d.pw_gid)
                  and set(os.getgrouplist(worker, group)) == {group, a.pw_gid}
                  and group not in os.getgrouplist(app, a.pw_gid)
                  and w.pw_shell in ("/usr/sbin/nologin", "/sbin/nologin", "/bin/false"))
        except KeyError:
            ok = False
        c.add("worker.identity-audit", PASS if ok else FAIL, "distinct, non-login worker identity and private primary group required")
    for name, path in (("worker.runtime-dir", runtime), ("worker.artifacts-dir", runtime / "artifacts")):
        if not path.is_dir() or path.is_symlink():
            c.add(name, FAIL, "%s missing or symlinked" % path)
        else:
            info = K.describe(path)
            ok = info["owner"] == worker and info["group"] == app and info["mode"] == "0o2750"
            c.add(name, PASS if ok else FAIL, "%s %s %s:%s (worker-owned, web read-only required)" % (path, info["mode"], info["owner"], info["group"]))
    hb = runtime / "runner_heartbeat.json"
    max_age = getattr(c.args, "heartbeat_max_age", DEFAULT_HEARTBEAT_MAX_AGE_SECONDS)
    if hb.is_symlink() or not hb.is_file():
        c.add("worker.heartbeat", FAIL, "%s missing or symlinked (worker must be live and writing heartbeats)" % hb)
    else:
        try:
            hb_data = json.loads(hb.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            hb_data = None
        if not isinstance(hb_data, dict):
            c.add("worker.heartbeat", FAIL, "%s is unreadable or not a JSON object" % hb)
        else:
            raw_ts = str(hb_data.get("updated_at") or hb_data.get("last_seen_at") or "").strip()
            age_s = None
            if raw_ts:
                try:
                    parsed = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
                    if parsed.tzinfo is None:
                        parsed = parsed.replace(tzinfo=timezone.utc)
                    age_s = (datetime.now(timezone.utc) - parsed).total_seconds()
                except ValueError:
                    age_s = None
            if age_s is None:
                c.add("worker.heartbeat", FAIL, "%s has missing or invalid timestamp" % hb)
            elif age_s < -60 or age_s > max_age:
                c.add("worker.heartbeat", FAIL, "worker heartbeat is stale or clock-skewed (age=%ds, limit=%ds)" % (int(age_s), int(max_age)))
            else:
                c.add("worker.heartbeat", PASS, "worker heartbeat fresh (age=%ds, worker=%s)" % (int(max(age_s, 0)), str(hb_data.get("worker_id") or "unknown")))
    envf = c.p("/etc/rastisi/ops-center.env")
    if envf.is_file() and not envf.is_symlink():
        info = K.describe(envf)
        ok_read, _ = K.readable_by(envf, app)
        values = parse_env(envf) if ok_read else {}
        ok = ok_read and info["owner"] == "root" and info["group"] == app and info["mode"] == "0o640"
        c.add("worker.env-file", PASS if ok else FAIL, "shared web/worker env must be root-owned, group-readable, not group-writable")
        c.add("worker.shared-token", FAIL if "RASTISI_OPS_RUNNER_TOKEN" in values else PASS, "runner credential must not be present in the shared env")
        c.add("worker.env.RASTISI_GITHUB_TOKEN", PASS if values.get("RASTISI_GITHUB_TOKEN") else WARN, "GitHub token %s" % ("set" if values.get("RASTISI_GITHUB_TOKEN") else "missing"))
        required = {"RASTISI_RELEASE_TRANSPORT": "gate", "RASTISI_CI_EVIDENCE_REQUIRE_HMAC": "1",
                    "RASTISI_SCHEDULER_STATE_FILE": "/var/lib/rastisi-ops/scheduler_state.json"}
        for key, want in required.items():
            c.add("worker.env." + key, PASS if values.get(key) == want else FAIL, "%s must equal %s" % (key, want))
        c.facts["ops_env"] = values
    else:
        c.add("worker.env-file", FAIL, "/etc/rastisi/ops-center.env missing or symlinked")
    private = c.p("/etc/rastisi/ops-worker.env")
    if private.is_file() and not private.is_symlink():
        info = K.describe(private)
        ok = info["owner"] == "root" and info["group"] == "root" and info["mode"] == "0o600"
        token = parse_env(private).get("RASTISI_OPS_RUNNER_TOKEN", "") if ok else ""
        c.add("worker.private-env", PASS if ok and re.fullmatch(r"[0-9a-f]{64}", token) else FAIL,
              "root-only worker credential file and generated token required")
    else:
        c.add("worker.private-env", FAIL, "worker-only credential file missing")
    if not c.root:
        # Run only filesystem permission probes, never an engine command.
        for name, user, flag, path, expected in (
            ("worker.web-cannot-read-token", app, "-r", private, False),
            ("worker.web-cannot-write-runtime", app, "-w", runtime, False),
            ("worker.web-cannot-write-artifacts", app, "-w", runtime / "artifacts", False),
            ("worker.can-read-app-env", worker, "-r", c.p("/etc/rastisi/rc-20261111.env"), True),
            ("worker.can-read-active", worker, "-r", c.p("/srv/rastisi/state/active.json"), True),
            ("worker.can-read-backup", worker, "-r", c.p(c.args.backup_state_dir) / "last_backup.json", True),
            ("worker.can-read-evidence", worker, "-r", c.p(c.args.backup_state_dir) / "release_evidence.json", True),
            ("worker.cannot-read-restic-password", worker, "-r", c.p("/var/lib/rastisi-backup-v5/private/password"), False),
        ):
            rc, _, _ = c.run(["runuser", "-u", user, "--", "/usr/bin/test", flag, str(path)])
            c.add(name, PASS if rc == (0 if expected else 1) else FAIL, "%s %s access to %s required" % (user, "positive" if expected else "negative", path))
        if ssh_enabled:
            admin_sock_raw = env_values.get("RASTISI_OWNER_SIGNER_ADMIN_SOCKET", "/run/rastisi-owner-signer-admin/admin.sock").strip() or "/run/rastisi-owner-signer-admin/admin.sock"
            admin_sock_p = c.p(admin_sock_raw)
            for pname, puser in (
                ("owner-signer.web-cannot-access-admin-socket", app),
                ("owner-signer.worker-cannot-access-admin-socket", worker),
                ("owner-signer.deploy-cannot-access-admin-socket", deploy),
            ):
                rc, _, _ = c.run(["runuser", "-u", puser, "--", "/usr/bin/test", "-S", str(admin_sock_p)])
                c.add(pname, PASS if rc != 0 else FAIL, "%s must not be able to reach %s" % (puser, admin_sock_p))
    bridge = ["/usr/bin/python3", "-I", "/usr/local/lib/rastisi/rastisi_gate_local.py"]
    backup = ["/usr/bin/python3", "-I", "/usr/local/lib/rastisi/ops_backup_bridge.py"]
    def allowed(user, target, argv):
        return c.run(["sudo", "-n", "-l", "-U", user, "-u", target] + argv)[0] == 0
    release_ok = allowed(worker, deploy, bridge)
    backup_ok = allowed(worker, app, backup)
    c.add("worker.sudo-bridge", PASS if release_ok else FAIL, "worker-only release bridge permission required")
    c.add("worker.backup-bridge", PASS if backup_ok else FAIL, "worker-only backup bridge permission required")
    web_allowed = allowed(app, deploy, bridge) or allowed(app, deploy, bridge[:1] + bridge[2:])
    c.add("worker.web-denied", FAIL if web_allowed else PASS, "the web account must have no local release bridge permission")
    must_refuse = [
        (deploy, bridge + ["version"]),
        (deploy, bridge[:1] + bridge[2:]),
        (app, backup + ["run"]),
        (deploy, ["/usr/bin/python3", "/usr/local/lib/rastisi/rastisi_release.py", "activate"]),
        (deploy, ["/usr/bin/python3", "/usr/local/lib/rastisi/rastisi_gate.py"]),
        ("root", ["/bin/sh", "-c", "id"]),
        (deploy, ["/bin/sh", "-c", "id"]),
        (app, ["/usr/bin/python3", "-c", "import os"]),
    ]
    too_broad = any(allowed(worker, target, argv) for target, argv in must_refuse)
    c.add("worker.sudo-scope", FAIL if too_broad else PASS, "only the exact two bridge commands may be allowed")


def check_owner_signer_prereqs(c: Ctx):
    signer, app, worker, deploy = "rastisi-owner-signer", c.args.app_user, "rastisi-ops", "rastisi-deploy"
    signer_dir = c.p("/var/lib/rastisi-owner-signer")
    grants_dir = c.p("/var/lib/rastisi-owner-grants")
    envf = c.p("/etc/rastisi/owner-signer.env")
    allowed = c.p("/etc/rastisi/owner_release_allowed_signers")
    sock = c.p("/run/rastisi-owner-signer/control.sock")

    rc_cry, _, _ = c.run(["/usr/bin/python3", "-I", "-c", "import cryptography"])
    c.add("owner-signer.cryptography", PASS if rc_cry == 0 else FAIL, "/usr/bin/python3 cryptography module %s" % ("available" if rc_cry == 0 else "missing"))

    if c.args.stage == "pre":
        c.add("owner-signer.state-dir", PASS if not signer_dir.exists() else WARN, "%s %s" % (signer_dir, "will be created by the installer" if not signer_dir.exists() else "already exists"))
        c.add("owner-signer.grants-dir", PASS if not grants_dir.exists() else WARN, "%s %s" % (grants_dir, "will be created by the installer" if not grants_dir.exists() else "already exists"))
        return

    if not c.root and os.geteuid() != 0:
        c.add("owner-signer.identity-audit", FAIL, "post-install owner signer isolation checks must run as root")
        return

    unit = "rastisi-owner-signer.service"
    rc_en, out_en, _ = c.run(["systemctl", "is-enabled", unit])
    rc_ac, out_ac, _ = c.run(["systemctl", "is-active", unit])
    en_state = out_en.strip() or "unknown"
    ac_state = out_ac.strip() or "unknown"
    ok_svc = (rc_en == 0 and en_state == "enabled" and rc_ac == 0 and ac_state == "active")
    c.add("owner-signer.service", PASS if ok_svc else FAIL,
          "%s: enabled=%s active=%s (must be enabled and active)" % (unit, en_state, ac_state))

    if not c.root:
        import pwd
        import grp
        try:
            s, a, w, d = (pwd.getpwnam(name) for name in (signer, app, worker, deploy))
            sgrp = grp.getgrnam(signer).gr_gid
            ok = (
                s.pw_uid not in (0, a.pw_uid, w.pw_uid, d.pw_uid)
                and s.pw_gid == sgrp
                and sgrp not in (0, a.pw_gid, w.pw_gid, d.pw_gid)
                and set(os.getgrouplist(signer, sgrp)) == {sgrp}
                and sgrp not in (set(os.getgrouplist(app, a.pw_gid)) | set(os.getgrouplist(worker, w.pw_gid)) | set(os.getgrouplist(deploy, d.pw_gid)))
                and s.pw_shell in ("/usr/sbin/nologin", "/sbin/nologin", "/bin/false")
            )
        except KeyError:
            ok = False
        c.add("owner-signer.identity-audit", PASS if ok else FAIL, "distinct, non-login owner signer identity with isolated private group required")

    if not signer_dir.is_dir() or signer_dir.is_symlink():
        c.add("owner-signer.state-dir", FAIL, "%s missing or symlinked" % signer_dir)
    else:
        info = K.describe(signer_dir)
        ok = info["owner"] == signer and info["group"] == signer and info["mode"] == "0o700"
        c.add("owner-signer.state-dir", PASS if ok else FAIL, "%s %s %s:%s (0700 %s:%s required)" % (signer_dir, info["mode"], info["owner"], info["group"], signer, signer))

    if not grants_dir.is_dir() or grants_dir.is_symlink():
        c.add("owner-signer.grants-dir", FAIL, "%s missing or symlinked" % grants_dir)
    else:
        info = K.describe(grants_dir)
        ok = info["owner"] == signer and info["group"] == deploy and info["mode"] == "0o2750"
        c.add("owner-signer.grants-dir", PASS if ok else FAIL, "%s %s %s:%s (2750 %s:%s required)" % (grants_dir, info["mode"], info["owner"], info["group"], signer, deploy))

    env_values: dict[str, str] = {}
    if envf.is_file() and not envf.is_symlink():
        info = K.describe(envf)
        ok_read, _ = K.readable_by(envf, app)
        env_values = parse_env(envf) if ok_read else {}
        ok = ok_read and info["owner"] == "root" and info["group"] == app and info["mode"] == "0o640"
        c.add("owner-signer.env-file", PASS if ok else FAIL, "/etc/rastisi/owner-signer.env must be 0640 root:%s" % app)
        origin = env_values.get("RASTISI_OWNER_AUTH_ORIGIN", "")
        rp_id = env_values.get("RASTISI_OWNER_AUTH_RP_ID", "")
        expected_origin = getattr(c.args, "expect_owner_origin", DEFAULT_OWNER_AUTH_ORIGIN) or DEFAULT_OWNER_AUTH_ORIGIN
        expected_rp_id = getattr(c.args, "expect_owner_rp_id", DEFAULT_OWNER_AUTH_RP_ID) or DEFAULT_OWNER_AUTH_RP_ID
        using_override = (expected_origin != DEFAULT_OWNER_AUTH_ORIGIN) or (expected_rp_id != DEFAULT_OWNER_AUTH_RP_ID)
        if using_override and not _is_isolated_staging_host(c):
            c.add("owner-signer.origin", FAIL,
                  "staging origin/RP-ID overrides refused without verified root-owned RASTISI_STAGING_ISOLATED=1 marker")
        else:
            origin_ok = (
                _valid_https_relying_party(expected_origin, expected_rp_id)
                and _valid_https_relying_party(origin, rp_id)
                and origin == expected_origin
                and rp_id == expected_rp_id
            )
            c.add("owner-signer.origin", PASS if origin_ok else FAIL,
                  "RASTISI_OWNER_AUTH_ORIGIN=%r RASTISI_OWNER_AUTH_RP_ID=%r (expected %r / %r over HTTPS)" % (origin, rp_id, expected_origin, expected_rp_id))
    else:
        c.add("owner-signer.env-file", FAIL, "/etc/rastisi/owner-signer.env missing or symlinked")

    raw_methods = env_values.get("RASTISI_OWNER_AUTH_METHODS", "").strip()
    raw_default = env_values.get("RASTISI_OWNER_AUTH_DEFAULT_METHOD", "").strip()
    policy_ok = True
    enabled_methods: list[str] = []
    if not raw_methods:
        enabled_methods = ["webauthn"]
    else:
        for tok in raw_methods.split(","):
            name = tok.strip().lower()
            if name not in ("ssh", "webauthn") or name in enabled_methods:
                policy_ok = False
                break
            enabled_methods.append(name)
        if not enabled_methods:
            policy_ok = False
    if policy_ok and raw_default and raw_default.lower() not in enabled_methods:
        policy_ok = False
    if not policy_ok:
        enabled_methods = []
    c.add(
        "owner-signer.auth-policy",
        PASS if policy_ok else FAIL,
        "enabled_methods=%s default=%s" % (",".join(enabled_methods) or "(invalid)", raw_default or ("ssh" if "ssh" in enabled_methods else (enabled_methods[0] if enabled_methods else "none"))),
    )

    if allowed.exists() or allowed.is_symlink():
        if allowed.is_symlink() or not allowed.is_file():
            c.add("owner-signer.allowed-signers", FAIL, "%s must be a regular file, not a symlink" % allowed)
        else:
            info = K.describe(allowed)
            mode_int = int(info["mode"], 8)
            owner_ok = (info["owner"] == "root") if not c.root else True
            try:
                lines = [ln.strip().split() for ln in allowed.read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
            except OSError:
                lines = []
            principals = [parts for parts in lines if parts[0] == OWNER_RELEASE_PRINCIPAL and len(parts) >= 3]
            ok = owner_ok and (mode_int & 0o022) == 0 and len(principals) == 1
            c.add("owner-signer.allowed-signers", PASS if ok else FAIL,
                  "%s %s %s:%s (root-owned, not group/world writable, single %s entry required)" % (allowed, info["mode"], info["owner"], info["group"], OWNER_RELEASE_PRINCIPAL))
    else:
        c.add("owner-signer.allowed-signers", FAIL, "%s missing (root-controlled owner signer trust file required)" % allowed)

    if sock.is_symlink() or not sock.exists():
        c.add("owner-signer.socket", FAIL, "%s missing or unavailable (owner signer service must expose its control socket)" % sock)
    else:
        st = sock.lstat()
        info = K.describe(sock)
        mode_int = int(info["mode"], 8)
        is_sock = stat.S_ISSOCK(st.st_mode)
        owner_ok = (info["owner"] == signer and info["group"] == app) if not c.root else True
        ok = is_sock and owner_ok and (mode_int & 0o007) == 0
        c.add("owner-signer.socket", PASS if ok else FAIL,
              "%s %s %s:%s (Unix socket, non-world-accessible required)" % (sock, info["mode"], info["owner"], info["group"]))

    ssh_enabled = policy_ok and ("ssh" in enabled_methods)
    webauthn_enabled = policy_ok and ("webauthn" in enabled_methods)
    webauthn_ready = False
    ssh_ready = False

    creds_file = signer_dir / "credentials.json"
    if creds_file.is_symlink() or not creds_file.is_file():
        if webauthn_enabled and not ssh_enabled:
            c.add("owner-signer.authenticator-enrolled", FAIL, "%s missing (owner hardware/WebAuthn authenticator not enrolled)" % creds_file)
        elif webauthn_enabled:
            c.add("owner-signer.authenticator-enrolled", WARN, "%s missing (optional WebAuthn backup method not enrolled; SSH policy enabled)" % creds_file)
    else:
        info = K.describe(creds_file)
        mode_int = int(info["mode"], 8)
        owner_ok = (info["owner"] == signer) if not c.root else True
        crypto_ok, enrolled_count, reason = _validate_enrolled_credentials_file(creds_file)
        ok = owner_ok and mode_int == 0o600 and crypto_ok
        webauthn_ready = bool(webauthn_enabled and ok)
        detail = (
            "%s: %d cryptographically verified owner authenticator(s) (mode=%s)" % (creds_file, enrolled_count, info["mode"])
            if ok
            else "%s rejected (mode=%s, owner=%s, reason=%s; 0600 and valid WebAuthn public key required)"
            % (creds_file, info["mode"], info["owner"], reason if not crypto_ok else "permissions/ownership")
        )
        c.add("owner-signer.authenticator-enrolled", PASS if ok else FAIL, detail)

    if ssh_enabled:
        admin_sock_raw = env_values.get("RASTISI_OWNER_SIGNER_ADMIN_SOCKET", "/run/rastisi-owner-signer-admin/admin.sock").strip() or "/run/rastisi-owner-signer-admin/admin.sock"
        admin_sock = c.p(admin_sock_raw)
        admin_dir = admin_sock.parent
        admin_dir_ok = False
        if admin_dir.is_symlink() or not admin_dir.is_dir():
            c.add("owner-signer.admin-socket-dir", FAIL, "%s missing or symlinked (0700 %s required)" % (admin_dir, signer))
        else:
            dinfo = K.describe(admin_dir)
            dmode = int(dinfo["mode"], 8)
            downer_ok = (dinfo["owner"] == signer) if not c.root else True
            admin_dir_ok = downer_ok and dmode == 0o700
            c.add("owner-signer.admin-socket-dir", PASS if admin_dir_ok else FAIL,
                  "%s %s %s:%s (0700 %s required)" % (admin_dir, dinfo["mode"], dinfo["owner"], dinfo["group"], signer))

        admin_sock_ok = False
        if admin_sock.is_symlink() or not admin_sock.exists():
            c.add("owner-signer.admin-socket", FAIL, "%s missing or symlinked (root-only admin socket required)" % admin_sock)
        else:
            ast = admin_sock.lstat()
            ainfo = K.describe(admin_sock)
            amode = int(ainfo["mode"], 8)
            aowner_ok = (ainfo["owner"] == signer) if not c.root else True
            admin_sock_ok = stat.S_ISSOCK(ast.st_mode) and aowner_ok and amode == 0o600
            c.add("owner-signer.admin-socket", PASS if admin_sock_ok else FAIL,
                  "%s %s %s:%s (0600 Unix socket owned by %s required)" % (admin_sock, ainfo["mode"], ainfo["owner"], ainfo["group"], signer))

        cli_path = c.p("/usr/local/bin/rastisi-ops")
        cli_ok = False
        if cli_path.is_symlink() or not cli_path.is_file():
            c.add("owner-signer.cli", FAIL, "%s missing or symlinked" % cli_path)
        else:
            cinfo = K.describe(cli_path)
            cmode = int(cinfo["mode"], 8)
            cowner_ok = (cinfo["owner"] == "root") if not c.root else True
            cli_ok = cowner_ok and cmode == 0o755
            c.add("owner-signer.cli", PASS if cli_ok else FAIL,
                  "%s %s %s:%s (0755 root required)" % (cli_path, cinfo["mode"], cinfo["owner"], cinfo["group"]))

        root_probe_ok = False
        if not c.root:
            if os.geteuid() != 0:
                c.add("owner-signer.root-admin-probe", FAIL,
                      "preflight must run as root to verify admin_status and ssh_ready on %s" % admin_sock)
            elif not admin_sock_ok:
                c.add("owner-signer.root-admin-probe", FAIL,
                      "admin socket %s failed prerequisite checks; cannot verify admin_status" % admin_sock)
            else:
                import socket as _sock
                probe_detail = ""
                try:
                    s_cli = _sock.socket(_sock.AF_UNIX, _sock.SOCK_STREAM)
                    s_cli.settimeout(5.0)
                    s_cli.connect(str(admin_sock))
                    s_cli.sendall(b'{"action":"admin_status"}\n')
                    chunks = []
                    while True:
                        chunk = s_cli.recv(65536)
                        if not chunk:
                            break
                        chunks.append(chunk)
                        if b"\n" in chunk:
                            break
                    s_cli.close()
                    raw = b"".join(chunks)
                    parsed = json.loads(raw.decode("utf-8").splitlines()[0]) if raw else {}
                    pdata = parsed.get("data") or {}
                    root_probe_ok = bool(parsed.get("ok") and pdata.get("ssh_ready"))
                    probe_detail = "root admin_status probe on %s (ok=%s ssh_ready=%s)" % (
                        admin_sock, parsed.get("ok"), pdata.get("ssh_ready")
                    )
                except Exception as exc:
                    root_probe_ok = False
                    probe_detail = "root admin_status probe on %s failed (%s)" % (admin_sock, type(exc).__name__)
                c.add("owner-signer.root-admin-probe", PASS if root_probe_ok else FAIL, probe_detail)
        else:
            root_probe_ok = True
            c.add("owner-signer.root-admin-probe", SKIP,
                  "live admin_status socket probe skipped on synthetic --root host")

        ssh_ready = bool(admin_dir_ok and admin_sock_ok and cli_ok and root_probe_ok)

    c.add(
        "owner-signer.auth-ready",
        PASS if (policy_ok and (ssh_ready or webauthn_ready)) else FAIL,
        "at least one enabled independent authorization method ready (ssh_ready=%s webauthn_ready=%s)" % (ssh_ready, webauthn_ready),
    )

    if not c.root:
        probes = [
            ("owner-signer.worker-cannot-read-state", worker, "-r", signer_dir, False),
            ("owner-signer.worker-cannot-write-grants", worker, "-w", grants_dir, False),
            ("owner-signer.web-cannot-read-state", app, "-r", signer_dir, False),
            ("owner-signer.web-cannot-write-grants", app, "-w", grants_dir, False),
            ("owner-signer.deploy-cannot-read-state", deploy, "-r", signer_dir, False),
            ("owner-signer.deploy-can-read-grants", deploy, "-r", grants_dir, True),
            ("owner-signer.signer-can-write-grants", signer, "-w", grants_dir, True),
            ("owner-signer.signer-cannot-read-worker-env", signer, "-r", c.p("/etc/rastisi/ops-worker.env"), False),
        ]
        if ssh_enabled:
            admin_dir_p = c.p(env_values.get("RASTISI_OWNER_SIGNER_ADMIN_SOCKET", "/run/rastisi-owner-signer-admin/admin.sock").strip() or "/run/rastisi-owner-signer-admin/admin.sock").parent
            probes.extend([
                ("owner-signer.web-cannot-access-admin-dir", app, "-x", admin_dir_p, False),
                ("owner-signer.worker-cannot-access-admin-dir", worker, "-x", admin_dir_p, False),
                ("owner-signer.deploy-cannot-access-admin-dir", deploy, "-x", admin_dir_p, False),
            ])
        for name, user, flag, path, expected in probes:
            rc, _, _ = c.run(["runuser", "-u", user, "--", "/usr/bin/test", flag, str(path)])
            c.add(name, PASS if rc == (0 if expected else 1) else FAIL, "%s %s access to %s required" % (user, "positive" if expected else "negative", path))

def check_github(c: Ctx):
    values = (c.facts.get("ops_env") or {})
    token = values.get("RASTISI_GITHUB_TOKEN") or os.environ.get("RASTISI_GITHUB_TOKEN", "")
    if not token or not c.args.probe_github:
        c.add("github.api", SKIP, "GitHub probe skipped (%s)" % ("no token configured yet" if not token else "disabled"))
        return
    import urllib.error
    import urllib.request

    request = urllib.request.Request("https://api.github.com/repos/%s/actions/runs?per_page=1" % c.args.repo,
                                     headers={"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json", "User-Agent": "rastisi-preflight"})
    try:
        with urllib.request.urlopen(request, timeout=15) as resp:
            c.add("github.api", PASS, "GitHub Actions API reachable with the configured read-only token (HTTP %d)" % resp.status)
    except urllib.error.HTTPError as exc:
        c.add("github.api", FAIL, "GitHub answered HTTP %d (the token needs read access to Actions and Contents of this repository only)" % exc.code)
    except OSError as exc:
        c.add("github.api", FAIL, "GitHub unreachable from this host (%s)" % type(exc).__name__)


def check_clock(c: Ctx):
    rc, out, _ = c.run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"])
    if rc != 0:
        c.add("clock", SKIP, "timedatectl not available")
    else:
        c.add("clock", PASS if out.strip() == "yes" else WARN, "clock synchronised: %s (90-minute evidence windows depend on it)" % (out.strip() or "unknown"))


# ---------------------------------------------------------------------------------------------------------------------- main
CHECKS = (check_identity, check_active_release, check_lock, check_running_engines, check_deploy_conf, check_backup_conf, check_tools,
          check_tooling, check_restic_and_secrets, check_database, check_scratch, check_backup_state, check_storage, check_services,
          check_worker_prereqs, check_owner_signer_prereqs, check_github, check_clock)


def verdict(results: list[dict]) -> str:
    statuses = {r["status"] for r in results}
    if FAIL in statuses:
        return "BLOCKED"
    return "READY_WITH_WARNINGS" if WARN in statuses else "READY"


def run_all(args) -> dict:
    ctx = Ctx(args)
    for check in CHECKS:
        try:
            check(ctx)
        except Exception as exc:  # noqa: BLE001 - a crashed check is itself a finding
            ctx.add(check.__name__.replace("check_", "") + ".crash", FAIL, "check crashed: %s: %s" % (type(exc).__name__, K.redact(str(exc))[:160]))
    return {
        "stage": args.stage, "verdict": verdict(ctx.results), "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "active_sha": ctx.facts.get("active_sha"), "lock_identity": ctx.facts.get("lock_identity"),
        "tooling_installed": ctx.facts.get("tooling_installed"), "results": ctx.results,
    }


def render(report: dict) -> str:
    icon = {PASS: "PASS", WARN: "WARN", FAIL: "FAIL", SKIP: "skip"}
    lines = ["RastiSi Operations Center preflight (%s)  %s" % (report["stage"], report["generated_at"]), ""]
    for r in report["results"]:
        lines.append("[%s] %-34s %s" % (icon[r["status"]], r["id"], r["message"]))
    counts = {s: sum(1 for r in report["results"] if r["status"] == s) for s in (PASS, WARN, FAIL, SKIP)}
    lines += ["", "VERDICT: %s   (pass %d, warn %d, fail %d, skipped %d)" % (report["verdict"], counts[PASS], counts[WARN], counts[FAIL], counts[SKIP]),
              "Read-only: nothing was changed, restarted, restored or locked."]
    return "\n".join(lines)


def build_parser():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--stage", choices=("pre", "post"), default="pre")
    ap.add_argument("--root", default="", help="path prefix for every absolute path (tests only)")
    ap.add_argument("--app-user", default="rastisi")
    ap.add_argument("--proc-root", default="/proc", help=argparse.SUPPRESS)
    ap.add_argument("--state-dir", default="/srv/rastisi/state")
    ap.add_argument("--backup-conf", default="/etc/rastisi/backup-v5.conf")
    ap.add_argument("--backup-state-dir", default="/var/lib/rastisi-backup-v5/state")
    ap.add_argument("--runtime-dir", default="/var/lib/rastisi-ops")
    ap.add_argument("--heartbeat-max-age", type=int, default=DEFAULT_HEARTBEAT_MAX_AGE_SECONDS, help="maximum allowed worker heartbeat age in seconds (default: 120)")
    ap.add_argument("--source", default="", help="checkout of the exact reviewed commit (tooling version / bundle comparison)")
    ap.add_argument("--expect-active-prefix", default="96b599604e87", help="abort the verdict if the active sha does not start with this ('' disables)")
    ap.add_argument("--expect-owner-origin", default=DEFAULT_OWNER_AUTH_ORIGIN, help="expected HTTPS RASTISI_OWNER_AUTH_ORIGIN (staging override requires root-owned RASTISI_STAGING_ISOLATED=1)")
    ap.add_argument("--expect-owner-rp-id", default=DEFAULT_OWNER_AUTH_RP_ID, help="expected RASTISI_OWNER_AUTH_RP_ID (staging override requires root-owned RASTISI_STAGING_ISOLATED=1)")
    ap.add_argument("--repo", default="manouchehr94-ux/Rasti_on_server-14050824")
    ap.add_argument("--no-db", dest="probe_db", action="store_false", help="do not run the two read-only PostgreSQL queries")
    ap.add_argument("--no-github", dest="probe_github", action="store_false")
    ap.add_argument("--size-budget-seconds", type=float, default=180.0)
    ap.add_argument("--json", metavar="FILE")
    return ap


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    report = run_all(args)
    print(render(report))
    if args.json:
        Path(args.json).write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return {"READY": 0, "READY_WITH_WARNINGS": 1, "BLOCKED": 2}[report["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
