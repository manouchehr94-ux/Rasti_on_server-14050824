"""Regression tests for Studio V4 smoke host isolation, real Django tenant routing, and release preflight/rollback."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[3]
PLUGIN = TOOLS / "smoke.d" / "30-studio-v4.py"
SMOKE_RUNNER = TOOLS / "rastisi_smoke.py"
PROD_STUDIO_PATH = "/admin-portal/storefront-builder/r4/v4/"
PUBLIC_HOST = "rastisi.ir"
STORE_ADMIN_HOST = "store-smoke-demo.rastisi.ir"

sys.path.insert(0, str(TOOLS))
import rastisi_common as C  # noqa: E402
import rastisi_release as R  # noqa: E402


class _StubServer:
    def __init__(self, handler_cls):
        self.httpd = HTTPServer(("127.0.0.1", 0), handler_cls)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def _make_handler(status: int, body: str = "", location: str = ""):
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != PROD_STUDIO_PATH:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(status)
            if location:
                self.send_header("Location", location)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body.encode("utf-8"))

        def log_message(self, *args):
            pass

    return H


def _make_dual_host_handler(*, public_host: str, studio_host: str):
    """Simulate real Production host routing: public host answers /, /login/, /robots.txt and 404s on /admin-portal/...,
    while store admin host redirects /admin-portal/storefront-builder/r4/v4/ to central login."""
    recorded_hosts: list[tuple[str, str]] = []

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            host = (self.headers.get("Host") or "").split(":", 1)[0].lower()
            recorded_hosts.append((host, self.path))
            if self.path == PROD_STUDIO_PATH:
                if host == studio_host.lower():
                    self.send_response(302)
                    self.send_header("Location", f"https://{public_host}/login/?admin_return=signed-token-demo")
                    self.end_headers()
                    return
                self.send_response(404)
                self.end_headers()
                return
            if host != public_host.lower():
                self.send_response(404)
                self.end_headers()
                return
            if self.path == "/":
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"<html><body>RastiSi Home</body></html>")
            elif self.path in ("/login/", "/register/", "/reset-password/", "/contact/"):
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(b'<html><body><form><input name="csrfmiddlewaretoken" value="tok"></form></body></html>')
            elif self.path == "/robots.txt":
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.end_headers()
                self.wfile.write(b"User-agent: *\nDisallow:\n")
            elif self.path == "/admin/":
                self.send_response(302)
                self.send_header("Location", "/admin/login/")
                self.end_headers()
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, *args):
            pass

    return H, recorded_hosts


class StudioV4SmokeTests(unittest.TestCase):
    def _make_release(
        self,
        *,
        include_v4_workspace=True,
        include_v4_html=True,
        html_content=None,
        release_id="20261221T090517Z-8bebd7c4ed8b",
        write_release_json=True,
    ):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        root = Path(td.name)
        if write_release_json:
            (root / "release.json").write_text(json.dumps({"id": release_id}), encoding="utf-8")
        app = root / "app"
        app.mkdir()
        (app / "manage.py").write_text("#!/usr/bin/env python3\n", encoding="utf-8")
        if include_v4_workspace:
            ws = app / "apps" / "storefront_builder" / "v4_workspace.py"
            ws.parent.mkdir(parents=True)
            ws.write_text("# v4 workspace\n", encoding="utf-8")
        if include_v4_html:
            html = app / "docs" / "ui" / "RastiSi-Universal-Design-Studio-Final-V4.html"
            html.parent.mkdir(parents=True)
            content = (
                html_content
                if html_content is not None
                else ("<html><head><title>RastiSi Universal Design Studio</title></head><body>" + ("x" * 1200) + "</body></html>")
            )
            html.write_text(content, encoding="utf-8")
        return root

    def _run_plugin(
        self,
        *,
        release_dir="",
        base_url="",
        expect_release="20261221T090517Z-8bebd7c4ed8b",
        smoke_host=PUBLIC_HOST,
        studio_host=STORE_ADMIN_HOST,
    ):
        env = dict(os.environ)
        env["RELEASE_DIR"] = str(release_dir)
        env["BASE_URL"] = base_url
        env["SMOKE_HOST"] = smoke_host
        env["SMOKE_STUDIO_HOST"] = studio_host
        env["EXPECT_RELEASE"] = expect_release
        env.pop("SMOKE_STUDIO_PATH", None)
        proc = subprocess.run([sys.executable, str(PLUGIN)], env=env, capture_output=True, text=True, timeout=30)
        return proc.returncode, json.loads(proc.stdout.strip().splitlines()[-1])

    def test_legacy_release_without_v4_skips_cleanly_even_without_studio_host(self):
        rel = self._make_release(include_v4_workspace=False, include_v4_html=False)
        rc, data = self._run_plugin(release_dir=rel, studio_host="")
        self.assertEqual(rc, 0, data)
        self.assertTrue(data["ok"])
        self.assertEqual(data["checks"]["runtime_file"], "skipped_legacy_release")

    def test_missing_v4_html_fails(self):
        rel = self._make_release(include_v4_workspace=True, include_v4_html=False)
        srv = _StubServer(_make_handler(302, location=f"https://{PUBLIC_HOST}/login/?admin_return=tok"))
        self.addCleanup(srv.close)
        rc, data = self._run_plugin(release_dir=rel, base_url=srv.url)
        self.assertEqual(rc, 1)
        self.assertFalse(data["ok"])
        self.assertEqual(data["checks"]["runtime_file_exists"], "failed")

    def test_missing_or_invalid_or_public_studio_host_fails_closed(self):
        rel = self._make_release()
        srv = _StubServer(_make_handler(302, location=f"https://{PUBLIC_HOST}/login/?admin_return=tok"))
        self.addCleanup(srv.close)
        for bad_host in ("", PUBLIC_HOST, "CHANGE_ME_STORE_ADMIN_HOST", "https://store.rastisi.ir", "store.rastisi.ir:443", "bad host", "127.0.0.1", "example.org", "a.b.rastisi.ir", "localhost", "user@store.rastisi.ir"):
            with self.subTest(bad_host=bad_host):
                rc, data = self._run_plugin(release_dir=rel, base_url=srv.url, studio_host=bad_host)
                self.assertEqual(rc, 1, data)
                self.assertFalse(data["ok"])
                self.assertEqual(data["checks"]["studio_host_config"], "failed")

    def test_missing_release_dir_or_release_json_or_base_url_fails_closed(self):
        rc, data = self._run_plugin(release_dir="", base_url="http://127.0.0.1:9")
        self.assertEqual(rc, 1)
        self.assertEqual(data["checks"]["active_release_alignment"], "failed")

        rel_no_json = self._make_release(write_release_json=False)
        rc, data = self._run_plugin(release_dir=rel_no_json, base_url="http://127.0.0.1:9")
        self.assertEqual(rc, 1)
        self.assertEqual(data["checks"]["active_release_alignment"], "failed")

        rel = self._make_release()
        rc, data = self._run_plugin(release_dir=rel, base_url="")
        self.assertEqual(rc, 1)
        self.assertEqual(data["checks"]["url_resolution"], "failed")

    def test_404_and_500_and_unauthorized_redirect_fail(self):
        rel = self._make_release()
        for code in (404, 500):
            srv = _StubServer(_make_handler(code))
            self.addCleanup(srv.close)
            rc, data = self._run_plugin(release_dir=rel, base_url=srv.url)
            self.assertEqual(rc, 1)
            self.assertFalse(data["ok"])

        # B02: non-standard port, unencrypted HTTP in prod, similar invalid path, userinfo,
        # external host, protocol-relative, and malformed URLs must all be rejected.
        bad_locations = (
            "https://evil.example/login/",
            f"https://{PUBLIC_HOST}:444/login/?admin_return=tok",
            f"http://{PUBLIC_HOST}/login/?admin_return=tok",
            f"https://{PUBLIC_HOST}/some/login/unrelated",
            f"https://{PUBLIC_HOST}/login/extra",
            f"https://user:pass@{PUBLIC_HOST}/login/?admin_return=tok",
            f"//{PUBLIC_HOST}/login/",
            f"https://{PUBLIC_HOST}:notaport/login/",
            f"https://{STORE_ADMIN_HOST}/login/?admin_return=tok",
        )
        for loc in bad_locations:
            with self.subTest(bad_location=loc):
                srv_bad = _StubServer(_make_handler(302, location=loc))
                self.addCleanup(srv_bad.close)
                rc, data = self._run_plugin(release_dir=rel, base_url=srv_bad.url)
                self.assertEqual(rc, 1, f"Expected failure for {loc!r}, got {data}")
                self.assertFalse(data["ok"])
                self.assertEqual(data["checks"]["url_resolution"], "unexpected_redirect_302")

    def test_local_test_http_redirect_allowed_only_for_local_domains_and_valid_ports(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("studio_v4_local_check", str(PLUGIN))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        # Production hosts: HTTPS only on default/443, exact paths only
        self.assertTrue(mod._is_valid_auth_redirect(
            f"https://{PUBLIC_HOST}/login/?admin_return=signed",
            studio_host=STORE_ADMIN_HOST, public_host=PUBLIC_HOST, base_url="http://127.0.0.1:18082",
        ))
        self.assertTrue(mod._is_valid_auth_redirect(
            f"https://{STORE_ADMIN_HOST}/admin-portal/login/?next=/admin-portal/",
            studio_host=STORE_ADMIN_HOST, public_host=PUBLIC_HOST, base_url="http://127.0.0.1:18082",
        ))
        self.assertFalse(mod._is_valid_auth_redirect(
            f"http://{PUBLIC_HOST}/login/?admin_return=signed",
            studio_host=STORE_ADMIN_HOST, public_host=PUBLIC_HOST, base_url="http://127.0.0.1:18082",
        ))

        # Local .localhost/.test domains with loopback BASE_URL allow local HTTP on default or BASE_URL port
        self.assertTrue(mod._is_valid_auth_redirect(
            "http://rastisi.localhost/login/?admin_return=signed",
            studio_host="shop-0.rastisi.localhost", public_host="rastisi.localhost", base_url="http://127.0.0.1:18992",
        ))
        self.assertTrue(mod._is_valid_auth_redirect(
            "http://rastisi.localhost:18992/login/?admin_return=signed",
            studio_host="shop-0.rastisi.localhost", public_host="rastisi.localhost", base_url="http://127.0.0.1:18992",
        ))
        # Even in local test mode, unauthorized port 444 and unrelated path are rejected
        self.assertFalse(mod._is_valid_auth_redirect(
            "http://rastisi.localhost:444/login/?admin_return=signed",
            studio_host="shop-0.rastisi.localhost", public_host="rastisi.localhost", base_url="http://127.0.0.1:18992",
        ))
        self.assertFalse(mod._is_valid_auth_redirect(
            "http://rastisi.localhost/some/login/unrelated",
            studio_host="shop-0.rastisi.localhost", public_host="rastisi.localhost", base_url="http://127.0.0.1:18992",
        ))

    def test_login_redirect_passes_url_resolution_without_claiming_authenticated_render(self):
        rel = self._make_release()
        srv = _StubServer(_make_handler(302, location=f"https://{PUBLIC_HOST}/login/?admin_return=signed-tok"))
        self.addCleanup(srv.close)
        rc, data = self._run_plugin(release_dir=rel, base_url=srv.url)
        self.assertEqual(rc, 0, data)
        self.assertTrue(data["ok"])
        self.assertEqual(data["checks"]["url_resolution"], "auth_gated_redirect")
        self.assertFalse(data["studio_authenticated_verified"])

    def test_unauthenticated_200_on_admin_portal_fails_closed(self):
        rel = self._make_release()
        srv = _StubServer(_make_handler(200, body="<html><body>Public page</body></html>"))
        self.addCleanup(srv.close)
        rc, data = self._run_plugin(release_dir=rel, base_url=srv.url)
        self.assertEqual(rc, 1)
        self.assertFalse(data["ok"])
        self.assertEqual(data["checks"]["url_resolution"], "failed_unauthenticated_200")
        self.assertFalse(data["studio_authenticated_verified"])

    def test_dual_host_routing_end_to_end_via_rastisi_smoke_runner(self):
        """Public host serves public pages & 404s Studio; store admin host serves Studio login redirect."""
        rel = self._make_release()
        handler_cls, recorded = _make_dual_host_handler(public_host=PUBLIC_HOST, studio_host=STORE_ADMIN_HOST)
        srv = _StubServer(handler_cls)
        self.addCleanup(srv.close)

        proc = subprocess.run(
            [
                sys.executable,
                str(SMOKE_RUNNER),
                "--base-url",
                srv.url,
                "--host",
                PUBLIC_HOST,
                "--studio-host",
                STORE_ADMIN_HOST,
                "--release-dir",
                str(rel / "app"),
                "--expect-release",
                "20261221T090517Z-8bebd7c4ed8b",
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        data = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(proc.returncode, 0, data)
        self.assertTrue(data["ok"], data)
        self.assertIn((PUBLIC_HOST, "/"), recorded)
        self.assertIn((PUBLIC_HOST, "/login/"), recorded)
        self.assertIn((STORE_ADMIN_HOST, PROD_STUDIO_PATH), recorded)
        self.assertNotIn((PUBLIC_HOST, PROD_STUDIO_PATH), recorded)


class ReleaseEngineStudioHostPreflightAndRollbackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.releases = self.base / "releases"
        self.releases.mkdir()

    def _make_v4_release(self, rel_id: str, sha: str):
        d = self.releases / rel_id
        (d / "app" / "apps" / "storefront_builder").mkdir(parents=True)
        (d / "app" / "manage.py").write_text("#!/usr/bin/env python3\n", encoding="utf-8")
        (d / "app" / "apps" / "storefront_builder" / "v4_workspace.py").write_text("# v4\n", encoding="utf-8")
        (d / "release.json").write_text(json.dumps({"id": rel_id, "sha": sha, "migration_report": {"level": "NONE"}}), encoding="utf-8")
        return d

    def _make_cfg(self, *, smoke_host=PUBLIC_HOST, studio_smoke_host=STORE_ADMIN_HOST):
        vals = {
            "base_dir": str(self.base),
            "app_user": "rastisi",
            "service": "rastisi.service",
            "env_file": str(self.base / "app.env"),
            "port": "18082",
            "app_runner": "python3 rastisi_app_task.py",
            "systemctl": "systemctl",
            "jobs_follow_current": "true",
            "edge_probe_enabled": "false",
            "smoke_host": smoke_host,
            "studio_smoke_host": studio_smoke_host,
        }
        return types.SimpleNamespace(
            base=self.base,
            releases=self.releases,
            venvs=self.base / "venvs",
            staging=self.base / "staging",
            current_link=self.base / "current",
            state=self.base / "state",
            get=lambda k, d=None: vals.get(k) if vals.get(k) not in (None, "") else d,
            int=lambda k, d=0: int(vals.get(k, d)),
        )

    def test_preflight_rejects_missing_or_public_studio_smoke_host_before_migration_or_switch(self):
        rel_id = "20261221T205615Z-a9e31960a520"
        self._make_v4_release(rel_id, "a" * 40)
        st = types.SimpleNamespace(incident=lambda: None, in_progress_file=self.base / "in_progress.json")
        app_calls = []
        runner = types.SimpleNamespace(
            say=lambda *a, **kw: None,
            tool=types.SimpleNamespace(app=lambda *a, **kw: (app_calls.append(a), (True, {"ok": True}))[1]),
        )

        for bad_studio in ("", PUBLIC_HOST, "https://store-x.rastisi.ir", "127.0.0.1", "example.org"):
            cfg = self._make_cfg(studio_smoke_host=bad_studio)
            with self.assertRaises(R.Abort) as ctx:
                R.preflight(cfg, st, runner, rel_id, {"id": rel_id}, types.SimpleNamespace())
            self.assertEqual(ctx.exception.code, C.EXIT_POLICY)
            self.assertIn("studio_smoke_host", str(ctx.exception))
        # Rejected before even calling app envcheck/check/healthcheck/migrate!
        self.assertEqual(app_calls, [])

        # Valid studio_smoke_host passes preflight and invokes real tenant studio-host-check
        cfg_ok = self._make_cfg(studio_smoke_host=STORE_ADMIN_HOST)
        R.preflight(cfg_ok, st, runner, rel_id, {"id": rel_id}, types.SimpleNamespace())
        self.assertTrue(any(call[0] == "healthcheck" for call in app_calls))
        self.assertTrue(any(call[0] == "studio-host-check" for call in app_calls))

    def test_preflight_rejects_syntactically_valid_nonexistent_store_before_migration_or_switch(self):
        """B01 regression: nonexistent-store.rastisi.ir has valid syntax but must stop preflight before migrate/switch."""
        active_id = "20261221T090517Z-8bebd7c4ed8b"
        target_id = "20261221T205615Z-a9e31960a520"
        self._make_v4_release(active_id, "8" * 40)
        self._make_v4_release(target_id, "a" * 40)
        (self.base / "current").symlink_to(self.releases / active_id)

        st = types.SimpleNamespace(incident=lambda: None, in_progress_file=self.base / "in_progress.json")
        nonexistent = f"nonexistent-store.{PUBLIC_HOST}"
        cfg = self._make_cfg(studio_smoke_host=nonexistent)
        calls = []

        def fake_app(*a, **kw):
            calls.append(a)
            if a[0] == "studio-host-check":
                return False, {"ok": False, "error": f"studio_smoke_host {nonexistent!r} does not resolve to an active non-internal store"}
            return True, {"ok": True}

        runner = types.SimpleNamespace(
            say=lambda *a, **kw: None,
            tool=types.SimpleNamespace(app=fake_app, service_active=lambda: True),
        )
        with self.assertRaises(R.Abort) as ctx:
            R.preflight(cfg, st, runner, target_id, {"id": target_id}, types.SimpleNamespace())
        self.assertEqual(ctx.exception.code, C.EXIT_POLICY)
        self.assertIn("nonexistent-store", str(ctx.exception))
        self.assertTrue(any(c[0] == "studio-host-check" for c in calls))
        self.assertFalse(any(c[0] in ("migrate", "migrate-plan", "publish-static") for c in calls))

    def test_preflight_verifies_active_v4_studio_route_read_only_before_migration_or_switch(self):
        """When active release has Studio V4, preflight runs read-only HTTP route check on active release too."""
        active_id = "20261221T090517Z-8bebd7c4ed8b"
        target_id = "20261221T205615Z-a9e31960a520"
        self._make_v4_release(active_id, "8" * 40)
        self._make_v4_release(target_id, "a" * 40)
        (self.base / "current").symlink_to(self.releases / active_id)

        st = types.SimpleNamespace(incident=lambda: None, in_progress_file=self.base / "in_progress.json")
        cfg = self._make_cfg(studio_smoke_host=STORE_ADMIN_HOST)
        calls = []

        def fake_app(*a, **kw):
            calls.append(a)
            if a[0] == "studio-host-check" and "--base-url" in a:
                return False, {"ok": False, "failures": ["Studio route returned 404"]}
            return True, {"ok": True}

        runner = types.SimpleNamespace(
            say=lambda *a, **kw: None,
            tool=types.SimpleNamespace(app=fake_app, service_active=lambda: True),
        )
        with self.assertRaises(R.Abort) as ctx:
            R.preflight(cfg, st, runner, target_id, {"id": target_id}, types.SimpleNamespace())
        self.assertEqual(ctx.exception.code, C.EXIT_POLICY)
        self.assertIn("404", str(ctx.exception))
        live_checks = [c for c in calls if c[0] == "studio-host-check" and "--base-url" in c]
        self.assertEqual(len(live_checks), 1)
        self.assertIn(active_id, live_checks[0])

    def test_verify_release_forwards_both_public_host_and_studio_host(self):
        cfg = self._make_cfg(smoke_host=PUBLIC_HOST, studio_smoke_host=STORE_ADMIN_HOST)
        captured = []

        def fake_app(*args, **kwargs):
            captured.append(args)
            return True, {"ok": True}

        runner = types.SimpleNamespace(
            tool=types.SimpleNamespace(service_active=lambda: True, app=fake_app),
        )
        ok, _ = R.verify_release(cfg, runner, "20261221T205615Z-a9e31960a520", 10)
        self.assertTrue(ok)
        smoke_call = next(c for c in captured if c[0] == "smoke")
        self.assertIn("--host", smoke_call)
        self.assertEqual(smoke_call[smoke_call.index("--host") + 1], PUBLIC_HOST)
        self.assertIn("--studio-host", smoke_call)
        self.assertEqual(smoke_call[smoke_call.index("--studio-host") + 1], STORE_ADMIN_HOST)

    def test_rollback_to_previous_v4_release_enforces_and_passes_with_valid_studio_host(self):
        prev_id = "20261221T090517Z-8bebd7c4ed8b"
        cur_id = "20261221T205615Z-a9e31960a520"
        self._make_v4_release(prev_id, "8" * 40)
        self._make_v4_release(cur_id, "a" * 40)
        (self.base / "state").mkdir()
        (self.base / "current").symlink_to(self.releases / cur_id)

        # Missing studio_smoke_host must fail closed BEFORE switching symlink
        cfg_bad = self._make_cfg(studio_smoke_host="")
        st_bad = R.State(cfg_bad)
        st_bad.set_active(current=cur_id, previous=prev_id, sha="a" * 40, rollback_safe_to_previous=True)
        args = types.SimpleNamespace(to="previous", unsafe_ack="", ignore_incident=False, run_id="", actor="")
        with mock.patch.object(R, "check_offline_maintenance"), \
             mock.patch.object(R, "restore_link") as m_restore:
            rc_bad = R.cmd_rollback(cfg_bad, args)
            self.assertEqual(rc_bad, C.EXIT_POLICY)
            m_restore.assert_not_called()

        # Valid studio_smoke_host allows rollback and passes verification with studio_host
        cfg_ok = self._make_cfg(studio_smoke_host=STORE_ADMIN_HOST)
        captured_smoke = []

        def fake_app(*a, **kw):
            if a[0] == "smoke":
                captured_smoke.append(a)
            return True, {"ok": True}

        with mock.patch.object(R, "check_offline_maintenance"), \
             mock.patch.object(R, "restore_link", return_value=True), \
             mock.patch.object(R, "Runner") as m_runner_cls:
            m_runner = types.SimpleNamespace(
                say=lambda *a, **kw: None,
                finish=lambda code, *a, **kw: code,
                tool=types.SimpleNamespace(service_active=lambda: True, app=fake_app),
            )
            m_runner_cls.return_value = m_runner
            rc = R.cmd_rollback(cfg_ok, args)
        self.assertEqual(rc, C.EXIT_OK)
        self.assertTrue(captured_smoke)
        self.assertIn("--studio-host", captured_smoke[0])
        self.assertEqual(captured_smoke[0][captured_smoke[0].index("--studio-host") + 1], STORE_ADMIN_HOST)



if __name__ == "__main__":
    unittest.main()
