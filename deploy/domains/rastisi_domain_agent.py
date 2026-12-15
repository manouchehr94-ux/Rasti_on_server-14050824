#!/usr/bin/env python3
"""RastiSi edge domain agent: the ONLY privileged component of custom-domain provisioning.

Standard library only, self-contained, installed root-owned outside the application tree. It never imports
application code, never opens a network listener and never talks to the database. The Django application
(unprivileged) writes small JSON job files into a spool directory; this agent validates each one against its
own strict schema and performs exactly four operations, each from fixed templates and fixed argument vectors:

  provision  write Nginx HTTP/ACME config, verify the challenge route, obtain a certificate (certbot, webroot),
             write the HTTPS config, verify the SERVED certificate equals the issued one
  renew      re-run certbot (no-op until due), reload Nginx when the certificate changed, verify served cert
  remove     delete the managed config of one host and reload
  inspect    read-only report (managed config, manual conflicts, certificate on disk and served)

Safety properties (all covered by tests in apps/stores/tests/test_edge_agent*.py):
  * no shell, no arbitrary command, no caller-supplied path, no caller-supplied Nginx text; only a validated
    ASCII hostname is ever interpolated into a template;
  * jobs are read with O_NOFOLLOW, size-limited, owner-checked, non-group/world-writable, expiring;
  * every config change is written to a temp file, atomically renamed, validated with ``nginx -t`` and only then
    reloaded; on any failure the previous file (or absence) is restored and re-validated;
  * one global lock serialises all mutation; a crashed run is resumed idempotently from ``processing/``;
  * a host that already appears in Nginx configuration this agent does not manage is NEVER shadowed
    (``manual_config_conflict``); such domains are adopted read-only with ``inspect``;
  * issuance is rate-limited locally and CA rate-limit responses are classified with a retry hint.

Config: JSON file (see deploy/domains/examples/agent.json.example). Exit status of ``run-once``: 0 when all jobs
were processed (individual job failures are reported in their result files), 2 on a fatal environment problem.
"""

from __future__ import annotations

import calendar
import fcntl
import hashlib
import json
import os
import re
import ssl
import shutil
import stat
import subprocess
import sys
import time
import uuid
from pathlib import Path

VERSION = "1"
MAX_JOBS_PER_CYCLE = 200
MAX_JOB_BYTES = 4096
MAX_HOSTNAME = 253
JOB_KINDS = ("provision", "renew", "remove", "inspect", "restore")
RETRYABLE = {"ca_rate_limited", "ca_unavailable", "acme_validation_failed", "reload_failed", "timeout", "nginx_invalid", "served_certificate_mismatch", "challenge_route_failed", "agent_busy"}

_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")
_SAFE_PATH = re.compile(r"^/[A-Za-z0-9._/@+-]+$")
_JOB_NAME = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.json$")
_EMAIL = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")


class AgentError(Exception):
    def __init__(self, category: str, message: str = "", retry_after: int | None = None, details: dict | None = None):
        super().__init__(f"{category}: {message}")
        self.details = dict(details or {})
        self.category = category
        self.message = message[:240]
        self.retry_after = retry_after


# ---------------------------------------------------------------------------------------------------------------------
# validation
# ---------------------------------------------------------------------------------------------------------------------
def validate_hostname(value, denied_suffixes=()) -> str:
    if not isinstance(value, str) or not value or len(value) > MAX_HOSTNAME:
        raise AgentError("invalid_job", "hostname missing or too long")
    if value != value.strip() or value != value.lower() or not value.isascii():
        raise AgentError("invalid_job", "hostname must be canonical lowercase ASCII (punycode)")
    labels = value.split(".")
    if len(labels) < 2 or any(not _LABEL.match(label) for label in labels):
        raise AgentError("invalid_job", "hostname is not a valid DNS name")
    if re.fullmatch(r"[0-9.]+", value):
        raise AgentError("invalid_job", "IP literals are not domains")
    if labels[-1].isdigit():
        raise AgentError("invalid_job", "numeric top-level label")
    for suffix in denied_suffixes:
        if value == suffix or value.endswith("." + suffix):
            raise AgentError("forbidden_hostname", "namespace reserved for the platform")
    return value


def _check_path(name, value, *, must_exist=False):
    if not isinstance(value, str) or not _SAFE_PATH.match(value) or ".." in value.split("/"):
        raise AgentError("bad_config", f"{name} must be a plain absolute path")
    if must_exist and not os.path.exists(value):
        raise AgentError("bad_config", f"{name} does not exist: {value}")
    return value


