"""Unit tests for deploy/release/smoke.d/30-studio-v4.py."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest

TOOLS = Path(__file__).resolve().parents[1]
PLUGIN = TOOLS / "smoke.d" / "30-studio-v4.py"
PROD_STUDIO_PATH = "/admin-portal/storefront-builder/r4/v4/"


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


class StudioV4SmokeTests(unittest.TestCase):
    def _make_release(self, *, include_v4_workspace=True, include_v4_html=True, html_content=None, release_id="20261221T090517Z-8bebd7c4ed8b", write_release_json=True):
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
            content = html_content if html_content is not None else ("<html><head><title>RastiSi Universal Design Studio</title></head><body>" + ("x" * 1200) + "</body></html>")
            html.write_text(content, encoding="utf-8")
        return root

    def _run_plugin(self, *, release_dir="", base_url="", expect_release="20261221T090517Z-8bebd7c4ed8b"):
        env = dict(os.environ)
        env["RELEASE_DIR"] = str(release_dir)
        env["BASE_URL"] = base_url
        env["SMOKE_HOST"] = "rastisi.ir"
        env["EXPECT_RELEASE"] = expect_release
        env.pop("SMOKE_STUDIO_PATH", None)
        proc = subprocess.run([sys.executable, str(PLUGIN)], env=env, capture_output=True, text=True, timeout=30)
        return proc.returncode, json.loads(proc.stdout.strip().splitlines()[-1])

    def test_legacy_release_without_v4_skips_cleanly(self):
        rel = self._make_release(include_v4_workspace=False, include_v4_html=False)
        rc, data = self._run_plugin(release_dir=rel)
        self.assertEqual(rc, 0, data)
        self.assertTrue(data["ok"])
        self.assertEqual(data["checks"]["runtime_file"], "skipped_legacy_release")

    def test_missing_v4_html_fails(self):
        rel = self._make_release(include_v4_workspace=True, include_v4_html=False)
        srv = _StubServer(_make_handler(302, location="/login/?next=/admin-portal/storefront-builder/r4/v4/"))
        self.addCleanup(srv.close)
        rc, data = self._run_plugin(release_dir=rel, base_url=srv.url)
        self.assertEqual(rc, 1)
        self.assertFalse(data["ok"])
        self.assertEqual(data["checks"]["runtime_file_exists"], "failed")

    def test_missing_release_dir_or_release_json_or_base_url_fails_closed(self):
        # Missing RELEASE_DIR while EXPECT_RELEASE is set
        rc, data = self._run_plugin(release_dir="", base_url="http://127.0.0.1:9")
        self.assertEqual(rc, 1)
        self.assertEqual(data["checks"]["active_release_alignment"], "failed")

        # Missing release.json
        rel_no_json = self._make_release(write_release_json=False)
        rc, data = self._run_plugin(release_dir=rel_no_json, base_url="http://127.0.0.1:9")
        self.assertEqual(rc, 1)
        self.assertEqual(data["checks"]["active_release_alignment"], "failed")

        # Missing BASE_URL when V4 is present
        rel = self._make_release()
        rc, data = self._run_plugin(release_dir=rel, base_url="")
        self.assertEqual(rc, 1)
        self.assertEqual(data["checks"]["url_resolution"], "failed")

    def test_404_and_500_fail(self):
        rel = self._make_release()
        for code in (404, 500):
            srv = _StubServer(_make_handler(code))
            self.addCleanup(srv.close)
            rc, data = self._run_plugin(release_dir=rel, base_url=srv.url)
            self.assertEqual(rc, 1)
            self.assertFalse(data["ok"])

    def test_login_redirect_passes_url_resolution_without_claiming_authenticated_render(self):
        rel = self._make_release()
        srv = _StubServer(_make_handler(302, location="/login/?next=/admin-portal/storefront-builder/r4/v4/"))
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


if __name__ == "__main__":
    unittest.main()
