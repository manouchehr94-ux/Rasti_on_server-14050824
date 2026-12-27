"""Playwright visual capture and browser error audit comparing main vs development Store Admin UI.

Guarantees (Mission 01 — A04/A06 + F01/F02/F05/F08):
- F01: Parses full stdout JSON cleanly from ``store_admin_preview.py --mode create-session``.
- F02: Strict URL allowlist using ``urllib.parse.urlsplit`` with exact scheme,
  hostname, and port validation + ``service_workers="block"`` on BrowserContext.
- F05: Fail-closed verdict:
  * Mandatory exact ``X-RastiSi-Preview-SHA`` AND ``X-RastiSi-Preview-Role`` headers
  * Pre-capture manifest drift -> ``NOT_COMPARABLE`` (exit 1)
  * Exact expected capture count (48 per instance = 12 routes x 2 viewports x 2 themes)
  * Failed local HTTP requests and broken images counted as FAIL
  * Per-page exception isolation so one broken page never aborts the whole report
  * Mid-run SHA/dirty change detection (``code_changed_during_capture``)
- F08: Reports business-data mutation separately from session table changes.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import html
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlsplit
import urllib.request

_SCRIPT_PATH = Path(__file__).resolve()
_TOOL_DIR = _SCRIPT_PATH.parent

VIEWPORTS = (
    ("desktop", {"width": 1440, "height": 900}),
    ("mobile", {"width": 390, "height": 844}),
)
THEMES = (
    ("light", ""),
    ("dark", "dark"),
)
EXPECTED_ROUTES_PER_INSTANCE = 12
EXPECTED_CAPTURES_PER_INSTANCE = EXPECTED_ROUTES_PER_INSTANCE * len(VIEWPORTS) * len(THEMES)

ERROR_MARKERS = (
    "Page not found",
    "Server Error (500)",
    "Traceback (most recent call last)",
    "TemplateSyntaxError",
    "DoesNotExist at ",
    "OperationalError at ",
)


def _load_seed_module():
    seed_path = _TOOL_DIR / "store_admin_seed.py"
    spec = importlib.util.spec_from_file_location("_rastisi_store_admin_seed_audit", seed_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load seed module from {seed_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def discover_browser(playwright, explicit: Path | None) -> Path:
    if explicit:
        if not explicit.is_file():
            raise RuntimeError(f"Browser executable not found: {explicit}")
        return explicit
    cached = Path(playwright.chromium.executable_path)
    if cached.is_file():
        return cached
    if os.name == "nt":
        local = Path(os.environ.get("LOCALAPPDATA", Path.home()))
        cache = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH", local / "ms-playwright"))
        for candidate in sorted(cache.glob("chromium-*/chrome-win*/chrome.exe"), reverse=True):
            if candidate.is_file():
                return candidate
        for var in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            root = os.environ.get(var)
            if not root:
                continue
            for rel in ("Microsoft/Edge/Application/msedge.exe", "Google/Chrome/Application/chrome.exe"):
                candidate = Path(root) / rel
                if candidate.is_file():
                    return candidate
    else:
        for candidate in ("/usr/bin/chromium", "/usr/bin/chromium-browser", "/usr/bin/google-chrome"):
            if Path(candidate).is_file():
                return Path(candidate)
    raise RuntimeError("No local Chromium/Edge/Chrome browser found. Pass --browser <path>.")


def fetch_meta(port: int) -> dict:
    url = f"http://127.0.0.1:{port}/__preview_meta__/"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        if resp.status != 200:
            raise RuntimeError(f"Metadata endpoint returned HTTP {resp.status}: {url}")
        return json.loads(resp.read().decode("utf-8"))


def create_session_cookie(
    *,
    role: str,
    code_dir: Path,
    state_dir: Path,
    port: int,
    admin_host: str,
    public_host: str,
    python_exe: str | None = None,
) -> dict:
    """Invoke store_admin_preview.py --mode create-session and parse full JSON stdout (F01)."""
    cmd = [
        python_exe or sys.executable,
        str(_TOOL_DIR / "store_admin_preview.py"),
        "--role",
        role,
        "--code-dir",
        str(code_dir),
        "--state-dir",
        str(state_dir),
        "--port",
        str(port),
        "--admin-host",
        admin_host,
        "--public-host",
        public_host,
        "--mode",
        "create-session",
    ]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="strict",
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"Failed to create audit session for {role} (exit {proc.returncode}): "
            f"{proc.stderr.strip() or proc.stdout.strip()}"
        )
    raw_stdout = proc.stdout.strip()
    if not raw_stdout:
        raise RuntimeError(f"Empty stdout from create-session for {role}.")
    try:
        payload = json.loads(raw_stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Invalid JSON from create-session for {role}: {exc}") from exc

    required = ("role", "admin_host", "cookie_name", "cookie_value")
    for key in required:
        if not isinstance(payload.get(key), str) or not payload[key]:
            raise RuntimeError(f"Missing or invalid field {key!r} in create-session response for {role}.")
    return payload


def is_allowed_local_url(url: str, *, allowed_hosts: set[str], allowed_ports: set[int]) -> bool:
    """Strict URL allowlist using urlsplit: exact scheme, hostname, port, and no userinfo (F02)."""
    if not isinstance(url, str) or not url:
        return False
    parsed = urlsplit(url)
    scheme = (parsed.scheme or "").lower()
    if scheme == "data":
        return True
    if scheme == "blob":
        return is_allowed_local_url(parsed.path, allowed_hosts=allowed_hosts, allowed_ports=allowed_ports)
    if scheme == "about":
        return parsed.path.lower() in {"blank", "srcdoc"} and not parsed.netloc
    if scheme != "http":
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    try:
        port = parsed.port
    except ValueError:
        return False
    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname or hostname not in allowed_hosts:
        return False
    if port is None or port not in allowed_ports:
        return False
    return True


def evaluate_page_failures(
    *,
    role: str,
    expected_sha: str,
    route_spec: dict,
    target_url: str,
    final_url: str,
    theme_name: str,
    status: int,
    resp_sha: str,
    resp_role: str,
    dom_info: dict,
    failed_requests: list,
    page_errors: list,
    console_errors: list,
) -> list[str]:
    """Fail-closed per-page evaluation (F05): mandatory SHA/Role, HTTP, theme, RTL, images, errors."""
    failures: list[str] = []
    if status < 200 or status >= 400:
        failures.append(f"HTTP status {status}")
    if not resp_sha or resp_sha != expected_sha:
        failures.append(f"Missing or mismatched X-RastiSi-Preview-SHA: {resp_sha!r} != {expected_sha!r}")
    if not resp_role or resp_role != role:
        failures.append(f"Missing or mismatched X-RastiSi-Preview-Role: {resp_role!r} != {role!r}")
    if "/login" in final_url or "/logout" in final_url:
        failures.append(f"Unexpected auth redirect to {final_url}")
    if not route_spec.get("allow_redirect_to_edit") and not final_url.startswith(target_url):
        failures.append(f"Unexpected redirect to {final_url}")
    if route_spec.get("allow_redirect_to_edit") and "/products/" not in final_url:
        failures.append(f"Product-add redirected unexpectedly to {final_url}")
    if dom_info["textLen"] < 40:
        failures.append("Empty or near-empty page body")
    for marker in ERROR_MARKERS:
        if marker in dom_info["bodySample"]:
            failures.append(f"Error page marker detected: {marker}")
    if dom_info["htmlDir"] != "rtl":
        failures.append(f"Expected dir='rtl', got {dom_info['htmlDir']!r}")
    if theme_name == "dark" and dom_info["bodyTheme"] != "dark":
        failures.append(f"Expected dark theme (data-theme='dark'), got {dom_info['bodyTheme']!r}")
    if theme_name == "light" and dom_info["bodyTheme"] == "dark":
        failures.append("Light theme unexpectedly rendered dark")
    if dom_info["brokenImages"]:
        failures.append(f"Broken/unloaded images: {len(dom_info['brokenImages'])}")
    if failed_requests:
        failures.append(f"Failed local HTTP requests: {len(failed_requests)}")
    if page_errors:
        failures.append(f"Uncaught page errors: {len(page_errors)}")
    if console_errors:
        failures.append(f"Console errors: {len(console_errors)}")
    return failures


def capture_instance(
    *,
    browser,
    role: str,
    meta: dict,
    session_info: dict,
    screenshots_dir: Path,
) -> list[dict]:
    admin_host = meta["admin_host"].lower()
    public_host = meta["public_host"].lower()
    port = int(meta["port"])
    origin = f"http://{admin_host}:{port}"
    expected_sha = meta["git"]["sha"]
    routes = meta["routes"]
    allowed_hosts = {admin_host, public_host, "rastisi.localhost", "127.0.0.1", "localhost"}
    allowed_ports = {port}

    role_shot_dir = screenshots_dir / role
    role_shot_dir.mkdir(parents=True, exist_ok=True)

    results: list[dict] = []

    for vp_name, vp_size in VIEWPORTS:
        for theme_name, theme_value in THEMES:
            # F02: block Service Workers so they cannot bypass context.route
            context = browser.new_context(
                viewport=vp_size,
                locale="fa-IR",
                service_workers="block",
            )
            context.set_default_timeout(20000)
            context.route(
                "**/*",
                lambda route: route.continue_()
                if is_allowed_local_url(route.request.url, allowed_hosts=allowed_hosts, allowed_ports=allowed_ports)
                else route.abort(),
            )
            context.add_init_script(f"window.localStorage.setItem('adminTheme', {json.dumps(theme_value)});")
            context.add_cookies(
                [
                    {
                        "name": session_info["cookie_name"],
                        "value": session_info["cookie_value"],
                        "domain": admin_host,
                        "path": "/",
                    }
                ]
            )
            page = context.new_page()
            try:
                for route_spec in routes:
                    console_errors: list[str] = []
                    console_warnings: list[str] = []
                    page_errors: list[str] = []
                    failed_requests: list[dict] = []
                    blocked_external_requests: list[str] = []

                    def _on_console(msg):
                        if msg.type == "error":
                            console_errors.append(msg.text)
                        elif msg.type == "warning":
                            console_warnings.append(msg.text)

                    def _on_pageerror(err):
                        page_errors.append(str(err))

                    def _on_requestfailed(req):
                        if is_allowed_local_url(req.url, allowed_hosts=allowed_hosts, allowed_ports=allowed_ports):
                            failed_requests.append({"url": req.url, "failure": str(req.failure)})
                        else:
                            blocked_external_requests.append(req.url)

                    def _on_response(resp):
                        if resp.status >= 400 and is_allowed_local_url(
                            resp.url, allowed_hosts=allowed_hosts, allowed_ports=allowed_ports
                        ):
                            failed_requests.append({"url": resp.url, "status": resp.status})

                    page.on("console", _on_console)
                    page.on("pageerror", _on_pageerror)
                    page.on("requestfailed", _on_requestfailed)
                    page.on("response", _on_response)

                    target_url = origin + route_spec["path"]
                    shot_name = f"{route_spec['key']}__{vp_name}__{theme_name}.png"
                    shot_path = role_shot_dir / shot_name

                    status = 0
                    resp_sha = ""
                    resp_role = ""
                    final_url = target_url
                    dom_info = {
                        "title": "",
                        "htmlDir": "",
                        "bodyTheme": "",
                        "storedTheme": "",
                        "textLen": 0,
                        "bodySample": "",
                        "overflowPx": 0,
                        "brokenImages": [],
                    }
                    failures: list[str] = []

                    try:
                        response = page.goto(target_url, wait_until="load")
                        status = response.status if response else 0
                        resp_sha = response.headers.get("x-rastisi-preview-sha", "") if response else ""
                        resp_role = response.headers.get("x-rastisi-preview-role", "") if response else ""
                        final_url = page.url

                        page.evaluate(
                            """async () => {
                                if (document.fonts && document.fonts.ready) {
                                    await document.fonts.ready;
                                }
                                const imgs = Array.from(document.images || []);
                                await Promise.all(imgs.map(img => img.complete ? Promise.resolve() : new Promise(res => {
                                    img.addEventListener('load', res, { once: true });
                                    img.addEventListener('error', res, { once: true });
                                    setTimeout(res, 3000);
                                })));
                                await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
                            }"""
                        )

                        dom_info = page.evaluate(
                            """() => {
                                const htmlDir = (document.documentElement.getAttribute('dir') || '').toLowerCase();
                                const bodyTheme = document.body ? (document.body.getAttribute('data-theme') || '') : '';
                                const storedTheme = window.localStorage.getItem('adminTheme') || '';
                                const textLen = document.body ? (document.body.innerText || '').trim().length : 0;
                                const bodySample = document.body ? (document.body.innerText || '').slice(0, 1500) : '';
                                const overflowPx = Math.max(0, document.documentElement.scrollWidth - document.documentElement.clientWidth);
                                const brokenImages = Array.from(document.images || [])
                                    .filter(img => {
                                        const rect = img.getBoundingClientRect();
                                        const visible = rect.width > 0 || rect.height > 0 || img.getAttribute('src');
                                        return visible && (!img.complete || img.naturalWidth === 0);
                                    })
                                    .map(img => img.getAttribute('src') || '(no-src)');
                                return {
                                    title: document.title || '',
                                    htmlDir,
                                    bodyTheme,
                                    storedTheme,
                                    textLen,
                                    bodySample,
                                    overflowPx,
                                    brokenImages,
                                };
                            }"""
                        )

                        # F05: Fail-closed checks
                        failures.extend(
                            evaluate_page_failures(
                                role=role,
                                expected_sha=expected_sha,
                                route_spec=route_spec,
                                target_url=target_url,
                                final_url=final_url,
                                theme_name=theme_name,
                                status=status,
                                resp_sha=resp_sha,
                                resp_role=resp_role,
                                dom_info=dom_info,
                                failed_requests=failed_requests,
                                page_errors=page_errors,
                                console_errors=console_errors,
                            )
                        )

                        page.screenshot(path=str(shot_path), full_page=True)
                    except Exception as exc:
                        # F05: One failing page must never abort reporting for all other pages
                        failures.append(f"Capture exception: {exc}")
                        try:
                            page.screenshot(path=str(shot_path), full_page=True)
                        except Exception:
                            shot_name = ""
                    finally:
                        page.remove_listener("console", _on_console)
                        page.remove_listener("pageerror", _on_pageerror)
                        page.remove_listener("requestfailed", _on_requestfailed)
                        page.remove_listener("response", _on_response)

                    results.append(
                        {
                            "role": role,
                            "route_key": route_spec["key"],
                            "route_label": route_spec["label"],
                            "path": route_spec["path"],
                            "final_url": final_url,
                            "viewport": vp_name,
                            "theme": theme_name,
                            "status": status,
                            "sha_header": resp_sha,
                            "role_header": resp_role,
                            "title": dom_info["title"],
                            "html_dir": dom_info["htmlDir"],
                            "body_theme": dom_info["bodyTheme"],
                            "overflow_px": dom_info["overflowPx"],
                            "broken_images": dom_info["brokenImages"],
                            "console_errors": console_errors,
                            "console_warnings": console_warnings,
                            "page_errors": page_errors,
                            "failed_requests": failed_requests,
                            "blocked_external_requests": blocked_external_requests,
                            "screenshot": f"{role}/{shot_name}" if shot_name else "",
                            "passed": not failures,
                            "failures": failures,
                        }
                    )
            finally:
                context.close()

    return results


def compute_audit_verdict(
    *,
    main_captures: list[dict],
    dev_captures: list[dict],
    parity_before: dict,
    main_business_mutated: bool,
    dev_business_mutated: bool,
    code_changed_during_capture: dict,
    expected_per_instance: int = EXPECTED_CAPTURES_PER_INSTANCE,
) -> dict:
    """Compute strict fail-closed verdict covering all F05/F08 criteria."""
    reasons: list[str] = []
    if not parity_before.get("equal"):
        reasons.append(
            "Pre-capture synthetic data manifests differ between main and development (NOT_COMPARABLE; aborted before session/capture)."
        )
    else:
        if len(main_captures) != expected_per_instance:
            reasons.append(f"Expected {expected_per_instance} main captures, got {len(main_captures)}.")
        if len(dev_captures) != expected_per_instance:
            reasons.append(f"Expected {expected_per_instance} development captures, got {len(dev_captures)}.")
    main_failed = sum(1 for r in main_captures if not r.get("passed"))
    dev_failed = sum(1 for r in dev_captures if not r.get("passed"))
    if main_failed:
        reasons.append(f"main has {main_failed} failed captures.")
    if dev_failed:
        reasons.append(f"development has {dev_failed} failed captures.")
    if main_business_mutated:
        reasons.append("main business database mutated during capture.")
    if dev_business_mutated:
        reasons.append("development business database mutated during capture.")
    if code_changed_during_capture.get("main"):
        reasons.append("main git SHA or dirty state changed during capture.")
    if code_changed_during_capture.get("development"):
        reasons.append("development git SHA or dirty state changed during capture.")

    if not parity_before.get("equal"):
        verdict = "NOT_COMPARABLE"
    elif reasons:
        verdict = "FAIL"
    else:
        verdict = "PASS"

    return {
        "verdict": verdict,
        "passed": verdict == "PASS",
        "reasons": reasons,
    }


def summarize_overflow_findings(main_captures: list[dict], dev_captures: list[dict]) -> dict:
    """Report horizontal overflow findings independently from functional/data verdict (H03)."""
    def _extract(captures: list[dict]) -> list[dict]:
        items = []
        for rec in captures:
            px = rec.get("overflow_px") or 0
            if px > 0:
                items.append(
                    {
                        "route_key": rec.get("route_key", ""),
                        "route_label": rec.get("route_label", ""),
                        "viewport": rec.get("viewport", ""),
                        "theme": rec.get("theme", ""),
                        "overflow_px": px,
                    }
                )
        return items

    main_items = _extract(main_captures)
    dev_items = _extract(dev_captures)
    return {
        "has_overflow": bool(main_items or dev_items),
        "main_count": len(main_items),
        "development_count": len(dev_items),
        "main": main_items,
        "development": dev_items,
    }


def render_html_report(report: dict, report_dir: Path, screenshots_dir: Path) -> Path:
    rel_shots = os.path.relpath(screenshots_dir, report_dir).replace("\\", "/")
    main_git = report["instances"]["main"]["git"]
    dev_git = report["instances"]["development"]["git"]
    parity = report["manifest_parity_before"]
    mut = report["business_data_mutated_during_capture"]
    sess_chg = report["session_tables_changed_during_capture"]
    verdict = report["verdict"]

    main_index = {(r["route_key"], r["viewport"], r["theme"]): r for r in report["captures"]["main"]}
    dev_index = {(r["route_key"], r["viewport"], r["theme"]): r for r in report["captures"]["development"]}

    rows_html: list[str] = []
    for key in sorted(set(main_index) | set(dev_index)):
        m = main_index.get(key)
        d = dev_index.get(key)
        label = (m or d)["route_label"]
        vp = key[1]
        theme = key[2]

        def _cell(rec):
            if not rec:
                return "<div class='card fail'>ثبت نشده</div>"
            cls = "ok" if rec["passed"] else "fail"
            badge = "PASS" if rec["passed"] else "FAIL"
            errs = "".join(f"<li>{html.escape(f)}</li>" for f in rec["failures"])
            err_block = f"<ul class='errs'>{errs}</ul>" if errs else ""
            if rec["screenshot"]:
                img_src = f"{rel_shots}/{rec['screenshot']}"
                img_html = (
                    f"<a href='{html.escape(img_src)}' target='_blank'>"
                    f"<img src='{html.escape(img_src)}' loading='lazy' alt='{html.escape(label)}'></a>"
                )
            else:
                img_html = "<div class='meta'>تصویر ثبت نشد</div>"
            return (
                f"<div class='card {cls}'>"
                f"<div class='meta'><strong>{badge}</strong> | HTTP {rec['status']} | "
                f"overflow={rec['overflow_px']}px | consoleErr={len(rec['console_errors'])} | "
                f"pageErr={len(rec['page_errors'])} | failedReq={len(rec['failed_requests'])} | "
                f"brokenImg={len(rec['broken_images'])}</div>"
                f"{err_block}{img_html}</div>"
            )

        rows_html.append(
            f"<section class='row'>"
            f"<h3>{html.escape(label)} — <code>{html.escape(vp)} / {html.escape(theme)}</code></h3>"
            f"<div class='grid'><div><h4>MAIN ({html.escape(main_git['version_label'])})</h4>{_cell(m)}</div>"
            f"<div><h4>DEV ({html.escape(dev_git['version_label'])})</h4>{_cell(d)}</div></div>"
            f"</section>"
        )

    reasons_html = ""
    if verdict["reasons"]:
        items = "".join(f"<li>{html.escape(r)}</li>" for r in verdict["reasons"])
        reasons_html = f"<ul class='errs'>{items}</ul>"

    m_hashes = report.get("manifest_hashes", {})
    m_hash_before = (m_hashes.get("main", {}) or {}).get("before", "")
    m_hash_after = (m_hashes.get("main", {}) or {}).get("after", "")
    d_hash_before = (m_hashes.get("development", {}) or {}).get("before", "")
    d_hash_after = (m_hashes.get("development", {}) or {}).get("after", "")

    manifest_diffs = report.get("manifest_diffs", {})
    diff_rows: list[str] = []
    for scope_name in ("main_during_capture", "development_during_capture", "pre_capture_parity"):
        for d in manifest_diffs.get(scope_name, []) or []:
            diff_rows.append(
                f"<tr><td>{html.escape(scope_name)}</td><td>{html.escape(str(d.get('section', '')))}</td>"
                f"<td><code>{html.escape(str(d.get('key', '')))}</code></td>"
                f"<td><code>{html.escape(str(d.get('main', d.get('main_len', ''))))}</code></td>"
                f"<td><code>{html.escape(str(d.get('development', d.get('development_len', ''))))}</code></td></tr>"
            )
    diffs_html = ""
    if diff_rows:
        diffs_html = (
            "<details open style='margin-top:12px'><summary><strong>تفاوت‌های دقیق Manifest (جدول‌ها / Entityها)</strong></summary>"
            "<table style='width:100%;border-collapse:collapse;font-size:12px;margin-top:6px' border='1' cellpadding='6'>"
            "<thead><tr><th>بخش</th><th>نوع</th><th>کلید/جدول</th><th>قبل / MAIN</th><th>بعد / DEV</th></tr></thead>"
            f"<tbody>{''.join(diff_rows)}</tbody></table></details>"
        )

    ov_info = report.get("ui_findings", {}).get("overflow", {"main_count": 0, "development_count": 0, "main": [], "development": []})
    ov_rows: list[str] = []
    for role_key in ("main", "development"):
        for item in ov_info.get(role_key, []) or []:
            ov_rows.append(
                f"<li><strong>{html.escape(role_key)}</strong> — {html.escape(item.get('route_label', item.get('route_key', '')))} "
                f"(<code>{html.escape(item.get('viewport', ''))}/{html.escape(item.get('theme', ''))}</code>): "
                f"<code>overflow_px={item.get('overflow_px', 0)}</code></li>"
            )
    overflow_html = ""
    if ov_rows:
        overflow_html = (
            "<details open style='margin-top:12px'><summary><strong>یافته‌های مستقل UI — Overflow افقی</strong></summary>"
            f"<ul style='font-size:12px;margin:6px 0 0;padding-right:18px'>{''.join(ov_rows)}</ul></details>"
        )

    doc = f"""<!doctype html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8">
