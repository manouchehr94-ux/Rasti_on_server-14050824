#!/usr/bin/env python3
"""Release smoke plugin: verify RastiSi Universal Design Studio V4 runtime asset & route (read-only, GET only).

Separates and reports:
  1. Runtime file existence (docs/ui/RastiSi-Universal-Design-Studio-Final-V4.html) when the release
     includes V4 Studio (apps/storefront_builder/v4_workspace.py). Older releases without V4 Studio
     are skipped cleanly so rollbacks never fail on newer checks.
  2. Runtime file readability and structural content sanity.
  3. Active release alignment (RELEASE_DIR / release.json matches EXPECT_RELEASE when present).
  4. URL resolution & live HTTP response for /dashboard/storefront-builder/r4/v4/:
     - 404 or 5xx is always a FAILURE.
     - A redirect to /login/ proves URL resolution and auth-gating ONLY; it is explicitly NOT
       reported as authenticated Studio rendering success.
     - When SMOKE_STUDIO_COOKIE is provided (isolated/authorized read-only test session), requires
       HTTP 200 with valid Studio HTML (strictly GET, zero mutations).

Prints one JSON line; exits 0 only when all applicable checks pass.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

BASE = os.environ.get("BASE_URL", "").rstrip("/")
HOST = os.environ.get("SMOKE_HOST", "")
RELEASE_DIR = os.environ.get("RELEASE_DIR", "")
EXPECT_RELEASE = os.environ.get("EXPECT_RELEASE", "")
STUDIO_PATH = os.environ.get("SMOKE_STUDIO_PATH", "/dashboard/storefront-builder/r4/v4/")
STUDIO_COOKIE = os.environ.get("SMOKE_STUDIO_COOKIE", "").strip()

V4_WORKSPACE_REL = Path("apps/storefront_builder/v4_workspace.py")
V4_HTML_REL = Path("docs/ui/RastiSi-Universal-Design-Studio-Final-V4.html")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _http_get(path: str, *, cookie: str = "") -> dict:
    req = urllib.request.Request(BASE + path, method="GET")
    if HOST:
        req.add_header("Host", HOST)
    req.add_header("User-Agent", "rastisi-deploy-smoke-studio/1")
    req.add_header("X-Forwarded-Proto", "https")
    if cookie:
        req.add_header("Cookie", cookie)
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
    v4_required = bool(app_root and (app_root / V4_WORKSPACE_REL).is_file())

    if app_root is not None and EXPECT_RELEASE:
        rel_json = app_root.parent / "release.json" if app_root.name == "app" else app_root / "release.json"
        if rel_json.is_file():
            try:
                meta = json.loads(rel_json.read_text(encoding="utf-8"))
                if meta.get("id") and meta.get("id") != EXPECT_RELEASE:
                    failures.append(f"active release mismatch: expected {EXPECT_RELEASE}, got {meta.get('id')}")
                    checks["active_release_alignment"] = "failed"
                else:
                    passed.append(f"active release aligned ({EXPECT_RELEASE})")
                    checks["active_release_alignment"] = "passed"
            except (OSError, ValueError) as exc:
                failures.append(f"release.json unreadable: {exc}")
                checks["active_release_alignment"] = "failed"

    if not v4_required:
        passed.append("V4 Studio not present in this release (version-adaptive skip)")
        checks["runtime_file"] = "skipped_legacy_release"
        print(json.dumps({"ok": not failures, "passed": passed, "failures": failures, "checks": checks, "studio_authenticated_verified": False}))
        return 0 if not failures else 1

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

    authenticated_verified = False
    if BASE:
        res = _http_get(STUDIO_PATH, cookie=STUDIO_COOKIE)
        status = res["status"]
        location = str(res["headers"].get("Location") or res["headers"].get("location") or "")
        if status == 0:
            failures.append(f"Studio route unreachable: {res['error']}")
            checks["url_resolution"] = "failed"
        elif status == 404:
            failures.append(f"Studio route returned 404 ({STUDIO_PATH})")
            checks["url_resolution"] = "failed"
        elif status >= 500:
            failures.append(f"Studio route returned HTTP {status} ({STUDIO_PATH})")
            checks["url_resolution"] = "failed"
        elif STUDIO_COOKIE:
            if status == 200 and "<html" in res["body"].lower() and "Traceback (most recent call last)" not in res["body"]:
                authenticated_verified = True
                checks["url_resolution"] = "passed"
                checks["authenticated_studio_render"] = "passed"
                passed.append(f"Studio route {STUDIO_PATH} returned HTTP 200 (authenticated read-only check)")
            else:
                failures.append(f"authenticated Studio check expected HTTP 200 HTML, got HTTP {status} (location={location or 'none'})")
                checks["authenticated_studio_render"] = "failed"
        elif status in (301, 302, 303, 307, 308):
            if "login" in location.lower() or "auth" in location.lower():
                checks["url_resolution"] = "auth_gated_redirect"
                checks["authenticated_studio_render"] = "not_tested_unauthenticated"
                passed.append(f"Studio route {STUDIO_PATH} resolved and gated by login redirect (HTTP {status}; authenticated render not claimed)")
            else:
                checks["url_resolution"] = f"redirect_{status}"
                passed.append(f"Studio route {STUDIO_PATH} resolved with HTTP {status}")
        elif status == 200:
            checks["url_resolution"] = "passed"
            passed.append(f"Studio route {STUDIO_PATH} returned HTTP 200")
        else:
            failures.append(f"Studio route {STUDIO_PATH} returned unexpected HTTP {status}")
            checks["url_resolution"] = f"unexpected_{status}"

    print(
        json.dumps(
            {
                "ok": not failures,
                "passed": passed,
                "failures": failures,
                "checks": checks,
                "studio_authenticated_verified": authenticated_verified,
            }
        )
    )
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
