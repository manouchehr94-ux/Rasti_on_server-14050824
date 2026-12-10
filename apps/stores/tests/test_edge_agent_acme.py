"""The edge agent with the REAL Certbot against a REAL ACME server (Pebble) and a REAL Nginx. Standard library only.

What is real here: the ACME protocol (account, order, authorization, http-01 challenge, finalization, download), the actual ``certbot``
executable, the challenge request travelling through the Nginx server block the AGENT generated, certificate chain validation of the
served certificate against Pebble's root, renewal, and the failure shapes a customer can really cause (DNS pointing elsewhere, no DNS,
CA unreachable).
What is NOT real: the CA is Pebble (a test server), DNS is Pebble's ``pebble-challtestsrv`` mock, and no public CA, public DNS or
production system is involved. CA rate limits are not emulated by Pebble: that classification is covered by the unit tests only.

Runs only in the ``domain-edge-integration`` workflow (``RASTISI_RUN_ACME_PEBBLE=1`` plus the ``PEBBLE_*`` variables set there).
"""

import json
import os
import shutil
import socket
import ssl
import subprocess
import threading
import time
import unittest
import urllib.request
from pathlib import Path

from apps.stores.tests.test_edge_agent_integration import (
    EDGE_ENV_OK, NGINX, OPENSSL, RealNginxBase, agent_mod, free_port, leaf_sha256,
)

PEBBLE = os.environ.get("PEBBLE_BIN", "")
CHALLTESTSRV = os.environ.get("PEBBLE_CHALLTESTSRV_BIN", "")
PEBBLE_SRC = os.environ.get("PEBBLE_SRC_DIR", "")
CERTBOT = os.environ.get("CERTBOT_BIN", "") or shutil.which("certbot") or ""


PEBBLE_OK = bool(os.environ.get("RASTISI_RUN_ACME_PEBBLE") == "1" and PEBBLE and CHALLTESTSRV and CERTBOT and PEBBLE_SRC)
PEBBLE_SKIP_REASON = "needs RASTISI_RUN_ACME_PEBBLE=1, PEBBLE_BIN, PEBBLE_CHALLTESTSRV_BIN, PEBBLE_SRC_DIR and certbot (set by the domain-edge-integration workflow)"


