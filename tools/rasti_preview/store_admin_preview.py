"""Hard-isolated Store Admin UI preview server for dual main vs development comparison.

Architecture guarantees (Mission 01 — A01..A07 + F01..F08):
- Runs ANY target checkout (``--code-dir``) — including unmodified ``main`` —
  without copying files into ``main``, without mutating its Git history, and
  without polluting Python imports with the launcher's ``development`` checkout.
- Proves post-setup that ``shop_core``, ``apps``, ``BASE_DIR``, static dirs,
  template dirs, SQLite DB, public/private media, caches, mailbox, logs, and
  runtime metadata all resolve strictly inside their respective isolated roots.
- Process-scoped outbound socket/DNS guard (F03): intercepts Python ``socket``
  ``connect``, ``connect_ex``, ``sendto``, ``sendmsg``, ``create_connection``,
  ``getaddrinfo``, ``gethostbyname``, ``gethostbyname_ex``, and
  ``gethostbyaddr`` to block non-loopback targets inside this Python process
  without touching Windows Firewall. Honest limitation: C extensions or child
  processes bypassing Python's ``socket`` module are not intercepted by this
  in-process guard; defense-in-depth relies on both this guard and Django
  fake/console/disabled-service settings.
- Clean JSON machine-readable contract (F01) and strict separation of
  ``create-session`` / ``meta`` / ``set-owner-password`` from ``migrate`` and
  ``seed`` (F08).
- Supports real owner manual login via ``rastisi.localhost:<port>/login/`` with
  ephemeral password set over stdin (F06 — never logged or written to disk).
"""

from __future__ import annotations

import argparse
from contextlib import redirect_stdout
from datetime import datetime, timezone
import hashlib
import importlib.util
import ipaddress
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import sqlite3
import subprocess
import sys
import time
from socketserver import ThreadingMixIn
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

PREVIEW_MARKER_FILENAME = ".rastisi-store-admin-preview-root"
RUNTIME_MARKER_VALUE = "rastisi-store-admin-preview-v1"
FORBIDDEN_STATE_PREFIXES = ("/srv", "/var/lib", "/etc", "/usr", "/opt", "/root")

_SCRIPT_PATH = Path(__file__).resolve()
_TOOL_DIR = _SCRIPT_PATH.parent
_TOOL_REPO_ROOT = _TOOL_DIR.parents[1]

_ORIGINAL_CONNECT = socket.socket.connect
_ORIGINAL_CONNECT_EX = socket.socket.connect_ex
_ORIGINAL_SENDTO = socket.socket.sendto
_ORIGINAL_SENDMSG = getattr(socket.socket, "sendmsg", None)
_ORIGINAL_CREATE_CONNECTION = socket.create_connection
_ORIGINAL_GETADDRINFO = socket.getaddrinfo
_ORIGINAL_GETHOSTBYNAME = socket.gethostbyname
_ORIGINAL_GETHOSTBYNAME_EX = socket.gethostbyname_ex
_ORIGINAL_GETHOSTBYADDR = socket.gethostbyaddr
_SOCKET_GUARD_INSTALLED = False