<title>گزارش مقایسه پنل مدیریت فروشگاه راستی‌سی — {html.escape(report['run_id'])}</title>
<style>
body{{font-family:Tahoma,system-ui,sans-serif;background:#f5f6fa;color:#1f2430;margin:0;padding:24px;line-height:1.6}}
header{{background:#fff;border:1px solid #dfe3ec;border-radius:12px;padding:18px;margin-bottom:20px}}
.kv{{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px;margin-top:12px}}
.box{{background:#f8f9fc;border:1px solid #e5e8f0;border-radius:8px;padding:10px 12px;font-size:13px}}
.row{{background:#fff;border:1px solid #dfe3ec;border-radius:12px;padding:16px;margin-bottom:18px}}
.grid{{display:grid;grid-template-columns:1fr 1fr;gap:16px}}
.card{{border:1px solid #dfe3ec;border-radius:8px;padding:10px;background:#fafbfd}}
.card.ok{{border-color:#22a06b}}
.card.fail{{border-color:#d93025;background:#fff6f5}}
.card img{{width:100%;height:auto;border:1px solid #e1e4ec;border-radius:6px;margin-top:8px}}
.meta{{font-size:12px;color:#444}}
.errs{{color:#b42318;font-size:12px;margin:6px 0 0;padding-right:18px}}
code{{background:#eef1f7;padding:2px 5px;border-radius:4px}}
</style>
</head>
<body>
<header>
  <h1>گزارش مقایسه بصری پنل مدیریت فروشگاه راستی‌سی — وضعیت: <code>{html.escape(verdict['verdict'])}</code></h1>
  {reasons_html}
  <div class="kv">
    <div class="box"><strong>Run ID:</strong> <code>{html.escape(report['run_id'])}</code></div>
    <div class="box"><strong>MAIN:</strong> <code>{html.escape(main_git['sha'])}</code> ({'DIRTY / NOT VERIFIED' if main_git['is_dirty'] else 'CLEAN'})</div>
    <div class="box"><strong>DEVELOPMENT:</strong> <code>{html.escape(dev_git['sha'])}</code> ({'DIRTY / NOT VERIFIED' if dev_git['is_dirty'] else 'CLEAN'})</div>
    <div class="box"><strong>تطابق داده مصنوعی (Pre-Capture):</strong> {'EQUAL' if parity['equal'] else 'DRIFT / NOT_COMPARABLE'}</div>
    <div class="box"><strong>Manifest Hash (MAIN):</strong> قبل <code>{html.escape(m_hash_before[:12])}</code> / بعد <code>{html.escape(m_hash_after[:12])}</code></div>
    <div class="box"><strong>Manifest Hash (DEV):</strong> قبل <code>{html.escape(d_hash_before[:12])}</code> / بعد <code>{html.escape(d_hash_after[:12])}</code></div>
    <div class="box"><strong>تغییر داده تجاری حین Capture:</strong> MAIN={mut['main']} | DEV={mut['development']}</div>
    <div class="box"><strong>کنترل مستقل نشست‌ها (django_session):</strong> MAIN={sess_chg['main']} | DEV={sess_chg['development']}</div>
    <div class="box"><strong>کنترل مستقل Overflow (یافته UI):</strong> MAIN={ov_info['main_count']} مورد | DEV={ov_info['development_count']} مورد</div>
    <div class="box"><strong>خلاصه Capture (انتظار ۴۸):</strong> MAIN {report['summary']['main_passed']}/{report['summary']['main_total']} | DEV {report['summary']['dev_passed']}/{report['summary']['dev_total']}</div>
  </div>
  {diffs_html}
  {overflow_html}
</header>
{''.join(rows_html)}
</body>
</html>
"""
    out = report_dir / "index.html"
    out.write_text(doc, encoding="utf-8")
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description="Capture and audit Store Admin UI across main and development")
    parser.add_argument("--main-port", type=int, default=8101)
    parser.add_argument("--dev-port", type=int, default=8102)
    parser.add_argument("--main-python", type=str, default="")
    parser.add_argument("--dev-python", type=str, default="")
    parser.add_argument("--reports-root", type=Path, required=True)
    parser.add_argument("--screenshots-root", type=Path, required=True)
    parser.add_argument("--browser", type=Path, default=None)
    parser.add_argument("--run-id", type=str, default="")
    args = parser.parse_args()

    seed_mod = _load_seed_module()
    run_id = args.run_id or datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    report_dir = (args.reports_root / run_id).resolve()
    screenshots_dir = (args.screenshots_root / run_id).resolve()
    report_dir.mkdir(parents=True, exist_ok=True)
    screenshots_dir.mkdir(parents=True, exist_ok=True)

    main_meta_before = fetch_meta(args.main_port)
    dev_meta_before = fetch_meta(args.dev_port)
    parity_before = seed_mod.compare_manifests(main_meta_before["manifest"], dev_meta_before["manifest"])

    # G04: Abort BEFORE creating sessions or launching Playwright if pre-capture data already drifted
    if not parity_before["equal"]:
        main_captures = []
        dev_captures = []
        main_meta_after = main_meta_before
        dev_meta_after = dev_meta_before
        main_diff_after = {
            "equal": True,
            "differences": [],
            "session_counts_changed": False,
            "main_session_counts": main_meta_before["manifest"].get("session_table_counts", {}),
            "development_session_counts": main_meta_before["manifest"].get("session_table_counts", {}),
        }
        dev_diff_after = {
            "equal": True,
            "differences": [],
            "session_counts_changed": False,
            "main_session_counts": dev_meta_before["manifest"].get("session_table_counts", {}),
            "development_session_counts": dev_meta_before["manifest"].get("session_table_counts", {}),
        }
        main_business_mutated = False
        dev_business_mutated = False
    else:
        main_session = create_session_cookie(
            role="main",
            code_dir=Path(main_meta_before["code_dir"]),
            state_dir=Path(main_meta_before["state_dir"]),
            port=args.main_port,
            admin_host=main_meta_before["admin_host"],
            public_host=main_meta_before["public_host"],
            python_exe=args.main_python or None,
        )
        dev_session = create_session_cookie(
            role="development",
            code_dir=Path(dev_meta_before["code_dir"]),
            state_dir=Path(dev_meta_before["state_dir"]),
            port=args.dev_port,
            admin_host=dev_meta_before["admin_host"],
            public_host=dev_meta_before["public_host"],
            python_exe=args.dev_python or None,
        )

        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            executable = discover_browser(pw, args.browser)
            launch_args = [
                "--no-proxy-server",
                f"--host-resolver-rules=MAP {main_meta_before['admin_host']} 127.0.0.1, "
                f"MAP {dev_meta_before['admin_host']} 127.0.0.1, "
                f"MAP {main_meta_before['public_host']} 127.0.0.1, "
                f"MAP {dev_meta_before['public_host']} 127.0.0.1, "
                f"MAP rastisi.localhost 127.0.0.1",
            ]
            if os.name != "nt":
                launch_args.append("--no-sandbox")
            with pw.chromium.launch(executable_path=str(executable), headless=True, args=launch_args) as browser:
                main_captures = capture_instance(
                    browser=browser,
                    role="main",
                    meta=main_meta_before,
                    session_info=main_session,
                    screenshots_dir=screenshots_dir,
                )
                dev_captures = capture_instance(
                    browser=browser,
                    role="development",
                    meta=dev_meta_before,
                    session_info=dev_session,
                    screenshots_dir=screenshots_dir,
                )

        main_meta_after = fetch_meta(args.main_port)
        dev_meta_after = fetch_meta(args.dev_port)
        main_diff_after = seed_mod.compare_manifests(main_meta_before["manifest"], main_meta_after["manifest"])
        dev_diff_after = seed_mod.compare_manifests(dev_meta_before["manifest"], dev_meta_after["manifest"])
        main_business_mutated = not main_diff_after["equal"]
        dev_business_mutated = not dev_diff_after["equal"]

    def _is_code_stale_or_changed(before_meta: dict, after_meta: dict) -> bool:
        b_live = before_meta.get("live_git") or before_meta["git"]
        a_live = after_meta.get("live_git") or after_meta["git"]
        return bool(
            before_meta.get("restart_required")
            or after_meta.get("restart_required")
            or before_meta.get("runtime_status") == "STALE"
            or after_meta.get("runtime_status") == "STALE"
            or before_meta["git"]["sha"] != after_meta["git"]["sha"]
            or b_live.get("sha") != a_live.get("sha")
            or b_live.get("worktree_fingerprint") != a_live.get("worktree_fingerprint")
        )

    code_changed_during_capture = {
        "main": _is_code_stale_or_changed(main_meta_before, main_meta_after),
        "development": _is_code_stale_or_changed(dev_meta_before, dev_meta_after),
    }

    verdict = compute_audit_verdict(
        main_captures=main_captures,
        dev_captures=dev_captures,
        parity_before=parity_before,
        main_business_mutated=main_business_mutated,
        dev_business_mutated=dev_business_mutated,
        code_changed_during_capture=code_changed_during_capture,
    )

    report = {
        "run_id": run_id,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "verdict": verdict,
        "instances": {
            "main": {
                "git": main_meta_before["git"],
                "git_after": main_meta_after["git"],
                "admin_url": main_meta_before["admin_url"],
                "db_path": main_meta_before["db_path"],
                "outbound_socket_guard_active": main_meta_before["outbound_socket_guard_active"],
            },
            "development": {
                "git": dev_meta_before["git"],
                "git_after": dev_meta_after["git"],
                "admin_url": dev_meta_before["admin_url"],
                "db_path": dev_meta_before["db_path"],
                "outbound_socket_guard_active": dev_meta_before["outbound_socket_guard_active"],
            },
        },
        "manifest_parity_before": parity_before,
        "manifest_hashes": {
            "main": {
                "before": main_meta_before["manifest"].get("manifest_sha256", ""),
                "after": main_meta_after["manifest"].get("manifest_sha256", ""),
            },
            "development": {
                "before": dev_meta_before["manifest"].get("manifest_sha256", ""),
                "after": dev_meta_after["manifest"].get("manifest_sha256", ""),
            },
        },
        "manifest_diffs": {
            "pre_capture_parity": parity_before.get("differences", []),
            "main_during_capture": main_diff_after.get("differences", []),
            "development_during_capture": dev_diff_after.get("differences", []),
        },
        "business_data_mutated_during_capture": {
            "main": main_business_mutated,
            "development": dev_business_mutated,
        },
        "session_tables_changed_during_capture": {
            "main": main_diff_after["session_counts_changed"],
            "development": dev_diff_after["session_counts_changed"],
        },
        "session_checks": {
            "main": {
                "changed": main_diff_after["session_counts_changed"],
                "before": main_meta_before["manifest"].get("session_table_counts", {}),
                "after": main_meta_after["manifest"].get("session_table_counts", {}),
            },
            "development": {
                "changed": dev_diff_after["session_counts_changed"],
                "before": dev_meta_before["manifest"].get("session_table_counts", {}),
                "after": dev_meta_after["manifest"].get("session_table_counts", {}),
            },
        },
        "ui_findings": {
            "overflow": summarize_overflow_findings(main_captures, dev_captures),
        },
        "code_changed_during_capture": code_changed_during_capture,
        "summary": {
            "expected_per_instance": EXPECTED_CAPTURES_PER_INSTANCE,
            "main_total": len(main_captures),
            "main_passed": sum(1 for r in main_captures if r["passed"]),
            "dev_total": len(dev_captures),
            "dev_passed": sum(1 for r in dev_captures if r["passed"]),
        },
        "captures": {
            "main": main_captures,
            "development": dev_captures,
        },
    }

    report_json = report_dir / "report.json"
    report_json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    report_html = render_html_report(report, report_dir, screenshots_dir)

    print(
        json.dumps(
            {
                "run_id": run_id,
                "verdict": verdict,
                "report_json": str(report_json),
                "report_html": str(report_html),
                "summary": report["summary"],
                "manifest_equal": parity_before["equal"],
                "business_data_mutated": report["business_data_mutated_during_capture"],
                "session_tables_changed": report["session_tables_changed_during_capture"],
                "code_changed_during_capture": code_changed_during_capture,
            },
            ensure_ascii=True,
            indent=2,
        ),
        flush=True,
    )
    return 0 if verdict["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
