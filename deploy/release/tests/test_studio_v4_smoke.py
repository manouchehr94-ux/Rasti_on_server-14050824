import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
PLUGIN = TOOLS / "smoke.d" / "30-studio-v4.py"
CONTROLLER = TOOLS / "offline_controls" / "maintenance_controller.py"


class _StudioStubHandler(http.server.BaseHTTPRequestHandler):
    mode = "login_redirect"

    def do_GET(self):  # noqa: N802
        if self.mode == "404":
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b"Not Found")
        elif self.mode == "500":
            self.send_response(500)
            self.end_headers()
            self.wfile.write(b"Server Error")
        elif self.mode == "auth_ok":
            if "sessionid=valid" in (self.headers.get("Cookie") or ""):
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"<!DOCTYPE html><html lang='fa'><body>RastiSi Universal Design Studio</body></html>")
            else:
                self.send_response(302)
                self.send_header("Location", "/login/?next=/dashboard/storefront-builder/r4/v4/")
                self.end_headers()
        else:
            self.send_response(302)
            self.send_header("Location", "/login/?next=/dashboard/storefront-builder/r4/v4/")
            self.end_headers()

    def log_message(self, *args):
        return


class StudioV4SmokeAndControllerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _StudioStubHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def _run_plugin(self, release_dir: Path, *, mode: str = "login_redirect", cookie: str = "", expect_release: str = ""):
        _StudioStubHandler.mode = mode
        env = dict(
            os.environ,
            BASE_URL=f"http://127.0.0.1:{self.port}",
            SMOKE_HOST="rastisi.ir",
            RELEASE_DIR=str(release_dir),
            EXPECT_RELEASE=expect_release,
            SMOKE_STUDIO_COOKIE=cookie,
        )
        proc = subprocess.run([sys.executable, str(PLUGIN)], env=env, capture_output=True, text=True, timeout=30)
        return proc.returncode, json.loads(proc.stdout.strip().splitlines()[-1])

    def _make_release(self, root: Path, *, with_v4_code=True, with_html=True, html_body=None, rel_id="20261221T090517Z-8bebd7c4ed8b"):
        app = root / "app"
        (app / "apps" / "storefront_builder").mkdir(parents=True, exist_ok=True)
        (app / "manage.py").write_text("# manage\n", encoding="utf-8")
        (root / "release.json").write_text(json.dumps({"id": rel_id}), encoding="utf-8")
        if with_v4_code:
            (app / "apps" / "storefront_builder" / "v4_workspace.py").write_text("# v4\n", encoding="utf-8")
        if with_html:
            html_path = app / "docs" / "ui" / "RastiSi-Universal-Design-Studio-Final-V4.html"
            html_path.parent.mkdir(parents=True, exist_ok=True)
            body = html_body if html_body is not None else ("<!DOCTYPE html><html><title>RastiSi Universal Design Studio</title>" + (" " * 1200) + "</html>")
            html_path.write_text(body, encoding="utf-8")
        return app

    def test_maintenance_controller_imports_cleanly_under_python_isolated_mode(self):
        proc = subprocess.run([sys.executable, "-I", str(CONTROLLER), "--help"], capture_output=True, text=True, timeout=15)
        self.assertNotIn("ModuleNotFoundError", proc.stderr)
        self.assertNotIn("ImportError", proc.stderr)

    def test_legacy_release_without_v4_skips_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = self._make_release(Path(tmp), with_v4_code=False, with_html=False)
            rc, data = self._run_plugin(app)
            self.assertEqual(rc, 0)
            self.assertTrue(data["ok"])
            self.assertEqual(data["checks"]["runtime_file"], "skipped_legacy_release")

    def test_missing_v4_html_fails_smoke(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = self._make_release(Path(tmp), with_v4_code=True, with_html=False)
            rc, data = self._run_plugin(app)
            self.assertEqual(rc, 1)
            self.assertFalse(data["ok"])
            self.assertEqual(data["checks"]["runtime_file_exists"], "failed")

    def test_corrupt_v4_html_fails_smoke(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = self._make_release(Path(tmp), with_v4_code=True, with_html=True, html_body="short")
            rc, data = self._run_plugin(app)
            self.assertEqual(rc, 1)
            self.assertFalse(data["ok"])
            self.assertEqual(data["checks"]["runtime_file_content"], "failed")

    def test_studio_404_fails_smoke(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = self._make_release(Path(tmp))
            rc, data = self._run_plugin(app, mode="404")
            self.assertEqual(rc, 1)
            self.assertFalse(data["ok"])
            self.assertEqual(data["checks"]["url_resolution"], "failed")

    def test_login_redirect_does_not_claim_authenticated_studio_render(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = self._make_release(Path(tmp))
            rc, data = self._run_plugin(app, mode="login_redirect")
            self.assertEqual(rc, 0)
            self.assertTrue(data["ok"])
            self.assertEqual(data["checks"]["url_resolution"], "auth_gated_redirect")
            self.assertFalse(data["studio_authenticated_verified"])

    def test_authenticated_isolated_check_verifies_200_studio(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = self._make_release(Path(tmp))
            rc, data = self._run_plugin(app, mode="auth_ok", cookie="sessionid=valid", expect_release="20261221T090517Z-8bebd7c4ed8b")
            self.assertEqual(rc, 0)
            self.assertTrue(data["ok"])
            self.assertTrue(data["studio_authenticated_verified"])
            self.assertEqual(data["checks"]["active_release_alignment"], "passed")

    def test_mismatched_active_release_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = self._make_release(Path(tmp), rel_id="20261221T090517Z-8bebd7c4ed8b")
            rc, data = self._run_plugin(app, expect_release="20261221T100000Z-aaaaaaaaaaaa")
            self.assertEqual(rc, 1)
            self.assertFalse(data["ok"])
            self.assertEqual(data["checks"]["active_release_alignment"], "failed")


if __name__ == "__main__":
    unittest.main()
