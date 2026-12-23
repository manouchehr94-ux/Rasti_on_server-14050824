"""Unit and integration tests for Mission 01 Store Admin Dual Preview (F01..F08 + A01..A07).

Run from repository root:
    python -m unittest tools/rasti_preview/tests/test_store_admin_preview.py -v
"""

from __future__ import annotations

import http.client
import importlib.util
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.parse import urlencode, urlsplit

REPO_ROOT = Path(__file__).resolve().parents[3]
TOOLS_DIR = REPO_ROOT / "tools" / "rasti_preview"
PREVIEW_SCRIPT = TOOLS_DIR / "store_admin_preview.py"
AUDIT_SCRIPT = TOOLS_DIR / "store_admin_audit.py"
SEED_SCRIPT = TOOLS_DIR / "store_admin_seed.py"
PS_SCRIPT = TOOLS_DIR / "Invoke-StoreAdminPreview.ps1"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load module from {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class TestF02BrowserAllowlist(unittest.TestCase):
    """F02: Exact scheme/hostname/port allowlist with urlsplit; reject spoofed hosts."""

    def setUp(self) -> None:
        self.audit = _load_module("_test_audit_f02", AUDIT_SCRIPT)
        self.allowed_hosts = {
            "main-admin.rastisi.localhost",
            "main-shop.localhost",
            "rastisi.localhost",
            "127.0.0.1",
            "localhost",
        }
        self.allowed_ports = {8101}

    def test_allows_exact_local_urls(self):
        valid_urls = [
            "http://main-admin.rastisi.localhost:8101/admin-portal/",
            "http://rastisi.localhost:8101/login/",
            "http://127.0.0.1:8101/static/dashboard/app.js",
            "http://localhost:8101/media/demo.png",
            "data:image/png;base64,iVBORw0KGgo=",
            "blob:http://main-admin.rastisi.localhost:8101/abc-123",
            "about:blank",
            "about:srcdoc",
        ]
        for url in valid_urls:
            with self.subTest(url=url):
                self.assertTrue(
                    self.audit.is_allowed_local_url(
                        url,
                        allowed_hosts=self.allowed_hosts,
                        allowed_ports=self.allowed_ports,
                    )
                )

    def test_blocks_spoofed_and_external_urls(self):
        invalid_urls = [
            "http://localhost.example.invalid:8101/admin-portal/",
            "http://127.0.0.1.evil.test:8101/",
            "http://main-admin.rastisi.localhost.evil.com:8101/",
            "http://evil-main-admin.rastisi.localhost:8101/",
            "https://main-admin.rastisi.localhost:8101/admin-portal/",
            "http://main-admin.rastisi.localhost:8102/admin-portal/",
            "http://main-admin.rastisi.localhost/admin-portal/",
            "http://127.0.0.1@evil.example:8101/",
            "http://user:pass@127.0.0.1:8101/",
            "ws://127.0.0.1:8101/ws/",
            "wss://127.0.0.1:8101/ws/",
            "file:///etc/passwd",
            "http://example.com/",
            "blob:https://evil.example/123",
        ]
        for url in invalid_urls:
            with self.subTest(url=url):
                self.assertFalse(
                    self.audit.is_allowed_local_url(
                        url,
                        allowed_hosts=self.allowed_hosts,
                        allowed_ports=self.allowed_ports,
                    )
                )


class TestF03BackendOutboundGuard(unittest.TestCase):
    """F03: Process-scoped socket guard blocks TCP, UDP, and external DNS while allowing loopback."""

    def test_tcp_udp_and_dns_blocked_for_external_targets(self):
        probe = """
import importlib.util, socket
spec = importlib.util.spec_from_file_location("p", r"__PREVIEW_SCRIPT__")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
mod.install_loopback_socket_guard()

def must_block(fn, label):
    try:
        fn()
    except ConnectionRefusedError:
        return
    raise AssertionError(f"Expected ConnectionRefusedError for {label}")

s1 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
must_block(lambda: s1.connect(("93.184.216.34", 80)), "tcp.connect")
s1.close()

s2 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
must_block(lambda: s2.connect_ex(("93.184.216.34", 80)), "tcp.connect_ex")
s2.close()

must_block(lambda: socket.create_connection(("example.com", 443), timeout=1), "create_connection")

s3 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
must_block(lambda: s3.sendto(b"ping", ("8.8.8.8", 53)), "udp.sendto")
s3.close()

must_block(lambda: socket.getaddrinfo("example.com", 80), "getaddrinfo(example.com)")
must_block(lambda: socket.gethostbyname("example.com"), "gethostbyname(example.com)")
must_block(lambda: socket.gethostbyname_ex("example.com"), "gethostbyname_ex(example.com)")
must_block(lambda: socket.gethostbyaddr("8.8.8.8"), "gethostbyaddr(8.8.8.8)")

res_ip = socket.getaddrinfo("127.0.0.1", 8101)
assert res_ip, "Loopback 127.0.0.1 resolution must succeed"
res_lh = socket.getaddrinfo("localhost", 8101)
assert res_lh, "Loopback localhost resolution must succeed"
print("GUARD_OK")
""".replace("__PREVIEW_SCRIPT__", str(PREVIEW_SCRIPT))
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=f"stderr={proc.stderr}\nstdout={proc.stdout}")
        self.assertIn("GUARD_OK", proc.stdout)