class Config:
    REQUIRED = ("spool_dir", "state_dir", "nginx_conf_dir", "acme_webroot", "letsencrypt_dir", "app_snippet", "acme_email", "allowed_job_uids")

    def __init__(self, raw: dict):
        missing = [k for k in self.REQUIRED if k not in raw]
        if missing:
            raise AgentError("bad_config", f"missing keys: {', '.join(missing)}")
        self.spool_dir = _check_path("spool_dir", raw["spool_dir"])
        self.state_dir = _check_path("state_dir", raw["state_dir"])
        self.nginx_conf_dir = _check_path("nginx_conf_dir", raw["nginx_conf_dir"])
        self.acme_webroot = _check_path("acme_webroot", raw["acme_webroot"])
        self.letsencrypt_dir = _check_path("letsencrypt_dir", raw["letsencrypt_dir"])
        self.app_snippet = _check_path("app_snippet", raw["app_snippet"])
        self.ssl_snippet = _check_path("ssl_snippet", raw["ssl_snippet"]) if raw.get("ssl_snippet") else ""
        if not _EMAIL.match(str(raw["acme_email"])):
            raise AgentError("bad_config", "acme_email is not an e-mail address")
        self.acme_email = str(raw["acme_email"])
        uids = raw["allowed_job_uids"]
        if not isinstance(uids, list) or not uids or not all(isinstance(u, int) and u >= 0 for u in uids):
            raise AgentError("bad_config", "allowed_job_uids must be a non-empty list of integers")
        self.allowed_job_uids = tuple(uids)
        self.denied_suffixes = tuple(str(s).lower().strip(".") for s in raw.get("denied_suffixes", ()))
        self.acme_server = str(raw.get("acme_server", "") or "")
        if self.acme_server and not re.match(r"^https://[A-Za-z0-9.:/_-]+$", self.acme_server):
            raise AgentError("bad_config", "acme_server must be an https URL")
        self.nginx_bin = _check_path("nginx_bin", raw.get("nginx_bin", "/usr/sbin/nginx"))
        self.certbot_bin = _check_path("certbot_bin", raw.get("certbot_bin", "/usr/bin/certbot"))
        self.openssl_bin = _check_path("openssl_bin", raw.get("openssl_bin", "/usr/bin/openssl"))
        self.nginx_extra_args = [str(a) for a in raw.get("nginx_extra_args", [])]
        if any(not re.match(r"^[A-Za-z0-9._/=-]+$", a) for a in self.nginx_extra_args):
            raise AgentError("bad_config", "nginx_extra_args contains unsafe characters")
        reload_cmd = raw.get("reload_command") or [self.nginx_bin, "-s", "reload"]
        self.reload_command = [str(a) for a in reload_cmd]
        self.loopback_host = str(raw.get("loopback_host", "127.0.0.1"))
        self.loopback_http_port = int(raw.get("loopback_http_port", 80))
        self.loopback_https_port = int(raw.get("loopback_https_port", 443))
        self.certbot_extra_args = [str(a) for a in raw.get("certbot_extra_args", [])]
        if any(not re.match(r"^[A-Za-z0-9._/=-]+$", a) for a in self.certbot_extra_args):
            raise AgentError("bad_config", "certbot_extra_args contains unsafe characters")
        self.http_port = int(raw.get("http_port", 80))
        self.https_port = int(raw.get("https_port", 443))
        if not (0 < self.http_port < 65536 and 0 < self.https_port < 65536):
            raise AgentError("bad_config", "ports must be in 1..65535")
        self.ipv6 = bool(raw.get("ipv6", True))
        self.served_check_timeout = float(raw.get("served_check_timeout_seconds", 10))
        self.renew_window_days = int(raw.get("renew_window_days", 30))
        self.max_domains = int(raw.get("max_domains", 5000))
        self.max_issuances_per_hour = int(raw.get("max_issuances_per_hour", 10))
        self.command_timeout = int(raw.get("command_timeout_seconds", 120))
        self.certbot_timeout = int(raw.get("certbot_timeout_seconds", 300))
        self.results_group = str(raw.get("results_group", "") or "")
        self.result_retention = max(3600, int(raw.get("result_retention_seconds", 86400)))  # the application cannot delete results; the agent does
        self.agent_uid = int(raw.get("agent_uid", os.geteuid()))

    @classmethod
    def load(cls, path: str) -> "Config":
        try:
            with open(path, "rb") as handle:
                return cls(json.loads(handle.read(65536)))
        except (OSError, ValueError) as exc:
            raise AgentError("bad_config", f"cannot read config: {exc}") from exc

    # derived paths
    @property
    def pending(self):
        return os.path.join(self.spool_dir, "pending")

    @property
    def processing(self):
        return os.path.join(self.spool_dir, "processing")

    @property
    def results(self):
        """Agent-written, application-READ-ONLY: results and heartbeat. The application can never forge either."""
        return os.path.join(self.spool_dir, "results")

    done = results  # historical name

    @property
    def cancel(self):
        return os.path.join(self.spool_dir, "cancel")

    @property
    def fence(self):
        return os.path.join(self.spool_dir, "fence")

    @property
    def heartbeat(self):
        return os.path.join(self.results, "heartbeat.json")

    def conf_path(self, host):
        return os.path.join(self.nginx_conf_dir, f"{host}.conf")

    def live(self, host):
        return os.path.join(self.letsencrypt_dir, "live", host)


# ---------------------------------------------------------------------------------------------------------------------
# job files
# ---------------------------------------------------------------------------------------------------------------------
def read_job(path: str, cfg: Config, now: float | None = None) -> dict:
    """Strictly parse one job file. Raises AgentError('invalid_job'|'expired_job')."""
    now = time.time() if now is None else now
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)  # O_NONBLOCK: a FIFO planted by the app must not hang the root agent
    except OSError as exc:
        raise AgentError("invalid_job", f"cannot open job: {exc.strerror}") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise AgentError("invalid_job", "not a regular file")
        if info.st_size > MAX_JOB_BYTES:
            raise AgentError("invalid_job", "job too large")
        if info.st_uid not in cfg.allowed_job_uids:
            raise AgentError("invalid_job", "job owner not allowed")
        if info.st_mode & 0o022:
            raise AgentError("invalid_job", "job file is group/world writable")
        data = os.read(fd, MAX_JOB_BYTES + 1)
    finally:
        os.close(fd)
    try:
        job = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise AgentError("invalid_job", "not valid JSON") from exc
    if not isinstance(job, dict) or set(job) != {"v", "op_id", "kind", "hostname", "issued_at", "expires_at", "generation"}:
        raise AgentError("invalid_job", "unexpected or missing keys")
    if job["v"] != 1:
        raise AgentError("invalid_job", "unsupported schema version")
    try:
        job["op_id"] = str(uuid.UUID(str(job["op_id"])))
    except ValueError as exc:
        raise AgentError("invalid_job", "op_id is not a UUID") from exc
    if job["kind"] not in JOB_KINDS:
        raise AgentError("invalid_job", "unknown kind")
    if not all(isinstance(job[k], int) and not isinstance(job[k], bool) and job[k] >= 0 for k in ("issued_at", "expires_at", "generation")):
        raise AgentError("invalid_job", "timestamps must be integers")
    job["hostname"] = validate_hostname(job["hostname"], cfg.denied_suffixes)
    if os.path.basename(path) != f"{job['op_id']}.json":
        raise AgentError("invalid_job", "file name does not match op_id")
    if job["expires_at"] < now:
        raise AgentError("expired_job", "job expired before it was executed")
    if job["issued_at"] > now + 300:
        raise AgentError("invalid_job", "job issued in the future")
    return job