def _load_seed_module():
    """Load sibling store_admin_seed.py by explicit file path without polluting sys.path."""
    seed_path = _TOOL_DIR / "store_admin_seed.py"
    spec = importlib.util.spec_from_file_location("_rastisi_store_admin_seed", seed_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load seed module from {seed_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _is_loopback_ip(ip_value) -> bool:
    if isinstance(ip_value, bytes):
        ip_value = ip_value.decode("ascii", errors="ignore")
    text = str(ip_value).strip().split("%", 1)[0]
    try:
        return ipaddress.ip_address(text).is_loopback
    except ValueError:
        return False


def _is_loopback_target(host) -> bool:
    if host is None:
        return True
    if isinstance(host, bytes):
        host = host.decode("ascii", errors="ignore")
    text = str(host).strip().lower().rstrip(".")
    if text in {"", "localhost", "127.0.0.1", "::1"} or text.endswith(".localhost"):
        return True
    return _is_loopback_ip(text)


def install_loopback_socket_guard() -> None:
    """Block non-loopback TCP, UDP, and DNS calls inside this Python process only (F03)."""
    global _SOCKET_GUARD_INSTALLED
    if _SOCKET_GUARD_INSTALLED:
        return

    def _validate_address(sock_family, address):
        if sock_family not in (socket.AF_INET, socket.AF_INET6):
            return
        if not isinstance(address, tuple) or not address:
            raise ConnectionRefusedError("Outbound socket address rejected in local preview.")
        host = address[0]
        if not _is_loopback_target(host):
            raise ConnectionRefusedError(
                f"Outbound network blocked in RastiSi Store Admin local preview: {host!r}"
            )

    def _guarded_connect(self, address):
        _validate_address(self.family, address)
        return _ORIGINAL_CONNECT(self, address)

    def _guarded_connect_ex(self, address):
        _validate_address(self.family, address)
        return _ORIGINAL_CONNECT_EX(self, address)

    def _guarded_sendto(self, data, *args):
        # Signature: sendto(data, address) or sendto(data, flags, address)
        if not args:
            raise ConnectionRefusedError("Outbound UDP sendto without address rejected.")
        address = args[-1]
        _validate_address(self.family, address)
        return _ORIGINAL_SENDTO(self, data, *args)

    def _guarded_sendmsg(self, buffers, ancdata=(), flags=0, address=None):
        if address is not None:
            _validate_address(self.family, address)
        return _ORIGINAL_SENDMSG(self, buffers, ancdata, flags, address)

    def _guarded_create_connection(address, *args, **kwargs):
        if isinstance(address, tuple) and address:
            if not _is_loopback_target(address[0]):
                raise ConnectionRefusedError(
                    f"Outbound network blocked in RastiSi Store Admin local preview: {address[0]!r}"
                )
        return _ORIGINAL_CREATE_CONNECTION(address, *args, **kwargs)

    def _guarded_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
        if not _is_loopback_target(host):
            raise ConnectionRefusedError(
                f"Outbound DNS resolution blocked in RastiSi Store Admin local preview: {host!r}"
            )
        results = _ORIGINAL_GETADDRINFO(host, port, family, type, proto, flags)
        for entry in results:
            af, _socktype, _proto, _canonname, sockaddr = entry
            if af in (socket.AF_INET, socket.AF_INET6) and isinstance(sockaddr, tuple) and sockaddr:
                resolved_ip = sockaddr[0]
                if not _is_loopback_ip(resolved_ip):
                    raise ConnectionRefusedError(
                        f"Non-loopback DNS result rejected for {host!r}: {resolved_ip!r}"
                    )
        return results

    def _guarded_gethostbyname(hostname):
        if not _is_loopback_target(hostname):
            raise ConnectionRefusedError(
                f"Outbound DNS resolution blocked in RastiSi Store Admin local preview: {hostname!r}"
            )
        resolved_ip = _ORIGINAL_GETHOSTBYNAME(hostname)
        if not _is_loopback_ip(resolved_ip):
            raise ConnectionRefusedError(
                f"Non-loopback DNS result rejected for {hostname!r}: {resolved_ip!r}"
            )
        return resolved_ip

    def _guarded_gethostbyname_ex(hostname):
        if not _is_loopback_target(hostname):
            raise ConnectionRefusedError(
                f"Outbound DNS resolution blocked in RastiSi Store Admin local preview: {hostname!r}"
            )
        result = _ORIGINAL_GETHOSTBYNAME_EX(hostname)
        for resolved_ip in result[2]:
            if not _is_loopback_ip(resolved_ip):
                raise ConnectionRefusedError(
                    f"Non-loopback DNS result rejected for {hostname!r}: {resolved_ip!r}"
                )
        return result

    def _guarded_gethostbyaddr(ip_address):
        if not _is_loopback_target(ip_address):
            raise ConnectionRefusedError(
                f"Outbound reverse-DNS blocked in RastiSi Store Admin local preview: {ip_address!r}"
            )
        result = _ORIGINAL_GETHOSTBYADDR(ip_address)
        for resolved_ip in result[2]:
            if not _is_loopback_ip(resolved_ip):
                raise ConnectionRefusedError(
                    f"Non-loopback reverse-DNS result rejected for {ip_address!r}: {resolved_ip!r}"
                )
        return result

    socket.socket.connect = _guarded_connect
    socket.socket.connect_ex = _guarded_connect_ex
    socket.socket.sendto = _guarded_sendto
    if _ORIGINAL_SENDMSG is not None:
        socket.socket.sendmsg = _guarded_sendmsg
    socket.create_connection = _guarded_create_connection
    socket.getaddrinfo = _guarded_getaddrinfo
    socket.gethostbyname = _guarded_gethostbyname
    socket.gethostbyname_ex = _guarded_gethostbyname_ex
    socket.gethostbyaddr = _guarded_gethostbyaddr
    _SOCKET_GUARD_INSTALLED = True


def uninstall_loopback_socket_guard() -> None:
    """Restore original socket functions (used only by unit tests)."""
    global _SOCKET_GUARD_INSTALLED
    if not _SOCKET_GUARD_INSTALLED:
        return
    socket.socket.connect = _ORIGINAL_CONNECT
    socket.socket.connect_ex = _ORIGINAL_CONNECT_EX
    socket.socket.sendto = _ORIGINAL_SENDTO
    if _ORIGINAL_SENDMSG is not None:
        socket.socket.sendmsg = _ORIGINAL_SENDMSG
    socket.create_connection = _ORIGINAL_CREATE_CONNECTION
    socket.getaddrinfo = _ORIGINAL_GETADDRINFO
    socket.gethostbyname = _ORIGINAL_GETHOSTBYNAME
    socket.gethostbyname_ex = _ORIGINAL_GETHOSTBYNAME_EX
    socket.gethostbyaddr = _ORIGINAL_GETHOSTBYADDR
    _SOCKET_GUARD_INSTALLED = False


def _is_link_or_junction(path: Path) -> bool:
    if path.is_symlink():
        return True
    isjunction = getattr(os.path, "isjunction", None)
    if isjunction is not None:
        try:
            if isjunction(str(path)):
                return True
        except OSError:
            pass
    return False


def _assert_no_link_in_ancestors(path: Path, *, stop_at: Path | None = None) -> None:
    cur = Path(os.path.abspath(str(path)))
    stop_resolved = Path(os.path.abspath(str(stop_at))) if stop_at else None
    while True:
        if cur.exists() and _is_link_or_junction(cur):
            raise RuntimeError(f"Symlink/junction path rejected: {cur}")
        if stop_resolved is not None and cur == stop_resolved:
            break
        parent = cur.parent
        if parent == cur:
            break
        cur = parent


def assert_disjoint_directories(dir_a: Path, dir_b: Path, label_a: str, label_b: str) -> None:
    """Reject identical or nested/overlapping directories (F04)."""
    a = Path(dir_a).resolve(strict=False)
    b = Path(dir_b).resolve(strict=False)
    if a == b:
        raise RuntimeError(f"{label_a} and {label_b} must not be the same directory: {a}")
    for first, second, n1, n2 in ((a, b, label_a, label_b), (b, a, label_b, label_a)):
        try:
            first.relative_to(second)
            raise RuntimeError(f"{n1} ({first}) must not overlap inside {n2} ({second}).")
        except ValueError:
            pass


def validate_code_dir(code_dir: Path) -> Path:
    """Verify code_dir is a valid RastiSi Git checkout without hardcoding repo name (F04)."""
    raw = Path(code_dir)
    if _is_link_or_junction(raw):
        raise RuntimeError(f"Symlink/junction code_dir rejected: {raw}")
    if not raw.is_dir():
        raise RuntimeError(f"code_dir does not exist: {raw}")
    resolved = raw.resolve(strict=True)
    for rel in ("manage.py", "shop_core/settings.py", "apps/dashboard/urls.py"):
        candidate = resolved / rel
        if not candidate.is_file():
            raise RuntimeError(f"Not a valid RastiSi checkout ({rel} missing): {resolved}")
    top = subprocess.run(
        ["git", "-C", str(resolved), "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        check=False,
    )
    if top.returncode != 0 or not top.stdout.strip():
        raise RuntimeError(f"code_dir is not a valid Git checkout/worktree: {resolved}")
    git_root = Path(top.stdout.strip()).resolve()
    if git_root != resolved:
        raise RuntimeError(f"code_dir ({resolved}) does not match Git root ({git_root}).")
    return resolved


def validate_state_dir(state_dir: Path, code_dir: Path, *, peer_state_dir: Path | None = None) -> Path:
    """Ensure state_dir is a safe, non-symlink isolated directory with explicit marker hygiene (F04)."""
    raw = Path(state_dir)
    _assert_no_link_in_ancestors(raw)
    candidate = raw.resolve(strict=False)
    posix_candidate = candidate.as_posix()
    for prefix in FORBIDDEN_STATE_PREFIXES:
        if posix_candidate == prefix or posix_candidate.startswith(prefix + "/"):
            raise RuntimeError(f"Unsafe system state_dir rejected: {candidate}")
    assert_disjoint_directories(candidate, code_dir, "state_dir", "code_dir")
    if peer_state_dir is not None:
        assert_disjoint_directories(candidate, peer_state_dir, "state_dir", "peer_state_dir")

    marker = candidate / PREVIEW_MARKER_FILENAME
    if candidate.exists():
        if not candidate.is_dir():
            raise RuntimeError(f"state_dir exists and is not a directory: {candidate}")
        if _is_link_or_junction(marker):
            raise RuntimeError(f"Symlink/junction marker file rejected: {marker}")
        existing_entries = [p.name for p in candidate.iterdir()]
        if marker.is_file():
            if marker.read_text(encoding="ascii", errors="ignore").strip() != RUNTIME_MARKER_VALUE:
                raise RuntimeError(f"Invalid preview marker content in {marker}")
        elif existing_entries:
            # F04: NEVER auto-create marker on a non-empty directory containing unknown data!
            raise RuntimeError(
                f"Refusing to adopt non-empty directory without valid preview marker: {candidate}"
            )
        else:
            marker.write_text(f"{RUNTIME_MARKER_VALUE}\n", encoding="ascii")
    else:
        raw.mkdir(parents=True, exist_ok=True)
        resolved_new = raw.resolve(strict=True)
        posix_new = resolved_new.as_posix()
        for prefix in FORBIDDEN_STATE_PREFIXES:
            if posix_new == prefix or posix_new.startswith(prefix + "/"):
                raise RuntimeError(f"Unsafe system state_dir rejected: {resolved_new}")
        (resolved_new / PREVIEW_MARKER_FILENAME).write_text(f"{RUNTIME_MARKER_VALUE}\n", encoding="ascii")

    return raw.resolve(strict=True)


def ensure_safe_child(state_dir: Path, relative: str, *, is_dir: bool = True) -> Path:
    child = state_dir / relative
    _assert_no_link_in_ancestors(child, stop_at=state_dir)
    if is_dir:
        child.mkdir(parents=True, exist_ok=True)
    else:
        child.parent.mkdir(parents=True, exist_ok=True)
    resolved = child.resolve()
    try:
        resolved.relative_to(state_dir)
    except ValueError as exc:
        raise RuntimeError(f"Child path escapes state_dir: {child} -> {resolved}") from exc
    return resolved


def inspect_git_state(code_dir: Path) -> dict:
    """Read real Git SHA, branch, remote URL, and dirty status from code_dir."""
    def _git(*args: str) -> str:
        proc = subprocess.run(
            ["git", "-C", str(code_dir), *args],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"git {' '.join(args)} failed in {code_dir}: {proc.stderr.strip()}")
        return proc.stdout.strip()

    sha = _git("rev-parse", "HEAD")
    branch = _git("rev-parse", "--abbrev-ref", "HEAD")
    porcelain = _git("status", "--porcelain", "--untracked-files=all")
    origin_proc = subprocess.run(
        ["git", "-C", str(code_dir), "remote", "get-url", "origin"],
        capture_output=True,
        text=True,
        check=False,
    )
    origin_url = origin_proc.stdout.strip() if origin_proc.returncode == 0 else ""
    is_dirty = bool(porcelain)
    dirty_files = [line for line in porcelain.splitlines() if line.strip()]
    fingerprint = compute_worktree_fingerprint(code_dir, head_sha=sha)
    return {
        "sha": sha,
        "sha_short": sha[:12],
        "branch": branch,
        "origin_url": origin_url,
        "is_dirty": is_dirty,
        "commit_verified": not is_dirty,
        "dirty_file_count": len(dirty_files),
        "worktree_fingerprint": fingerprint,
        "version_label": f"{sha[:12]}-dirty" if is_dirty else sha[:12],
    }


def compute_worktree_fingerprint(code_dir: Path, *, head_sha: str) -> str:
    """Hash HEAD SHA plus exact contents of all modified/untracked files so edits inside an already-dirty tree are detected (G03)."""
    hasher = hashlib.sha256()
    hasher.update(head_sha.encode("utf-8"))
    hasher.update(b"\0")
    proc = subprocess.run(
        ["git", "-C", str(code_dir), "status", "--porcelain=v1", "-z", "--untracked-files=all"],
        capture_output=True,
        check=True,
    )
    raw = proc.stdout
    hasher.update(raw)
    hasher.update(b"\0")
    entries = raw.split(b"\0")
    idx = 0
    paths_to_hash: list[str] = []
    while idx < len(entries):
        entry = entries[idx]
        idx += 1
        if len(entry) < 4:
            continue
        status_code = entry[:2]
        rel_path = entry[3:].decode("utf-8", errors="surrogateescape")
        paths_to_hash.append(rel_path)
        if status_code[:1] in (b"R", b"C") or status_code[1:2] in (b"R", b"C"):
            idx += 1
    for rel_path in sorted(set(paths_to_hash)):
        full = code_dir / rel_path
        hasher.update(rel_path.encode("utf-8", errors="surrogateescape"))
        hasher.update(b"=")
        if full.is_file() and not full.is_symlink():
            try:
                hasher.update(hashlib.sha256(full.read_bytes()).hexdigest().encode("ascii"))
            except OSError:
                hasher.update(b"UNREADABLE")
        elif full.is_symlink():
            try:
                hasher.update(f"SYMLINK:{os.readlink(full)}".encode("utf-8", errors="surrogateescape"))
            except OSError:
                hasher.update(b"SYMLINK_ERR")
        else:
            hasher.update(b"MISSING")
        hasher.update(b"\0")
    return hasher.hexdigest()


def _scrub_and_configure_env(
    *,
    role: str,
    state_dir: Path,
    db_path: Path,
    media_dir: Path,
    private_media_dir: Path,
    static_dir: Path,
    mailbox_dir: Path,
    admin_host: str,
    public_host: str,
    secret_key: str,
) -> None:
    prefixes = (
        "DJANGO_",
        "RASTISI_",
        "ZIBAL_",
        "SMSRASTI_",
        "AWS_",
        "PG",
        "POSTGRES_",
        "KAVENEGAR_",
        "MELIPAYAMAK_",
    )
    exact_forbidden = {
        "DATABASE_URL",
        "REDIS_URL",
        "PAYMENT_CREDENTIAL_KEY",
    }
    for key in list(os.environ):
        if key.startswith(prefixes) or key in exact_forbidden:
            os.environ.pop(key, None)

    os.environ.update(
        DJANGO_SETTINGS_MODULE="shop_core.settings",
        DJANGO_DEBUG="True",
        DJANGO_SECRET_KEY=secret_key,
        DJANGO_ALLOWED_HOSTS=f"{admin_host},{public_host},rastisi.localhost,127.0.0.1,localhost",
        DJANGO_MEDIA_ROOT=str(media_dir),
        DJANGO_PRIVATE_MEDIA_ROOT=str(private_media_dir),
        DJANGO_STATIC_ROOT=str(static_dir),
        RASTISI_PLATFORM_PRIMARY_HOST="rastisi.localhost",
        RASTISI_PLATFORM_HOSTS="rastisi.localhost,www.rastisi.localhost",
        RASTISI_PLATFORM_ADMIN_HOSTS="platformadmins.rastisi.localhost",
        RASTISI_QA_MODE="1",
        RASTISI_OPS_MODE="local_preview",
        RASTISI_EMAIL_PROVIDER="fake",
        RASTISI_FAKE_EMAIL_STATE_FILE=str(state_dir / "data" / "fake-email-state.json"),
        RASTISI_FAKE_EMAIL_MAILBOX_DIR=str(mailbox_dir),
        RASTISI_EMAIL_DNS_ADVISORY_LOOKUP="False",
        RASTISI_NOTIF_EMAIL_ENABLED="False",
        RASTISI_NOTIF_WEBPUSH_ENABLED="False",
        RASTISI_NOTIF_MOBILE_ENABLED="False",
        RASTISI_OWNER_SMS_BACKEND="console",
        RASTISI_OWNER_SMS_ALLOW_CONSOLE_OTP="1",
        RASTISI_SMS_REFUND_ENABLED="False",
        PAYMENTS_SIMULATION_ENABLED="True",
        RASTISI_QA_PAYMENT_SIMULATOR="True",
        RASTISI_QA_SIMULATOR_DB_CONFIRM=str(db_path),
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONUTF8="1",
    )


def _isolate_sys_path(code_dir: Path) -> None:
    """Guarantee Python imports come strictly from code_dir, never the launcher repo."""
    cleaned: list[str] = []
    tool_dir_str = str(_TOOL_DIR)
    tool_repo_str = str(_TOOL_REPO_ROOT)
    code_dir_str = str(code_dir)
    for entry in sys.path:
        try:
            resolved = str(Path(entry).resolve()) if entry else ""
        except OSError:
            resolved = entry
        if resolved in {tool_dir_str, tool_repo_str} and resolved != code_dir_str:
            continue
        if resolved == code_dir_str:
            continue
        cleaned.append(entry)
    sys.path[:] = [code_dir_str, *cleaned]
    os.chdir(code_dir)


def _load_or_create_secret_key(state_dir: Path) -> str:
    secret_file = ensure_safe_child(state_dir, "data/preview.secret", is_dir=False)
    if secret_file.is_file():
        existing = secret_file.read_text(encoding="ascii").strip()
        if len(existing) >= 32:
            return existing
    value = secrets.token_urlsafe(48)
    secret_file.write_text(value, encoding="ascii")
    return value


def bootstrap_django_isolated(
    *,
    role: str,
    code_dir: Path,
    state_dir: Path,
    admin_host: str,
    public_host: str,
) -> dict:
    """Configure, setup, and prove complete isolation of Django for code_dir + state_dir."""
    install_loopback_socket_guard()

    data_dir = ensure_safe_child(state_dir, "data", is_dir=True)
    db_path = ensure_safe_child(state_dir, "data/preview.sqlite3", is_dir=False)
    media_dir = ensure_safe_child(state_dir, "data/media", is_dir=True)
    private_media_dir = ensure_safe_child(state_dir, "data/private-media", is_dir=True)
    static_dir = ensure_safe_child(state_dir, "data/staticfiles", is_dir=True)
    mailbox_dir = ensure_safe_child(state_dir, "mailbox", is_dir=True)
    logs_dir = ensure_safe_child(state_dir, "logs", is_dir=True)
    backups_dir = ensure_safe_child(state_dir, "backups", is_dir=True)

    secret_key = _load_or_create_secret_key(state_dir)
    _scrub_and_configure_env(
        role=role,
        state_dir=state_dir,
        db_path=db_path,
        media_dir=media_dir,
        private_media_dir=private_media_dir,
        static_dir=static_dir,
        mailbox_dir=mailbox_dir,
        admin_host=admin_host,
        public_host=public_host,
        secret_key=secret_key,
    )
    _isolate_sys_path(code_dir)

    import django
    from django.conf import settings

    settings.DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": str(db_path),
        }
    }
    settings.ALLOWED_HOSTS = [admin_host, public_host, "rastisi.localhost", "127.0.0.1", "localhost"]
    settings.RASTISI_PLATFORM_PRIMARY_HOST = "rastisi.localhost"
    settings.MEDIA_ROOT = media_dir
    settings.PRIVATE_MEDIA_ROOT = private_media_dir
    settings.STATIC_ROOT = static_dir
    settings.SESSION_COOKIE_NAME = f"rastisi_{role}_sessionid"
    settings.CSRF_COOKIE_NAME = f"rastisi_{role}_csrftoken"
    settings.CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": f"rastisi-store-admin-preview-{role}-default",
        },
        "ratelimit": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": f"rastisi-store-admin-preview-{role}-ratelimit",
        },
    }
    settings.RASTISI_RATE_LIMIT_CACHE_ALIAS = "ratelimit"
    settings.EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
    settings.EMAIL_HOST = ""
    settings.EMAIL_HOST_USER = ""
    settings.EMAIL_HOST_PASSWORD = ""
    settings.RASTISI_EMAIL_PROVIDER = "fake"
    settings.RASTISI_EMAIL_DNS_ADVISORY_LOOKUP = False
    settings.RASTISI_NOTIF_EMAIL_ENABLED = False
    settings.RASTISI_NOTIF_WEBPUSH_ENABLED = False
    settings.RASTISI_NOTIF_MOBILE_ENABLED = False
    settings.RASTISI_OWNER_SMS_BACKEND = "console"
    settings.RASTISI_OWNER_SMS_API_KEY = ""
    settings.RASTISI_OWNER_SMS_PASSWORD = ""
    settings.RASTISI_OWNER_SMS_USERNAME = ""
    settings.PAYMENTS_SIMULATION_ENABLED = True
    settings.RASTISI_QA_SIMULATOR_DB_CONFIRM = str(db_path)
    settings.RASTISI_OPS_MODE = "local_preview"

    django.setup()

    # Post-setup fail-closed proof of code & storage isolation (A02 + A03)
    import apps
    import shop_core

    for label, mod_file in (("shop_core", shop_core.__file__), ("apps", apps.__file__)):
        resolved_mod = Path(mod_file).resolve()
        try:
            resolved_mod.relative_to(code_dir)
        except ValueError as exc:
            raise RuntimeError(
                f"Import isolation failed: {label} loaded from {resolved_mod} instead of {code_dir}"
            ) from exc

    if Path(settings.BASE_DIR).resolve() != code_dir:
        raise RuntimeError(f"BASE_DIR mismatch: {settings.BASE_DIR} != {code_dir}")

    for sdir in getattr(settings, "STATICFILES_DIRS", ()):
        p = Path(sdir[1] if isinstance(sdir, tuple) else sdir).resolve()
        if p.exists():
            try:
                p.relative_to(code_dir)
            except ValueError as exc:
                raise RuntimeError(f"STATICFILES_DIRS entry escapes code_dir: {p}") from exc

    for tpl in getattr(settings, "TEMPLATES", ()):
        for tdir in tpl.get("DIRS", ()):
            p = Path(tdir).resolve()
            if p.exists():
                try:
                    p.relative_to(code_dir)
                except ValueError as exc:
                    raise RuntimeError(f"TEMPLATE DIRS entry escapes code_dir: {p}") from exc

    if Path(settings.DATABASES["default"]["NAME"]).resolve() != db_path:
        raise RuntimeError("Active DATABASES['default']['NAME'] does not match isolated db_path.")
    if Path(settings.MEDIA_ROOT).resolve() != media_dir:
        raise RuntimeError("Active MEDIA_ROOT does not match isolated media_dir.")
    if Path(settings.PRIVATE_MEDIA_ROOT).resolve() != private_media_dir:
        raise RuntimeError("Active PRIVATE_MEDIA_ROOT does not match isolated private_media_dir.")

    return {
        "data_dir": data_dir,
        "db_path": db_path,
        "media_dir": media_dir,
        "private_media_dir": private_media_dir,
        "static_dir": static_dir,
        "mailbox_dir": mailbox_dir,
        "logs_dir": logs_dir,
        "backups_dir": backups_dir,
        "session_cookie_name": settings.SESSION_COOKIE_NAME,
        "csrf_cookie_name": settings.CSRF_COOKIE_NAME,
        "shop_core_file": str(Path(shop_core.__file__).resolve()),
        "apps_file": str(Path(apps.__file__).resolve()),
    }