class TestF04PathAndMarkerSafety(unittest.TestCase):
    """F04: Disjoint dirs, unknown non-empty dir rejection, symlink/ancestor rejection, Git root check."""

    def setUp(self) -> None:
        self.preview = _load_module("_test_preview_f04", PREVIEW_SCRIPT)

    def test_disjoint_directories_reject_identical_and_nested(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = Path(tmp) / "state_a"
            b = a / "nested"
            a.mkdir()
            b.mkdir()
            with self.assertRaises(RuntimeError):
                self.preview.assert_disjoint_directories(a, a, "A", "B")
            with self.assertRaises(RuntimeError):
                self.preview.assert_disjoint_directories(a, b, "A", "B")

    def test_unknown_non_empty_state_dir_without_marker_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "unknown_data"
            state.mkdir()
            (state / "important.txt").write_text("do not touch", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                self.preview.validate_state_dir(state, REPO_ROOT)
            self.assertFalse((state / self.preview.PREVIEW_MARKER_FILENAME).exists())

    def test_symlink_and_symlink_ancestor_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            real_dir = Path(tmp) / "real"
            real_dir.mkdir()
            link_dir = Path(tmp) / "link"
            try:
                link_dir.symlink_to(real_dir, target_is_directory=True)
            except OSError:
                self.skipTest("Symlink creation not permitted in this environment")
            with self.assertRaises(RuntimeError):
                self.preview.validate_state_dir(link_dir, REPO_ROOT)
            with self.assertRaises(RuntimeError):
                self.preview.validate_state_dir(link_dir / "child", REPO_ROOT)

    def test_subdirectory_of_git_repo_rejected_as_code_dir(self):
        with self.assertRaises(RuntimeError):
            self.preview.validate_code_dir(REPO_ROOT / "tools")


class TestF05FailClosedAuditVerdict(unittest.TestCase):
    """F05: Missing SHA/Role headers, pre-capture drift, count != 48, broken images/requests, mid-run change."""

    def setUp(self) -> None:
        self.audit = _load_module("_test_audit_f05", AUDIT_SCRIPT)
        self.base_dom = {
            "title": "Dashboard",
            "htmlDir": "rtl",
            "bodyTheme": "",
            "storedTheme": "",
            "textLen": 250,
            "bodySample": "داشبورد مدیریت فروشگاه راستیسی با داده‌های مصنوعی کامل",
            "overflowPx": 0,
            "brokenImages": [],
        }

    def test_missing_sha_or_role_header_fails_page_evaluation(self):
        f_no_sha = self.audit.evaluate_page_failures(
            role="main",
            expected_sha="abc123",
            route_spec={"key": "dashboard", "path": "/admin-portal/"},
            target_url="http://main-admin.rastisi.localhost:8101/admin-portal/",
            final_url="http://main-admin.rastisi.localhost:8101/admin-portal/",
            theme_name="light",
            status=200,
            resp_sha="",
            resp_role="main",
            dom_info=self.base_dom,
            failed_requests=[],
            page_errors=[],
            console_errors=[],
        )
        self.assertTrue(any("SHA" in r for r in f_no_sha), msg=f_no_sha)

        f_bad_role = self.audit.evaluate_page_failures(
            role="main",
            expected_sha="abc123",
            route_spec={"key": "dashboard", "path": "/admin-portal/"},
            target_url="http://main-admin.rastisi.localhost:8101/admin-portal/",
            final_url="http://main-admin.rastisi.localhost:8101/admin-portal/",
            theme_name="light",
            status=200,
            resp_sha="abc123",
            resp_role="development",
            dom_info=self.base_dom,
            failed_requests=[],
            page_errors=[],
            console_errors=[],
        )
        self.assertTrue(any("Role" in r for r in f_bad_role), msg=f_bad_role)

    def test_failed_requests_and_broken_images_fail_page_evaluation(self):
        dom = dict(self.base_dom, brokenImages=["/media/missing.png"])
        failures = self.audit.evaluate_page_failures(
            role="main",
            expected_sha="abc123",
            route_spec={"key": "dashboard", "path": "/admin-portal/"},
            target_url="http://main-admin.rastisi.localhost:8101/admin-portal/",
            final_url="http://main-admin.rastisi.localhost:8101/admin-portal/",
            theme_name="light",
            status=200,
            resp_sha="abc123",
            resp_role="main",
            dom_info=dom,
            failed_requests=[{"url": "http://main-admin.rastisi.localhost:8101/static/missing.css", "status": 404}],
            page_errors=[],
            console_errors=[],
        )
        self.assertTrue(any("Broken/unloaded images" in r for r in failures), msg=failures)
        self.assertTrue(any("Failed local HTTP requests" in r for r in failures), msg=failures)

    def test_verdict_not_comparable_on_pre_capture_drift(self):
        n = self.audit.EXPECTED_CAPTURES_PER_INSTANCE
        verdict = self.audit.compute_audit_verdict(
            main_captures=[{"passed": True}] * n,
            dev_captures=[{"passed": True}] * n,
            parity_before={"equal": False, "differences": {"products": {"main": [], "development": ["x"]}}},
            main_business_mutated=False,
            dev_business_mutated=False,
            code_changed_during_capture={"main": False, "development": False},
        )
        self.assertEqual(verdict["verdict"], "NOT_COMPARABLE")
        self.assertFalse(verdict["passed"])

    def test_verdict_fails_on_wrong_capture_count_or_midrun_code_change(self):
        n = self.audit.EXPECTED_CAPTURES_PER_INSTANCE
        verdict_short = self.audit.compute_audit_verdict(
            main_captures=[{"passed": True}] * (n - 1),
            dev_captures=[{"passed": True}] * n,
            parity_before={"equal": True, "differences": {}},
            main_business_mutated=False,
            dev_business_mutated=False,
            code_changed_during_capture={"main": False, "development": False},
        )
        self.assertEqual(verdict_short["verdict"], "FAIL")
        self.assertFalse(verdict_short["passed"])

        verdict_sha = self.audit.compute_audit_verdict(
            main_captures=[{"passed": True}] * n,
            dev_captures=[{"passed": True}] * n,
            parity_before={"equal": True, "differences": {}},
            main_business_mutated=False,
            dev_business_mutated=False,
            code_changed_during_capture={"main": True, "development": False},
        )
        self.assertEqual(verdict_sha["verdict"], "FAIL")
        self.assertFalse(verdict_sha["passed"])


class TestF01F06F08EndToEndAndIsolation(unittest.TestCase):
    """F01 (producer/consumer JSON), F04 (spaces in path), F06 (real manual login), F08 (no migrate/seed on create-session/meta + business/session separation)."""

    def test_producer_consumer_session_and_non_mutation_with_spaces_in_path(self):
        audit = _load_module("_test_audit_f01", AUDIT_SCRIPT)
        seed_mod = _load_module("_test_seed_f08", SEED_SCRIPT)
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "preview state with spaces"
            peer_dir = Path(tmp) / "peer state dir"
            port = _find_free_port()

            seed_proc = subprocess.run(
                [
                    sys.executable,
                    str(PREVIEW_SCRIPT),
                    "--role",
                    "main",
                    "--code-dir",
                    str(REPO_ROOT),
                    "--state-dir",
                    str(state_dir),
                    "--peer-state-dir",
                    str(peer_dir),
                    "--port",
                    str(port),
                    "--mode",
                    "seed",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(seed_proc.returncode, 0, msg=f"stderr={seed_proc.stderr}\nstdout={seed_proc.stdout}")
            seed_json = json.loads(seed_proc.stdout.strip())
            self.assertEqual(seed_json["role"], "main")

            meta_before_proc = subprocess.run(
                [
                    sys.executable,
                    str(PREVIEW_SCRIPT),
                    "--role",
                    "main",
                    "--code-dir",
                    str(REPO_ROOT),
                    "--state-dir",
                    str(state_dir),
                    "--peer-state-dir",
                    str(peer_dir),
                    "--port",
                    str(port),
                    "--mode",
                    "meta",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(meta_before_proc.returncode, 0, msg=meta_before_proc.stderr)
            meta_before = json.loads(meta_before_proc.stdout.strip())
            self.assertEqual(meta_before["migrations_applied"], 0)
            self.assertIn("business_table_counts", meta_before["manifest"])
            self.assertIn("session_table_counts", meta_before["manifest"])

            session_info = audit.create_session_cookie(
                role="main",
                code_dir=REPO_ROOT,
                state_dir=state_dir,
                port=port,
                admin_host="main-admin.rastisi.localhost",
                public_host="main-shop.localhost",
                python_exe=sys.executable,
            )
            self.assertEqual(session_info["role"], "main")
            self.assertEqual(session_info["cookie_name"], "rastisi_main_sessionid")
            self.assertTrue(len(session_info["cookie_value"]) >= 16)

            meta_after_proc = subprocess.run(
                [
                    sys.executable,
                    str(PREVIEW_SCRIPT),
                    "--role",
                    "main",
                    "--code-dir",
                    str(REPO_ROOT),
                    "--state-dir",
                    str(state_dir),
                    "--peer-state-dir",
                    str(peer_dir),
                    "--port",
                    str(port),
                    "--mode",
                    "meta",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(meta_after_proc.returncode, 0, msg=meta_after_proc.stderr)
            meta_after = json.loads(meta_after_proc.stdout.strip())
            diff = seed_mod.compare_manifests(meta_before["manifest"], meta_after["manifest"])
            self.assertTrue(diff["equal"], msg=f"Business manifest mutated by create-session: {diff}")
            self.assertTrue(diff["session_counts_changed"])

    def test_real_manual_owner_login_and_handoff_flow(self):
        """F06: Set ephemeral password via stdin, login via rastisi.localhost:<port>/login/, follow handoff to /admin-portal/."""
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "preview_login_test"
            peer_dir = Path(tmp) / "preview_login_peer"
            port = _find_free_port()
            ephemeral_pwd = "Rs!LocalPreviewTest9876"

            server_proc = subprocess.Popen(
                [
                    sys.executable,
                    str(PREVIEW_SCRIPT),
                    "--role",
                    "main",
                    "--code-dir",
                    str(REPO_ROOT),
                    "--state-dir",
                    str(state_dir),
                    "--peer-state-dir",
                    str(peer_dir),
                    "--port",
                    str(port),
                    "--mode",
                    "serve",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                meta = None
                for _ in range(180):
                    if server_proc.poll() is not None:
                        _, err = server_proc.communicate(timeout=5)
                        self.fail(f"Preview server exited early: {err}")
                    try:
                        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                        conn.request("GET", "/__preview_meta__/")
                        resp = conn.getresponse()
                        body = resp.read()
                        conn.close()
                        if resp.status == 200:
                            meta = json.loads(body.decode("utf-8"))
                            break
                    except OSError:
                        time.sleep(0.5)
                self.assertIsNotNone(meta, "Server did not become ready within 90s")

                pwd_proc = subprocess.run(
                    [
                        sys.executable,
                        str(PREVIEW_SCRIPT),
                        "--role",
                        "main",
                        "--code-dir",
                        str(REPO_ROOT),
                        "--state-dir",
                        str(state_dir),
                        "--peer-state-dir",
                        str(peer_dir),
                        "--port",
                        str(port),
                        "--mode",
                        "set-owner-password",
                    ],
                    input=ephemeral_pwd + "\n",
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(pwd_proc.returncode, 0, msg=pwd_proc.stderr)
                self.assertNotIn(ephemeral_pwd, pwd_proc.stdout)
                self.assertNotIn(ephemeral_pwd, (state_dir / "runtime.json").read_text(encoding="utf-8"))

                def _req(host: str, path: str, method: str = "GET", body: str | None = None, headers: dict | None = None):
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                    hdrs = {"Host": f"{host}:{port}"}
                    if headers:
                        hdrs.update(headers)
                    conn.request(method, path, body=body, headers=hdrs)
                    resp = conn.getresponse()
                    data = resp.read().decode("utf-8", errors="replace")
                    hdr_list = resp.getheaders()
                    status = resp.status
                    conn.close()
                    return status, hdr_list, data

                st1, h1, _ = _req("main-admin.rastisi.localhost", "/admin-portal/")
                self.assertIn(st1, (301, 302))
                loc = dict((k.lower(), v) for k, v in h1).get("location", "")
                if loc.startswith("/admin-portal/login/"):
                    st2, h2, _ = _req("main-admin.rastisi.localhost", loc)
                    self.assertIn(st2, (301, 302))
                    loc = dict((k.lower(), v) for k, v in h2).get("location", "")
                parsed_login = urlsplit(loc)
                self.assertEqual(parsed_login.hostname, "rastisi.localhost")
                self.assertEqual(parsed_login.port, port)
                self.assertIn("admin_return=", parsed_login.query)

                login_path = f"{parsed_login.path}?{parsed_login.query}"
                st3, h3, login_html = _req("rastisi.localhost", login_path)
                self.assertEqual(st3, 200)
                csrf_match = re.search(r'name="csrfmiddlewaretoken"\s+value="([^"]+)"', login_html)
                self.assertIsNotNone(csrf_match, "CSRF token not found on central login page")
                csrf_token = csrf_match.group(1)
                cookies_in = [v.split(";", 1)[0] for k, v in h3 if k.lower() == "set-cookie"]
                admin_ret_match = re.search(r'name="admin_return"\s+value="([^"]+)"', login_html)
                self.assertIsNotNone(admin_ret_match, "admin_return hidden field missing on login page")
                admin_ret_val = admin_ret_match.group(1)

                form_body = urlencode(
                    {
                        "csrfmiddlewaretoken": csrf_token,
                        "identifier": "preview-store-owner@example.invalid",
                        "password": ephemeral_pwd,
                        "admin_return": admin_ret_val,
                    }
                )
                st4, h4, body4 = _req(
                    "rastisi.localhost",
                    "/login/password/",
                    method="POST",
                    body=form_body,
                    headers={
                        "Content-Type": "application/x-www-form-urlencoded",
                        "Cookie": "; ".join(cookies_in),
                        "Referer": f"http://rastisi.localhost:{port}{login_path}",
                    },
                )
                self.assertIn(st4, (301, 302), msg=f"Login POST did not redirect (status={st4}): {body4[:400]}")
                loc4 = dict((k.lower(), v) for k, v in h4).get("location", "")
                parsed_handoff = urlsplit(loc4)
                self.assertEqual(parsed_handoff.hostname, "main-admin.rastisi.localhost")
                self.assertIn("/admin-portal/handoff/", parsed_handoff.path)

                st5, h5, _ = _req("main-admin.rastisi.localhost", parsed_handoff.path)
                self.assertIn(st5, (301, 302))
                admin_cookies = [v.split(";", 1)[0] for k, v in h5 if k.lower() == "set-cookie"]
                self.assertTrue(
                    any(c.startswith("rastisi_main_sessionid=") for c in admin_cookies),
                    msg=f"Role session cookie not set by handoff: {admin_cookies}",
                )

                st6, h6, admin_html = _req(
                    "main-admin.rastisi.localhost",
                    "/admin-portal/",
                    headers={"Cookie": "; ".join(admin_cookies)},
                )
                self.assertEqual(st6, 200)
                h6_map = {k.lower(): v for k, v in h6}
                self.assertEqual(h6_map.get("x-rastisi-preview-role"), "main")
                self.assertEqual(h6_map.get("x-rastisi-preview-sha"), meta["git"]["sha"])
                self.assertNotIn("Page not found", admin_html)
            finally:
                server_proc.terminate()
                try:
                    server_proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    server_proc.kill()
                if server_proc.stdout:
                    server_proc.stdout.close()
                if server_proc.stderr:
                    server_proc.stderr.close()


class TestA01ExistingToolsUntouched(unittest.TestCase):
    """A01: Verify legacy preview and QA tools are untouched relative to HEAD."""

    def test_existing_tools_not_modified(self):
        protected = [
            "tools/rasti_preview/Start-RastiSiPreview.ps1",
            "tools/rasti_preview/local_preview.py",
            "tools/rasti_preview/demo_catalog.py",
            "tools/rasti_preview/heritage.py",
            "tools/windows-qa",
            "tools/qa",
        ]
        proc = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "diff", "--name-only", "HEAD", "--", *protected],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(proc.stdout.strip(), "", msg=f"Protected tools modified: {proc.stdout}")

    def test_powershell_script_is_ascii_only(self):
        raw = PS_SCRIPT.read_bytes()
        non_ascii = [b for b in raw if b > 127]
        self.assertEqual(non_ascii, [], msg="Invoke-StoreAdminPreview.ps1 must be pure ASCII for PS 5.1 safety")



class TestG01ToG04FinalCorrections(unittest.TestCase):
    """Targeted V3 verification tests for G01, G02, G03, and G04."""

    def test_g01_and_g02_and_g04_powershell_safety_invariants(self):
        ps_text = PS_SCRIPT.read_text(encoding="utf-8")
        # G01: Reset archives into backups/reset-archives without deleting backups; checks tree reparse points; protects ForceRecreateVenv
        self.assertIn("Assert-NoReparsePointInTree", ps_text)
        self.assertIn("reset-archives", ps_text)
        self.assertIn('$_.Name -ne "backups"', ps_text)
        self.assertIn("$VENV_MARKER_FILENAME", ps_text)
        reset_section = ps_text.split('"Reset" {', 1)[1].split('"Sync" {', 1)[0]
        self.assertNotIn("Remove-Item", reset_section)
        self.assertIn("Move-Item", reset_section)

        # G02: Windows venv launcher/child PID verification, Role/ScriptPath check, and rollback on 2nd instance failure
        self.assertIn("Test-IsDescendantProcess", ps_text)
        self.assertIn("launcher_pid", ps_text)
        self.assertIn("pid.json role mismatch", ps_text)
        self.assertIn("pid.json script_path mismatch", ps_text)
        self.assertIn("Main instance status: $rollbackStatus", ps_text)

        # G04: No hardcoded C:\Users\hp default; explicit branch validation for main & ui/store-admin-redesign
        self.assertNotIn(r"C:\Users\hp", ps_text)
        self.assertIn('$ExpectedMainBranch = "main"', ps_text)
        self.assertIn('$ExpectedDevBranch = "ui/store-admin-redesign"', ps_text)

    def test_g03_immutable_startup_sha_stale_on_dirty_edit_and_zero_git_on_static(self):
        preview = _load_module("_test_preview_g03", PREVIEW_SCRIPT)
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "mini_repo"
            repo.mkdir()
            subprocess.run(["git", "-C", str(repo), "init"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.invalid"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
            f = repo / "app.py"
            f.write_text("x = 1\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "app.py"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)

            # Make worktree ALREADY dirty before server startup
            dirty_file = repo / "dirty.txt"
            dirty_file.write_text("version-1\n", encoding="utf-8")
            startup_git = preview.inspect_git_state(repo)
            self.assertTrue(startup_git["is_dirty"])
            sha1 = startup_git["sha"]

            git_calls = {"count": 0}
            real_inspect = preview.inspect_git_state

            def _counting_inspect(cd):
                git_calls["count"] += 1
                return real_inspect(cd)

            preview.inspect_git_state = _counting_inspect
            try:
                def _dummy_wsgi(environ, start_response):
                    start_response("200 OK", [("Content-Type", "text/plain")])
                    return [b"ok"]

                app = preview.build_wsgi_app(
                    _dummy_wsgi,
                    role="development",
                    code_dir=repo,
                    startup_git=startup_git,
                    runtime_snapshot_fn=lambda lg, rs, rr, dr: {
                        "git": startup_git,
                        "live_git": lg,
                        "runtime_status": rs,
                        "restart_required": rr,
                        "code_drift_reason": dr,
                    },
                    refresh_interval_sec=0.0,
                )

                def _call(path: str):
                    captured = {}
                    def _sr(status, headers, exc_info=None):
                        captured["status"] = status
                        captured["headers"] = {k.lower(): v for k, v in headers}
                    body = b"".join(app({"PATH_INFO": path}, _sr))
                    return captured["headers"], body

                # 1) Static asset must NOT invoke git at all
                git_calls["count"] = 0
                hdr_static, _ = _call("/static/dashboard/app.css")
                self.assertEqual(git_calls["count"], 0)
                self.assertEqual(hdr_static["x-rastisi-preview-sha"], sha1)
                self.assertEqual(hdr_static["x-rastisi-preview-runtime-status"], "FRESH")
                self.assertEqual(hdr_static["x-rastisi-preview-restart-required"], "0")

                # 2) Editing an ALREADY-dirty file must trigger STALE / RESTART_REQUIRED while keeping startup SHA fixed
                dirty_file.write_text("version-2-modified\n", encoding="utf-8")
                hdr_dirty_edit, meta_body = _call("/__preview_meta__/")
                self.assertEqual(hdr_dirty_edit["x-rastisi-preview-sha"], sha1)
                self.assertEqual(hdr_dirty_edit["x-rastisi-preview-runtime-status"], "STALE")
                self.assertEqual(hdr_dirty_edit["x-rastisi-preview-restart-required"], "1")
                meta_payload = json.loads(meta_body.decode("utf-8"))
                self.assertEqual(meta_payload["runtime_status"], "STALE")
                self.assertTrue(meta_payload["restart_required"])

                # 3) Advancing HEAD to SHA2 keeps loaded X-RastiSi-Preview-SHA == SHA1, updates Live-HEAD == SHA2, and stays STALE
                f.write_text("x = 2\n", encoding="utf-8")
                subprocess.run(["git", "-C", str(repo), "add", "app.py"], check=True)
                subprocess.run(["git", "-C", str(repo), "commit", "-m", "second"], check=True, capture_output=True)
                sha2 = subprocess.run(
                    ["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
                ).stdout.strip()
                self.assertNotEqual(sha1, sha2)
                hdr_commit, _ = _call("/__preview_meta__/")
                self.assertEqual(hdr_commit["x-rastisi-preview-sha"], sha1)
                self.assertEqual(hdr_commit["x-rastisi-preview-live-head"], sha2)
                self.assertEqual(hdr_commit["x-rastisi-preview-runtime-status"], "STALE")
                self.assertEqual(hdr_commit["x-rastisi-preview-restart-required"], "1")
            finally:
                preview.inspect_git_state = real_inspect

    def test_g04_dns_result_loopback_validation_blocks_poisoned_localhost(self):
        probe = """
import importlib.util, socket
spec = importlib.util.spec_from_file_location("p", r"__PREVIEW_SCRIPT__")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

# Mock original DNS resolvers to return a non-loopback IP for "localhost"
mod._ORIGINAL_GETADDRINFO = lambda host, port, family=0, type=0, proto=0, flags=0: [
    (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))
]
mod._ORIGINAL_GETHOSTBYNAME = lambda hostname: "93.184.216.34"
mod._ORIGINAL_GETHOSTBYNAME_EX = lambda hostname: ("localhost", [], ["93.184.216.34"])
mod._ORIGINAL_GETHOSTBYADDR = lambda ip: ("localhost", [], ["93.184.216.34"])

mod.install_loopback_socket_guard()

for label, fn in [
    ("getaddrinfo", lambda: socket.getaddrinfo("localhost", 8101)),
    ("gethostbyname", lambda: socket.gethostbyname("localhost")),
    ("gethostbyname_ex", lambda: socket.gethostbyname_ex("localhost")),
    ("gethostbyaddr", lambda: socket.gethostbyaddr("127.0.0.1")),
]:
    try:
        fn()
    except ConnectionRefusedError:
        continue
    raise AssertionError(f"Expected ConnectionRefusedError for poisoned {label}")
print("POISONED_DNS_BLOCKED")
""".replace("__PREVIEW_SCRIPT__", str(PREVIEW_SCRIPT))
        proc = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, msg=f"stderr={proc.stderr}\nstdout={proc.stdout}")
        self.assertIn("POISONED_DNS_BLOCKED", proc.stdout)

    def test_g04_audit_aborts_before_session_or_browser_on_pre_capture_drift(self):
        audit = _load_module("_test_audit_g04_early", AUDIT_SCRIPT)
        with tempfile.TemporaryDirectory() as tmp:
            reports_root = Path(tmp) / "reports"
            shots_root = Path(tmp) / "screenshots"

            base_meta = {
                "code_dir": str(REPO_ROOT),
                "state_dir": tmp,
                "admin_host": "main-admin.rastisi.localhost",
                "public_host": "main-shop.localhost",
                "admin_url": "http://main-admin.rastisi.localhost:8101/admin-portal/",
                "db_path": str(Path(tmp) / "db.sqlite3"),
                "outbound_socket_guard_active": True,
                "runtime_status": "FRESH",
                "restart_required": False,
                "git": {"sha": "aaa111", "is_dirty": False, "worktree_fingerprint": "fp1"},
                "live_git": {"sha": "aaa111", "is_dirty": False, "worktree_fingerprint": "fp1"},
                "manifest": {
                    "manifest_sha256": "hash-main",
                    "counts": {"products": 1},
                    "entities": {"products": [{"slug": "p1", "price": 100}]},
                    "business_table_counts": {"catalog_product": 1},
                    "session_table_counts": {"django_session": 0},
                },
            }
            dev_meta = json.loads(json.dumps(base_meta))
            dev_meta["admin_host"] = "dev-admin.rastisi.localhost"
            dev_meta["manifest"]["manifest_sha256"] = "hash-dev-drifted"
            dev_meta["manifest"]["entities"]["products"] = [{"slug": "p1", "price": 999}]  # Drift!

            session_called = {"called": False}
            orig_fetch = audit.fetch_meta
            orig_session = audit.create_session_cookie
            orig_argv = sys.argv
            try:
                audit.fetch_meta = lambda port: base_meta if port == 8101 else dev_meta
                def _fail_if_called(**kwargs):
                    session_called["called"] = True
                    raise AssertionError("create_session_cookie must NOT be called on pre-capture drift")
                audit.create_session_cookie = _fail_if_called
                sys.argv = [
                    str(AUDIT_SCRIPT),
                    "--main-port", "8101",
                    "--dev-port", "8102",
                    "--reports-root", str(reports_root),
                    "--screenshots-root", str(shots_root),
                    "--run-id", "drift-early-exit",
                ]
                exit_code = audit.main()
                self.assertEqual(exit_code, 1)
                self.assertFalse(session_called["called"])
                report_json = reports_root / "drift-early-exit" / "report.json"
                self.assertTrue(report_json.is_file())
                report_data = json.loads(report_json.read_text(encoding="utf-8"))
                self.assertEqual(report_data["verdict"]["verdict"], "NOT_COMPARABLE")
                self.assertEqual(report_data["captures"], {"main": [], "development": []})
            finally:
                audit.fetch_meta = orig_fetch
                audit.create_session_cookie = orig_session
                sys.argv = orig_argv


class TestH01ToH03V31Corrections(unittest.TestCase):
    """V3.1 targeted regression tests for H01 (CP1256 JSON), H02 (fresh DB 12-route non-mutation), and H03 (report transparency)."""

    def test_h01_emit_json_is_ascii_safe_under_cp1256_locale(self):
        probe = """
import importlib.util
spec = importlib.util.spec_from_file_location("p", r"__PREVIEW_SCRIPT__")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
mod._emit_json({"label": "فروشگاه راستی‌سی", "chars": "ی ک گ چ پ ژ"})
""".replace("__PREVIEW_SCRIPT__", str(PREVIEW_SCRIPT))
        env = dict(os.environ)
        env.pop("PYTHONUTF8", None)
        env["PYTHONIOENCODING"] = "cp1256"
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            capture_output=True,
            env=env,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=f"stderr={proc.stderr!r}")
        raw_bytes = proc.stdout
        self.assertTrue(all(b < 128 for b in raw_bytes), msg=f"Non-ASCII bytes found: {raw_bytes!r}")
        decoded = json.loads(raw_bytes.decode("ascii"))
        self.assertEqual(decoded["label"], "فروشگاه راستی‌سی")
        self.assertEqual(decoded["chars"], "ی ک گ چ پ ژ")

    def test_h02_fresh_db_seed_bootstraps_defaults_and_12_routes_do_not_mutate_manifest(self):
        seed_mod = _load_module("_test_seed_h02", SEED_SCRIPT)
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "fresh_h02_state"
            peer_dir = Path(tmp) / "fresh_h02_peer"
            port = _find_free_port()

            server_proc = subprocess.Popen(
                [
                    sys.executable,
                    str(PREVIEW_SCRIPT),
                    "--role", "main",
                    "--code-dir", str(REPO_ROOT),
                    "--state-dir", str(state_dir),
                    "--peer-state-dir", str(peer_dir),
                    "--port", str(port),
                    "--mode", "serve",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                meta_before = None
                for _ in range(180):
                    if server_proc.poll() is not None:
                        _, err = server_proc.communicate(timeout=5)
                        self.fail(f"Server exited early: {err}")
                    try:
                        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                        conn.request("GET", "/__preview_meta__/")
                        resp = conn.getresponse()
                        body = resp.read()
                        conn.close()
                        if resp.status == 200:
                            meta_before = json.loads(body.decode("utf-8"))
                            break
                    except OSError:
                        time.sleep(0.5)
                self.assertIsNotNone(meta_before, "Server did not become ready in time")

                # Verify canonical defaults were bootstrapped BEFORE any HTTP route visit
                btc = meta_before["manifest"]["business_table_counts"]
                self.assertGreaterEqual(btc.get("catalog_producttag", 0), 6)
                self.assertEqual(btc.get("portal_platformconfiguration", 0), 1)
                self.assertGreaterEqual(btc.get("sms_smstemplate", 0), 29)

                # Create session cookie via F01 consumer
                audit = _load_module("_test_audit_h02", AUDIT_SCRIPT)
                sess = audit.create_session_cookie(
                    role="main",
                    code_dir=REPO_ROOT,
                    state_dir=state_dir,
                    port=port,
                    admin_host="main-admin.rastisi.localhost",
                    public_host="main-shop.localhost",
                    python_exe=sys.executable,
                )
                cookie_hdr = f"{sess['cookie_name']}={sess['cookie_value']}"

                # Visit all 12 representative Store Admin routes
                for route in meta_before["routes"]:
                    path = route["path"]
                    for _hop in range(3):
                        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
                        conn.request(
                            "GET",
                            path,
                            headers={"Host": f"main-admin.rastisi.localhost:{port}", "Cookie": cookie_hdr},
                        )
                        resp = conn.getresponse()
                        resp.read()
                        st = resp.status
                        loc = resp.getheader("Location", "")
                        conn.close()
                        if st in (301, 302) and loc.startswith("/"):
                            path = loc
                            continue
                        break
                    self.assertEqual(st, 200, msg=f"Route {route['key']} ({route['path']}) returned HTTP {st}")

                # Fetch meta AFTER visiting all 12 routes and verify zero business manifest mutation
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                conn.request("GET", "/__preview_meta__/")
                resp = conn.getresponse()
                meta_after = json.loads(resp.read().decode("utf-8"))
                conn.close()

                diff = seed_mod.compare_manifests(meta_before["manifest"], meta_after["manifest"])
                self.assertTrue(
                    diff["equal"],
                    msg=f"Business manifest mutated after visiting 12 routes: {diff['differences']}",
                )
            finally:
                server_proc.terminate()
                try:
                    server_proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    server_proc.kill()
                if server_proc.stdout:
                    server_proc.stdout.close()
                if server_proc.stderr:
                    server_proc.stderr.close()

    def test_h03_overflow_summary_and_html_report_transparency(self):
        audit = _load_module("_test_audit_h03", AUDIT_SCRIPT)
        ov = audit.summarize_overflow_findings(
            main_captures=[
                {"route_key": "03_product_add", "route_label": "افزودن کالا", "viewport": "mobile", "theme": "light", "overflow_px": 266},
                {"route_key": "01_dashboard", "route_label": "داشبورد", "viewport": "desktop", "theme": "light", "overflow_px": 0},
            ],
            dev_captures=[
                {"route_key": "04_product_edit", "route_label": "ویرایش کالا", "viewport": "mobile", "theme": "dark", "overflow_px": 266},
            ],
        )
        self.assertTrue(ov["has_overflow"])
        self.assertEqual(ov["main_count"], 1)
        self.assertEqual(ov["development_count"], 1)
        self.assertEqual(ov["main"][0]["overflow_px"], 266)

        with tempfile.TemporaryDirectory() as tmp:
            report_dir = Path(tmp) / "rep"
            shots_dir = Path(tmp) / "shots"
            report_dir.mkdir()
            shots_dir.mkdir()
            report = {
                "run_id": "h03-check",
                "verdict": {"verdict": "PASS", "passed": True, "reasons": []},
                "instances": {
                    "main": {"git": {"sha": "aaa111", "version_label": "aaa111", "is_dirty": False}},
                    "development": {"git": {"sha": "bbb222", "version_label": "bbb222", "is_dirty": False}},
                },
                "manifest_parity_before": {"equal": True, "differences": []},
                "manifest_hashes": {
                    "main": {"before": "hash-m-before", "after": "hash-m-after"},
                    "development": {"before": "hash-d-before", "after": "hash-d-after"},
                },
                "manifest_diffs": {
                    "pre_capture_parity": [],
                    "main_during_capture": [{"section": "business_table_counts", "key": "sms_smstemplate", "main": 3, "development": 29}],
                    "development_during_capture": [],
                },
                "business_data_mutated_during_capture": {"main": False, "development": False},
                "session_tables_changed_during_capture": {"main": True, "development": True},
                "summary": {"expected_per_instance": 48, "main_total": 0, "main_passed": 0, "dev_total": 0, "dev_passed": 0},
                "ui_findings": {"overflow": ov},
                "captures": {"main": [], "development": []},
            }
            out_html = audit.render_html_report(report, report_dir, shots_dir)
            html_text = out_html.read_text(encoding="utf-8")
            self.assertIn("hash-m-befor", html_text)
            self.assertIn("hash-d-after", html_text)
            self.assertIn("sms_smstemplate", html_text)
            self.assertIn("overflow_px=266", html_text)

if __name__ == "__main__":
    unittest.main()
