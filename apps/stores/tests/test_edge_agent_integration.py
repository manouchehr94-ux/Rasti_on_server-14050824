"""The real edge agent against a REAL Nginx process with REAL TLS (synthetic CA). Standard library only.

What is real: Nginx (``nginx -t`` validation, graceful reload, ``nginx -T`` conflict detection), the TLS handshakes, the
certificate Nginx actually serves, the challenge route, concurrent client traffic during reloads.
What is synthetic: the certificate issuer. ``certbot`` is replaced by a small script that signs with a throw-away local CA via
``openssl``; the ACME protocol itself is NOT exercised here. No public CA, no DNS, no production system is involved.

Skipped (explicitly) when ``nginx`` or ``openssl`` is not installed; the dedicated workflow
``.github/workflows/domain-edge-integration.yml`` installs both and runs this module.
"""

import hashlib
import importlib.util
import os
import shutil
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path

from apps.stores.tests.testpki import make_pki

ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location("rastisi_domain_agent_it", ROOT / "deploy" / "domains" / "rastisi_domain_agent.py")
agent_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(agent_mod)

NGINX = shutil.which("nginx") or ("/usr/sbin/nginx" if os.path.exists("/usr/sbin/nginx") else None)
OPENSSL = shutil.which("openssl")

FAKE_CERTBOT = r'''#!%(python)s
import os, subprocess, sys
args = sys.argv[1:]
host = args[args.index("--cert-name") + 1]
le = %(le)r
ca_crt, ca_key, openssl = %(ca_crt)r, %(ca_key)r, %(openssl)r
live = os.path.join(le, "live", host)
force = os.path.exists(os.path.join(le, "FORCE_NEW"))
corrupt = os.path.exists(os.path.join(le, "CORRUPT_KEY"))
if os.path.exists(os.path.join(le, "FAIL")):
    print("Challenge failed for domain " + host + ": unauthorized"); sys.exit(1)
if os.path.exists(os.path.join(live, "fullchain.pem")) and not force:
    print("Certificate not yet due for renewal"); sys.exit(0)
os.makedirs(live, exist_ok=True)
key, csr, crt, ext = (os.path.join(live, n) for n in ("privkey.pem", "req.csr", "leaf.pem", "ext.cnf"))
open(ext, "w").write("subjectAltName=DNS:%%s\nbasicConstraints=CA:FALSE\n" %% host)
run = lambda *a: subprocess.run(a, check=True, capture_output=True)
run(openssl, "req", "-new", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", csr, "-subj", "/CN=" + host)
run(openssl, "x509", "-req", "-in", csr, "-CA", ca_crt, "-CAkey", ca_key, "-CAcreateserial", "-out", crt, "-days", "60", "-extfile", ext)
with open(os.path.join(live, "fullchain.pem"), "w") as out:
    out.write(open(crt).read() + open(ca_crt).read())
if corrupt:
    open(key, "w").write("not a private key\n")
os.chmod(key, 0o600)
print("Successfully received certificate")
'''


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def leaf_sha256(fullchain_path):
    pem = Path(fullchain_path).read_text()
    first = pem.split("-----END CERTIFICATE-----")[0] + "-----END CERTIFICATE-----\n"
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(first.strip() + "\n")).hexdigest()