class PebbleMixin:
    """Pebble (a real ACME server) + pebble-challtestsrv (mock DNS) + the REAL certbot as the agent's issuer. Combine with ``NginxEdgeMixin``."""

    GOOD, GOOD2, ELSEWHERE, NODNS = "ok.acme.test", "ok2.acme.test", "elsewhere.acme.test", "nodns.acme.test"

    @classmethod
    def configure(cls, raw):
        t = cls.tmp
        cls.acme_port, cls.mgmt_port, cls.tls_port = free_port(), free_port(), free_port()
        cls.dns_port, cls.chall_mgmt_port = free_port(), free_port()
        cls.certbot_args = ["--no-verify-ssl", f"--config-dir={t}/le", f"--work-dir={t}/certbot-work", f"--logs-dir={t}/certbot-logs"]
        return {**raw, "certbot_bin": CERTBOT, "acme_server": f"https://127.0.0.1:{cls.acme_port}/dir", "certbot_extra_args": cls.certbot_args,
                "certbot_timeout_seconds": 150, "served_check_timeout_seconds": 15}

    @classmethod
    def start_pebble(cls):
        t = cls.tmp
        Path(f"{t}/certbot-work").mkdir(exist_ok=True)
        Path(f"{t}/certbot-logs").mkdir(exist_ok=True)
        cls.procs = []
        cls.pebble_config = Path(f"{t}/pebble-config.json")
        cls.pebble_config.write_text(json.dumps({"pebble": {
            "listenAddress": f"127.0.0.1:{cls.acme_port}", "managementListenAddress": f"127.0.0.1:{cls.mgmt_port}",
            "certificate": f"{PEBBLE_SRC}/test/certs/localhost/cert.pem", "privateKey": f"{PEBBLE_SRC}/test/certs/localhost/key.pem",
            "httpPort": cls.http_port, "tlsPort": cls.tls_port, "ocspResponderURL": "", "externalAccountBindingRequired": False,
            "domainBlocklist": ["blocked-domain.example"], "retryAfter": {"authz": 1, "order": 1}, "keyAlgorithm": "ecdsa",
            "profiles": {"default": {"description": "default", "validityPeriod": 7776000}},
        }}))
        env = {**os.environ, "PEBBLE_VA_NOSLEEP": "1", "PEBBLE_WFE_NONCEREJECT": "0"}
        log = open(f"{t}/pebble.log", "wb")
        cls.procs.append(subprocess.Popen(
            [CHALLTESTSRV, "-http01", "", "-https01", "", "-tlsalpn01", "", "-dnsserver", f"127.0.0.1:{cls.dns_port}",
             "-management", f"127.0.0.1:{cls.chall_mgmt_port}"], stdout=log, stderr=subprocess.STDOUT))
        cls._wait_port(cls.chall_mgmt_port)
        cls.procs.append(subprocess.Popen([PEBBLE, "-config", str(cls.pebble_config), "-dnsserver", f"127.0.0.1:{cls.dns_port}"],
                                          env=env, stdout=log, stderr=subprocess.STDOUT))
        cls._wait_port(cls.acme_port)
        cls._wait_port(cls.mgmt_port)
        # explicit DNS: good hosts -> this machine (where the agent's Nginx answers the challenge); ELSEWHERE -> a blackhole; NODNS -> nothing
        for host in (cls.GOOD, cls.GOOD2, *getattr(cls, "EXTRA_DNS_HOSTS", ())):
            cls._challtest("add-a", {"host": host, "addresses": ["127.0.0.1"]})
        cls._challtest("add-a", {"host": cls.ELSEWHERE, "addresses": ["192.0.2.1"]})
        cls._challtest("set-default-ipv4", {"ip": ""})
        cls._challtest("set-default-ipv6", {"ip": ""})
        minica = ssl.create_default_context(cafile=f"{PEBBLE_SRC}/test/certs/pebble.minica.pem")
        root = urllib.request.urlopen(f"https://localhost:{cls.mgmt_port}/roots/0", context=minica, timeout=10).read()
        cls.root_pem = Path(f"{t}/pebble-root.pem")
        cls.root_pem.write_bytes(root)

    @classmethod
    def stop_pebble(cls):
        for proc in getattr(cls, "procs", []):
            try:
                proc.terminate()
                proc.wait(timeout=10)
            except Exception:  # noqa: BLE001
                proc.kill()
        log = Path(f"{cls.tmp}/pebble.log")
        if log.exists():
            print("\n--- pebble/challtestsrv log (tail) ---\n" + "\n".join(log.read_text(errors="replace").splitlines()[-25:]))

    @staticmethod
    def _wait_port(port, seconds=20):
        deadline = time.time() + seconds
        while time.time() < deadline:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
                return
            except OSError:
                time.sleep(0.2)
        raise RuntimeError(f"port {port} did not open")

    @classmethod
    def _challtest(cls, path, body):
        request = urllib.request.Request(f"http://127.0.0.1:{cls.chall_mgmt_port}/{path}", data=json.dumps(body).encode(), method="POST")
        urllib.request.urlopen(request, timeout=10).read()

    def served(self, host, path="/"):
        """(status, body, sha256 of the served leaf), verifying the chain against PEBBLE'S root and the host name through SNI.
        The response is decoded by ``http.client`` (the application behind Nginx may answer chunked)."""
        import hashlib
        import http.client

        context = ssl.create_default_context(cafile=str(self.root_pem))
        raw = socket.create_connection(("127.0.0.1", self.https_port), timeout=10)
        conn = http.client.HTTPSConnection("127.0.0.1", self.https_port, timeout=10, context=context)
        try:
            conn.sock = context.wrap_socket(raw, server_hostname=host)
            der = conn.sock.getpeercert(binary_form=True)
            conn.request("GET", path, headers={"Host": host, "Connection": "close"})
            response = conn.getresponse()
            body = response.read().decode("utf-8", "replace").strip()
            return response.status, body, hashlib.sha256(der).hexdigest()
        finally:
            conn.close()


