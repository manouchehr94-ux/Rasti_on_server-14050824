#!/usr/bin/env python3
"""Release smoke plugin: verify RastiSi Universal Design Studio V4 runtime asset & route (strictly read-only, unauthenticated GET only).

Checks performed:
  1. Active release alignment: when EXPECT_RELEASE is set, RELEASE_DIR and release.json MUST exist
     and match EXPECT_RELEASE (never silently skipped).
  2. Version-adaptive detection: when RELEASE_DIR contains apps/storefront_builder/v4_workspace.py,
     the V4 Studio runtime template (docs/ui/RastiSi-Universal-Design-Studio-Final-V4.html) is
     REQUIRED and must pass structural content sanity. Legacy releases without V4 Studio skip
     cleanly so rollbacks verify.
  3. Read-only unauthenticated HTTP check against /admin-portal/storefront-builder/r4/v4/
     (requires BASE_URL when V4 Studio is present; never sends authenticated GETs that could
     create drafts or mutate Production state):
       - 404 or 5xx or unreachable is always a FAILURE.
       - Redirect (301/302/303/307/308) to login/auth proves URL resolution and auth-gating ONLY
         (explicitly sets studio_authenticated_verified=False).
       - Unauthenticated HTTP 200 on the admin-portal route is a FAILURE (auth gate broken, and
         public HTML 200 is never accepted as proof of authenticated Studio rendering).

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
STUDIO_PATH = os.environ.get("SMOKE_STUDIO_PATH", "/admin-portal/storefront-builder/r4/v4/")

V4_WORKSPACE_REL = Path("apps/storefront_builder/v4_workspace.py")
V4_HTML_REL = Path("docs/ui/RastiSi-Universal-Design-Studio-Final-V4.html")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _http_get(path: str) -> dict:
    req = urllib.request.Request(BASE + path, method="GET")
    if HOST:
        req.add_header("Host", HOST)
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

    # 3. Unauthenticated read-only URL resolution check (BASE_URL is required when V4 is present)
    if not BASE:
        failures.append("BASE_URL is required for V4 Studio URL resolution check")
        checks["url_resolution"] = "failed"
    else:
        res = _http_get(STUDIO_PATH)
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
        elif status in (301, 302, 303, 307, 308):
            if "login" in location.lower() or "auth" in location.lower():
                checks["url_resolution"] = "auth_gated_redirect"
                checks["authenticated_studio_render"] = "not_tested_readonly_production"
                passed.append(f"Studio route {STUDIO_PATH} resolved and gated by login redirect (HTTP {status}; authenticated render not claimed)")
            else:
                failures.append(f"Studio route {STUDIO_PATH} redirected unexpectedly to {location or 'unknown'} (HTTP {status})")
                checks["url_resolution"] = f"unexpected_redirect_{status}"
        elif status == 200:
            failures.append(f"admin-portal Studio route {STUDIO_PATH} returned HTTP 200 without authentication (expected login redirect; public 200 is not valid Studio verification)")
            checks["url_resolution"] = "failed_unauthenticated_200"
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
                "studio_authenticated_verified": False,
            }
        )
    )
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