def migrate_with_backup(db_path: Path, backups_dir: Path) -> int:
    from django.core.management import call_command
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor

    existing = db_path.is_file() and db_path.stat().st_size > 0
    executor = MigrationExecutor(connection)
    executor.loader.check_consistent_history(connection)
    known = executor.loader.disk_migrations.keys()
    if executor.loader.applied_migrations.keys() - known:
        raise RuntimeError(
            "Preview SQLite DB has migrations newer than this checkout. "
            "Stop and run explicit -Action Reset -ConfirmReset if you want a fresh DB."
        )
    steps = executor.migration_plan(executor.loader.graph.leaf_nodes())
    if not steps:
        return 0
    if existing:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
        backup_target = backups_dir / f"before-migrate-{stamp}.sqlite3"
        with sqlite3.connect(db_path) as src, sqlite3.connect(backup_target) as dst:
            src.backup(dst)
    call_command("migrate", interactive=False, verbosity=0)
    return len(steps)


def create_owner_session(admin_host: str, session_cookie_name: str, owner_username: str) -> str:
    from django.contrib.auth import get_user_model
    from django.test import Client

    user = get_user_model().objects.get(username=owner_username)
    client = Client(HTTP_HOST=admin_host)
    client.force_login(user)
    return client.cookies[session_cookie_name].value


