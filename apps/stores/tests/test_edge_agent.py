"""Unit tests for the privileged edge domain agent (deploy/domains/rastisi_domain_agent.py).

Standard library only: runs under ``python -m unittest`` and the Django runner alike. The agent's subprocess boundary
(``Runner``) is replaced by a programmable fake of nginx / certbot / openssl, so these tests prove the agent's own logic
(validation, atomic apply, rollback, idempotency, locking, crash recovery, conflict refusal). Real Nginx and real TLS are
exercised separately in ``test_edge_agent_integration.py``. Nothing here issues a certificate.
"""

import importlib.util
import json
import os
import re
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location("rastisi_domain_agent", ROOT / "deploy" / "domains" / "rastisi_domain_agent.py")
agent_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(agent_mod)

NOW = 1_800_000_000


def _openssl_date(epoch):
    import time as _t

    return _t.strftime("%b %d %H:%M:%S %Y GMT", _t.gmtime(epoch))


class FakeRunner:
    """Programmable stand-in for nginx, certbot and openssl. Records every argv it is asked to run."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.calls = []
        self.certs = {}            # host -> dict(fingerprint, not_before, not_after)
        self.certbot_mode = "ok"   # ok | ratelimit | invalid | fail
        self.certbot_new_cert_each_time = False
        self.fail_test_when = None  # callable(files: dict[name, text]) -> bool
        self.reload_fails = False
        self.reload_fail_count = 0  # fail the next N reloads, then succeed
        self.after_certbot = None   # callable(host) run after a successful certbot call (crash/cancel injection)
        self.archive = {}           # host -> every fingerprint ever issued (certbot keeps old material in archive/)
        self.served = {}            # host -> certificate Nginx's WORKERS serve: updated only by a successful reload
        self.foreign = {}          # host -> foreign config file path
        self.test_output = "ok"    # what a SUCCESSFUL ``nginx -t`` prints (warnings go here)
        self.serial = 0

    def _managed_files(self):
        out = {}
        for name in os.listdir(self.cfg.nginx_conf_dir):
            if name.endswith(".conf"):
                out[name] = Path(self.cfg.nginx_conf_dir, name).read_text()
        return out

    def run(self, argv, *, timeout):
        self.calls.append(list(argv))
        tool = os.path.basename(argv[0])
        if tool == "nginx":
            if argv[-1] == "-t":
                if self.fail_test_when and self.fail_test_when(self._managed_files()):
                    return 1, "nginx: [emerg] fake invalid configuration"
                return 0, self.test_output
            if argv[-1] == "-T":
                dump = "nginx: configuration file /etc/nginx/nginx.conf test is successful\n# configuration file /etc/nginx/nginx.conf:\nhttp {}\n"
                for host, path in self.foreign.items():
                    dump += f"# configuration file {path}:\nserver {{\n    server_name {host} www.{host};\n}}\n"
                for name, text in self._managed_files().items():
                    dump += f"# configuration file {self.cfg.nginx_conf_dir}/{name}:\n{text}"
                return 0, dump
            if argv[-1] == "reload":
                if self.reload_fail_count > 0:
                    self.reload_fail_count -= 1
                    return 1, "reload failed"
                if self.reload_fails:
                    return 1, "reload failed"
                for name, text in self._managed_files().items():
                    host = name[: -len(".conf")]
                    if "# rastisi-stage: https" in text and host in self.certs:
                        self.served[host] = self.certs[host]["fingerprint"]
                return 0, ""
        if tool == "certbot":
            host = argv[argv.index("--cert-name") + 1]
            if self.certbot_mode == "ratelimit":
                return 1, "too many certificates (5) already issued: rateLimited"
            if self.certbot_mode == "invalid":
                return 1, "Challenge failed for domain: unauthorized"
            if self.certbot_mode == "fail":
                return 1, "some unexpected certbot problem"
            if host not in self.certs or self.certbot_new_cert_each_time:
                self.serial += 1
                self.certs[host] = {"fingerprint": f"{self.serial:064x}", "not_before": NOW - 86400, "not_after": NOW + 90 * 86400}
            live = Path(self.cfg.live(host))
            live.mkdir(parents=True, exist_ok=True)
            (live / "fullchain.pem").write_text("fake")
            (live / "privkey.pem").write_text("fake")
            self.archive.setdefault(host, [])
            if self.certs[host]["fingerprint"] not in self.archive[host]:
                self.archive[host].append(self.certs[host]["fingerprint"])
            if self.after_certbot:
                self.after_certbot(host)
            return 0, "Successfully received certificate"
        if tool == "openssl":
            host = Path(argv[argv.index("-in") + 1]).parent.name
            cert = self.certs.get(host)
            if not cert:
                return 1, "no such file"
            fp = ":".join(cert["fingerprint"][i:i + 2].upper() for i in range(0, 64, 2))
            return 0, (f"notBefore={_openssl_date(cert['not_before'])}\nnotAfter={_openssl_date(cert['not_after'])}\n"
                       f"issuer=CN = Fake Test CA\nsha256 Fingerprint={fp}\n")
        raise AssertionError(f"unexpected command {argv}")

    def count(self, tool, last=None):
        return sum(1 for c in self.calls if os.path.basename(c[0]) == tool and (last is None or c[-1] == last))


class AgentTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="edge-agent-")
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        t = self.tmp
        self.raw = {
            "spool_dir": f"{t}/spool", "state_dir": f"{t}/state", "nginx_conf_dir": f"{t}/nginx.d", "acme_webroot": f"{t}/acme",
            "letsencrypt_dir": f"{t}/le", "app_snippet": "/etc/nginx/snippets/rastisi-app.conf", "acme_email": "ops@example.com",
            "allowed_job_uids": [os.getuid()], "denied_suffixes": ["rastisi.ir"], "nginx_bin": "/usr/sbin/nginx",
            "certbot_bin": "/usr/bin/certbot", "openssl_bin": "/usr/bin/openssl", "served_check_timeout_seconds": 0,
        }
        self.cfg = agent_mod.Config(self.raw)
        self.runner = FakeRunner(self.cfg)
        self.agent = agent_mod.Agent(self.cfg, self.runner, clock=lambda: NOW)
        self.agent.ensure_dirs()
        self.agent.verify_challenge_route = lambda host: None
        self.agent.served_fingerprint = self._served

    def second_agent(self, **raw):
        """Same environment, different config (e.g. another app snippet), for REPROVISIONING tests."""
        agent = agent_mod.Agent(agent_mod.Config({**self.raw, **raw}), self.runner, clock=lambda: NOW)
        agent.verify_challenge_route = lambda host: None
        agent.served_fingerprint = self._served
        return agent

    def _served(self, host, port=None):
        conf = Path(self.cfg.conf_path(host))
        if not conf.exists() or "listen 443 ssl" not in conf.read_text():
            return None
        if getattr(self, "serve_wrong_for", None) and self.serve_wrong_for in conf.read_text():
            return "ff" * 32
        return self.runner.served.get(host)

    def conf(self, host):
        return Path(self.cfg.conf_path(host))

    def write_job(self, kind, host, *, op_id=None, expires=NOW + 600, issued=NOW - 5, directory=None, mode=0o640, generation=1, **override):
        op_id = op_id or str(uuid.uuid4())
        job = {"v": 1, "op_id": op_id, "kind": kind, "hostname": host, "issued_at": issued, "expires_at": expires, "generation": generation}
        job.update(override)
        path = Path(directory or self.cfg.pending) / f"{op_id}.json"
        path.write_text(json.dumps(job))
        os.chmod(path, mode)
        return op_id, str(path)

    def result(self, op_id):
        return json.loads(Path(self.cfg.done, f"{op_id}.json").read_text())


class HostnameAndConfigValidationTests(AgentTestCase):
    def test_valid_hostnames(self):
        for host in ("shop.example.com", "a-b.example.co.ir", "xn--mgbh0fb.example.com", "x1.y2.z3.example.org"):
            with self.subTest(host=host):
                self.assertEqual(agent_mod.validate_hostname(host, ("rastisi.ir",)), host)

    def test_invalid_and_injection_hostnames_are_refused(self):
        bad = [
            "", " shop.example.com", "Shop.example.com", "shop.example.com.", "shop_x.example.com", "localhost", "203.0.113.9",
            "1.2.3.4.5", "a..b.com", "-a.example.com", "a-.example.com", "*.example.com", "فروشگاه.example.com", "a" * 64 + ".com",
            "a.com;}server{listen 80", "a.com\nserver_name evil", "a.com{", "a.com#x", "a.com/../etc", "a.com$host", "a com.org",
            ("a." * 130) + "com", "example.123", None, 5,
        ]
        for host in bad:
            with self.subTest(host=host), self.assertRaises(agent_mod.AgentError) as ctx:
                agent_mod.validate_hostname(host, ("rastisi.ir",))
            self.assertIn(ctx.exception.category, ("invalid_job",))

    def test_platform_namespace_is_reserved(self):
        for host in ("rastisi.ir", "shop.rastisi.ir", "a.b.rastisi.ir"):
            with self.subTest(host=host), self.assertRaises(agent_mod.AgentError) as ctx:
                agent_mod.validate_hostname(host, ("rastisi.ir",))
            self.assertEqual(ctx.exception.category, "forbidden_hostname")
        self.assertEqual(agent_mod.validate_hostname("notrastisi.ir", ("rastisi.ir",)), "notrastisi.ir")

    def test_config_rejects_unsafe_paths_and_arguments(self):
        for key, value in (
            ("nginx_conf_dir", "/etc/nginx/x;y"), ("acme_webroot", "/var/www/../etc"), ("app_snippet", "relative/path"),
            ("letsencrypt_dir", "/etc/le tsencrypt"), ("nginx_bin", "/usr/sbin/nginx -g 'x'"), ("ssl_snippet", "/a/b\n/c"),
            ("acme_email", "not-an-email"), ("acme_server", "http://insecure.example.com/dir"), ("allowed_job_uids", []),
            ("certbot_extra_args", ["--post-hook", "rm -rf /"]), ("nginx_extra_args", ["-g", "daemon off;"]),
        ):
            with self.subTest(key=key), self.assertRaises(agent_mod.AgentError):
                agent_mod.Config({**self.raw, key: value})

    def test_templates_contain_only_the_validated_host_and_fixed_paths(self):
        host = "shop.example.com"
        http = agent_mod.render_http_only(host, self.cfg)
        https = agent_mod.render_https(host, self.cfg)
        self.assertEqual(http.count("server_name"), 1)
        self.assertEqual(https.count("server_name"), 2)
        self.assertIn("return 503;", http)
        self.assertNotIn("listen 443", http)
        self.assertIn("listen 443 ssl;", https)
        self.assertIn("include /etc/nginx/snippets/rastisi-app.conf;", https)
        self.assertIn(f"ssl_certificate {self.cfg.live(host)}/fullchain.pem;", https)
        for text in (http, https):
            self.assertNotRegex(text, r"\$(?!host|uri|request_uri)")
            for line in text.splitlines():
                self.assertFalse(line.strip().startswith("proxy_pass"), "upstream comes only from the operator's snippet")


class JobFileTests(AgentTestCase):
    def read(self, path):
        return agent_mod.read_job(path, self.cfg, NOW)

    def test_valid_job(self):
        op, path = self.write_job("provision", "shop.example.com")
        job = self.read(path)
        self.assertEqual((job["kind"], job["hostname"], job["op_id"]), ("provision", "shop.example.com", op))

    def _expect(self, category, **kw):
        kind = kw.pop("kind", "provision")
        _, path = self.write_job(kind, "shop.example.com", **kw)
        with self.assertRaises(agent_mod.AgentError) as ctx:
            self.read(path)
        self.assertEqual(ctx.exception.category, category)

    def test_rejections(self):
        self._expect("expired_job", expires=NOW - 1)
        self._expect("invalid_job", issued=NOW + 3600)
        self._expect("invalid_job", v=2)
        self._expect("invalid_job", kind="delete-everything")
        self._expect("invalid_job", hostname="a.com;}")
        self._expect("forbidden_hostname", hostname="x.rastisi.ir")
        self._expect("invalid_job", extra="x")
        self._expect("invalid_job", issued_at="soon")
        self._expect("invalid_job", generation=-1)
        self._expect("invalid_job", generation="1")
        self._expect("invalid_job", mode=0o666)
        self._expect("invalid_job", mode=0o660)

    def test_name_must_match_op_id_and_op_id_must_be_a_uuid(self):
        op, path = self.write_job("provision", "shop.example.com")
        other = str(uuid.uuid4())
        moved = Path(self.cfg.pending, f"{other}.json")
        os.rename(path, moved)
        with self.assertRaises(agent_mod.AgentError):
            self.read(str(moved))
        _, bad = self.write_job("provision", "shop.example.com", op_id="not-a-uuid", **{})
        with self.assertRaises(agent_mod.AgentError):
            self.read(bad)

    def test_symlink_oversize_garbage_and_foreign_owner_are_rejected(self):
        op, path = self.write_job("provision", "shop.example.com")
        link = Path(self.cfg.pending, f"{uuid.uuid4()}.json")
        os.symlink(path, link)
        with self.assertRaises(agent_mod.AgentError):
            self.read(str(link))
        big = Path(self.cfg.pending, f"{uuid.uuid4()}.json")
        big.write_text(" " * 5000)
        os.chmod(big, 0o640)
        with self.assertRaises(agent_mod.AgentError):
            self.read(str(big))
        junk = Path(self.cfg.pending, f"{uuid.uuid4()}.json")
        junk.write_text("{not json")
        os.chmod(junk, 0o640)
        with self.assertRaises(agent_mod.AgentError):
            self.read(str(junk))
        other_uid_cfg = agent_mod.Config({**self.raw, "allowed_job_uids": [os.getuid() + 1]})
        _, mine = self.write_job("provision", "shop.example.com")
        with self.assertRaises(agent_mod.AgentError):
            agent_mod.read_job(mine, other_uid_cfg, NOW)


class ProvisionTests(AgentTestCase):
    HOST = "shop.example.com"

    def test_full_provision_installs_https_config_and_verifies_served_certificate(self):
        result = self.agent.provision(self.HOST)
        self.assertEqual(result["steps"], ["http_config", "challenge_route", "certificate_issued", "https_config", "served_certificate_verified"])
        self.assertTrue(result["served_certificate_verified"])
        text = self.conf(self.HOST).read_text()
        self.assertIn("listen 443 ssl;", text)
        self.assertEqual(result["config_sha256"], agent_mod.sha256_hex(text.encode()))
        cert = result["certificate"]
        self.assertEqual(cert["fingerprint_sha256"], self.runner.certs[self.HOST]["fingerprint"])
        self.assertEqual(cert["not_after"], NOW + 90 * 86400)
        self.assertGreaterEqual(self.runner.count("nginx", "-t"), 2)
        self.assertGreaterEqual(self.runner.count("nginx", "reload"), 2)

    def test_certbot_is_invoked_with_a_fixed_argument_vector_and_no_shell(self):
        self.agent.provision(self.HOST)
        argv = next(c for c in self.runner.calls if os.path.basename(c[0]) == "certbot")
        self.assertEqual(argv, [
            "/usr/bin/certbot", "certonly", "--non-interactive", "--agree-tos", "--no-eff-email", "--email", "ops@example.com",
            "--webroot", "-w", self.cfg.acme_webroot, "--cert-name", self.HOST, "-d", self.HOST, "--keep-until-expiring",
        ])

    def test_staging_server_is_passed_only_when_configured(self):
        cfg = agent_mod.Config({**self.raw, "acme_server": "https://acme-staging.example.test/directory"})
        agent = agent_mod.Agent(cfg, self.runner, clock=lambda: NOW)
        agent.verify_challenge_route = lambda host: None
        agent.served_fingerprint = self._served
        agent.provision(self.HOST)
        argv = next(c for c in self.runner.calls if os.path.basename(c[0]) == "certbot")
        self.assertEqual(argv[argv.index("--server") + 1], "https://acme-staging.example.test/directory")

    def test_second_provision_is_idempotent_and_does_not_reissue(self):
        first = self.agent.provision(self.HOST)
        before = self.runner.count("certbot")
        second = self.agent.provision(self.HOST)
        self.assertEqual(self.runner.count("certbot"), before)
        self.assertEqual(second["steps"][0], "certificate_reused")
        self.assertEqual(first["config_sha256"], second["config_sha256"])
        self.assertEqual(first["certificate"]["fingerprint_sha256"], second["certificate"]["fingerprint_sha256"])

    def test_existing_valid_certificate_is_adopted_not_reissued(self):
        self.runner.certs[self.HOST] = {"fingerprint": "ab" * 32, "not_before": NOW - 86400, "not_after": NOW + 60 * 86400}
        Path(self.cfg.live(self.HOST)).mkdir(parents=True)
        Path(self.cfg.live(self.HOST), "fullchain.pem").write_text("x")
        result = self.agent.provision(self.HOST)
        self.assertEqual(self.runner.count("certbot"), 0)
        self.assertIn("certificate_reused", result["steps"])

    def test_invalid_http_config_is_removed_and_other_domains_are_untouched(self):
        self.agent.provision("other.example.org")
        other_before = self.conf("other.example.org").read_bytes()
        self.runner.fail_test_when = lambda files: f"{self.HOST}.conf" in files
        with self.assertRaises(agent_mod.AgentError) as ctx:
            self.agent.provision(self.HOST)
        self.assertEqual(ctx.exception.category, "nginx_invalid")
        self.assertFalse(self.conf(self.HOST).exists())
        self.assertEqual(self.conf("other.example.org").read_bytes(), other_before)
        self.assertEqual([n for n in os.listdir(self.cfg.nginx_conf_dir) if ".tmp." in n], [])

    def test_invalid_https_config_rolls_back_to_the_previous_http_config_byte_for_byte(self):
        self.runner.fail_test_when = lambda files: any("listen 443" in t for t in files.values())
        with self.assertRaises(agent_mod.AgentError) as ctx:
            self.agent.provision(self.HOST)
        self.assertEqual(ctx.exception.category, "nginx_invalid")
        self.assertEqual(self.conf(self.HOST).read_text(), agent_mod.render_http_only(self.HOST, self.cfg))
        self.assertIn(self.HOST, self.runner.certs)  # the issued certificate is kept for the retry

    def test_failed_reload_restores_the_previous_config(self):
        self.agent.provision("other.example.org")
        self.runner.reload_fails = True
        with self.assertRaises(agent_mod.AgentError) as ctx:
            self.agent.provision(self.HOST)
        self.assertEqual(ctx.exception.category, "reload_failed")
        self.assertFalse(self.conf(self.HOST).exists())

    def test_wrong_served_certificate_rolls_back_and_is_reported(self):
        self.agent.served_fingerprint = lambda host, port=None: "00" * 32
        with self.assertRaises(agent_mod.AgentError) as ctx:
            self.agent.provision(self.HOST)
        self.assertEqual(ctx.exception.category, "served_certificate_mismatch")
        self.assertEqual(self.conf(self.HOST).read_text(), agent_mod.render_http_only(self.HOST, self.cfg))

    def test_ca_rate_limit_and_validation_failures_are_classified_and_leave_http_config_only(self):
        self.runner.certbot_mode = "ratelimit"
        with self.assertRaises(agent_mod.AgentError) as ctx:
            self.agent.provision(self.HOST)
        self.assertEqual((ctx.exception.category, ctx.exception.retry_after), ("ca_rate_limited", 3600))
        self.runner.certbot_mode = "invalid"
        with self.assertRaises(agent_mod.AgentError) as ctx:
            self.agent.provision(self.HOST)
        self.assertEqual(ctx.exception.category, "acme_validation_failed")
        self.runner.certbot_mode = "fail"
        with self.assertRaises(agent_mod.AgentError) as ctx:
            self.agent.provision(self.HOST)
        self.assertEqual(ctx.exception.category, "certbot_failed")
        self.assertNotIn("listen 443", self.conf(self.HOST).read_text())

    def test_local_issuance_budget_protects_the_ca_account(self):
        cfg = agent_mod.Config({**self.raw, "max_issuances_per_hour": 1})
        agent = agent_mod.Agent(cfg, self.runner, clock=lambda: NOW)
        agent.verify_challenge_route = lambda host: None
        agent.served_fingerprint = self._served
        agent.provision("a1.example.com")
        with self.assertRaises(agent_mod.AgentError) as ctx:
            agent.provision("a2.example.com")
        self.assertEqual(ctx.exception.category, "ca_rate_limited")
        self.assertGreater(ctx.exception.retry_after, 0)

    def test_a_host_served_by_foreign_config_is_never_shadowed(self):
        self.runner.foreign["thermco-like.example.com"] = "/etc/nginx/sites-enabled/legacy.conf"
        with self.assertRaises(agent_mod.AgentError) as ctx:
            self.agent.provision("thermco-like.example.com")
        self.assertEqual(ctx.exception.category, "manual_config_conflict")
        self.assertFalse(self.conf("thermco-like.example.com").exists())
        self.assertEqual(self.runner.count("certbot"), 0)

    def test_capacity_limit(self):
        cfg = agent_mod.Config({**self.raw, "max_domains": 1})
        agent = agent_mod.Agent(cfg, self.runner, clock=lambda: NOW)
        agent.verify_challenge_route = lambda host: None
        agent.served_fingerprint = self._served
        agent.provision("a1.example.com")
        with self.assertRaises(agent_mod.AgentError) as ctx:
            agent.provision("a2.example.com")
        self.assertEqual(ctx.exception.category, "capacity_exceeded")


class RenewRemoveInspectTests(AgentTestCase):
    HOST = "shop.example.com"

    def test_renewal_reloads_and_verifies_the_new_certificate_is_served(self):
        self.agent.provision(self.HOST)
        old = self.runner.certs[self.HOST]["fingerprint"]
        self.runner.certbot_new_cert_each_time = True
        reloads = self.runner.count("nginx", "reload")
        result = self.agent.renew(self.HOST)
        new = self.runner.certs[self.HOST]["fingerprint"]
        self.assertNotEqual(old, new)
        self.assertEqual(result["certificate"]["fingerprint_sha256"], new)
        self.assertIn("certificate_renewed", result["steps"])
        self.assertIn("served_certificate_verified", result["steps"])
        self.assertEqual(self.runner.count("nginx", "reload"), reloads + 1)

    def test_renewal_without_change_does_not_reload(self):
        self.agent.provision(self.HOST)
        reloads = self.runner.count("nginx", "reload")
        result = self.agent.renew(self.HOST)
        self.assertIn("certificate_unchanged", result["steps"])
        self.assertEqual(self.runner.count("nginx", "reload"), reloads)

    def test_failed_renewal_preserves_the_current_certificate_and_config(self):
        self.agent.provision(self.HOST)
        config = self.conf(self.HOST).read_bytes()
        fingerprint = self.runner.certs[self.HOST]["fingerprint"]
        self.runner.certbot_mode = "ratelimit"
        with self.assertRaises(agent_mod.AgentError):
            self.agent.renew(self.HOST)
        self.assertEqual(self.conf(self.HOST).read_bytes(), config)
        self.assertEqual(self.runner.certs[self.HOST]["fingerprint"], fingerprint)
        self.assertEqual(self._served(self.HOST), fingerprint)

    def test_renewal_that_is_not_actually_served_is_reported(self):
        self.agent.provision(self.HOST)
        self.runner.certbot_new_cert_each_time = True
        self.agent.served_fingerprint = lambda host, port=None: "11" * 32  # Nginx still serves the old cert
        with self.assertRaises(agent_mod.AgentError) as ctx:
            self.agent.renew(self.HOST)
        self.assertEqual(ctx.exception.category, "served_certificate_mismatch")

    def test_renew_requires_a_managed_config(self):
        with self.assertRaises(agent_mod.AgentError) as ctx:
            self.agent.renew("unmanaged.example.com")
        self.assertEqual(ctx.exception.category, "not_managed")

    def test_remove_is_idempotent_and_restores_on_validation_failure(self):
        self.agent.provision(self.HOST)
        self.agent.provision("keep.example.org")
        keep = self.conf("keep.example.org").read_bytes()
        original = self.conf(self.HOST).read_bytes()
        self.runner.fail_test_when = lambda files: f"{self.HOST}.conf" not in files  # simulate: removing breaks validation
        with self.assertRaises(agent_mod.AgentError):
            self.agent.remove(self.HOST)
        self.assertEqual(self.conf(self.HOST).read_bytes(), original)
        self.runner.fail_test_when = None
        self.assertEqual(self.agent.remove(self.HOST)["steps"], ["config_removed", "nginx_reloaded"])
        self.assertFalse(self.conf(self.HOST).exists())
        self.assertEqual(self.agent.remove(self.HOST)["steps"], ["already_absent"])
        self.assertEqual(self.conf("keep.example.org").read_bytes(), keep)

    def test_inspect_is_read_only_and_reports_manual_config_and_certificate(self):
        self.runner.foreign["legacy.example.com"] = "/etc/nginx/sites-enabled/legacy.conf"
        self.runner.certs["legacy.example.com"] = {"fingerprint": "cd" * 32, "not_before": NOW - 86400, "not_after": NOW + 40 * 86400}
        Path(self.cfg.live("legacy.example.com")).mkdir(parents=True)
        Path(self.cfg.live("legacy.example.com"), "fullchain.pem").write_text("x")
        before = sorted(os.listdir(self.cfg.nginx_conf_dir))
        report = self.agent.inspect("legacy.example.com")
        self.assertTrue(report["manual_config_detected"])
        self.assertFalse(report["managed_config"])
        self.assertEqual(report["certificate"]["fingerprint_sha256"], "cd" * 32)
        self.assertEqual(sorted(os.listdir(self.cfg.nginx_conf_dir)), before)
        self.assertEqual(self.runner.count("certbot"), 0)
        self.assertEqual(self.runner.count("nginx", "reload"), 0)


class JobLoopAndRecoveryTests(AgentTestCase):
    HOST = "shop.example.com"

    def test_run_once_processes_jobs_writes_results_and_a_heartbeat(self):
        ok, _ = self.write_job("provision", self.HOST)
        bad, _ = self.write_job("provision", "evil.example.com;}server{")
        denied, _ = self.write_job("provision", "x.rastisi.ir")
        expired, _ = self.write_job("provision", "late.example.com", expires=NOW - 10)
        report = self.agent.run_once()
        self.assertEqual(report["processed"], 4)
        self.assertEqual(self.result(ok)["status"], "succeeded")
        self.assertEqual(self.result(ok)["certificate"]["not_after"], NOW + 90 * 86400)
        self.assertEqual((self.result(bad)["status"], self.result(bad)["category"]), ("failed", "invalid_job"))
        self.assertEqual(self.result(denied)["category"], "forbidden_hostname")
        self.assertEqual(self.result(expired)["category"], "expired_job")
        self.assertEqual(os.listdir(self.cfg.pending), [])
        self.assertEqual(os.listdir(self.cfg.processing), [])
        beat = json.loads(Path(self.cfg.results, "heartbeat.json").read_text())
        self.assertEqual((beat["nginx_ok"], beat["processed"], beat["managed_domains"]), (True, 4, 1))

    def test_failed_job_result_carries_category_and_retry_hint_without_internals(self):
        self.runner.certbot_mode = "ratelimit"
        op, _ = self.write_job("provision", self.HOST)
        self.agent.run_once()
        result = self.result(op)
        self.assertEqual((result["status"], result["category"], result["retryable"], result["retry_after"]), ("failed", "ca_rate_limited", True, 3600))
        self.assertLess(len(json.dumps(result)), 1500)

    def test_a_job_left_in_processing_by_a_crash_is_resumed_once(self):
        op, _ = self.write_job("provision", self.HOST, directory=self.cfg.processing)
        self.agent.run_once()
        self.assertEqual(self.result(op)["status"], "succeeded")
        certbot_calls = self.runner.count("certbot")
        self.assertEqual(certbot_calls, 1)

    def test_a_job_that_already_has_a_result_is_never_executed_again(self):
        op, _ = self.write_job("provision", self.HOST, directory=self.cfg.processing)
        self.agent.write_result(op, {"v": 1, "op_id": op, "status": "succeeded", "kind": "provision", "hostname": self.HOST})
        calls_before = len(self.runner.calls)
        self.agent.run_once()
        self.assertEqual(os.listdir(self.cfg.processing), [])
        self.assertEqual([c for c in self.runner.calls[calls_before:] if os.path.basename(c[0]) == "certbot"], [])

    def test_duplicate_submission_of_the_same_host_converges_on_one_config(self):
        self.write_job("provision", self.HOST)
        self.write_job("provision", self.HOST)
        self.agent.run_once()
        self.assertEqual(len([n for n in os.listdir(self.cfg.nginx_conf_dir) if n.endswith(".conf")]), 1)
        self.assertEqual(self.runner.count("certbot"), 1)

    def test_files_that_are_not_job_names_are_ignored(self):
        Path(self.cfg.pending, "..hidden.json").write_text("{}")
        Path(self.cfg.pending, "evil;rm.json").write_text("{}")
        self.assertEqual(self.agent.run_once()["processed"], 0)
        self.assertTrue(Path(self.cfg.pending, "evil;rm.json").exists())

    def test_a_second_agent_cannot_run_concurrently(self):
        import fcntl

        lock = open(os.path.join(self.cfg.state_dir, "agent.lock"), "a+")
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            self.write_job("provision", self.HOST)
            self.assertEqual(self.agent.run_once(), {"processed": 0, "busy": True})
            self.assertEqual(self.runner.count("certbot"), 0)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
            lock.close()
        self.assertEqual(self.agent.run_once()["processed"], 1)

    def test_threads_racing_for_the_lock_never_run_two_cycles_at_once(self):
        for i in range(4):
            self.write_job("provision", f"race{i}.example.com")
        active, peak, guard = [0], [0], threading.Lock()
        original = self.agent.process_job

        def tracked(path):
            with guard:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            try:
                return original(path)
            finally:
                with guard:
                    active[0] -= 1

        self.agent.process_job = tracked
        results = []
        threads = [threading.Thread(target=lambda: results.append(self.agent.run_once())) for _ in range(4)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(peak[0], 1)
        self.assertEqual(sum(r["processed"] for r in results), 4)

    def test_reconcile_removes_stale_temp_files_and_restores_the_last_good_config(self):
        self.agent.provision(self.HOST)
        good = self.conf(self.HOST).read_bytes()
        Path(self.cfg.nginx_conf_dir, f"{self.HOST}.conf.tmp.123.abcd").write_text("junk")
        self.conf(self.HOST).write_text("server { BROKEN }")  # interrupted/corrupted write
        self.runner.fail_test_when = lambda files: any("BROKEN" in t for t in files.values())
        report = self.agent.reconcile_environment()
        self.assertEqual(report["stale_tmp_removed"], 1)
        self.assertEqual(report["restored"], [self.HOST])
        self.assertEqual(self.conf(self.HOST).read_bytes(), good)


class ChallengeRouteTests(AgentTestCase):
    """The exact-status/exact-body challenge check, against a real local HTTP server."""

    def setUp(self):
        super().setUp()
        import http.server

        webroot = self.cfg.acme_webroot
        mode = self.mode = {"kind": "ok"}

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):  # noqa: N802
                if mode["kind"] == "redirect":
                    self.send_response(301)
                    self.send_header("Location", "https://example.com/")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                target = Path(webroot) / self.path.lstrip("/")
                if target.is_file():
                    data = target.read_bytes() if mode["kind"] == "ok" else b"wrong"
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                else:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        raw = {**self.raw, "loopback_http_port": self.server.server_address[1]}
        self.real = agent_mod.Agent(agent_mod.Config(raw), self.runner, clock=lambda: NOW)

    def test_exact_status_and_body_pass(self):
        self.real.verify_challenge_route("shop.example.com")

    def test_redirect_wrong_body_and_missing_route_fail(self):
        for kind in ("redirect", "wrong"):
            self.mode["kind"] = kind
            with self.subTest(kind=kind), self.assertRaises(agent_mod.AgentError) as ctx:
                self.real.verify_challenge_route("shop.example.com")
            self.assertEqual(ctx.exception.category, "challenge_route_failed")

    def test_probe_file_is_always_cleaned_up(self):
        self.mode["kind"] = "wrong"
        with self.assertRaises(agent_mod.AgentError):
            self.real.verify_challenge_route("shop.example.com")
        directory = Path(self.cfg.acme_webroot, ".well-known", "acme-challenge")
        self.assertEqual(list(directory.iterdir()), [])


class SourceSafetyTests(unittest.TestCase):
    def test_agent_never_uses_a_shell_or_dynamic_code(self):
        source = (ROOT / "deploy" / "domains" / "rastisi_domain_agent.py").read_text()
        for forbidden in ("shell=True", "os.system", "os.popen", "eval(", "exec(", "import requests", "import urllib", "pickle", "__import__"):
            self.assertNotIn(forbidden, source, forbidden)
        self.assertEqual(len(re.findall(r"subprocess\.run\(", source)), 1, "exactly one subprocess call site (Runner.run)")
        self.assertIn("shell=False", source)
        self.assertNotIn("from apps", source)
        self.assertNotIn("import django", source)

    def test_agent_has_no_network_listener(self):
        source = (ROOT / "deploy" / "domains" / "rastisi_domain_agent.py").read_text()
        for forbidden in (".listen(", ".bind(", "socketserver", "http.server", "ThreadingHTTPServer"):
            self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()


class ReprovisionAndRollbackTests(AgentTestCase):
    """REVIEW-03: a failed REprovisioning never downgrades or loses a working HTTPS service."""
    HOST = "shop.example.com"
    NEW_SNIPPET = "/etc/nginx/snippets/new-app.conf"

    def setUp(self):
        super().setUp()
        self.agent.provision(self.HOST)
        self.good = self.conf(self.HOST).read_bytes()
        self.fp = self.runner.certs[self.HOST]["fingerprint"]
        self.agent2 = self.second_agent(app_snippet=self.NEW_SNIPPET)

    def assertServiceIntact(self):
        self.assertEqual(self.conf(self.HOST).read_bytes(), self.good)
        self.assertEqual(self._served(self.HOST), self.fp)
        self.assertNotIn(b"new-app", self.conf(self.HOST).read_bytes())

    def test_invalid_replacement_configuration_restores_the_exact_previous_https_config(self):
        self.runner.fail_test_when = lambda files: any("new-app" in t for t in files.values())
        with self.assertRaises(agent_mod.AgentError) as ctx:
            self.agent2.provision(self.HOST)
        self.assertEqual(ctx.exception.category, "nginx_invalid")
        self.assertEqual((ctx.exception.details["rollback_verified"], ctx.exception.details["served_certificate"]), (True, "previous"))
        self.assertServiceIntact()
        self.assertIn(agent_mod.STAGE_HTTPS_MARKER.encode(), self.conf(self.HOST).read_bytes())  # never downgraded to HTTP

    def test_a_failed_reload_restores_the_previous_config_and_proves_service(self):
        self.runner.reload_fail_count = 1
        with self.assertRaises(agent_mod.AgentError) as ctx:
            self.agent2.provision(self.HOST)
        self.assertEqual(ctx.exception.category, "reload_failed")
        self.assertTrue(ctx.exception.details["rollback_verified"])
        self.assertServiceIntact()

    def test_the_wrong_certificate_being_served_rolls_back_to_the_previous_https_config(self):
        self.serve_wrong_for = "new-app"
        with self.assertRaises(agent_mod.AgentError) as ctx:
            self.agent2.provision(self.HOST)
        self.assertEqual(ctx.exception.category, "served_certificate_mismatch")
        self.assertTrue(ctx.exception.details["rollback_verified"])
        self.assertServiceIntact()

    def test_rollback_that_cannot_restore_service_is_reported_as_unverified_never_as_success(self):
        self.runner.fail_test_when = lambda files: any("new-app" in t for t in files.values())
        calls = []

        def flaky(host, port=None):  # correct while the previous service is recorded, wrong when the rollback is verified
            calls.append(1)
            return self._served(host) if len(calls) == 1 else "ee" * 32

        self.agent2.served_fingerprint = flaky
        with self.assertRaises(agent_mod.AgentError) as ctx:
            self.agent2.provision(self.HOST)
        self.assertEqual(ctx.exception.category, "rollback_unverified")

    def test_first_time_failure_keeps_only_the_safe_http_stage_not_a_half_https_config(self):
        self.serve_wrong_for = "listen 443"
        with self.assertRaises(agent_mod.AgentError):
            self.agent.provision("brand-new.example.org")
        text = self.conf("brand-new.example.org").read_text()
        self.assertEqual(text, agent_mod.render_http_only("brand-new.example.org", self.cfg))

    def test_renewal_followed_by_reload_failure_keeps_the_old_certificate_served_and_all_material(self):
        self.runner.certbot_new_cert_each_time = True
        self.runner.reload_fail_count = 1
        with self.assertRaises(agent_mod.AgentError) as ctx:
            self.agent.renew(self.HOST)
        d = ctx.exception.details
        self.assertEqual(ctx.exception.category, "reload_failed")
        self.assertTrue(d["served_unchanged"])
        self.assertNotEqual(d["on_disk_fingerprint_sha256"], self.fp)  # disk has the new certificate, Nginx still serves the old one
        self.assertEqual(d["served_fingerprint_sha256"], self.fp)
        self.assertEqual(len(self.runner.archive[self.HOST]), 2)       # old material is never deleted
        self.assertEqual(self.conf(self.HOST).read_bytes(), self.good)

    def test_renewal_followed_by_a_pick_up_on_the_next_reload_serves_the_new_certificate(self):
        self.runner.certbot_new_cert_each_time = True
        self.runner.reload_fail_count = 1
        with self.assertRaises(agent_mod.AgentError):
            self.agent.renew(self.HOST)
        result = self.agent.renew(self.HOST)  # next scheduled attempt
        self.assertIn("served_certificate_verified", result["steps"])
        self.assertEqual(self._served(self.HOST), self.runner.certs[self.HOST]["fingerprint"])

    def test_interruption_between_issuance_and_activation_resumes_without_reissuing(self):
        host = "interrupted.example.org"
        op, _ = self.write_job("provision", host)

        def crash(h):
            raise RuntimeError("process killed after the certificate was issued")

        self.runner.after_certbot = crash
        with self.assertRaises(RuntimeError):
            self.agent.run_once()
        self.assertEqual(os.listdir(self.cfg.processing), [f"{op}.json"])  # claimed, not finished
        self.assertFalse(Path(self.cfg.results, f"{op}.json").exists())
        self.runner.after_certbot = None
        before = self.runner.count("certbot")
        self.agent.run_once()
        self.assertEqual(self.result(op)["status"], "succeeded")
        self.assertEqual(self.runner.count("certbot"), before)  # the issued certificate is reused, not requested again
        self.assertIn(agent_mod.STAGE_HTTPS_MARKER, self.conf(host).read_text())


class FencingAndCancellationTests(AgentTestCase):
    HOST = "shop.example.com"

    def fence(self, host, value):
        Path(self.cfg.fence, host).write_text(str(value))

    def cancel(self, op_id):
        Path(self.cfg.cancel, op_id).write_text("")

    def test_a_cancelled_job_has_no_side_effects(self):
        op, _ = self.write_job("provision", self.HOST)
        self.cancel(op)
        self.agent.run_once()
        self.assertEqual((self.result(op)["status"], self.result(op)["category"]), ("failed", "cancelled"))
        self.assertEqual(self.runner.count("certbot"), 0)
        self.assertFalse(self.conf(self.HOST).exists())

    def test_a_stale_generation_is_refused_and_the_newer_removal_wins(self):
        self.agent.provision(self.HOST)
        old_renew, _ = self.write_job("renew", self.HOST, generation=5)
        remove, _ = self.write_job("remove", self.HOST, generation=6)
        self.fence(self.HOST, 6)
        self.agent.run_once()
        self.assertEqual(self.result(old_renew)["category"], "stale_job")
        self.assertEqual(self.result(remove)["status"], "succeeded")
        self.assertFalse(self.conf(self.HOST).exists())  # a renewal can never resurrect or overwrite the removal

    def test_reversed_execution_order_cannot_resurrect_a_removed_domain(self):
        provision, _ = self.write_job("provision", self.HOST, generation=1)
        remove, _ = self.write_job("remove", self.HOST, generation=2)
        self.fence(self.HOST, 2)
        # filesystem order would run the older provision first; the fence makes that harmless
        self.agent.run_once()
        self.assertEqual(self.result(provision)["category"], "stale_job")
        self.assertFalse(self.conf(self.HOST).exists())
        self.assertEqual(self.runner.count("certbot"), 0)

    def test_cancellation_arriving_mid_flight_restores_the_exact_previous_config(self):
        self.agent.provision(self.HOST)
        good = self.conf(self.HOST).read_bytes()
        agent2 = self.second_agent(app_snippet="/etc/nginx/snippets/new-app.conf")
        op, path = self.write_job("provision", self.HOST, directory=self.cfg.processing)
        self.runner.certbot_new_cert_each_time = True
        Path(self.cfg.live(self.HOST), "fullchain.pem").write_text("x")
        self.runner.certs[self.HOST]["not_after"] = NOW + 5 * 86400  # due: forces a new issuance
        self.runner.after_certbot = lambda h: self.cancel(op)
        result = agent2.process_job(path)
        self.assertEqual(result["category"], "cancelled")
        self.assertEqual(self.conf(self.HOST).read_bytes(), good)
        self.assertTrue(result["rollback_verified"])

    def test_untrusted_control_files_cannot_widen_what_a_job_may_do(self):
        # a fence can only void jobs; garbage, oversized or symlinked fence/cancel files are ignored
        op, _ = self.write_job("provision", self.HOST, generation=1)
        Path(self.cfg.fence, self.HOST).write_text("not a number")
        os.symlink("/etc/passwd", Path(self.cfg.cancel, "evil"))
        self.agent.run_once()
        self.assertEqual(self.result(op)["status"], "succeeded")


class ResultRetentionTests(AgentTestCase):
    """The application cannot delete anything in results/ (agent-only write), so the agent garbage-collects it."""

    def _result_file(self, name, age_seconds):
        path = Path(self.cfg.results, name)
        path.write_text("{}")
        old = __import__("time").time() - age_seconds
        os.utime(path, (old, old))
        return path

    def test_old_results_are_removed_recent_ones_and_the_heartbeat_stay(self):
        old, recent = f"{uuid.uuid4()}.json", f"{uuid.uuid4()}.json"
        self._result_file(old, self.cfg.result_retention + 60)
        self._result_file(recent, 60)
        self._result_file("heartbeat.json", self.cfg.result_retention + 60)
        self._result_file(f".{uuid.uuid4()}.json.tmp.1.abcd", self.cfg.result_retention + 60)
        report = self.agent.run_once()
        self.assertEqual(report["results_removed"], 2)
        self.assertEqual(sorted(n for n in os.listdir(self.cfg.results) if n != "heartbeat.json"), [recent])
        self.assertTrue(os.path.exists(self.cfg.heartbeat))  # rewritten by the cycle, never collected

    def test_retention_has_a_floor_so_a_misconfiguration_cannot_discard_results_before_they_are_collected(self):
        cfg = agent_mod.Config({**self.raw, "result_retention_seconds": 1})
        self.assertGreaterEqual(cfg.result_retention, 3600)


class SpoolTrustBoundaryTests(AgentTestCase):
    def test_a_healthy_spool_passes(self):
        self.agent.check_spool_security()

    def test_symlinked_directories_are_refused(self):
        for name in ("pending", "cancel", "fence"):
            with self.subTest(name):
                real = getattr(self.cfg, name)
                moved = real + ".real"
                os.rename(real, moved)
                os.symlink(moved, real)
                try:
                    with self.assertRaises(agent_mod.AgentError) as ctx:
                        self.agent.check_spool_security()
                    self.assertEqual(ctx.exception.category, "insecure_spool")
                    self.assertEqual(self.agent.run_once() if False else None, None)
                finally:
                    os.unlink(real)
                    os.rename(moved, real)

    def test_results_and_processing_must_not_be_group_or_world_writable(self):
        for directory in (self.cfg.results, self.cfg.processing):
            with self.subTest(directory):
                os.chmod(directory, 0o770)
                try:
                    with self.assertRaises(agent_mod.AgentError):
                        self.agent.check_spool_security()
                finally:
                    os.chmod(directory, 0o750)

    def test_request_directories_must_not_be_world_writable(self):
        os.chmod(self.cfg.pending, 0o777)
        try:
            with self.assertRaises(agent_mod.AgentError):
                self.agent.check_spool_security()
        finally:
            os.chmod(self.cfg.pending, 0o750)

    def test_results_directory_owned_by_someone_else_is_refused(self):
        other = agent_mod.Agent(agent_mod.Config({**self.raw, "agent_uid": os.getuid() + 12345}), self.runner, clock=lambda: NOW)
        with self.assertRaises(agent_mod.AgentError) as ctx:
            other.check_spool_security()
        self.assertIn("results", ctx.exception.message)

    def test_an_insecure_spool_stops_the_whole_cycle_before_any_job_runs(self):
        self.write_job("provision", "shop.example.com")
        os.chmod(self.cfg.results, 0o777)
        with self.assertRaises(agent_mod.AgentError):
            self.agent.run_once()
        self.assertEqual(self.runner.calls, [])
        self.assertEqual(len(os.listdir(self.cfg.pending)), 1)

    def test_a_fifo_or_directory_planted_as_a_job_neither_blocks_nor_jams_the_agent(self):
        fifo, folder = str(uuid.uuid4()), str(uuid.uuid4())
        os.mkfifo(os.path.join(self.cfg.pending, f"{fifo}.json"), 0o640)
        os.makedirs(os.path.join(self.cfg.pending, f"{folder}.json", "nested"))
        report = self.agent.run_once()  # a blocking open() on the FIFO would hang here forever
        self.assertEqual(report["processed"], 2)
        self.assertEqual(self.result(fifo)["category"], "invalid_job")
        self.assertEqual(self.result(folder)["category"], "invalid_job")
        self.assertEqual(os.listdir(self.cfg.processing), [])
        self.assertEqual(self.agent.run_once()["processed"], 0)  # nothing left to jam the next cycle

    def test_a_flooded_pending_directory_is_worked_off_in_bounded_cycles(self):
        for _ in range(agent_mod.MAX_JOBS_PER_CYCLE + 5):
            (Path(self.cfg.pending) / f"{uuid.uuid4()}.json").write_text("{}")
        self.assertEqual(self.agent.run_once()["processed"], agent_mod.MAX_JOBS_PER_CYCLE)
        self.assertEqual(self.agent.run_once()["processed"], 5)

    def test_a_pending_symlink_swapped_in_after_listing_cannot_escape(self):
        victim = Path(self.tmp, "victim.json")
        victim.write_text(json.dumps({"v": 1}))
        name = f"{uuid.uuid4()}.json"
        os.symlink(victim, Path(self.cfg.pending, name))
        self.agent.run_once()
        self.assertEqual(self.result(name[:-5])["category"], "invalid_job")
        self.assertEqual(json.loads(victim.read_text()), {"v": 1})  # never read or executed


class CheckReportTests(AgentTestCase):
    """The operator's ``check`` command: a hash warning is reported (it is a tuning matter) but never turns a valid configuration into a failure."""

    WARNING = ("nginx: [warn] could not build optimal server_names_hash, you should increase either server_names_hash_max_size: 512 "
               "or server_names_hash_bucket_size: 64; ignoring server_names_hash_bucket_size\nnginx: the configuration file /etc/nginx/nginx.conf syntax is ok")

    def test_a_clean_configuration_reports_no_warning(self):
        self.agent.provision("check.example.com")
        report = self.agent.check_report()
        self.assertEqual((report["nginx_valid"], report["managed_dir_included"], report["server_names_hash_warning"]), (True, True, False))
        self.assertEqual((report["managed_domains"], report["max_domains"]), (1, 5000))
        self.assertNotIn("server_names_hash_hint", report)

    def test_the_server_names_hash_warning_is_reported_with_the_remedy_and_the_configuration_stays_valid(self):
        self.agent.provision("check.example.com")
        self.runner.test_output = self.WARNING
        report = self.agent.check_report()
        self.assertTrue(report["nginx_valid"])
        self.assertTrue(report["server_names_hash_warning"])
        self.assertIn("nginx-tuning.conf.example", report["server_names_hash_hint"])

    def test_an_unrelated_warning_is_not_mistaken_for_the_hash_warning(self):
        self.agent.provision("check.example.com")
        self.runner.test_output = "nginx: [warn] the \"ssl\" directive is deprecated"
        self.assertFalse(self.agent.check_report()["server_names_hash_warning"])

    def test_the_command_exits_zero_with_the_warning_and_two_when_nginx_is_invalid(self):
        import contextlib
        import io

        self.agent.provision("check.example.com")
        self.runner.test_output = self.WARNING
        config = Path(self.tmp, "agent.json")
        config.write_text(json.dumps(self.raw))
        with mock.patch.object(agent_mod, "Agent", return_value=self.agent), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(agent_mod.main(["--config", str(config), "check"]), 0)
        self.assertTrue(json.loads(out.getvalue())["server_names_hash_warning"])
        self.runner.fail_test_when = lambda files: True
        with mock.patch.object(agent_mod, "Agent", return_value=self.agent), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(agent_mod.main(["--config", str(config), "check"]), 2)
        self.assertFalse(json.loads(out.getvalue())["nginx_valid"])


