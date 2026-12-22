#!/usr/bin/env python3
"""Release smoke plugin: verify RastiSi Universal Design Studio V4 runtime asset & route (strictly read-only, unauthenticated GET only).

Checks performed:
  1. Active release alignment: when EXPECT_RELEASE is set, RELEASE_DIR and release.json MUST exist
     and match EXPECT_RELEASE (never silently skipped).
  2. Version-adaptive detection: when RELEASE_DIR contains apps/storefront_builder/v4_workspace.py,
     the V4 Studio runtime template (docs/ui/RastiSi-Universal-Design-Studio-Final-V4.html) is
     REQUIRED and must pass structural content sanity. Legacy releases without V4 Studio skip
     cleanly so rollbacks verify.
  3. Dedicated store admin host validation & read-only unauthenticated HTTP check against
     /admin-portal/storefront-builder/r4/v4/ using SMOKE_STUDIO_HOST (never the public SMOKE_HOST):
       - Missing, malformed, placeholder, or public-host SMOKE_STUDIO_HOST fails closed.
       - 404, 5xx, or unreachable is always a FAILURE.
       - Redirect (301/302/303/307/308) to an authorized login/auth URL on the platform public
         host or studio host proves URL resolution and auth-gating ONLY
         (explicitly sets studio_authenticated_verified=False).
       - Unauthenticated HTTP 200 on the admin-portal route is a FAILURE (auth gate broken, and
         public HTML 200 is never accepted as proof of authenticated Studio rendering).

Prints one JSON line; exits 0 only when all applicable checks pass.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BASE = os.environ.get("BASE_URL", "").rstrip("/")
PUBLIC_HOST = os.environ.get("SMOKE_HOST", "").strip()
STUDIO_HOST = os.environ.get("SMOKE_STUDIO_HOST", "").strip()
RELEASE_DIR = os.environ.get("RELEASE_DIR", "")
EXPECT_RELEASE = os.environ.get("EXPECT_RELEASE", "")
STUDIO_PATH = os.environ.get("SMOKE_STUDIO_PATH", "/admin-portal/storefront-builder/r4/v4/")

V4_WORKSPACE_REL = Path("apps/storefront_builder/v4_workspace.py")
V4_HTML_REL = Path("docs/ui/RastiSi-Universal-Design-Studio-Final-V4.html")
STUDIO_HOST_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_EXACT_CENTRAL_LOGIN_PATHS = frozenset({"/login", "/login/"})
_EXACT_ADMIN_LOGIN_PATHS = frozenset({"/admin-portal/login", "/admin-portal/login/"})
_LOCAL_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _is_ip_literal(value: str) -> bool:
    candidate = value.strip("[]")
    try:
        ipaddress.ip_address(candidate)
        return True
    except ValueError:
        return False


def _is_local_test_domain(host: str) -> bool:
    h = (host or "").strip().lower()
    return h == "localhost" or h.endswith(".localhost") or h.endswith(".test")


def _validate_studio_host(studio_host: str, public_host: str) -> str | None:
    raw = str(studio_host or "").strip()
    if not raw:
        return "SMOKE_STUDIO_HOST (studio_smoke_host in /etc/rastisi/deploy.conf) is required for V4 Studio verification"
    lowered = raw.lower()
    if (
        "change_me" in lowered
        or "://" in raw
        or "/" in raw
        or ":" in raw
        or "@" in raw
        or ".." in raw
        or any(ch.isspace() for ch in raw)
    ):
        return f"invalid SMOKE_STUDIO_HOST {raw!r}: must be a bare store admin hostname"
    if _is_ip_literal(lowered) or lowered == "localhost":
        return f"invalid SMOKE_STUDIO_HOST {raw!r}: IP literals and localhost are not valid store admin hostnames"
    if len(lowered) > 253 or not STUDIO_HOST_RE.fullmatch(lowered):
        return f"invalid SMOKE_STUDIO_HOST {raw!r}: must be a valid DNS hostname"
    pub = str(public_host or "").strip().lower()
    if pub:
        if lowered == pub:
            return f"invalid SMOKE_STUDIO_HOST {raw!r}: must be a store admin subdomain, not the public platform SMOKE_HOST ({pub!r})"
        base_domain = pub[4:] if pub.startswith("www.") else pub
        if "." in base_domain:
            suffix = "." + base_domain
            if not lowered.endswith(suffix):
                return f"invalid SMOKE_STUDIO_HOST {raw!r}: must be a single-label store admin subdomain under {base_domain!r}"
            label = lowered[: -len(suffix)]
            if not label or "." in label:
                return f"invalid SMOKE_STUDIO_HOST {raw!r}: must have a single store admin label under {base_domain!r}"
    return None


def _is_valid_auth_redirect(location: str, *, studio_host: str, public_host: str, base_url: str = "") -> bool:
    if not isinstance(location, str) or not location:
        return False
    if any(ord(ch) <= 32 or ord(ch) == 127 for ch in location) or "\\" in location:
        return False
    if location.startswith("//"):
        return False
    try:
        parsed = urllib.parse.urlsplit(location)
    except ValueError:
        return False
    if parsed.username is not None or parsed.password is not None or "@" in (parsed.netloc or ""):
        return False

    path = parsed.path or ""
    is_central_login = path in _EXACT_CENTRAL_LOGIN_PATHS
    is_admin_login = path in _EXACT_ADMIN_LOGIN_PATHS
    if not (is_central_login or is_admin_login):
        return False

    studio_norm = (studio_host or "").strip().lower()
    public_norm = (public_host or "").strip().lower()

    # Local HTTP fallback is allowed ONLY when BASE_URL is loopback HTTP AND
    # the configured hosts are RFC-reserved local/test domains (.localhost / .test).
    allow_local_http = False
    base_port = None
    if base_url:
        try:
            b = urllib.parse.urlsplit(base_url)
            b_port = b.port
            if (
                b.scheme.lower() == "http"
                and (b.hostname or "").lower() in _LOCAL_LOOPBACK_HOSTS
                and _is_local_test_domain(studio_norm)
                and (not public_norm or _is_local_test_domain(public_norm))
            ):
                allow_local_http = True
                base_port = b_port
        except ValueError:
            allow_local_http = False

    if parsed.scheme or parsed.netloc:
        if not (parsed.scheme and parsed.netloc):
            return False
        scheme = parsed.scheme.lower()
        if scheme == "https":
            try:
                port = parsed.port
            except ValueError:
                return False
            if port not in (None, 443):
                return False
        elif scheme == "http" and allow_local_http:
            try:
                port = parsed.port
            except ValueError:
                return False
            allowed_http_ports = {None, 80}
            if base_port is not None:
                allowed_http_ports.add(base_port)
            if port not in allowed_http_ports:
                return False
        else:
            return False

        target_host = (parsed.hostname or "").lower()
        if not target_host:
            return False
        if is_central_login:
            if not public_norm or target_host != public_norm:
                return False
        elif is_admin_login:
            if not studio_norm or target_host != studio_norm:
                return False
        return True

    # Relative redirect (no scheme/netloc): must be an exact root-anchored auth path.
    return location.startswith("/") and not location.startswith("//")


def _http_get(path: str, host: str) -> dict:
    req = urllib.request.Request(BASE + path, method="GET")
    req.add_header("Host", host)
    req.add_header("User-Agent", "rastisi-deploy-smoke-studio/1")
    req.add_header("X-Forwarded-Proto", "https")
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        resp = opener.open(req, timeout=15)
        return {"status": resp.status, "body": resp.read(200000).decode("utf-8", "replace"), "headers": dict(resp.headers), "error": ""}
    except urllib.error.HTTPError as exc:
        return {"status": exc.code, "body": exc.read(200000).decode("utf-8", "replace"), "headers": dict(exc.headers), "error": ""}
    except Exception as exc:  # noqa: BLE001
        return {"status": 0, "body": "", "headers": {}, "error": exc.__class__.__name__}


def _find_app_root(release_dir: str) -> Path | None:
    if not release_dir:
        return None
    p = Path(release_dir)
    if (p / "manage.py").is_file():
        return p
    if (p / "app" / "manage.py").is_file():
        return p / "app"
    return p if p.is_dir() else None


def main() -> int:
    passed: list[str] = []
    failures: list[str] = []
    checks: dict[str, str] = {}

    app_root = _find_app_root(RELEASE_DIR)

    # 1. Active release alignment (fail closed whenever EXPECT_RELEASE is specified)
    if EXPECT_RELEASE:
        if app_root is None:
            failures.append(f"RELEASE_DIR is missing or invalid while EXPECT_RELEASE={EXPECT_RELEASE} is set")
            checks["active_release_alignment"] = "failed"
        else:
            rel_json = app_root.parent / "release.json" if app_root.name == "app" else app_root / "release.json"
            if not rel_json.is_file():
                failures.append(f"release.json is missing for expected release {EXPECT_RELEASE}")
                checks["active_release_alignment"] = "failed"
            else:
                try:
                    meta = json.loads(rel_json.read_text(encoding="utf-8"))
                    actual_id = str(meta.get("id") or "")
                    if not actual_id or actual_id != EXPECT_RELEASE:
                        failures.append(f"active release mismatch: expected {EXPECT_RELEASE}, got {actual_id or 'missing'}")
                        checks["active_release_alignment"] = "failed"
                    else:
                        passed.append(f"active release aligned ({EXPECT_RELEASE})")
                        checks["active_release_alignment"] = "passed"
                except (OSError, ValueError) as exc:
                    failures.append(f"release.json unreadable: {exc}")
                    checks["active_release_alignment"] = "failed"

    v4_required = bool(app_root and (app_root / V4_WORKSPACE_REL).is_file())
    if not v4_required:
        passed.append("V4 Studio not present in this release (version-adaptive skip)")
        checks["runtime_file"] = "skipped_legacy_release"
        print(json.dumps({"ok": not failures, "passed": passed, "failures": failures, "checks": checks, "studio_authenticated_verified": False}))
        return 0 if not failures else 1

    # 2. Required V4 runtime file existence & content sanity
    v4_file = app_root / V4_HTML_REL
    if not v4_file.is_file():
        failures.append(f"missing required V4 Studio runtime file: {V4_HTML_REL.as_posix()}")
        checks["runtime_file_exists"] = "failed"
    else:
        checks["runtime_file_exists"] = "passed"
        passed.append("V4 Studio runtime HTML file exists")
        try:
            content = v4_file.read_text(encoding="utf-8")
            if len(content) < 1024 or "<html" not in content.lower() or "RastiSi Universal Design Studio" not in content:
                failures.append("V4 Studio runtime HTML content is truncated or missing expected markers")
                checks["runtime_file_content"] = "failed"
            else:
                checks["runtime_file_content"] = "passed"
                passed.append("V4 Studio runtime HTML content verified")
        except OSError as exc:
            failures.append(f"V4 Studio runtime HTML unreadable: {exc}")
            checks["runtime_file_content"] = "failed"

    # 3. Dedicated store admin host & unauthenticated read-only URL resolution check
    host_err = _validate_studio_host(STUDIO_HOST, PUBLIC_HOST)
    if host_err:
        failures.append(host_err)
        checks["studio_host_config"] = "failed"
        checks["url_resolution"] = "failed"
    elif not BASE:
        checks["studio_host_config"] = "passed"
        failures.append("BASE_URL is required for V4 Studio URL resolution check")
        checks["url_resolution"] = "failed"
    else:
        checks["studio_host_config"] = "passed"
        res = _http_get(STUDIO_PATH, STUDIO_HOST)
        status = res["status"]
        location = str(res["headers"].get("Location") or res["headers"].get("location") or "")
        if status == 0:
            failures.append(f"Studio route unreachable on host {STUDIO_HOST}: {res['error']}")
            checks["url_resolution"] = "failed"
        elif status == 404:
            failures.append(f"Studio route returned 404 ({STUDIO_PATH}) on host {STUDIO_HOST}")
            checks["url_resolution"] = "failed"
        elif status >= 500:
            failures.append(f"Studio route returned HTTP {status} ({STUDIO_PATH}) on host {STUDIO_HOST}")
            checks["url_resolution"] = "failed"
        elif status in (301, 302, 303, 307, 308):
            if _is_valid_auth_redirect(location, studio_host=STUDIO_HOST, public_host=PUBLIC_HOST, base_url=BASE):
                checks["url_resolution"] = "auth_gated_redirect"
                checks["authenticated_studio_render"] = "not_tested_readonly_production"
                passed.append(
                    f"Studio route {STUDIO_PATH} on {STUDIO_HOST} resolved and gated by login redirect "
                    f"(HTTP {status}; authenticated render not claimed)"
                )
            else:
                failures.append(
                    f"Studio route {STUDIO_PATH} on {STUDIO_HOST} redirected unexpectedly to {location or 'unknown'} (HTTP {status})"
                )
                checks["url_resolution"] = f"unexpected_redirect_{status}"
        elif status == 200:
            failures.append(
                f"admin-portal Studio route {STUDIO_PATH} on {STUDIO_HOST} returned HTTP 200 without authentication "
                f"(expected login redirect; public 200 is not valid Studio verification)"
            )
            checks["url_resolution"] = "failed_unauthenticated_200"
        else:
            failures.append(f"Studio route {STUDIO_PATH} on {STUDIO_HOST} returned unexpected HTTP {status}")
            checks["url_resolution"] = f"unexpected_{status}"

    print(
        json.dumps(
            {
                "ok": not failures,
                "passed": passed,
                "failures": failures,
                "checks": checks,
                "studio_host": STUDIO_HOST,
                "studio_authenticated_verified": False,
            }
        )
    )
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