def set_owner_password_from_stdin(owner_username: str, owner_email: str) -> None:
    """Update the local preview owner password from stdin without logging or echoing it (F06)."""
    from django.contrib.auth import get_user_model
    from django.contrib.auth.password_validation import validate_password

    raw = sys.stdin.read().strip()
    if len(raw) < 12:
        raise RuntimeError("Owner password read from stdin must be at least 12 characters.")
    user_model = get_user_model()
    user = user_model.objects.get(username=owner_username)
    validate_password(raw, user)
    user.set_password(raw)
    if user.email != owner_email:
        user.email = owner_email
        user.save(update_fields=["password", "email"])
    else:
        user.save(update_fields=["password"])


class PreviewServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True
    allow_reuse_address = True


class PreviewRequestHandler(WSGIRequestHandler):
    def log_request(self, code="-", size="-"):
        if isinstance(code, int) and code >= 400:
            super().log_request(code, size)


def _is_static_asset_path(path_info: str) -> bool:
    return (
        path_info.startswith("/static/")
        or path_info.startswith("/media/")
        or path_info == "/favicon.ico"
    )


def evaluate_runtime_freshness(startup_git: dict, live_git: dict) -> tuple[str, bool, str]:
    """Compare immutable startup git/fingerprint against live worktree (G03)."""
    if live_git["sha"] != startup_git["sha"]:
        return (
            "STALE",
            True,
            f"HEAD changed from {startup_git['sha_short']} to {live_git['sha_short']} (RESTART_REQUIRED)",
        )
    if live_git.get("worktree_fingerprint") != startup_git.get("worktree_fingerprint"):
        return (
            "STALE",
            True,
            "Worktree file contents changed after server startup (RESTART_REQUIRED)",
        )
    return ("FRESH", False, "")