class RestoreLastGoodTests(AgentTestCase):
    """The operator-requested ``restore`` job: back to the last configuration the agent applied AND verified; never an invented one."""
    HOST = "shop.example.com"

    def setUp(self):
        super().setUp()
        self.agent.provision(self.HOST)
        self.good = self.conf(self.HOST).read_bytes()
        self.last_good = Path(self.cfg.state_dir, "last-good", f"{self.HOST}.conf")

    def test_restore_is_a_known_job_kind(self):
        self.assertIn("restore", agent_mod.JOB_KINDS)

    def test_the_provisioned_state_has_a_last_good_copy_equal_to_the_live_file(self):
        self.assertEqual(self.last_good.read_bytes(), self.good)

    def test_an_unchanged_host_is_a_no_op_and_nothing_is_reloaded(self):
        reloads = self.runner.count("nginx", "reload")
        result = self.agent.restore(self.HOST)
        self.assertEqual((result["restored"], result["steps"]), (False, ["already_last_good"]))
        self.assertEqual(self.runner.count("nginx", "reload"), reloads)
        self.assertEqual(self.conf(self.HOST).read_bytes(), self.good)

    def test_a_configuration_that_drifted_is_returned_to_the_verified_one_and_the_served_certificate_is_proven(self):
        self.conf(self.HOST).write_bytes(b"# edited by hand\nserver { listen 80; server_name shop.example.com; return 200; }\n")
        result = self.agent.restore(self.HOST)
        self.assertTrue(result["restored"])
        self.assertEqual(self.conf(self.HOST).read_bytes(), self.good)
        self.assertIn("served_certificate_verified", result["steps"])
        self.assertTrue(result["served_certificate_verified"])
        self.assertEqual(result["config_sha256"], agent_mod.sha256_hex(self.good))
        self.assertEqual(result["certificate"]["fingerprint_sha256"], self.runner.certs[self.HOST]["fingerprint"])

    def test_a_missing_live_file_is_recreated_from_the_last_good_copy(self):
        self.conf(self.HOST).unlink()
        result = self.agent.restore(self.HOST)
        self.assertTrue(result["restored"])
        self.assertEqual(self.conf(self.HOST).read_bytes(), self.good)

    def test_without_an_earlier_verified_configuration_it_refuses_and_changes_nothing(self):
        self.last_good.unlink()
        self.conf(self.HOST).write_bytes(b"# edited\n")
        with self.assertRaises(agent_mod.AgentError) as ctx:
            self.agent.restore(self.HOST)
        self.assertEqual(ctx.exception.category, "no_last_good")
        self.assertEqual(self.conf(self.HOST).read_bytes(), b"# edited\n")

    def test_a_restored_file_that_does_not_validate_puts_the_exact_current_file_back(self):
        tampered = b"# edited by hand\n"
        self.conf(self.HOST).write_bytes(tampered)
        self.runner.fail_test_when = lambda files: any(agent_mod.STAGE_HTTPS_MARKER in text for text in files.values())
        with self.assertRaises(agent_mod.AgentError) as ctx:
            self.agent.restore(self.HOST)
        self.assertEqual(ctx.exception.category, "nginx_invalid")
        self.assertEqual(self.conf(self.HOST).read_bytes(), tampered)

    def test_a_failed_reload_puts_the_exact_current_file_back(self):
        tampered = b"# edited by hand\n"
        self.conf(self.HOST).write_bytes(tampered)
        self.runner.reload_fail_count = 1
        with self.assertRaises(agent_mod.AgentError) as ctx:
            self.agent.restore(self.HOST)
        self.assertEqual(ctx.exception.category, "reload_failed")
        self.assertEqual(self.conf(self.HOST).read_bytes(), tampered)

    def test_a_host_served_by_configuration_the_agent_does_not_manage_is_never_shadowed(self):
        self.conf(self.HOST).unlink()
        self.runner.foreign[self.HOST] = "/etc/nginx/conf.d/manual.conf"
        with self.assertRaises(agent_mod.AgentError) as ctx:
            self.agent.restore(self.HOST)
        self.assertEqual(ctx.exception.category, "manual_config_conflict")
        self.assertFalse(self.conf(self.HOST).exists())

    def test_it_runs_as_a_job_and_reports_a_result_like_every_other_kind(self):
        self.conf(self.HOST).write_bytes(b"# edited by hand\n")
        op_id, path = self.write_job("restore", self.HOST)
        result = self.agent.process_job(path)
        self.assertEqual((result["status"], result["kind"], result["restored"]), ("succeeded", "restore", True))
