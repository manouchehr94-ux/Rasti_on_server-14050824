"""The original acceptance scenarios E, F, H and J on the REAL edge: Django live server, real Nginx with TLS, real Certbot, Pebble.

``test_domain_original_scenarios`` runs scenarios A, B, C, D and G with fake DNS and a fake runner. These journeys need the real thing:

* **E. Existing store protection during new domain provisioning.** A store with a live custom domain keeps serving, with zero client
  errors and the same content, while other domains are provisioned, fail, are renewed and collide with a hand-written configuration on the
  same Nginx. Its configuration bytes and certificate are not touched by any of it.

  A client requests the live store continuously during EVERY agent run (the window in which Nginx is reloaded and certificates are issued).
  It is one client, and it runs only inside the agent's window, on purpose: a Django live-server test shares ONE in-memory SQLite connection
  between the server threads and the test thread, which is not safe for concurrent use. A first version used three client threads next to the
  test thread's own database work and produced HTTP 500s (``IndexError`` inside the ORM's result iteration), which was this harness problem and
  not an edge or application defect. The agent does not use the database, so inside its window the application sees exactly one request at a
  time. Concurrency at the Nginx level (three threads, 1000 domains) is measured without Django by ``RealNginxEdgeTests`` and the scale job.
* **F. Invalid DNS or certificate failure.** A name whose DNS points elsewhere cannot be validated by the CA: the operation fails with the
  stable category ``acme_validation_failed`` (retryable, backed off), the edge stays a neutral HTTP-only answer, no certificate is served for
  the name, and nothing else is disturbed.
* **H. Certificate renewal.** The application schedules the renewal, the real agent runs the real Certbot (forced, because a fresh 90-day
  certificate is not due for a real renewal), the new certificate is served and recorded, traffic sees no error; a renewal while the CA is
  unreachable keeps the old certificate serving and records the failure.
* **J. Existing manually configured domain.** A name already served by hand-written Nginx configuration is never shadowed or modified:
  provisioning is refused with ``manual_config_conflict`` before any certificate is requested, and the manual answer is unchanged.

Not covered by Pebble and listed in ``docs/domains/ACCEPTANCE_MATRIX.md``: a public CA, its rate limits, real DNS propagation, and a real
production Nginx layout.
"""

import threading
import time
import unittest
from pathlib import Path

from django.test import override_settings
from django.utils import timezone

from apps.stores.models import DomainInfrastructure, DomainOperation, StoreDomain
from apps.stores.services import domain_provisioning_service as provisioning
from apps.stores.tests.test_domain_e2e_pebble import PebbleEdgeBase, http_status
from apps.stores.tests.test_dynamic_host_admission import make_store
from apps.stores.tests.test_edge_agent_acme import PEBBLE_OK, PEBBLE_SKIP_REASON, agent_mod
from apps.stores.tests.test_edge_agent_integration import EDGE_ENV_OK, free_port

V = StoreDomain.VerificationStatus
Op = DomainOperation
Infra = DomainInfrastructure.State
HOST_LIVE = "live.acme-sc.com"            # not a reserved test TLD: the SEO policy (sitemap) treats those as non-public
HOST_FRESH = "fresh.acme-sc.com"
HOST_BAD = "baddns.acme-sc.com"
HOST_MANUAL = "legacy.acme-sc.com"