def build_wsgi_app(
    base_app,
    *,
    role: str,
    code_dir: Path,
    startup_git: dict,
    runtime_snapshot_fn,
    refresh_interval_sec: float = 2.0,
):
    """Wrap Django WSGI app with immutable startup SHA, STALE/RESTART_REQUIRED detection, and zero git calls on static assets (G03)."""
    cache = {
        "live_git": startup_git,
        "checked_at": time.monotonic(),
    }

    def _get_live_git(*, force: bool = False) -> dict:
        now = time.monotonic()
        if force or (now - cache["checked_at"]) >= refresh_interval_sec:
            cache["live_git"] = inspect_git_state(code_dir)
            cache["checked_at"] = now
        return cache["live_git"]

    def _app(environ, start_response):
        path_info = environ.get("PATH_INFO", "")
        if path_info == "/__preview_meta__/":
            live_git = _get_live_git(force=True)
        elif _is_static_asset_path(path_info):
            live_git = cache["live_git"]
        else:
            live_git = _get_live_git(force=False)

        runtime_status, restart_required, drift_reason = evaluate_runtime_freshness(startup_git, live_git)
        extra_headers = [
            ("X-RastiSi-Preview-Role", role),
            ("X-RastiSi-Preview-SHA", startup_git["sha"]),
            ("X-RastiSi-Preview-Live-HEAD", live_git["sha"]),
            ("X-RastiSi-Preview-Dirty", "1" if startup_git["is_dirty"] else "0"),
            ("X-RastiSi-Preview-Commit-Verified", "1" if (startup_git["commit_verified"] and not restart_required) else "0"),
            ("X-RastiSi-Preview-Runtime-Status", runtime_status),
            ("X-RastiSi-Preview-Restart-Required", "1" if restart_required else "0"),
        ]
        if path_info == "/__preview_meta__/":
            payload = json.dumps(
                runtime_snapshot_fn(live_git, runtime_status, restart_required, drift_reason),
                ensure_ascii=False,
                indent=2,
            ).encode("utf-8")
            headers = [
                ("Content-Type", "application/json; charset=utf-8"),
                ("Content-Length", str(len(payload))),
                ("Cache-Control", "no-store"),
                *extra_headers,
            ]
            start_response("200 OK", headers)
            return [payload]

        def _wrapped_start_response(status, response_headers, exc_info=None):
            merged = list(response_headers) + extra_headers
            return start_response(status, merged, exc_info)

        return base_app(environ, _wrapped_start_response)

    return _app