# ---------------------------------------------------------------------------------------------------------------------
# command runner (the only place a subprocess is created; argv lists only, never a shell)
# ---------------------------------------------------------------------------------------------------------------------
class Runner:
    def run(self, argv: list[str], *, timeout: int) -> tuple[int, str]:
        env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8", "HOME": "/root"}
        try:
            proc = subprocess.run(argv, capture_output=True, timeout=timeout, env=env, check=False, shell=False)
        except subprocess.TimeoutExpired as exc:
            raise AgentError("timeout", f"{os.path.basename(argv[0])} timed out after {timeout}s") from exc
        except OSError as exc:
            raise AgentError("tool_missing", f"{os.path.basename(argv[0])}: {exc.strerror}") from exc
        return proc.returncode, (proc.stdout + proc.stderr).decode("utf-8", "replace")


# ---------------------------------------------------------------------------------------------------------------------
# templates (the only Nginx text this agent ever emits)
# ---------------------------------------------------------------------------------------------------------------------
HEADER = "# Managed by rastisi-domain-agent v%s. Manual edits will be overwritten.\n# rastisi-stage: %s\n"
STAGE_HTTPS_MARKER = "# rastisi-stage: https"


def _listen(port: int, cfg: "Config", suffix: str = "") -> str:
    lines = f"    listen {port}{suffix};\n"
    if cfg.ipv6:
        lines += f"    listen [::]:{port}{suffix};\n"
    return lines


def render_http_only(host: str, cfg: Config) -> str:
    return (HEADER % (VERSION, "http")) + f"""server {{
{_listen(cfg.http_port, cfg)}    server_name {host};
    location ^~ /.well-known/acme-challenge/ {{
        root {cfg.acme_webroot};
        default_type "text/plain";
        try_files $uri =404;
    }}
    location / {{
        add_header Retry-After 300 always;
        return 503;
    }}
}}
"""


def render_https(host: str, cfg: Config) -> str:
    live = cfg.live(host)
    ssl_include = f"    include {cfg.ssl_snippet};\n" if cfg.ssl_snippet else ""
    return (HEADER % (VERSION, "https")) + f"""server {{
{_listen(cfg.http_port, cfg)}    server_name {host};
    location ^~ /.well-known/acme-challenge/ {{
        root {cfg.acme_webroot};
        default_type "text/plain";
        try_files $uri =404;
    }}
    location / {{
        return 301 https://$host$request_uri;
    }}
}}
server {{
{_listen(cfg.https_port, cfg, " ssl")}    server_name {host};
    ssl_certificate {live}/fullchain.pem;
    ssl_certificate_key {live}/privkey.pem;
{ssl_include}    include {cfg.app_snippet};
}}
"""


# ---------------------------------------------------------------------------------------------------------------------
# the agent
# ---------------------------------------------------------------------------------------------------------------------
def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _fsync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write(path: str, data: bytes, mode: int = 0o644) -> None:
    tmp = f"{path}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    _fsync_dir(os.path.dirname(path))