@unittest.skipUnless(PEBBLE_OK and EDGE_ENV_OK, PEBBLE_SKIP_REASON)
class ScenariosOnTheRealEdge(PebbleEdgeBase):
    EXTRA_DNS_HOSTS = (HOST_LIVE, HOST_FRESH)
    CUSTOM_HOST = HOST_LIVE

    def domain(self, store, hostname, **extra):
        now = timezone.now()
        fields = dict(store=store, hostname=hostname, domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN, verification_status=V.VERIFIED, verified_at=now,
                      routing_status=StoreDomain.RoutingStatus.CONNECTED, routing_checked_at=now)
        fields.update(extra)
        return StoreDomain.objects.create(**fields)

    def operation(self, domain, kind=Op.Kind.PROVISION):
        operation, _ = provisioning.request_operation(domain=domain, kind=kind)
        return operation

    def start_traffic(self):
        self.window = threading.Event()
        self.workers = [threading.Thread(target=self.sample, args=(self.window,), daemon=True)]
        self.workers[0].start()

    def sample(self, stop):
        while not stop.is_set():
            try:
                status, body, _fp = self.served(HOST_LIVE, "/sitemap.xml")
                ok = status == 200 and HOST_LIVE in body
            except Exception as exc:  # noqa: BLE001
                ok, status = False, repr(exc)[:80]
            self.stats["total"] += 1
            if not ok:
                self.stats["errors"] += 1
                self.stats["bad"].append(status)
            time.sleep(0.02)

    def stop_traffic(self):
        self.window.set()
        for worker in self.workers:
            worker.join(timeout=30)
            self.assertFalse(worker.is_alive(), "the traffic client did not finish its last request")

    def tick(self):
        """The base pipeline step, with the live store requested continuously while the agent works (and ONLY then: see the module docstring)."""
        now = timezone.now()
        self.agent.clock = lambda: now.timestamp()
        sent = provisioning.dispatch_due(now=now)
        sampling = self.stats is not None            # not before the live store exists and is activated
        if sampling:
            self.start_traffic()
        try:
            report = self.agent.run_once()
        finally:
            if sampling:
                self.stop_traffic()
        got = provisioning.collect_results(now=now)
        return len(sent), report["processed"], got

    def test_the_original_scenarios_on_the_real_edge(self):
        self.stats = None
        self.agent = agent_mod.Agent(self.cfg)
        live_store, fresh_store = make_store("sc-live"), make_store("sc-fresh")
        live = self.domain(live_store, HOST_LIVE)
        # the live store: provisioned, activated (the owner's OTP gate has its own tests), serving
        self.operation(live)
        self.drive_until(lambda: Op.objects.get(domain=live, kind=Op.Kind.PROVISION).status == Op.Status.SUCCEEDED)
        StoreDomain.objects.filter(pk=live.pk).update(is_primary=True)
        status, body, fingerprint = self.served(HOST_LIVE, "/sitemap.xml")
        self.assertEqual((status, HOST_LIVE in body), (200, True))
        live_conf = Path(self.cfg.conf_path(HOST_LIVE)).read_bytes()
        self.stats = {"total": 0, "errors": 0, "bad": []}          # filled by the client that runs inside every agent window from here on
        with self.subTest(scenario="E: another domain is provisioned next to a live one"):
            self.scenario_e(fresh_store, live_conf, fingerprint)
        with self.subTest(scenario="F: invalid DNS fails safely"):
            self.scenario_f(fresh_store)
        with self.subTest(scenario="J: a hand-written configuration is never shadowed"):
            self.scenario_j(fresh_store, live_conf)
        with self.subTest(scenario="H: renewal keeps serving, a CA outage keeps the old certificate"):
            self.scenario_h(live)
        print(f"\nSCENARIOS_TRAFFIC requests={self.stats['total']} errors={self.stats['errors']}")
        self.assertGreater(self.stats["total"], 50)
        self.assertEqual(self.stats["errors"], 0, f"the live store saw errors: {self.stats['bad'][:5]}")

    # -- E ----------------------------------------------------------------------------------------------------------------
    def scenario_e(self, fresh_store, live_conf, live_fingerprint):
        fresh = self.domain(fresh_store, HOST_FRESH)
        self.operation(fresh)
        self.drive_until(lambda: Op.objects.get(domain=fresh, kind=Op.Kind.PROVISION).status == Op.Status.SUCCEEDED)
        self.assertEqual(DomainInfrastructure.objects.get(domain=fresh).state, Infra.CERTIFICATE_READY)
        self.assertEqual(Path(self.cfg.conf_path(HOST_LIVE)).read_bytes(), live_conf, "the live domain's configuration was not touched")
        self.assertEqual(self.served(HOST_LIVE)[2], live_fingerprint, "the live domain still serves its own certificate")
        self.assertNotEqual(self.served(HOST_FRESH)[2], live_fingerprint, "each domain has its own certificate")
        self.assertEqual(self.served(HOST_FRESH, "/sitemap.xml")[0], 503, "the new domain is not public until its owner confirms")
        self.assertEqual(self.served(HOST_LIVE, "/sitemap.xml")[0], 200)
        self.assertFalse(StoreDomain.objects.get(pk=fresh.pk).is_primary)

    # -- F ----------------------------------------------------------------------------------------------------------------
    def scenario_f(self, fresh_store):
        # the name resolves, but to an address that is not this edge: the CA's validation request can never reach us
        self._challtest("add-a", {"host": HOST_BAD, "addresses": ["192.0.2.1"]})
        bad = self.domain(fresh_store, HOST_BAD)
        operation = self.operation(bad)
        self.tick()
        operation.refresh_from_db()
        self.assertEqual((operation.status, operation.error_category, operation.attempt), (Op.Status.PENDING, "acme_validation_failed", 1),
                         "a retryable failure: backed off, not lost and not hammered")
        self.assertGreater(operation.not_before, timezone.now())
        infra = DomainInfrastructure.objects.get(domain=bad)
        self.assertEqual(infra.state, Infra.CONFIG_PENDING)
        self.assertEqual(http_status(self, "/", host=HOST_BAD), 503, "the edge answers neutrally while the domain is being prepared")
        with self.assertRaises(OSError):
            self.served(HOST_BAD)                       # no certificate is served for a name that could not be validated
        self.assertEqual(self.served(HOST_LIVE, "/sitemap.xml")[0], 200)
        self.assertEqual(self.agent.nginx_test()[0], True, "Nginx is valid after the failure")
        self.assertFalse(StoreDomain.objects.get(pk=bad.pk).is_primary)

    # -- J ----------------------------------------------------------------------------------------------------------------
    def scenario_j(self, fresh_store, live_conf):
        main = Path(f"{self.tmp}/nginx.conf")
        original = main.read_text()
        main.write_text(original.replace("include ", f"server {{ listen {self.http_port}; server_name {HOST_MANUAL}; return 200 'hand-written'; }}\n    include ", 1))
        self.agent.nginx_reload()
        self.wait_for_reload_to_settle()
        edited = main.read_bytes()
        self.assertEqual(self.http_body(HOST_MANUAL), "hand-written")
        legacy = self.domain(fresh_store, HOST_MANUAL)
        operation = self.operation(legacy)
        self.tick()
        operation.refresh_from_db()
        self.assertEqual((operation.status, operation.error_category, operation.attempt), (Op.Status.FAILED, "manual_config_conflict", 1),
                         "not retryable: a human decides what to do with a hand-written configuration")
        self.assertFalse(Path(self.cfg.conf_path(HOST_MANUAL)).exists(), "no managed configuration was written for it")
        self.assertEqual(main.read_bytes(), edited, "nginx.conf is exactly as the operator left it")
        self.assertEqual(self.http_body(HOST_MANUAL), "hand-written", "the hand-written answer is unchanged")
        self.assertEqual(Path(self.cfg.conf_path(HOST_LIVE)).read_bytes(), live_conf)
        self.assertFalse(StoreDomain.objects.get(pk=legacy.pk).is_primary)

    def http_body(self, host):
        import http.client

        conn = http.client.HTTPConnection("127.0.0.1", self.http_port, timeout=10)
        try:
            conn.request("GET", "/", headers={"Host": host})
            return conn.getresponse().read().decode()
        finally:
            conn.close()

    # -- H ----------------------------------------------------------------------------------------------------------------
    def scenario_h(self, live):
        before = DomainInfrastructure.objects.get(domain=live).certificate_fingerprint_sha256
        forcing = {**self.raw, "certbot_extra_args": self.certbot_args + ["--force-renewal"]}
        normal_agent = self.agent
        try:
            # 1. the application queues the renewal (the window is widened because a fresh certificate is not due), the real Certbot renews
            with override_settings(RASTISI_CERT_RENEW_WINDOW_DAYS=100):
                self.assertGreaterEqual(provisioning.schedule_renewals(now=timezone.now()), 1)
            self.agent = agent_mod.Agent(agent_mod.Config(forcing))
            renewal = Op.objects.get(domain=live, kind=Op.Kind.RENEW, status=Op.Status.PENDING)
            self.drive_until(lambda: Op.objects.get(pk=renewal.pk).status == Op.Status.SUCCEEDED)
            infra = DomainInfrastructure.objects.get(domain=live)
            self.assertNotEqual(infra.certificate_fingerprint_sha256, before, "a new certificate was issued")
            self.assertEqual(self.served(HOST_LIVE)[2], infra.certificate_fingerprint_sha256, "and it is the one that is served")
            self.assertEqual((infra.state, infra.renewal_failures), (Infra.CERTIFICATE_READY, 0))
            # 2. the CA is unreachable at the next renewal: the certificate in service keeps serving and the failure is recorded
            dead_ca = {**forcing, "acme_server": f"https://127.0.0.1:{free_port()}/dir"}
            self.agent = agent_mod.Agent(agent_mod.Config(dead_ca))
            with override_settings(RASTISI_CERT_RENEW_WINDOW_DAYS=100):
                self.assertGreaterEqual(provisioning.schedule_renewals(now=timezone.now()), 1)
            self.tick()
            infra = DomainInfrastructure.objects.get(domain=live)
            self.assertEqual(infra.state, Infra.CERTIFICATE_READY)
            self.assertEqual((infra.renewal_failures, infra.last_error_category), (1, "ca_unavailable"))
            self.assertEqual(self.served(HOST_LIVE)[2], infra.certificate_fingerprint_sha256, "the old certificate is still the one served")
            self.assertEqual(self.served(HOST_LIVE, "/sitemap.xml")[0], 200)
        finally:
            self.agent = normal_agent
