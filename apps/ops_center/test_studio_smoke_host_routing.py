"""Real Django tenant routing & active-store verification tests for Studio V4 smoke host isolation.

Discovered and executed automatically by CI's ``tests-fast`` tier (``apps.ops_center``
in ``tools/ci/tiers.json``) on every non-docs run — never skipped under plain unittest.
"""

from __future__ import annotations

import http.server
import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from django.db import connection
from django.test import Client, TestCase, TransactionTestCase, override_settings

from apps.stores.models import Store
from apps.stores.resolution import resolve_store_for_admin_host

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "deploy" / "release"
PLUGIN_PATH = TOOLS_DIR / "smoke.d" / "30-studio-v4.py"
APP_TASK_PATH = TOOLS_DIR / "rastisi_app_task.py"


def _load_studio_plugin():
    spec = importlib.util.spec_from_file_location("studio_v4_smoke_plugin_ci", str(PLUGIN_PATH))
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


class _LocalStubServer:
    def __init__(self, status: int, location: str = ""):
        class _Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(status)
                if location:
                    self.send_header("Location", location)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *args):
                pass

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.port = self.srv.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class RealDjangoTenantStudioRoutingTests(TestCase):
    """Verify real Django tenant middleware, admin resolver, auth redirect, and real studio-host-check CLI."""

    def setUp(self):
        self.public_host = "rastisi.test"
        self.active_sub = "smoke-shop-01"
        self.closed_sub = "smoke-shop-closed"
        self.active_host = f"{self.active_sub}.{self.public_host}"
        self.closed_host = f"{self.closed_sub}.{self.public_host}"
        self.nonexistent_host = f"nonexistent-store.{self.public_host}"

        self.active_store = Store.objects.create(
            name="Smoke Active Store",
            slug="smoke-active-store-v4",
            admin_subdomain=self.active_sub,
            status=Store.Status.ACTIVE,
        )
        self.closed_store = Store.objects.create(
            name="Smoke Closed Store",
            slug="smoke-closed-store-v4",
            admin_subdomain=self.closed_sub,
            status=Store.Status.CLOSED,
        )

    def test_public_host_returns_404_and_active_store_admin_host_returns_valid_central_login_redirect(self):
        studio_mod = _load_studio_plugin()
        with override_settings(
            ALLOWED_HOSTS=[self.public_host, f".{self.public_host}", "testserver"],
            RASTISI_PLATFORM_PRIMARY_HOST=self.public_host,
            RASTISI_ADMIN_DOMAIN_SUFFIX=self.public_host,
        ):
            client = Client()
            pub_resp = client.get(
                "/admin-portal/storefront-builder/r4/v4/",
                HTTP_HOST=self.public_host,
                HTTP_X_FORWARDED_PROTO="https",
                secure=True,
            )
            self.assertEqual(pub_resp.status_code, 404)

            store_resp = client.get(
                "/admin-portal/storefront-builder/r4/v4/",
                HTTP_HOST=self.active_host,
                HTTP_X_FORWARDED_PROTO="https",
                secure=True,
            )
            self.assertEqual(store_resp.status_code, 302)
            location = store_resp["Location"]
            self.assertTrue(
                location.startswith(f"https://{self.public_host}/login/?admin_return="),
                f"Unexpected redirect Location: {location!r}",
            )
            self.assertTrue(
                studio_mod._is_valid_auth_redirect(
                    location,
                    studio_host=self.active_host,
                    public_host=self.public_host,
                ),
                f"30-studio-v4 rejected real Django auth redirect: {location!r}",
            )

    def test_nonexistent_and_closed_store_hosts_fail_tenant_resolution_and_return_404(self):
        with override_settings(
            ALLOWED_HOSTS=[self.public_host, f".{self.public_host}", "example.org", "testserver"],
            RASTISI_PLATFORM_PRIMARY_HOST=self.public_host,
            RASTISI_ADMIN_DOMAIN_SUFFIX=self.public_host,
        ):
            self.assertEqual(resolve_store_for_admin_host(self.active_host), self.active_store)
            self.assertIsNone(resolve_store_for_admin_host(self.nonexistent_host))
            self.assertIsNone(resolve_store_for_admin_host(self.closed_host))
            self.assertIsNone(resolve_store_for_admin_host("example.org"))
            self.assertIsNone(resolve_store_for_admin_host("127.0.0.1"))

            client = Client()
            for bad_host in (self.nonexistent_host, self.closed_host, "example.org"):
                resp = client.get(
                    "/admin-portal/storefront-builder/r4/v4/",
                    HTTP_HOST=bad_host,
                    HTTP_X_FORWARDED_PROTO="https",
                    secure=True,
                )
                self.assertEqual(resp.status_code, 404, f"Expected 404 for {bad_host}")