class Agent:
    def __init__(self, cfg: Config, runner: Runner | None = None, clock=time.time):
        self.cfg = cfg
        self.runner = runner or Runner()
        self.clock = clock
        self.current = None  # the job being executed (fencing / cancellation checks)

    # --- low-level helpers ---------------------------------------------------------------------------------------------
    def _run(self, argv, timeout=None):
        return self.runner.run(argv, timeout=timeout or self.cfg.command_timeout)

    def nginx_test(self) -> tuple[bool, str]:
        code, out = self._run([self.cfg.nginx_bin, *self.cfg.nginx_extra_args, "-t"])
        return code == 0, out

    def nginx_reload(self) -> None:
        code, out = self._run(self.cfg.reload_command)
        if code != 0:
            raise AgentError("reload_failed", out.strip()[-200:])

    def nginx_dump(self) -> str:
        code, out = self._run([self.cfg.nginx_bin, *self.cfg.nginx_extra_args, "-T"])
        return out if code == 0 else ""

    HASH_WARNING = "could not build optimal"

    def check_report(self) -> dict:
        """Read-only report for the operator's ``check`` command. ``server_names_hash_warning`` is True when ``nginx -t`` succeeds but warns that the
        server_names hash is not optimal (too many names for the configured server_names_hash_max_size / bucket_size)."""
        ok, out = self.nginx_test()
        report = {
            "nginx_valid": ok, "managed_dir_included": self.cfg.nginx_conf_dir in self.nginx_dump(),
            "managed_domains": self._managed_count(), "max_domains": self.cfg.max_domains,
            "server_names_hash_warning": self.HASH_WARNING in out and "server_names_hash" in out,
        }
        if report["server_names_hash_warning"]:
            report["server_names_hash_hint"] = "raise server_names_hash_max_size / server_names_hash_bucket_size (deploy/domains/examples/nginx-tuning.conf.example)"
        return report

    def ensure_dirs(self):
        for directory, mode in ((self.cfg.pending, 0o750), (self.cfg.cancel, 0o750), (self.cfg.fence, 0o750), (self.cfg.processing, 0o700),
                                (self.cfg.results, 0o750), (self.cfg.state_dir, 0o750), (os.path.join(self.cfg.state_dir, "last-good"), 0o750),
                                (self.cfg.nginx_conf_dir, 0o755), (self.cfg.acme_webroot, 0o755)):
            os.makedirs(directory, mode=mode, exist_ok=True)

    def check_spool_security(self) -> None:
        """Refuse to run on a spool whose trust boundary is broken (symlinks, wrong owners, writable results)."""
        cfg, problems = self.cfg, []
        request_uids = set(cfg.allowed_job_uids) | {cfg.agent_uid}

        def check(path, owners, forbidden_bits, label):
            try:
                st = os.lstat(path)
            except OSError as exc:
                problems.append(f"{label}: {exc.strerror}")
                return
            if not stat.S_ISDIR(st.st_mode):
                problems.append(f"{label}: not a real directory (symlink or file)")
            elif st.st_uid not in owners:
                problems.append(f"{label}: unexpected owner uid {st.st_uid}")
            elif st.st_mode & forbidden_bits:
                problems.append(f"{label}: unsafe mode {oct(st.st_mode & 0o777)}")

        check(cfg.spool_dir, {cfg.agent_uid}, 0o022, "spool")  # root-owned: the application must not be able to rename results/ away
        for name, path in (("pending", cfg.pending), ("cancel", cfg.cancel), ("fence", cfg.fence)):
            check(path, request_uids, 0o002, name)  # the application writes requests here; never world-writable
        check(cfg.processing, {cfg.agent_uid}, 0o022, "processing")
        check(cfg.results, {cfg.agent_uid}, 0o022, "results")  # only the agent may write results and the heartbeat
        if problems:
            raise AgentError("insecure_spool", "; ".join(problems))

    # --- control channel (application -> agent): cancellation and fencing --------------------------------------------------
    @staticmethod
    def _open_dir(path: str) -> int:
        return os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)

    def _cancelled(self, op_id: str) -> bool:
        try:
            dfd = self._open_dir(self.cfg.cancel)
        except OSError:
            return False
        try:
            os.stat(f"{op_id}", dir_fd=dfd, follow_symlinks=False)
            return True
        except OSError:
            return False
        finally:
            os.close(dfd)

    def _fence(self, host: str) -> int | None:
        try:
            dfd = self._open_dir(self.cfg.fence)
        except OSError:
            return None
        try:
            fd = os.open(host, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dfd)
        except OSError:
            return None
        finally:
            os.close(dfd)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > 20 or info.st_uid not in (set(self.cfg.allowed_job_uids) | {self.cfg.agent_uid}):
                return None
            text = os.read(fd, 21).decode("ascii", "ignore").strip()
        finally:
            os.close(fd)
        return int(text) if text.isdigit() else None

    def _guard(self, step: str) -> None:
        """Called before every step that has an external side effect: a cancelled or superseded job must not resurrect anything."""
        job = self.current
        if job is None:
            return
        if self._cancelled(job["op_id"]):
            raise AgentError("cancelled", f"operation was cancelled before {step}")
        fence = self._fence(job["hostname"])
        if fence is not None and job["generation"] < fence:
            raise AgentError("stale_job", f"generation {job['generation']} is older than the fence {fence} (before {step})")

    # --- config transaction -------------------------------------------------------------------------------------------
    def apply_config(self, host: str, text: str) -> str:
        """Atomically install ``text`` as the host's config; validate; reload; roll back on any failure."""
        path = self.cfg.conf_path(host)
        previous = None
        if os.path.exists(path):
            with open(path, "rb") as handle:
                previous = handle.read()
        data = text.encode("utf-8")
        if previous == data:
            ok, out = self.nginx_test()
            if not ok:
                raise AgentError("nginx_invalid", out.strip()[-200:])
            return sha256_hex(data)
        atomic_write(path, data)
        try:
            ok, out = self.nginx_test()
            if not ok:
                raise AgentError("nginx_invalid", out.strip()[-200:])
            self.nginx_reload()
        except AgentError:
            self._restore(path, previous)
            raise
        atomic_write(os.path.join(self.cfg.state_dir, "last-good", f"{host}.conf"), data)
        return sha256_hex(data)

    def _restore(self, path: str, previous: bytes | None) -> None:
        if previous is None:
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
        else:
            atomic_write(path, previous)
        ok, _ = self.nginx_test()
        if ok:
            try:
                self.nginx_reload()
            except AgentError:
                pass

    # --- inspection helpers --------------------------------------------------------------------------------------------
    def foreign_server_name_conflict(self, host: str) -> bool:
        """True when ``host`` is already a server_name in Nginx config that this agent does not manage."""
        dump = self.nginx_dump()
        if not dump:
            return False
        managed_dir = self.cfg.nginx_conf_dir.rstrip("/") + "/"
        current_file = ""
        pattern = re.compile(r"(?<![A-Za-z0-9_])server_name\s+([^;]*);")
        for chunk in re.split(r"(?m)^# configuration file ", dump):
            header, _, body = chunk.partition("\n")
            current_file = header.split(":", 1)[0]
            if current_file.startswith(managed_dir):
                continue
            for match in pattern.finditer(body):
                if host in match.group(1).split():
                    return True
        return False

    def certificate_info(self, host: str) -> dict | None:
        fullchain = os.path.join(self.cfg.live(host), "fullchain.pem")
        if not os.path.exists(fullchain):
            return None
        code, out = self._run([self.cfg.openssl_bin, "x509", "-in", fullchain, "-noout", "-startdate", "-enddate", "-issuer", "-fingerprint", "-sha256"], timeout=30)
        if code != 0:
            return None
        info: dict = {}
        for line in out.splitlines():
            if line.startswith("notBefore="):
                info["not_before"] = _parse_openssl_date(line.split("=", 1)[1])
            elif line.startswith("notAfter="):
                info["not_after"] = _parse_openssl_date(line.split("=", 1)[1])
            elif line.startswith("issuer="):
                info["issuer"] = line.split("=", 1)[1].strip()[:200]
            elif "Fingerprint=" in line:
                info["fingerprint_sha256"] = line.split("=", 1)[1].replace(":", "").strip().lower()
        if not {"not_before", "not_after", "fingerprint_sha256"} <= set(info):
            return None
        return info

    def served_fingerprint(self, host: str, port: int | None = None) -> str | None:
        """SHA-256 of the leaf certificate Nginx actually serves for ``host`` (SNI) on this machine's loopback."""
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        import socket

        try:
            with socket.create_connection((self.cfg.loopback_host, port or self.cfg.loopback_https_port), timeout=10) as raw:
                with context.wrap_socket(raw, server_hostname=host) as tls:
                    der = tls.getpeercert(binary_form=True)
        except (OSError, ssl.SSLError):
            return None
        return sha256_hex(der) if der else None

    def _poll(self, check, what: str):
        """``nginx -s reload`` returns before the new workers serve: retry ``check`` until it passes or the bounded timeout ends."""
        deadline = time.monotonic() + self.cfg.served_check_timeout
        while True:
            try:
                return check()
            except AgentError as exc:
                if time.monotonic() >= deadline or exc.category not in ("challenge_route_failed", "served_certificate_mismatch"):
                    raise
                time.sleep(0.25)

    def verify_challenge_route(self, host: str) -> None:
        """Exact status + exact body, no redirects, through the real Nginx on loopback with the real Host header."""
        self._poll(lambda: self._verify_challenge_route_once(host), "challenge route")

    def _verify_challenge_route_once(self, host: str) -> None:
        import http.client

        token = f"rastisi-probe-{uuid.uuid4().hex}"
        directory = os.path.join(self.cfg.acme_webroot, ".well-known", "acme-challenge")
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, token)
        body = uuid.uuid4().hex
        atomic_write(path, body.encode(), 0o644)
        try:
            conn = http.client.HTTPConnection(self.cfg.loopback_host, self.cfg.loopback_http_port, timeout=10)
            try:
                conn.request("GET", f"/.well-known/acme-challenge/{token}", headers={"Host": host, "Connection": "close"})
                response = conn.getresponse()
                got = response.read(1024).decode("utf-8", "replace")
            finally:
                conn.close()
        except OSError as exc:
            raise AgentError("challenge_route_failed", f"loopback request failed: {exc.strerror}") from exc
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
        if response.status != 200 or got != body:
            raise AgentError("challenge_route_failed", f"challenge route returned status {response.status} (redirect or wrong body)")

    # --- certificate issuance -------------------------------------------------------------------------------------------
    def _issuance_budget(self) -> None:
        path = os.path.join(self.cfg.state_dir, "issuance.json")
        now = self.clock()
        try:
            with open(path, "r", encoding="utf-8") as handle:
                recent = [t for t in json.load(handle) if isinstance(t, (int, float)) and now - t < 3600]
        except (OSError, ValueError):
            recent = []
        if len(recent) >= self.cfg.max_issuances_per_hour:
            raise AgentError("ca_rate_limited", "local hourly issuance budget exhausted", retry_after=int(3600 - (now - min(recent))) + 1)
        recent.append(now)
        atomic_write(path, json.dumps(recent).encode(), 0o600)

    def run_certbot(self, host: str) -> None:
        argv = [
            self.cfg.certbot_bin, "certonly", "--non-interactive", "--agree-tos", "--no-eff-email",
            "--email", self.cfg.acme_email, "--webroot", "-w", self.cfg.acme_webroot,
            "--cert-name", host, "-d", host, "--keep-until-expiring",
        ]
        if self.cfg.acme_server:
            argv += ["--server", self.cfg.acme_server]
        argv += self.cfg.certbot_extra_args
        code, out = self._run(argv, timeout=self.cfg.certbot_timeout)
        if code == 0:
            return
        lowered = out.lower()
        if "ratelimited" in lowered or "too many" in lowered or "rate limit" in lowered:
            raise AgentError("ca_rate_limited", "the certificate authority rate-limited this request", retry_after=3600)
        if any(m in lowered for m in ("challenge failed", "some challenges have failed", "unauthorized", "invalid response", "dns problem",
                                      "acme:error:connection", "acme:error:dns", "timeout during connect")):
            raise AgentError("acme_validation_failed", "the certificate authority could not validate the domain")
        if any(m in lowered for m in ("max retries exceeded", "failed to establish a new connection", "error communicating with the acme",
                                      "connection aborted", "read timed out", "name or service not known", "server unreachable")):
            raise AgentError("ca_unavailable", "the certificate authority could not be reached", retry_after=900)
        raise AgentError("certbot_failed", out.strip()[-200:])

    def verify_served(self, host: str, expected_fingerprint: str) -> None:
        """The certificate Nginx SERVES for ``host`` must be the one on disk; polls while a reload settles."""
        def check():
            served = self.served_fingerprint(host)
            if served != expected_fingerprint:
                raise AgentError("served_certificate_mismatch", "Nginx is not serving the expected certificate")
        self._poll(check, "served certificate")

    # --- operations -----------------------------------------------------------------------------------------------------
    def provision(self, host: str) -> dict:
        self._guard("start")
        if self.foreign_server_name_conflict(host):
            raise AgentError("manual_config_conflict", "host already served by configuration this agent does not manage; use inspect")
        path = self.cfg.conf_path(host)
        if self._managed_count() >= self.cfg.max_domains and not os.path.exists(path):
            raise AgentError("capacity_exceeded", "managed domain limit reached")
        snapshot = Path(path).read_bytes() if os.path.exists(path) else None
        served_before = self.served_fingerprint(host) if snapshot is not None and STAGE_HTTPS_MARKER.encode() in snapshot else None
        try:
            return self._provision_steps(host, snapshot)
        except AgentError as exc:
            if snapshot is not None:
                # REPROVISIONING: the exact previous configuration comes back and the previous service is proven to answer again
                exc.details.update(self._restore_exact(host, snapshot, served_before))
            raise

    def _provision_steps(self, host: str, snapshot: bytes | None) -> dict:
        steps = []
        had_conf = snapshot is not None
        info = self.certificate_info(host)
        fresh = bool(info and info["not_after"] - self.clock() > self.cfg.renew_window_days * 86400)
        if not had_conf:
            self._guard("http config")
            self.apply_config(host, render_http_only(host, self.cfg))
            steps.append("http_config")
        if not (fresh and self._conf_is_https(host)):
            self.verify_challenge_route(host)
            steps.append("challenge_route")
        if not fresh:
            self._issuance_budget()
            self._guard("certificate issuance")
            self.run_certbot(host)
            steps.append("certificate_issued")
            info = self.certificate_info(host)
            if info is None:
                raise AgentError("certbot_failed", "certificate files missing after issuance")
        else:
            steps.append("certificate_reused")
        self._guard("https config")
        config_sha = self._apply_https_with_rollback(host)
        steps.append("https_config")
        try:
            self.verify_served(host, info["fingerprint_sha256"])
        except AgentError:
            if not had_conf:
                self._rollback_to_http(host)  # first-time provisioning: there is no earlier service to return to
            raise
        steps.append("served_certificate_verified")
        return self._cert_result(info, config_sha, steps, served=True)

    def _restore_exact(self, host: str, snapshot: bytes, served_before: str | None) -> dict:
        """Put the previous configuration back byte for byte and PROVE the service answers again.

        A restored file is not a restored service: validation and reload must succeed, and Nginx must serve a certificate we can
        account for (the one served before, or the one now on disk after an issuance that already replaced the live link)."""
        path = self.cfg.conf_path(host)
        current = Path(path).read_bytes() if os.path.exists(path) else None
        details: dict = {"rolled_back": current != snapshot}
        if current != snapshot:
            atomic_write(path, snapshot)
            ok, out = self.nginx_test()
            if not ok:
                raise AgentError("rollback_unverified", "the restored configuration does not validate: " + out.strip()[-120:], details=details)
            try:
                self.nginx_reload()
            except AgentError as exc:
                raise AgentError("rollback_unverified", f"reload after restoring failed: {exc.message}", details=details) from exc
        if served_before is not None:
            on_disk = self.certificate_info(host)
            accept = {served_before} | ({on_disk["fingerprint_sha256"]} if on_disk else set())
            try:
                self._poll(lambda: self._served_in(host, accept), "served certificate")
            except AgentError as exc:
                raise AgentError("rollback_unverified", "no accountable certificate is served after the rollback", details=details) from exc
            details["rollback_verified"] = True
            details["served_certificate"] = "previous" if self.served_fingerprint(host) == served_before else "current_on_disk"
        else:
            details["rollback_verified"] = None  # the previous config was not HTTPS: nothing certificate-related to verify
        return details

    def _served_in(self, host: str, accept: set) -> None:
        if self.served_fingerprint(host) not in accept:
            raise AgentError("served_certificate_mismatch", "not yet serving an accountable certificate")

    def renew(self, host: str) -> dict:
        self._guard("start")
        path = self.cfg.conf_path(host)
        if not os.path.exists(path):
            raise AgentError("not_managed", "no managed config for this host; provision it first")
        snapshot = Path(path).read_bytes()
        served_before = self.served_fingerprint(host)
        before = self.certificate_info(host)
        steps = []
        try:
            self._issuance_budget()
            self._guard("certificate renewal")
            self.run_certbot(host)
            info = self.certificate_info(host)
            if info is None:
                raise AgentError("certbot_failed", "certificate files missing after renewal")
            changed = before is None or before["fingerprint_sha256"] != info["fingerprint_sha256"]
            steps.append("certificate_renewed" if changed else "certificate_unchanged")
            if changed:
                self._guard("reload")
                self.nginx_reload()
                steps.append("nginx_reloaded")
            self.verify_served(host, info["fingerprint_sha256"])
            steps.append("served_certificate_verified")
        except AgentError as exc:
            now_info = self.certificate_info(host)
            served_now = self.served_fingerprint(host)
            exc.details.update({
                "on_disk_fingerprint_sha256": now_info["fingerprint_sha256"] if now_info else "",
                "served_fingerprint_sha256": served_now or "",
                "served_unchanged": bool(served_before and served_now == served_before),
            })
            if (Path(path).read_bytes() if os.path.exists(path) else None) != snapshot:
                exc.details.update(self._restore_exact(host, snapshot, served_before))
            raise
        config_sha = self._current_config_sha(host)
        return self._cert_result(info, config_sha, steps, served=True)

    def remove(self, host: str) -> dict:
        self._guard("start")
        path = self.cfg.conf_path(host)
        if not os.path.exists(path):
            return {"steps": ["already_absent"], "served_certificate_verified": False}
        with open(path, "rb") as handle:
            previous = handle.read()
        self._guard("removal")
        os.unlink(path)
        try:
            ok, out = self.nginx_test()
            if not ok:
                raise AgentError("nginx_invalid", out.strip()[-200:])
            self.nginx_reload()
        except AgentError:
            atomic_write(path, previous)
            self._restore(path, previous)
            raise
        try:
            os.unlink(os.path.join(self.cfg.state_dir, "last-good", f"{host}.conf"))
        except OSError:
            pass
        return {"steps": ["config_removed", "nginx_reloaded"], "served_certificate_verified": False}

    def restore(self, host: str) -> dict:
        """Operator-requested return to the LAST KNOWN-GOOD configuration of ``host``: the copy this agent kept after its last verified apply.

        It never invents a configuration (no template is rendered) and never touches a host the agent does not manage. The restored file is
        validated and loaded like any other change; if that fails, the exact current file comes back and Nginx is proven to answer again."""
        self._guard("start")
        path = self.cfg.conf_path(host)
        good_path = os.path.join(self.cfg.state_dir, "last-good", f"{host}.conf")
        if not os.path.exists(good_path):
            raise AgentError("no_last_good", "there is no earlier verified configuration for this host")
        good = Path(good_path).read_bytes()
        current = Path(path).read_bytes() if os.path.exists(path) else None
        if current == good:
            return {"steps": ["already_last_good"], "restored": False, "config_sha256": sha256_hex(good), "served_certificate_verified": False}
        if current is None and self.foreign_server_name_conflict(host):
            raise AgentError("manual_config_conflict", "host already served by configuration this agent does not manage")
        served_before = self.served_fingerprint(host) if current is not None and STAGE_HTTPS_MARKER.encode() in current else None
        self._guard("restore")
        atomic_write(path, good)
        steps = ["last_good_written"]
        try:
            ok, out = self.nginx_test()
            if not ok:
                raise AgentError("nginx_invalid", out.strip()[-200:])
            self.nginx_reload()
            steps.append("nginx_reloaded")
            info = self.certificate_info(host) if STAGE_HTTPS_MARKER.encode() in good else None
            if info:
                self.verify_served(host, info["fingerprint_sha256"])
                steps.append("served_certificate_verified")
        except AgentError as exc:
            if current is not None:
                exc.details.update(self._restore_exact(host, current, served_before))
            else:
                self._restore(path, None)
            raise
        result = {"steps": steps, "restored": True, "config_sha256": sha256_hex(good), "served_certificate_verified": False}
        if info:
            result = {**self._cert_result(info, sha256_hex(good), steps, served=True), "restored": True}
        return result

    def inspect(self, host: str) -> dict:
        path = self.cfg.conf_path(host)
        managed = os.path.exists(path)
        info = self.certificate_info(host)
        result = {
            "steps": ["inspected"], "managed_config": managed, "manual_config_detected": self.foreign_server_name_conflict(host),
            "config_sha256": sha256_hex(Path(path).read_bytes()) if managed else "",
            "served_certificate_verified": False,
        }
        if info:
            result["certificate"] = {k: (int(v) if k.startswith("not_") else v) for k, v in info.items()}
            served = self.served_fingerprint(host)
            result["served_fingerprint_sha256"] = served or ""
            result["served_certificate_verified"] = bool(served and served == info["fingerprint_sha256"])
        return result

    # --- internals ------------------------------------------------------------------------------------------------------
    def _managed_count(self) -> int:
        try:
            return sum(1 for n in os.listdir(self.cfg.nginx_conf_dir) if n.endswith(".conf"))
        except OSError:
            return 0

    def _conf_is_https(self, host: str) -> bool:
        try:
            return STAGE_HTTPS_MARKER in Path(self.cfg.conf_path(host)).read_text(encoding="utf-8")
        except OSError:
            return False

    def _current_config_sha(self, host: str) -> str:
        try:
            return sha256_hex(Path(self.cfg.conf_path(host)).read_bytes())
        except OSError:
            return ""

    def _apply_https_with_rollback(self, host: str) -> str:
        # apply_config restores the previous file (HTTP-only config) and re-validates when validation or reload fails
        return self.apply_config(host, render_https(host, self.cfg))

    def _rollback_to_http(self, host: str) -> None:
        try:
            self.apply_config(host, render_http_only(host, self.cfg))
        except AgentError:
            pass

    def _cert_result(self, info: dict, config_sha: str, steps: list, *, served: bool) -> dict:
        return {
            "steps": steps, "config_sha256": config_sha, "served_certificate_verified": served,
            "certificate": {"fingerprint_sha256": info["fingerprint_sha256"], "not_before": int(info["not_before"]),
                            "not_after": int(info["not_after"]), "issuer": info.get("issuer", "")},
        }

    # --- job loop -------------------------------------------------------------------------------------------------------
    def process_job(self, path: str) -> dict:
        now = self.clock()
        base = {"v": 1, "finished_at": int(now), "agent_version": VERSION}
        op_id = os.path.basename(path)[: -len(".json")]
        try:
            job = read_job(path, self.cfg, now)
            self.current = job
            self._guard("claim")
            self.current = None
        except AgentError as exc:
            self.current = None
            return {**base, "op_id": op_id, "kind": "unknown", "hostname": "", "status": "failed", "category": exc.category, "message": exc.message}
        self.current = job
        base["generation"] = job["generation"]
        try:
            handler = getattr(self, job["kind"])
            outcome = handler(job["hostname"])
            return {**base, "op_id": job["op_id"], "kind": job["kind"], "hostname": job["hostname"], "status": "succeeded", **outcome}
        except AgentError as exc:
            result = {**base, "op_id": job["op_id"], "kind": job["kind"], "hostname": job["hostname"], "status": "failed",
                      "category": exc.category, "message": exc.message, "retryable": exc.category in RETRYABLE, **exc.details}
            if exc.retry_after:
                result["retry_after"] = int(exc.retry_after)
            return result
        finally:
            self.current = None

    def write_result(self, op_id: str, result: dict) -> None:
        path = os.path.join(self.cfg.results, f"{op_id}.json")
        atomic_write(path, json.dumps(result, sort_keys=True).encode(), 0o640)
        self._chown_group(path)

    def _chown_group(self, path: str) -> None:
        if not self.cfg.results_group:
            return
        try:
            import grp

            os.chown(path, -1, grp.getgrnam(self.cfg.results_group).gr_gid)
        except (KeyError, OSError):
            pass  # the install check reports a wrong group; never fail a job over it

    def reconcile_environment(self) -> dict:
        """Start-of-run self-healing: drop stale temp files; if Nginx is invalid, restore managed files from last-good."""
        report = {"stale_tmp_removed": 0, "restored": []}
        for name in os.listdir(self.cfg.nginx_conf_dir):
            if ".tmp." in name:
                try:
                    os.unlink(os.path.join(self.cfg.nginx_conf_dir, name))
                    report["stale_tmp_removed"] += 1
                except OSError:
                    pass
        ok, _ = self.nginx_test()
        if not ok:
            last_good = os.path.join(self.cfg.state_dir, "last-good")
            for name in sorted(os.listdir(self.cfg.nginx_conf_dir)):
                if not name.endswith(".conf"):
                    continue
                good = os.path.join(last_good, name)
                if os.path.exists(good) and Path(good).read_bytes() != Path(self.cfg.conf_path(name[:-5])).read_bytes():
                    atomic_write(self.cfg.conf_path(name[:-5]), Path(good).read_bytes())
                    report["restored"].append(name[:-5])
                    if self.nginx_test()[0]:
                        break
            report["nginx_ok_after_reconcile"] = self.nginx_test()[0]
        return report

    def run_once(self) -> dict:
        self.ensure_dirs()
        lock_path = os.path.join(self.cfg.state_dir, "agent.lock")
        lock = open(lock_path, "a+")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            lock.close()
            return {"processed": 0, "busy": True}
        try:
            self.check_spool_security()
            report = {"processed": 0, "busy": False, "reconcile": self.reconcile_environment()}
            # resume jobs a crashed run had already claimed, then take new ones (oldest first); directory descriptors, never path races
            pending_fd, processing_fd = self._open_dir(self.cfg.pending), self._open_dir(self.cfg.processing)
            try:
                queue = [(self.cfg.processing, n) for n in sorted(os.listdir(processing_fd)) if _JOB_NAME.match(n)]
                for name in sorted(n for n in os.listdir(pending_fd) if _JOB_NAME.match(n))[:MAX_JOBS_PER_CYCLE]:  # bounded: a flooded spool cannot starve the cycle
                    try:
                        os.rename(name, name, src_dir_fd=pending_fd, dst_dir_fd=processing_fd)
                    except OSError:
                        continue
                    queue.append((self.cfg.processing, name))
            finally:
                os.close(pending_fd)
                os.close(processing_fd)
            for directory, name in queue:
                path = os.path.join(directory, name)
                op_id = name[: -len(".json")]
                if os.path.exists(os.path.join(self.cfg.results, name)):
                    self._discard_entry(path)  # already finished before a crash: never repeat
                    continue
                result = self.process_job(path)
                self.write_result(op_id, result)
                self._discard_entry(path)
                report["processed"] += 1
            report["results_removed"] = self.gc_results()
            ok, _ = self.nginx_test()
            self.write_heartbeat(ok, report["processed"])
            return report
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
            lock.close()

    def gc_results(self) -> int:
        """Delete result files older than the retention period (the application has no write permission in ``results/``, so
        garbage collection belongs to the agent). Uses real file age; never touches the heartbeat; never follows a link."""
        cutoff = time.time() - self.cfg.result_retention
        removed = 0
        try:
            dfd = self._open_dir(self.cfg.results)
        except OSError:
            return 0
        try:
            for name in os.listdir(dfd):
                if not (_JOB_NAME.match(name) or ".tmp." in name):
                    continue
                try:
                    if os.stat(name, dir_fd=dfd, follow_symlinks=False).st_mtime < cutoff:
                        os.unlink(name, dir_fd=dfd)
                        removed += 1
                except OSError:
                    continue
        finally:
            os.close(dfd)
        return removed

    def _discard_entry(self, path: str) -> None:
        """Remove a claimed job entry whatever the application made it: file, symlink, FIFO or (nested) directory. Never follows links.
        An entry that cannot be removed is quarantined under a name the job scanner ignores, so it can never jam the cycle."""
        try:
            os.unlink(path)
            return
        except FileNotFoundError:
            return
        except OSError:
            pass
        try:
            shutil.rmtree(path)  # symlink-safe (fd based) on Linux
            return
        except OSError:
            pass
        try:
            os.rename(path, os.path.join(self.cfg.processing, f".quarantine-{uuid.uuid4().hex[:12]}"))
        except OSError:
            pass

    def write_heartbeat(self, nginx_ok: bool, processed: int) -> None:
        beat = {"v": 1, "ts": int(self.clock()), "agent_version": VERSION, "nginx_ok": bool(nginx_ok), "processed": processed,
                "managed_domains": self._managed_count()}
        atomic_write(self.cfg.heartbeat, json.dumps(beat).encode(), 0o644)
        self._chown_group(self.cfg.heartbeat)


def _parse_openssl_date(text: str) -> float:
    return float(calendar.timegm(time.strptime(text.strip().replace("  ", " "), "%b %d %H:%M:%S %Y GMT")))


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 3 or argv[0] != "--config" or argv[2] not in ("run-once", "check"):
        print("usage: rastisi_domain_agent.py --config /etc/rastisi-edge/agent.json (run-once|check)", file=sys.stderr)
        return 2
    try:
        cfg = Config.load(argv[1])
        agent = Agent(cfg)
        if argv[2] == "check":
            agent.ensure_dirs()
            report = agent.check_report()
            print(json.dumps(report, sort_keys=True))
            return 0 if report["nginx_valid"] and report["managed_dir_included"] else 2  # the hash warning is reported, never a failure
        report = agent.run_once()
        print(json.dumps(report, sort_keys=True))
        return 0
    except AgentError as exc:
        print(f"fatal: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