@unittest.skipUnless(
    NGINX and OPENSSL and os.environ.get("RASTISI_RUN_EDGE_INTEGRATION") == "1",
    "needs nginx + openssl and RASTISI_RUN_EDGE_INTEGRATION=1 (set by the domain-edge-integration workflow)",
)
class RealNginxEdgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="edge-it-")
        t = cls.tmp
        cls.pki = make_pki()
        cls.http_port, cls.https_port = free_port(), free_port()
        for sub in ("spool/pending", "spool/cancel", "spool/fence", "spool/processing", "spool/results", "state", "nginx.d", "acme", "le", "nginxtmp"):
            os.makedirs(f"{t}/{sub}", exist_ok=True)
        Path(f"{t}/app.conf").write_text('location / { default_type text/plain; return 200 "app-for-$host\\n"; }\n')
        Path(f"{t}/nginx.conf").write_text(textwrap.dedent(f"""\
            daemon off;
            worker_processes 1;
            pid {t}/nginx.pid;
            error_log {t}/error.log notice;
            events {{ worker_connections 256; }}
            http {{
                access_log off;
                client_body_temp_path {t}/nginxtmp/body;
                proxy_temp_path {t}/nginxtmp/proxy;
                fastcgi_temp_path {t}/nginxtmp/fcgi;
                uwsgi_temp_path {t}/nginxtmp/uwsgi;
                scgi_temp_path {t}/nginxtmp/scgi;
                include {t}/nginx.d/*.conf;
                server {{ listen {cls.http_port} default_server; server_name _; return 404; }}
            }}
        """))
        certbot = Path(f"{t}/fake-certbot")
        certbot.write_text(FAKE_CERTBOT % {
            "python": sys.executable, "le": f"{t}/le", "ca_crt": cls.pki.ca_cert, "ca_key": cls.pki.ca_key, "openssl": OPENSSL,
        })
        certbot.chmod(certbot.stat().st_mode | stat.S_IXUSR)
        nginx_args = ["-p", f"{t}/", "-c", f"{t}/nginx.conf"]
        cls.cfg = agent_mod.Config({
            "spool_dir": f"{t}/spool", "state_dir": f"{t}/state", "nginx_conf_dir": f"{t}/nginx.d", "acme_webroot": f"{t}/acme",
            "letsencrypt_dir": f"{t}/le", "app_snippet": f"{t}/app.conf", "acme_email": "ops@example.com",
            "allowed_job_uids": [os.getuid()], "denied_suffixes": ["rastisi.ir"], "nginx_bin": NGINX, "certbot_bin": str(certbot),
            "openssl_bin": OPENSSL, "nginx_extra_args": nginx_args, "reload_command": [NGINX, *nginx_args, "-s", "reload"],
            "http_port": cls.http_port, "https_port": cls.https_port, "ipv6": False, "max_issuances_per_hour": 100,
            "loopback_http_port": cls.http_port, "loopback_https_port": cls.https_port, "served_check_timeout_seconds": 15,
        })
        cls.agent = agent_mod.Agent(cls.cfg)
        cls.agent.ensure_dirs()
        cls.proc = subprocess.Popen([NGINX, *nginx_args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                socket.create_connection(("127.0.0.1", cls.http_port), timeout=0.5).close()
                break
            except OSError:
                time.sleep(0.1)
        else:
            raise RuntimeError("nginx did not start: " + (Path(f"{t}/error.log").read_text() if Path(f"{t}/error.log").exists() else ""))

    @classmethod
    def tearDownClass(cls):
        try:
            cls.proc.terminate()
            cls.proc.wait(timeout=10)
        except Exception:  # noqa: BLE001
            cls.proc.kill()
        if cls.pki:
            cls.pki.cleanup()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # -- helpers -------------------------------------------------------------------------------------------------------------
    def client_get(self, host, path="/", *, verify=True):
        """HTTPS GET through the loopback with SNI=host. Verifies the chain against the synthetic CA when ``verify``."""
        context = ssl.create_default_context(cafile=self.pki.ca_cert) if verify else ssl._create_unverified_context()
        context.check_hostname = verify
        with socket.create_connection(("127.0.0.1", self.https_port), timeout=5) as raw:
            with context.wrap_socket(raw, server_hostname=host) as tls:
                tls.sendall(f"GET {path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode())
                data = b""
                while chunk := tls.recv(4096):
                    data += chunk
                der = tls.getpeercert(binary_form=True)
        status = int(data.split(b" ", 2)[1])
        return status, data.split(b"\r\n\r\n", 1)[1].decode(), hashlib.sha256(der).hexdigest()

    def traffic(self, host, stop, stats):
        while not stop.is_set():
            started = time.perf_counter()
            try:
                status, body, _ = self.client_get(host)
                ok = status == 200 and body.strip() == f"app-for-{host}"
            except Exception:  # noqa: BLE001
                ok = False
            stats["total"] += 1
            stats["errors"] += 0 if ok else 1
            stats["lat"].append((time.perf_counter() - started) * 1000)
            time.sleep(0.01)

    def tearDown(self):
        for flag in ("FORCE_NEW", "FAIL", "CORRUPT_KEY"):
            try:
                os.unlink(f"{self.tmp}/le/{flag}")
            except OSError:
                pass

    # -- the tests (ordered by name so state builds up deterministically) --------------------------------------------------
    def test_1_provision_serves_the_issued_certificate_and_the_right_content(self):
        host = "shop-one.example.com"
        result = self.agent.provision(host)
        self.assertEqual(result["steps"], ["http_config", "challenge_route", "certificate_issued", "https_config", "served_certificate_verified"])
        status, body, served = self.client_get(host)  # chain verified against the synthetic CA, hostname verified via SNI
        self.assertEqual((status, body.strip()), (200, f"app-for-{host}"))
        on_disk = leaf_sha256(f"{self.cfg.live(host)}/fullchain.pem")
        self.assertEqual(served, on_disk)
        self.assertEqual(result["certificate"]["fingerprint_sha256"], on_disk)
        http_redirect = self._http_get(host, "/x")
        self.assertEqual(http_redirect[0], 301)
        self.assertTrue(http_redirect[1].startswith("https://" + host))

    def _http_get(self, host, path):
        import http.client

        conn = http.client.HTTPConnection("127.0.0.1", self.http_port, timeout=5)
        conn.request("GET", path, headers={"Host": host})
        response = conn.getresponse()
        response.read()
        location = response.getheader("Location") or ""
        conn.close()
        return response.status, location

    def test_2_provision_is_idempotent_and_does_not_reissue(self):
        host = "shop-one.example.com"
        before = leaf_sha256(f"{self.cfg.live(host)}/fullchain.pem")
        result = self.agent.provision(host)
        self.assertIn("certificate_reused", result["steps"])
        self.assertEqual(leaf_sha256(f"{self.cfg.live(host)}/fullchain.pem"), before)

    def test_3_existing_domain_keeps_serving_with_zero_errors_while_other_domains_are_provisioned_and_renewed(self):
        steady = "shop-one.example.com"
        stats = {"total": 0, "errors": 0, "lat": []}
        stop = threading.Event()
        workers = [threading.Thread(target=self.traffic, args=(steady, stop, stats), daemon=True) for _ in range(3)]
        [w.start() for w in workers]
        try:
            time.sleep(0.5)
            for index in range(3):
                self.agent.provision(f"newshop{index}.example.org")
            old = leaf_sha256(f"{self.cfg.live(steady)}/fullchain.pem")
            Path(f"{self.tmp}/le/FORCE_NEW").write_text("1")
            renewed = self.agent.renew(steady)  # new certificate while traffic flows
            self.assertNotEqual(renewed["certificate"]["fingerprint_sha256"], old)
            time.sleep(0.5)
        finally:
            stop.set()
            [w.join(timeout=10) for w in workers]
        lat = sorted(stats["lat"])
        p95 = lat[int(len(lat) * 0.95)]
        print(f"\nEDGE_CONTINUITY requests={stats['total']} errors={stats['errors']} p95_ms={p95:.1f} max_ms={lat[-1]:.1f} domains_provisioned=3 renewals=1")
        self.assertGreater(stats["total"], 50)
        self.assertEqual(stats["errors"], 0)
        self.assertEqual(self.client_get(steady)[2], renewed["certificate"]["fingerprint_sha256"])  # the NEW certificate is what is served now

    def test_4_invalid_generated_configuration_is_rejected_and_rolled_back_with_other_domains_untouched(self):
        steady_before = self.client_get("shop-one.example.com")
        host = "broken.example.net"
        Path(f"{self.tmp}/le/CORRUPT_KEY").write_text("1")  # the issued key is unusable: only THIS host's HTTPS stage is invalid
        with self.assertRaises(agent_mod.AgentError) as ctx:
            self.agent.provision(host)
        self.assertEqual(ctx.exception.category, "nginx_invalid")
        # rolled back to the validated HTTP-only config; nginx still healthy; other domain untouched
        self.assertEqual(Path(self.cfg.conf_path(host)).read_text(), agent_mod.render_http_only(host, self.cfg))
        self.assertTrue(self.agent.nginx_test()[0])
        self.assertEqual(self.client_get("shop-one.example.com")[:2], steady_before[:2])
        self.assertEqual(self._http_get(host, "/")[0], 503)
        # safe retry once the cause is fixed (a fresh lineage is issued)
        os.unlink(f"{self.tmp}/le/CORRUPT_KEY")
        shutil.rmtree(self.cfg.live(host))
        self.assertEqual(self.agent.provision(host)["steps"][-1], "served_certificate_verified")
        self.assertEqual(self.client_get(host)[0], 200)

    def test_5_failed_issuance_leaves_a_valid_http_only_edge_and_a_classified_error(self):
        host = "nocert.example.net"
        Path(f"{self.tmp}/le/FAIL").write_text("1")
        with self.assertRaises(agent_mod.AgentError) as ctx:
            self.agent.provision(host)
        self.assertEqual(ctx.exception.category, "acme_validation_failed")
        self.assertTrue(self.agent.nginx_test()[0])
        self.assertEqual(self._http_get(host, "/")[0], 503)  # neutral "being prepared" at the edge
        self.assertEqual(self._http_get("shop-one.example.com", "/")[0], 301)

    def test_6_a_host_served_by_hand_written_config_is_never_shadowed(self):
        legacy = "legacy-manual.example.com"
        main = Path(f"{self.tmp}/nginx.conf")
        text = main.read_text()
        main.write_text(text.replace("include ", f"server {{ listen {self.http_port}; server_name {legacy}; return 200 'manual'; }}\n    include ", 1))
        self.agent.nginx_reload()
        time.sleep(0.5)
        try:
            with self.assertRaises(agent_mod.AgentError) as ctx:
                self.agent.provision(legacy)
            self.assertEqual(ctx.exception.category, "manual_config_conflict")
            self.assertFalse(Path(self.cfg.conf_path(legacy)).exists())
            report = self.agent.inspect(legacy)
            self.assertTrue(report["manual_config_detected"])
            self.assertFalse(report["managed_config"])
            self.assertEqual(self._http_get(legacy, "/")[0], 200)  # the manual site is untouched
        finally:
            main.write_text(text)
            self.agent.nginx_reload()

    def test_7_remove_deletes_only_that_hosts_config(self):
        host = "newshop0.example.org"
        other = Path(self.cfg.conf_path("newshop1.example.org")).read_bytes()
        self.assertEqual(self.agent.remove(host)["steps"], ["config_removed", "nginx_reloaded"])
        self.assertFalse(Path(self.cfg.conf_path(host)).exists())
        self.assertEqual(Path(self.cfg.conf_path("newshop1.example.org")).read_bytes(), other)
        self.assertTrue(self.agent.nginx_test()[0])
        self.assertEqual(self.client_get("newshop1.example.org")[0], 200)

    def test_8_the_spool_pipeline_end_to_end_with_real_nginx(self):
        import json
        import uuid

        op = str(uuid.uuid4())
        now = int(time.time())
        job = {"v": 1, "op_id": op, "kind": "provision", "hostname": "spooled.example.org", "generation": 0, "issued_at": now, "expires_at": now + 600}
        path = Path(self.cfg.pending, f"{op}.json")
        path.write_text(json.dumps(job))
        path.chmod(0o640)
        report = self.agent.run_once()
        self.assertEqual(report["processed"], 1)
        result = json.loads(Path(self.cfg.done, f"{op}.json").read_text())
        self.assertEqual((result["status"], result["served_certificate_verified"]), ("succeeded", True))
        self.assertEqual(self.client_get("spooled.example.org")[0], 200)
        beat = json.loads(Path(self.cfg.heartbeat).read_text())
        self.assertTrue(beat["nginx_ok"])

    def test_9_reconcile_restores_the_last_good_config_after_interrupted_corruption(self):
        host = "newshop1.example.org"
        conf = Path(self.cfg.conf_path(host))
        good = conf.read_bytes()
        conf.write_text("server { listen BROKEN }")  # simulate a torn write
        self.assertFalse(self.agent.nginx_test()[0])
        report = self.agent.reconcile_environment()
        self.assertEqual(report["restored"], [host])
        self.assertEqual(conf.read_bytes(), good)
        self.assertTrue(self.agent.nginx_test()[0])
        self.agent.nginx_reload()


if __name__ == "__main__":
    unittest.main()