class StudioHostCheckEndToEndTests(TransactionTestCase):
    """End-to-end execution of rastisi_app_task.py studio-host-check against committed Django SQLite DB."""

    def setUp(self):
        self.public_host = "rastisi.test"
        self.active_sub = "smoke-shop-e2e"
        self.closed_sub = "smoke-shop-e2e-closed"
        self.active_host = f"{self.active_sub}.{self.public_host}"
        self.closed_host = f"{self.closed_sub}.{self.public_host}"
        self.nonexistent_host = f"nonexistent-store.{self.public_host}"

        self.active_store = Store.objects.create(
            name="Smoke Active Store E2E",
            slug="smoke-active-store-e2e-v4",
            admin_subdomain=self.active_sub,
            status=Store.Status.ACTIVE,
        )
        self.closed_store = Store.objects.create(
            name="Smoke Closed Store E2E",
            slug="smoke-closed-store-e2e-v4",
            admin_subdomain=self.closed_sub,
            status=Store.Status.CLOSED,
        )

    def test_real_rastisi_app_task_studio_host_check_end_to_end_with_django_db_and_ctx_run(self):
        """Exercise the real rastisi_app_task.py studio-host-check CLI, real _STUDIO_HOST_TENANT_SCRIPT,
        JSON serialization of str(store.pk), and real ctx.run(..., extra_env=...) invoking 30-studio-v4.py."""
        if connection.vendor != "sqlite":
            self.skipTest("SQLite backup snapshot helper applies to fast SQLite tier")

        with tempfile.TemporaryDirectory(prefix="rastisi-studio-host-e2e-") as td:
            root = Path(td)
            # Snapshot the live migrated Django SQLite database (with active_store & closed_store)
            db_file = root / "snapshot.sqlite3"
            connection.ensure_connection()
            dst_conn = sqlite3.connect(str(db_file))
            try:
                connection.connection.backup(dst_conn)
            finally:
                dst_conn.close()

            # Write isolated settings module pointing to the snapshotted SQLite DB
            settings_dir = root / "cfgmod"
            settings_dir.mkdir()
            (settings_dir / "studio_check_settings.py").write_text(
                "\n".join([
                    "from shop_core.settings import *",
                    f"DATABASES['default']['NAME'] = {str(db_file)!r}",
                    f"ALLOWED_HOSTS = [{self.public_host!r}, {('.' + self.public_host)!r}, '127.0.0.1', 'localhost']",
                    f"RASTISI_PLATFORM_PRIMARY_HOST = {self.public_host!r}",
                    f"RASTISI_ADMIN_DOMAIN_SUFFIX = {self.public_host!r}",
                ]) + "\n",
                encoding="utf-8",
            )

            # Build real release layout for rastisi_app_task.py
            rel_id = "20261221T090517Z-8bebd7c4ed8b"
            base_dir = root / "srv"
            rel_dir = base_dir / "releases" / rel_id
            (rel_dir / "venv" / "bin").mkdir(parents=True)
            (rel_dir / "app").symlink_to(REPO_ROOT)
            (rel_dir / "venv" / "bin" / "python").symlink_to(sys.executable)

            app_env = root / "app.env"
            app_env.write_text(
                "\n".join([
                    "DJANGO_SETTINGS_MODULE=studio_check_settings",
                    f"PYTHONPATH={os.pathsep.join([str(settings_dir), str(REPO_ROOT)] + [p for p in sys.path if p])}",
                ]) + "\n",
                encoding="utf-8",
            )
            deploy_conf = root / "deploy.conf"
            deploy_conf.write_text(
                "\n".join([
                    "[rastisi]",
                    f"base_dir = {base_dir}",
                    "app_user = tester",
                    "service = rastisi-test.service",
                    f"env_file = {app_env}",
                    "port = 18082",
                    f"smoke_host = {self.public_host}",
                    f"studio_smoke_host = {self.active_host}",
                ]) + "\n",
                encoding="utf-8",
            )

            env = dict(os.environ, RASTISI_DEPLOY_CONF=str(deploy_conf), PYTHONDONTWRITEBYTECODE="1")

            def run_task(*extra_args):
                proc = subprocess.run(
                    [sys.executable, str(APP_TASK_PATH), "studio-host-check", "--release", rel_id, *extra_args],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                return proc.returncode, json.loads(proc.stdout.strip().splitlines()[-1]), proc.stderr

            # 1. Valid active store succeeds with JSON-serialized string store_id
            rc, data, err = run_task("--host", self.public_host, "--studio-host", self.active_host)
            self.assertEqual(rc, 0, f"stderr={err} data={data}")
            self.assertTrue(data["ok"], data)
            self.assertEqual(data["studio_host"], self.active_host)
            self.assertEqual(data["store_id"], str(self.active_store.pk))
            self.assertIsInstance(data["store_id"], str)
            self.assertEqual(data["admin_subdomain"], self.active_sub)

            # 2. Valid active store + real --base-url exercises ctx.run(..., extra_env=...) -> 30-studio-v4.py
            ok_srv = _LocalStubServer(302, location=f"https://{self.public_host}/login/?admin_return=signed-tok")
            self.addCleanup(ok_srv.close)
            rc_live, data_live, err_live = run_task(
                "--host", self.public_host, "--studio-host", self.active_host, "--base-url", ok_srv.url,
            )
            self.assertEqual(rc_live, 0, f"stderr={err_live} data={data_live}")
            self.assertTrue(data_live["ok"], data_live)

            # 3. Active store with 404 on live route fails closed via ctx.run(..., extra_env=...)
            bad_srv = _LocalStubServer(404)
            self.addCleanup(bad_srv.close)
            rc_404, data_404, _ = run_task(
                "--host", self.public_host, "--studio-host", self.active_host, "--base-url", bad_srv.url,
            )
            self.assertEqual(rc_404, 1, data_404)
            self.assertFalse(data_404["ok"])

            # 4. Nonexistent store & closed store fail closed in real Django tenant check
            for bad_host in (self.nonexistent_host, self.closed_host):
                rc_bad, data_bad, _ = run_task("--host", self.public_host, "--studio-host", bad_host)
                self.assertEqual(rc_bad, 1, f"Expected failure for {bad_host}, got {data_bad}")
                self.assertFalse(data_bad["ok"])