@unittest.skipUnless(PEBBLE_OK and EDGE_ENV_OK, PEBBLE_SKIP_REASON)
class RealCertbotPebbleTests(PebbleMixin, RealNginxBase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.start_pebble()

    @classmethod
    def tearDownClass(cls):
        cls.stop_pebble()
        super().tearDownClass()

    # --- helpers -----------------------------------------------------------------------------------------------------------
    def agent_with(self, **overrides):
        raw = {**self.raw, **overrides}
        agent = agent_mod.Agent(agent_mod.Config(raw))
        agent.ensure_dirs()
        return agent

    # --- tests (name order builds state) -----------------------------------------------------------------------------------
    def test_0_the_certbot_flag_the_agent_relies_on_exists(self):
        out = subprocess.run([CERTBOT, "--help", "all"], capture_output=True, text=True, timeout=60).stdout
        self.assertIn("--no-verify-ssl", out)
        version = subprocess.run([CERTBOT, "--version"], capture_output=True, text=True, timeout=60)
        print("\nACME_ENV certbot=", (version.stdout + version.stderr).strip(), "pebble=", os.environ.get("PEBBLE_VERSION", "?"))

    def test_1_real_issuance_through_the_agents_own_nginx_challenge_route(self):
        result = self.agent.provision(self.GOOD)
        self.assertEqual(result["steps"], ["http_config", "challenge_route", "certificate_issued", "https_config", "served_certificate_verified"])
        status, body, fingerprint = self.served(self.GOOD)  # chain validated against Pebble's ROOT, host name against the SAN
        self.assertEqual((status, body), (200, f"app-for-{self.GOOD}"))
        self.assertEqual(fingerprint, result["certificate"]["fingerprint_sha256"])
        live = Path(self.cfg.live(self.GOOD))
        self.assertEqual(leaf_sha256(live / "fullchain.pem"), fingerprint)
        self.assertTrue((live / "privkey.pem").is_symlink() or (live / "privkey.pem").exists())  # certbot's live/archive layout
        key_mode = os.stat(live / "privkey.pem").st_mode & 0o777  # follows certbot's symlink into archive/
        self.assertEqual(key_mode & 0o077, 0, oct(key_mode))
        self.assertTrue(any(Path(self.cfg.letsencrypt_dir, "archive", self.GOOD).glob("privkey*.pem")))
        self.assertIn("Pebble", result["certificate"]["issuer"])

    def test_2_real_renewal_replaces_the_served_certificate_with_zero_client_errors(self):
        before = self.served(self.GOOD)[2]
        stats = {"total": 0, "errors": 0}
        stop = threading.Event()

        def hammer():
            while not stop.is_set():
                try:
                    ok = self.served(self.GOOD)[:2] == (200, f"app-for-{self.GOOD}")
                except Exception:  # noqa: BLE001
                    ok = False
                stats["total"] += 1
                stats["errors"] += 0 if ok else 1
                time.sleep(0.02)

        threads = [threading.Thread(target=hammer, daemon=True) for _ in range(3)]
        [th.start() for th in threads]
        try:
            time.sleep(0.4)
            renewing = self.agent_with(certbot_extra_args=self.certbot_args + ["--force-renewal"])
            result = renewing.renew(self.GOOD)
            time.sleep(0.4)
        finally:
            stop.set()
            [th.join(timeout=10) for th in threads]
        self.assertIn("certificate_renewed", result["steps"])
        self.assertNotEqual(result["certificate"]["fingerprint_sha256"], before)
        self.assertEqual(self.served(self.GOOD)[2], result["certificate"]["fingerprint_sha256"])
        print(f"\nACME_RENEWAL requests={stats['total']} errors={stats['errors']}")
        self.assertGreater(stats["total"], 20)
        self.assertEqual(stats["errors"], 0)
        # without --force-renewal a still-valid certificate is NOT reissued
        self.assertIn("certificate_unchanged", self.agent.renew(self.GOOD)["steps"])

    def test_3_dns_pointing_at_another_server_is_a_classified_validation_failure_and_leaves_a_valid_edge(self):
        with self.assertRaises(agent_mod.AgentError) as ctx:
            self.agent.provision(self.ELSEWHERE)
        self.assertEqual(ctx.exception.category, "acme_validation_failed")
        self.assertFalse(ctx.exception.retry_after)
        self.assertTrue(self.agent.nginx_test()[0])
        self.assertEqual(self.agent.certificate_info(self.ELSEWHERE), None)
        self.assertEqual(self.served(self.GOOD)[:2], (200, f"app-for-{self.GOOD}"))  # the unrelated domain is untouched

    def test_4_a_name_without_any_dns_record_is_a_classified_validation_failure(self):
        with self.assertRaises(agent_mod.AgentError) as ctx:
            self.agent.provision(self.NODNS)
        self.assertEqual(ctx.exception.category, "acme_validation_failed")
        self.assertTrue(self.agent.nginx_test()[0])

    def test_5_an_unreachable_ca_is_retryable_and_distinct_from_a_validation_failure(self):
        dead = self.agent_with(acme_server=f"https://127.0.0.1:{free_port()}/dir")
        with self.assertRaises(agent_mod.AgentError) as ctx:
            dead.provision(self.GOOD2)
        self.assertEqual(ctx.exception.category, "ca_unavailable")
        self.assertTrue(ctx.exception.retry_after)
        self.assertIn("ca_unavailable", agent_mod.RETRYABLE)
        self.assertTrue(self.agent.nginx_test()[0])

    def test_6_a_failed_renewal_because_the_ca_is_down_changes_nothing_that_is_served(self):
        config_before = Path(self.cfg.conf_path(self.GOOD)).read_bytes()
        served_before = self.served(self.GOOD)
        dead = self.agent_with(acme_server=f"https://127.0.0.1:{free_port()}/dir", certbot_extra_args=self.certbot_args + ["--force-renewal"])
        with self.assertRaises(agent_mod.AgentError) as ctx:
            dead.renew(self.GOOD)
        self.assertEqual(ctx.exception.category, "ca_unavailable")
        self.assertTrue(ctx.exception.details["served_unchanged"])
        self.assertEqual(Path(self.cfg.conf_path(self.GOOD)).read_bytes(), config_before)
        self.assertEqual(self.served(self.GOOD), served_before)

    def test_7_the_spool_pipeline_with_real_certbot_end_to_end(self):
        import uuid

        op = str(uuid.uuid4())
        now = int(time.time())
        job = {"v": 1, "op_id": op, "kind": "provision", "hostname": self.GOOD2, "generation": 0, "issued_at": now, "expires_at": now + 900}
        path = Path(self.cfg.pending, f"{op}.json")
        path.write_text(json.dumps(job))
        path.chmod(0o640)
        report = self.agent.run_once()
        self.assertEqual(report["processed"], 1)
        result = json.loads(Path(self.cfg.results, f"{op}.json").read_text())
        self.assertEqual((result["status"], result["served_certificate_verified"]), ("succeeded", True))
        self.assertEqual(self.served(self.GOOD2)[2], result["certificate"]["fingerprint_sha256"])
        blob = Path(self.cfg.results, f"{op}.json").read_text()
        self.assertNotIn("PRIVATE KEY", blob)
        self.assertNotIn(self.cfg.letsencrypt_dir + "/archive", blob)


if __name__ == "__main__":
    unittest.main()