def write_runtime_json(state_dir: Path, payload: dict) -> Path:
    runtime_path = ensure_safe_child(state_dir, "runtime.json", is_dir=False)
    tmp_path = ensure_safe_child(state_dir, "runtime.json.tmp", is_dir=False)
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_path.replace(runtime_path)
    return runtime_path


def _emit_json(payload: dict) -> None:
    """Emit pure single-line ASCII-safe JSON on stdout, safe under Windows CP1256/legacy locales (F01 + H01)."""
    line = json.dumps(payload, ensure_ascii=True, separators=(",", ":")) + "\n"
    buf = getattr(sys.stdout, "buffer", None)
    if buf is not None:
        buf.write(line.encode("ascii"))
        buf.flush()
    else:
        sys.stdout.write(line)
        sys.stdout.flush()


def main() -> int:
    parser = argparse.ArgumentParser(description="RastiSi Store Admin isolated preview runner")
    parser.add_argument("--role", choices=("main", "development"), required=True)
    parser.add_argument("--code-dir", type=Path, required=True)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--peer-state-dir", type=Path, default=None)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--admin-host", type=str, default="")
    parser.add_argument("--public-host", type=str, default="")
    parser.add_argument(
        "--mode",
        choices=("serve", "seed", "meta", "create-session", "set-owner-password"),
        default="serve",
    )
    args = parser.parse_args()

    role = args.role
    admin_host = args.admin_host or ("main-admin.rastisi.localhost" if role == "main" else "dev-admin.rastisi.localhost")
    public_host = args.public_host or ("main-shop.localhost" if role == "main" else "dev-shop.localhost")
    admin_subdomain = admin_host.split(".", 1)[0]

    seed_mod = _load_seed_module()
    code_dir = validate_code_dir(args.code_dir)
    state_dir = validate_state_dir(args.state_dir, code_dir, peer_state_dir=args.peer_state_dir)
    git_info = inspect_git_state(code_dir)

    paths = bootstrap_django_isolated(
        role=role,
        code_dir=code_dir,
        state_dir=state_dir,
        admin_host=admin_host,
        public_host=public_host,
    )

    # F08: Strictly separate read/session/password modes from migrate+seed!
    migrations_applied = 0
    if args.mode in ("serve", "seed"):
        with redirect_stdout(sys.stderr):
            migrations_applied = migrate_with_backup(paths["db_path"], paths["backups_dir"])
            seed_result = seed_mod.seed_store_admin_preview(
                code_dir=code_dir,
                state_dir=state_dir,
                admin_subdomain=admin_subdomain,
                public_host=public_host,
            )
    else:
        if not paths["db_path"].is_file() or paths["db_path"].stat().st_size == 0:
            raise RuntimeError(
                f"Mode {args.mode!r} requires an already seeded preview database at {paths['db_path']}."
            )
        seed_result = None

    def _build_snapshot(
        live_git: dict,
        runtime_status: str = "FRESH",
        restart_required: bool = False,
        code_drift_reason: str = "",
        *,
        running: bool = True,
    ) -> dict:
        from apps.stores.models import Store

        store = Store.objects.get(slug=seed_mod.PREVIEW_STORE_SLUG)
        return {
            "marker": RUNTIME_MARKER_VALUE,
            "role": role,
            "running": running,
            "pid": os.getpid(),
            "python_executable": sys.executable,
            "script_path": str(_SCRIPT_PATH),
            "code_dir": str(code_dir),
            "state_dir": str(state_dir),
            "db_path": str(paths["db_path"]),
            "media_dir": str(paths["media_dir"]),
            "private_media_dir": str(paths["private_media_dir"]),
            "mailbox_dir": str(paths["mailbox_dir"]),
            "logs_dir": str(paths["logs_dir"]),
            "shop_core_file": paths["shop_core_file"],
            "apps_file": paths["apps_file"],
            "session_cookie_name": paths["session_cookie_name"],
            "csrf_cookie_name": paths["csrf_cookie_name"],
            "port": args.port,
            "admin_host": admin_host,
            "public_host": public_host,
            "central_login_url": f"http://rastisi.localhost:{args.port}/login/",
            "admin_url": f"http://{admin_host}:{args.port}/admin-portal/",
            "meta_url": f"http://127.0.0.1:{args.port}/__preview_meta__/",
            "owner_username": seed_mod.PREVIEW_OWNER_USERNAME,
            "owner_email": seed_mod.PREVIEW_OWNER_EMAIL,
            "outbound_socket_guard_active": _SOCKET_GUARD_INSTALLED,
            "outbound_guard_scope": "python-process-socket-tcp-udp-dns",
            "migrations_applied": migrations_applied,
            "git": git_info,
            "live_git": live_git,
            "runtime_status": runtime_status,
            "restart_required": restart_required,
            "code_drift_reason": code_drift_reason,
            "manifest": seed_mod.build_seed_manifest(store),
            "routes": seed_mod.resolve_representative_routes(store),
            "started_at_utc": datetime.now(timezone.utc).isoformat(),
        }

    if args.mode == "seed":
        _emit_json({"role": role, "git": git_info, "seed": seed_result})
        return 0

    if args.mode == "meta":
        _emit_json(_build_snapshot(git_info, running=False))
        return 0

    if args.mode == "create-session":
        cookie_val = create_owner_session(
            admin_host,
            paths["session_cookie_name"],
            seed_mod.PREVIEW_OWNER_USERNAME,
        )
        _emit_json(
            {
                "role": role,
                "admin_host": admin_host,
                "cookie_name": paths["session_cookie_name"],
                "cookie_value": cookie_val,
            }
        )
        return 0

    if args.mode == "set-owner-password":
        set_owner_password_from_stdin(seed_mod.PREVIEW_OWNER_USERNAME, seed_mod.PREVIEW_OWNER_EMAIL)
        _emit_json(
            {
                "role": role,
                "owner_username": seed_mod.PREVIEW_OWNER_USERNAME,
                "owner_email": seed_mod.PREVIEW_OWNER_EMAIL,
                "password_updated": True,
            }
        )
        return 0

    from django.contrib.staticfiles.handlers import StaticFilesHandler
    from django.core.wsgi import get_wsgi_application

    wsgi_app = build_wsgi_app(
        StaticFilesHandler(get_wsgi_application()),
        role=role,
        code_dir=code_dir,
        startup_git=git_info,
        runtime_snapshot_fn=lambda live_git, rstatus, rreq, dreason: _build_snapshot(
            live_git, rstatus, rreq, dreason, running=True
        ),
    )

    server = make_server(
        "127.0.0.1",
        args.port,
        wsgi_app,
        server_class=PreviewServer,
        handler_class=PreviewRequestHandler,
    )
    snapshot = _build_snapshot(git_info, running=True)
    write_runtime_json(state_dir, snapshot)

    def _handle_stop(signum, frame):
        raise KeyboardInterrupt()

    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)

    print(
        f"[{role.upper()}] Ready on http://{admin_host}:{args.port}/admin-portal/ "
        f"| SHA={git_info['version_label']} | branch={git_info['branch']} "
        f"| DB={paths['db_path']}",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        stopped = {**snapshot, "running": False, "stopped_at_utc": datetime.now(timezone.utc).isoformat()}
        write_runtime_json(state_dir, stopped)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
