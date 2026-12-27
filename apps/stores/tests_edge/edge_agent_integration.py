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
NEWKEY = %(newkey)r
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
run(openssl, "req", "-new", *NEWKEY, "-nodes", "-keyout", key, "-out", csr, "-subj", "/CN=" + host)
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


EDGE_ENV_OK = bool(NGINX and OPENSSL and os.environ.get("RASTISI_RUN_EDGE_INTEGRATION") == "1")
EDGE_SKIP_REASON = "needs nginx + openssl and RASTISI_RUN_EDGE_INTEGRATION=1 (set by the domain-edge-integration workflow)"


class NginxEdgeMixin:
    """A real Nginx + the real agent in a temp directory. Usable from plain unittest classes and from Django live-server test cases:
    call ``start_edge()`` / ``stop_edge()`` from ``setUpClass`` / ``tearDownClass``."""

    certbot_newkey = ["-newkey", "rsa:2048"]
    nginx_workers = 1
    nginx_http_extra = ""  # extra directives for the http { } block (e.g. the server_names_hash tuning the scale profile verifies)

    @classmethod
    def configure(cls, raw):
        """Hook for subclasses that need a different agent configuration (e.g. a real certbot against a local ACME server)."""
        return raw

    @classmethod
    def app_snippet_text(cls) -> str:
        """The application location block every managed domain includes. Subclasses may proxy to a real application server instead."""
        return 'location / { default_type text/plain; return 200 "app-for-$host\\n"; }\n'

    @classmethod
    def start_edge(cls):
        cls.tmp = tempfile.mkdtemp(prefix="edge-it-")
        t = cls.tmp
        cls.pki = make_pki()
        cls.http_port, cls.https_port = free_port(), free_port()
        for sub in ("spool/pending", "spool/cancel", "spool/fence", "spool/processing", "spool/results", "state", "nginx.d", "acme", "le", "nginxtmp"):
            os.makedirs(f"{t}/{sub}", exist_ok=True)
        Path(f"{t}/app.conf").write_text(cls.app_snippet_text())
        Path(f"{t}/nginx.conf").write_text(textwrap.dedent(f"""\
            daemon off;
            worker_processes {cls.nginx_workers};
            pid {t}/nginx.pid;
            error_log {t}/error.log notice;
            events {{ worker_connections 256; }}
            http {{
                access_log off;
                {cls.nginx_http_extra}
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
            "newkey": list(cls.certbot_newkey),
        })
        certbot.chmod(certbot.stat().st_mode | stat.S_IXUSR)
        nginx_args = ["-p", f"{t}/", "-c", f"{t}/nginx.conf"]
        # Fault injection for the reload step (real nginx otherwise): FAIL_RELOAD_ONCE fails exactly one reload, FAIL_RELOAD_NTH=n fails the n-th; NOOP_RELOAD reports
        # success without reloading (the workers keep serving the OLD configuration/certificate).
        wrapper = Path(f"{t}/reload-wrapper")
        wrapper.write_text(textwrap.dedent(f"""\
            #!/bin/sh
            if [ -e {t}/le/FAIL_RELOAD_ONCE ]; then rm -f {t}/le/FAIL_RELOAD_ONCE; echo "injected reload failure" >&2; exit 1; fi
            if [ -e {t}/le/FAIL_RELOAD_NTH ]; then
                n=$(($(cat {t}/le/FAIL_RELOAD_NTH) - 1))
                if [ "$n" -le 0 ]; then rm -f {t}/le/FAIL_RELOAD_NTH; echo "injected reload failure" >&2; exit 1; fi
                echo "$n" > {t}/le/FAIL_RELOAD_NTH
            fi
            if [ -e {t}/le/NOOP_RELOAD ]; then exit 0; fi
            exec {NGINX} {' '.join(nginx_args)} -s reload
        """))
        wrapper.chmod(0o755)
        cls.raw = {
            "spool_dir": f"{t}/spool", "state_dir": f"{t}/state", "nginx_conf_dir": f"{t}/nginx.d", "acme_webroot": f"{t}/acme",
            "letsencrypt_dir": f"{t}/le", "app_snippet": f"{t}/app.conf", "acme_email": "ops@example.com",
            "allowed_job_uids": [os.getuid()], "denied_suffixes": ["rastisi.ir"], "nginx_bin": NGINX, "certbot_bin": str(certbot),
            "openssl_bin": OPENSSL, "nginx_extra_args": nginx_args, "reload_command": [str(wrapper)],
            "http_port": cls.http_port, "https_port": cls.https_port, "ipv6": False, "max_issuances_per_hour": 1000,
            "loopback_http_port": cls.http_port, "loopback_https_port": cls.https_port, "served_check_timeout_seconds": 15,
        }
        cls.raw = cls.configure(cls.raw)
        cls.cfg = agent_mod.Config(cls.raw)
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
    def stop_edge(cls):
        try:
            cls.proc.terminate()
            cls.proc.wait(timeout=10)
        except Exception:  # noqa: BLE001
            cls.proc.kill()
        if cls.pki:
            cls.pki.cleanup()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # -- helpers -------------------------------------------------------------------------------------------------------------
    @classmethod
    def nginx_workers_info(cls) -> dict[int, str] | None:
        """Map ``{pid: cmdline_title}`` for the Nginx master's worker children; None where /proc is unavailable."""
        try:
            master = int(Path(f"{cls.tmp}/nginx.pid").read_text().strip())
        except (OSError, ValueError):
            return None
        if not os.path.isdir("/proc"):
            return None
        workers: dict[int, str] = {}
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            try:
                stat_fields = Path(f"/proc/{entry}/stat").read_text().rsplit(")", 1)[1].split()
                if int(stat_fields[1]) != master:        # field 4 of /proc/<pid>/stat is the parent pid
                    continue
                workers[int(entry)] = Path(f"/proc/{entry}/cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace").strip()
            except (OSError, IndexError, ValueError):
                continue
        return workers

    @classmethod
    def nginx_worker_titles(cls) -> list[str] | None:
        """Process titles of the master's children (``nginx: worker process`` or ``... is shutting down``); None where /proc is unavailable."""
        workers = cls.nginx_workers_info()
        return None if workers is None else list(workers.values())

    @classmethod
    def wait_for_reload_to_settle(cls, timeout: float = 15.0, *, previous_pids: set[int] | None = None) -> None:
        """Block until EVERY worker serves the current configuration: exactly ``nginx_workers`` workers, none ``is shutting down``, and
        (when ``previous_pids`` is supplied) every pre-reload worker PID has been replaced by a newly forked post-reload worker.

        ``nginx -s reload`` returns as soon as SIGHUP is sent—often BEFORE the master has even forked the new workers or marked the old
        workers as ``shutting down``. Without checking ``previous_pids``, a caller polling immediately after ``nginx -s reload`` can
        observe the pre-reload worker still alive and alone, return prematurely, and receive a 404 from the old configuration."""
        deadline = time.monotonic() + timeout
        while True:
            workers = cls.nginx_workers_info()
            if workers is None:
                time.sleep(0.5)          # no /proc: the only option is a bounded pause
                return
            titles = list(workers.values())
            pids_replaced = not previous_pids or set(workers).isdisjoint(previous_pids)
            if len(titles) == cls.nginx_workers and not any("shutting down" in t for t in titles) and pids_replaced:
                return
            if time.monotonic() >= deadline:
                raise AssertionError(f"nginx did not finish the reload within {timeout}s: workers={workers} previous_pids={previous_pids}")
            time.sleep(0.02)

    @classmethod
    def reload_and_settle(cls, agent=None, *, timeout: float = 15.0) -> None:
        """Reload Nginx and wait until all pre-reload worker PIDs are replaced by freshly forked workers."""
        before = cls.nginx_workers_info()
        previous_pids = set(before) if before else None
        (agent or cls.agent).nginx_reload()
        cls.wait_for_reload_to_settle(timeout=timeout, previous_pids=previous_pids)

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
        for flag in ("FORCE_NEW", "FAIL", "CORRUPT_KEY", "FAIL_RELOAD_ONCE", "FAIL_RELOAD_NTH", "NOOP_RELOAD"):
            try:
                os.unlink(f"{self.tmp}/le/{flag}")
            except OSError:
                pass



@unittest.skipUnless(EDGE_ENV_OK, EDGE_SKIP_REASON)
class RealNginxBase(NginxEdgeMixin, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.start_edge()

    @classmethod
    def tearDownClass(cls):
        cls.stop_edge()


class RealNginxEdgeTests(RealNginxBase):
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

        self.wait_for_reload_to_settle()      # the status of a plain-HTTP request must come from the CURRENT configuration, never from an old worker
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
        self.reload_and_settle(self.agent)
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
            self.reload_and_settle(self.agent)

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

    @unittest.skipUnless(os.path.isdir("/proc"), "needs /proc to observe the worker processes")
    def test_9b_a_reload_leaves_old_workers_alive_while_they_hold_a_connection_and_the_settle_step_waits_for_them(self):
        """The mechanism behind a 404 right after a reload (the former flake of test 5), shown instead of assumed: ``nginx -s reload`` returns
        at once, and an old worker that still holds a connection keeps running, with the PREVIOUS configuration, until that connection ends."""
        self.wait_for_reload_to_settle()
        holder = socket.create_connection(("127.0.0.1", self.http_port), timeout=5)
        try:
            holder.sendall(b"GET / HTTP/1.1\r\nHost: shop-one.example.com\r\n")        # an unfinished request: the worker must wait for it
            time.sleep(0.2)
            self.agent.nginx_reload()
            deadline = time.monotonic() + 10
            while not any("shutting down" in t for t in (self.nginx_worker_titles() or [])):
                self.assertLess(time.monotonic(), deadline, f"no old worker was kept alive: {self.nginx_worker_titles()}")
                time.sleep(0.02)
            with self.assertRaises(AssertionError):
                self.wait_for_reload_to_settle(timeout=0.5)          # the helper sees the old worker and does not pretend the reload is complete
        finally:
            holder.close()
        self.wait_for_reload_to_settle()                              # once the connection ends the old worker exits and the reload is complete
        self.assertEqual(len(self.nginx_worker_titles()), self.nginx_workers)
        self.assertEqual(self._http_get("shop-one.example.com", "/")[0], 301)

    @unittest.skipUnless(os.path.isdir("/proc"), "needs /proc to observe the worker processes")
    def test_9c_reload_and_settle_waits_until_old_worker_pids_are_replaced(self):
        """Regression for the Scenario J SIGHUP race: ``reload_and_settle`` never returns before Nginx replaces pre-reload worker PIDs."""
        main = Path(f"{self.tmp}/nginx.conf")
        original = main.read_text()
        try:
            for i in range(10):
                host = f"manual-race-{i}.example.com"
                before_pids = set(self.nginx_workers_info() or {})
                main.write_text(original.replace("include ", f"server {{ listen {self.http_port}; server_name {host}; return 200 'hand-written-{i}'; }}\n    include ", 1))
                self.reload_and_settle(self.agent)
                after_pids = set(self.nginx_workers_info() or {})
                self.assertTrue(after_pids.isdisjoint(before_pids), f"worker PIDs were not replaced on iteration {i}: {before_pids} -> {after_pids}")
                import http.client
                conn = http.client.HTTPConnection("127.0.0.1", self.http_port, timeout=5)
                try:
                    conn.request("GET", "/", headers={"Host": host})
                    resp = conn.getresponse()
                    status, body = resp.status, resp.read().decode()
                finally:
                    conn.close()
                self.assertEqual((status, body), (200, f"hand-written-{i}"))
        finally:
            main.write_text(original)
            self.reload_and_settle(self.agent)

    @unittest.skipUnless(os.path.isdir("/proc"), "needs /proc to observe the worker processes")
    def test_9d_provision_http_redirect_never_observes_stale_503_after_worker_settle(self):
        """Regression for FINAL-04: after provision() upgrades a host from HTTP-only (503) to HTTPS (301),
        waiting for pre-provision Nginx worker PIDs to be replaced guarantees plain HTTP returns 301, never 503."""
        for i in range(5):
            host = f"redirect-settle-{i}.example.com"
            before_pids = set(self.nginx_workers_info() or {})
            result = self.agent.provision(host)
            self.assertTrue(result["served_certificate_verified"])
            self.wait_for_reload_to_settle(previous_pids=before_pids)
            status, location = self._http_get(host, "/anything")
            self.assertEqual(status, 301, f"expected 301 after settle on iteration {i}, got {status}")
            self.assertEqual(location, f"https://{host}/anything")


class RealNginxRestoreTests(RealNginxBase):
    """The operator's «restore the last verified configuration» against REAL Nginx: drift is undone, the served certificate is proven, and a
    restore that Nginx rejects puts the exact current file back with the service answering."""

    def test_1_a_drifted_configuration_is_restored_and_the_right_certificate_is_served_again(self):
        host = "restore-one.example.com"
        self.agent.provision(host)
        good = Path(self.cfg.conf_path(host)).read_bytes()
        served_before = self.client_get(host)
        Path(self.cfg.conf_path(host)).write_bytes(good + b"\n# drifted by hand\n")
        self.assertNotEqual(Path(self.cfg.conf_path(host)).read_bytes(), good)
        result = self.agent.restore(host)
        self.assertTrue(result["restored"])
        self.assertEqual(Path(self.cfg.conf_path(host)).read_bytes(), good)
        status, body, fingerprint = self.client_get(host)
        self.assertEqual((status, body.strip()), (200, f"app-for-{host}"))
        self.assertEqual(fingerprint, served_before[2])
        self.assertEqual(fingerprint, leaf_sha256(f"{self.cfg.live(host)}/fullchain.pem"))

    def test_2_a_restore_that_nginx_rejects_puts_the_current_file_back_and_the_service_keeps_answering(self):
        host = "restore-two.example.com"
        self.agent.provision(host)
        last_good = Path(self.cfg.state_dir, "last-good", f"{host}.conf")
        last_good.write_text("this is not valid nginx configuration;\n")          # a corrupted «last good» copy
        current = Path(self.cfg.conf_path(host)).read_bytes() + b"\n# harmless comment\n"
        Path(self.cfg.conf_path(host)).write_bytes(current)
        with self.assertRaises(agent_mod.AgentError) as ctx:
            self.agent.restore(host)
        self.assertEqual(ctx.exception.category, "nginx_invalid")
        self.assertEqual(Path(self.cfg.conf_path(host)).read_bytes(), current)
        self.assertTrue(self.agent.nginx_test()[0])
        self.assertEqual(self.client_get(host)[:2], (200, f"app-for-{host}\n"))

    def test_3_nothing_to_restore_for_a_host_the_agent_never_provisioned(self):
        with self.assertRaises(agent_mod.AgentError) as ctx:
            self.agent.restore("never-provisioned.example.com")
        self.assertEqual(ctx.exception.category, "no_last_good")


class SimulatedCrash(BaseException):
    """Process death: not an AgentError, so no agent code path may catch it and tidy up."""


class CrashingRunner(agent_mod.Runner):
    def __init__(self):
        self.crash_after_certbot = False

    def run(self, argv, *, timeout):
        out = super().run(argv, timeout=timeout)
        if self.crash_after_certbot and os.path.basename(argv[0]) == "fake-certbot" and out[0] == 0:
            raise SimulatedCrash()
        return out


class RealNginxFailureTests(RealNginxBase):
    """REVIEW-03: every failure mode against REAL Nginx with continuous client traffic on two unrelated domains.

    Proven per scenario: the previous HTTPS configuration is back byte for byte, the certificate Nginx SERVES is accountable (the
    one served before, never silently a different one), other domains saw zero errors, and the failure was classified."""

    SECOND = "second-guard.example.org"
    STEADY, VICTIM = "steady.example.com", "victim.example.com"
    _http_get = RealNginxEdgeTests._http_get

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.agent.provision(cls.STEADY)
        cls.agent.provision(cls.SECOND)
        cls.agent.provision(cls.VICTIM)
        Path(f"{cls.tmp}/app-bad.conf").write_text("this_is_not_a_directive on;\n")
        Path(f"{cls.tmp}/app-v2.conf").write_text('location / { default_type text/plain; return 200 "v2-for-$host\\n"; }\n')

    def agent_with(self, snippet, runner=None):
        agent = agent_mod.Agent(agent_mod.Config({**self.raw, "app_snippet": f"{self.tmp}/{snippet}"}), runner)
        agent.ensure_dirs()
        return agent

    def conf_bytes(self, host):
        return Path(self.cfg.conf_path(host)).read_bytes()

    class _Traffic:
        def __init__(self, test, host):
            self.test, self.host = test, host
            self.stats = {"total": 0, "errors": 0, "lat": []}
            self.stop = threading.Event()
            self.threads = [threading.Thread(target=test.traffic, args=(host, self.stop, self.stats), daemon=True) for _ in range(3)]

        def __enter__(self):
            [t.start() for t in self.threads]
            time.sleep(0.3)
            return self

        def __exit__(self, *exc):
            time.sleep(0.3)
            self.stop.set()
            [t.join(timeout=10) for t in self.threads]
            print(f"\nEDGE_FAILURE_CONTINUITY host={self.host} requests={self.stats['total']} errors={self.stats['errors']}")
            if exc[0] is None:
                self.test.assertGreater(self.stats["total"], 30)
                self.test.assertEqual(self.stats["errors"], 0, "an unrelated domain saw errors during the failure scenario")

    def traffic_on_steady(self):
        from contextlib import ExitStack
        with ExitStack() as stack:
            for host in (self.STEADY, self.SECOND):
                stack.enter_context(self._Traffic(self, host))
            return stack.pop_all()

    def test_0_worker_replacement_keeps_both_hosts_available(self):
        before = self.nginx_workers_info()
        with self.traffic_on_steady():
            self.reload_and_settle(self.agent)
        if before is not None:
            self.assertTrue(set(before).isdisjoint(self.nginx_workers_info()))
        self.assert_healthy()

    def assert_healthy(self):
        self.assertTrue(self.agent.nginx_test()[0])
        for host in (self.STEADY, self.VICTIM):
            self.assertEqual(self.client_get(host)[:2][0], 200)
        leftovers = [n for n in os.listdir(self.cfg.nginx_conf_dir) if not n.endswith(".conf")]
        self.assertEqual(leftovers, [], "temporary files left in the managed include directory")

    def test_1_new_domain_failures_never_disturb_other_domains(self):
        with self.traffic_on_steady():
            Path(f"{self.tmp}/le/FAIL").write_text("1")
            with self.assertRaises(agent_mod.AgentError) as acme:
                self.agent.provision("new-a.example.net")
            self.assertEqual(acme.exception.category, "acme_validation_failed")
            os.unlink(f"{self.tmp}/le/FAIL")
            Path(f"{self.tmp}/le/CORRUPT_KEY").write_text("1")
            with self.assertRaises(agent_mod.AgentError) as bad:
                self.agent.provision("new-b.example.net")
            self.assertEqual(bad.exception.category, "nginx_invalid")
            os.unlink(f"{self.tmp}/le/CORRUPT_KEY")
            Path(f"{self.tmp}/le/FAIL_RELOAD_NTH").write_text("2")  # the HTTP stage reloads fine; the HTTPS activation reload fails
            with self.assertRaises(agent_mod.AgentError) as reload_failed:
                self.agent.provision("new-c.example.net")
            self.assertEqual(reload_failed.exception.category, "reload_failed")
            # every failed NEW domain is left as a valid, neutral HTTP-only edge (503), never as broken or half-HTTPS config
            for host in ("new-a.example.net", "new-b.example.net", "new-c.example.net"):
                self.assertEqual(self.conf_bytes(host).decode(), agent_mod.render_http_only(host, self.cfg), host)
        self.assert_healthy()

    def test_2_reprovision_with_invalid_config_restores_the_exact_previous_https_config_and_service(self):
        before_bytes = self.conf_bytes(self.VICTIM)
        served_before = self.client_get(self.VICTIM)
        with self.traffic_on_steady():
            with self.assertRaises(agent_mod.AgentError) as ctx:
                self.agent_with("app-bad.conf").provision(self.VICTIM)
        self.assertEqual(ctx.exception.category, "nginx_invalid")
        self.assertEqual(self.conf_bytes(self.VICTIM), before_bytes)
        self.assertTrue(ctx.exception.details["rollback_verified"])
        self.assertEqual(self.client_get(self.VICTIM), served_before)  # same status, same body, same served certificate
        self.assert_healthy()

    def test_3_reprovision_whose_reload_fails_restores_the_previous_config_and_proves_service(self):
        before_bytes = self.conf_bytes(self.VICTIM)
        served_before = self.client_get(self.VICTIM)
        with self.traffic_on_steady():
            Path(f"{self.tmp}/le/FAIL_RELOAD_ONCE").write_text("1")
            with self.assertRaises(agent_mod.AgentError) as ctx:
                self.agent_with("app-v2.conf").provision(self.VICTIM)
        self.assertEqual(ctx.exception.category, "reload_failed")
        self.assertEqual(self.conf_bytes(self.VICTIM), before_bytes)
        self.assertTrue(ctx.exception.details["rollback_verified"])
        self.assertEqual(self.client_get(self.VICTIM), served_before)
        self.assertTrue(self.client_get(self.VICTIM)[1].startswith("app-for-"))  # still the OLD application config, not v2
        self.assert_healthy()

    def test_4_a_certificate_on_disk_that_nginx_does_not_serve_is_reported_as_a_mismatch_not_as_success(self):
        host = self.VICTIM
        before_bytes = self.conf_bytes(host)
        served_before = self.client_get(host)[2]
        old_timeout = self.cfg.served_check_timeout
        self.cfg.served_check_timeout = 2
        try:
            with self.traffic_on_steady():
                Path(f"{self.tmp}/le/FORCE_NEW").write_text("1")
                Path(f"{self.tmp}/le/NOOP_RELOAD").write_text("1")  # "reload" reports success but the workers keep the old certificate
                with self.assertRaises(agent_mod.AgentError) as ctx:
                    self.agent.renew(host)
        finally:
            self.cfg.served_check_timeout = old_timeout
        err = ctx.exception
        on_disk = leaf_sha256(f"{self.cfg.live(host)}/fullchain.pem")
        self.assertEqual(err.category, "served_certificate_mismatch")
        self.assertNotEqual(on_disk, served_before)  # the disk really has a different certificate than the one being served
        self.assertEqual(err.details["on_disk_fingerprint_sha256"], on_disk)
        self.assertEqual(err.details["served_fingerprint_sha256"], served_before)
        self.assertTrue(err.details["served_unchanged"])
        self.assertEqual(self.conf_bytes(host), before_bytes)
        self.assertEqual(self.client_get(host)[2], served_before)  # the customer still gets the OLD, still valid certificate
        # recovery: the next real reload (agent cycle or the certbot deploy hook) activates the certificate that is on disk
        os.unlink(f"{self.tmp}/le/NOOP_RELOAD")
        os.unlink(f"{self.tmp}/le/FORCE_NEW")
        self.agent.nginx_reload()
        self.assertEqual(self._wait_served(host), on_disk)
        self.assertIn("served_certificate_verified", self.agent.renew(host)["steps"])
        self.assert_healthy()

    def _wait_served(self, host):
        deadline = time.time() + 10
        while True:
            fp = self.client_get(host)[2]
            if fp == leaf_sha256(f"{self.cfg.live(host)}/fullchain.pem") or time.time() > deadline:
                return fp
            time.sleep(0.2)

    def test_5_renewal_followed_by_a_failed_reload_keeps_serving_and_keeps_usable_certificate_material(self):
        host = self.VICTIM
        before_bytes = self.conf_bytes(host)
        served_before = self.client_get(host)[2]
        with self.traffic_on_steady():
            Path(f"{self.tmp}/le/FORCE_NEW").write_text("1")
            Path(f"{self.tmp}/le/FAIL_RELOAD_ONCE").write_text("1")
            with self.assertRaises(agent_mod.AgentError) as ctx:
                self.agent.renew(host)
        os.unlink(f"{self.tmp}/le/FORCE_NEW")
        err = ctx.exception
        on_disk = leaf_sha256(f"{self.cfg.live(host)}/fullchain.pem")
        self.assertEqual(err.category, "reload_failed")
        self.assertTrue(err.details["served_unchanged"])
        self.assertNotEqual(err.details["on_disk_fingerprint_sha256"], err.details["served_fingerprint_sha256"])
        self.assertEqual(self.conf_bytes(host), before_bytes)
        self.assertEqual(self.client_get(host)[2], served_before)
        # the renewed material on disk is complete and consistent (certificate and private key belong together)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(f"{self.cfg.live(host)}/fullchain.pem", f"{self.cfg.live(host)}/privkey.pem")
        self.assertEqual(stat.S_IMODE(os.stat(f"{self.cfg.live(host)}/privkey.pem").st_mode) & 0o077, 0)
        # recovery without any manual repair: the next attempt only has to reload
        self.agent.nginx_reload()
        self.assertEqual(self._wait_served(host), on_disk)
        self.assert_healthy()

    def test_6_a_crash_between_issuance_and_activation_is_resumed_without_a_second_issuance(self):
        import json
        import uuid

        host = "crash.example.org"
        runner = CrashingRunner()
        runner.crash_after_certbot = True
        crashing = agent_mod.Agent(self.cfg, runner)
        op = str(uuid.uuid4())
        now = int(time.time())
        job = {"v": 1, "op_id": op, "kind": "provision", "hostname": host, "generation": 0, "issued_at": now, "expires_at": now + 600}
        path = Path(self.cfg.pending, f"{op}.json")
        path.write_text(json.dumps(job))
        path.chmod(0o640)
        with self.traffic_on_steady():
            with self.assertRaises(SimulatedCrash):
                crashing.run_once()
            # the process "died": certificate issued, HTTPS not activated, job still claimed
            self.assertTrue(Path(f"{self.cfg.live(host)}/fullchain.pem").exists())
            self.assertEqual(self.conf_bytes(host).decode(), agent_mod.render_http_only(host, self.cfg))
            self.assertEqual(os.listdir(self.cfg.processing), [f"{op}.json"])
            issued_before = leaf_sha256(f"{self.cfg.live(host)}/fullchain.pem")
            report = self.agent.run_once()  # the next cycle (e.g. the systemd timer) resumes it
        self.assertEqual(report["processed"], 1)
        result = json.loads(Path(self.cfg.results, f"{op}.json").read_text())
        self.assertEqual((result["status"], result["served_certificate_verified"]), ("succeeded", True))
        self.assertIn("certificate_reused", result["steps"])  # no second issuance
        self.assertEqual(self.client_get(host)[2], issued_before)
        self.assertEqual(os.listdir(self.cfg.processing), [])
        self.assert_healthy()

    def test_7_after_every_failure_the_whole_edge_is_back_to_a_known_good_state(self):
        for host in (self.STEADY, self.VICTIM, "crash.example.org"):
            status, body, _ = self.client_get(host)
            self.assertEqual((status, body.strip()), (200, f"app-for-{host}"))
        self.assertEqual(self.agent.reconcile_environment()["restored"], [])
        self.assert_healthy()



if __name__ == "__main__":
    unittest.main()
