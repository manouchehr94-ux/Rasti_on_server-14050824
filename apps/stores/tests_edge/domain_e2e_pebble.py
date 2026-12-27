"""End to end, in one process tree: the Django application (live server, real admission middleware, real services), the real spool, the real
edge agent, the REAL Certbot against a REAL ACME server (Pebble), and a REAL Nginx that proxies to the live application.

The journey (N1 of ``docs/domains/E2E_SCENARIOS.md``; the owner's original scenarios A to J are mapped in ``ACCEPTANCE_MATRIX.md``) plus the operator actions that must take effect without any Nginx reload:

  verified + routed domain -> provisioning request -> DB-durable operation -> job in the spool -> agent -> Certbot/ACME -> Nginx HTTPS config ->
  served-certificate proof -> result collected -> pre-activation answers 503 (and only the identity proof) -> owner's OTP confirmation on the
  panel -> the storefront is served over HTTPS with the real certificate -> suspension is refused immediately (no reload) and restore brings it back
  -> disconnection removes the edge config through the same pipeline and the platform address is the primary again.

What is NOT real here: DNS (Pebble's mock resolves the test names; the DNS resolver is a fixture), the SMS transport (a fixed OTP code), and the CA (Pebble, not a public CA).
"""

import http.client
import threading
from concurrent.futures import ThreadPoolExecutor
import time
import io
import json
import os
import unittest
import uuid
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.management import call_command
from django.test import Client, override_settings
from django.utils import timezone

from apps.portal.models import OwnerProfile
from apps.stores.middleware import DOMAIN_CHECK_PATH, domain_identity_proof
from apps.stores.models import DomainInfrastructure, DomainOperation, Store, StoreDomain, StoreMembership
from apps.stores.services import domain_center_service as center
from apps.stores.services import domain_provisioning_service as provisioning
from apps.stores.tests.test_dynamic_host_admission import make_store
from apps.stores.tests_edge.edge_agent_acme import PEBBLE_OK, PEBBLE_SKIP_REASON, PebbleMixin, agent_mod
from apps.stores.tests_edge.edge_agent_integration import EDGE_ENV_OK, NginxEdgeMixin

V = StoreDomain.VerificationStatus
HOSTNAME = "shop.acme-e2e.com"  # not a reserved test TLD: the SEO policy (sitemap) treats those as non-public
PLATFORM_SUFFIX = "rastisi-e2e.com"  # isolated public-shaped test-only platform namespace (local loopback only, never external DNS)
PANEL_HOST = f"e2e-panel.{PLATFORM_SUFFIX}"
PLATFORM_HOST = f"old-shop.{PLATFORM_SUFFIX}"
OTP = "123456"


@unittest.skipUnless(PEBBLE_OK and EDGE_ENV_OK, PEBBLE_SKIP_REASON)
class PebbleEdgeBase(PebbleMixin, NginxEdgeMixin, StaticLiveServerTestCase):
    """The integrated environment, reusable by other acceptance modules: the Django live server (real middleware and services), the real
    spool and edge agent, the real Certbot against Pebble, and a real Nginx that proxies to the live application.

    Subclasses name the hosts Pebble must resolve (``EXTRA_DNS_HOSTS``), the merchant panel host (``PANEL``), the host ``get_through_nginx``
    talks to (``CUSTOM_HOST``) and any extra settings (``extra_settings``)."""

    EXTRA_DNS_HOSTS = (HOSTNAME,)
    CUSTOM_HOST = HOSTNAME
    PANEL = PANEL_HOST
    EXTRA_ALLOWED_HOSTS: tuple = ()

    @classmethod
    def extra_settings(cls) -> dict:
        """Settings for the whole class (called once the edge exists, so ``cls.tmp`` can be used for paths)."""
        return {}

    @classmethod
    def app_snippet_text(cls) -> str:
        return (
            f"location / {{ proxy_pass http://127.0.0.1:{cls.server_thread.port}; proxy_set_header Host $host; "
            "proxy_set_header X-Real-IP $remote_addr; proxy_set_header X-Forwarded-For $remote_addr; proxy_set_header X-Forwarded-Proto $scheme; }\n"
        )

    @classmethod
    def setUpClass(cls):
        super().setUpClass()  # the live application server first: Nginx proxies to its port
        try:
            cls.start_edge()
            cls.start_pebble()
        except BaseException:
            cls.stop_pebble()
            cls.stop_edge()
            super().tearDownClass()
            raise
        cls.enterClassContext(override_settings(
            ALLOWED_HOSTS=["localhost", "127.0.0.1", "testserver", cls.PANEL, *cls.EXTRA_ALLOWED_HOSTS],
            RASTISI_DYNAMIC_HOST_ADMISSION_ENABLED=True, RASTISI_EDGE_SPOOL_DIR=f"{cls.tmp}/spool",
            RASTISI_CUSTOM_DOMAIN_A_TARGETS=("203.0.113.10",), RASTISI_CUSTOM_DOMAIN_CNAME_TARGET="", SECURE_SSL_REDIRECT=False,
            **cls.extra_settings(),
        ))

    @classmethod
    def tearDownClass(cls):
        cls.stop_pebble()
        cls.stop_edge()
        super().tearDownClass()

    # -- the real pipeline, driven one tick at a time (what cron + the agent timer do) ---------------------------------------
    def tick(self):
        now = timezone.now()
        self.agent.clock = lambda: now.timestamp()
        sent = provisioning.dispatch_due(now=now)
        report = self.agent.run_once()
        got = provisioning.collect_results(now=now)
        return len(sent), report["processed"], got

    def drive_until(self, predicate, *, ticks=6):
        for _ in range(ticks):
            self.tick()
            if predicate():
                return
        self.fail("the pipeline did not reach the expected state")

    def get_through_nginx(self, path="/"):
        return self.served(self.CUSTOM_HOST, path)

    def wait_until_nothing_is_served(self, seconds: float = 15.0) -> None:
        import time

        deadline = time.time() + seconds
        while time.time() < deadline:
            try:
                self.get_through_nginx("/")
            except OSError:
                return
            time.sleep(0.25)
        self.fail("Nginx still answers for the removed domain")

    def count_nginx_reloads(self) -> int:
        log = os.path.join(self.tmp, "error.log")
        try:
            return open(log, encoding="utf-8", errors="replace").read().count("signal process started")
        except OSError:
            return 0


@unittest.skipUnless(PEBBLE_OK and EDGE_ENV_OK, PEBBLE_SKIP_REASON)
class DomainEndToEndTests(PebbleEdgeBase):
    EXTRA_ALLOWED_HOSTS = ("guard-a.example.com", "guard-b.example.com", PLATFORM_HOST)

    @classmethod
    def extra_settings(cls) -> dict:
        return {"RASTISI_ADMIN_DOMAIN_SUFFIX": PLATFORM_SUFFIX}

    def traffic(self, hosts):
        stop = threading.Event()
        counts = dict.fromkeys(hosts, 0)
        verified = dict.fromkeys(hosts, 0)
        host_failures = dict.fromkeys(hosts, 0)
        failures = []

        def sample():
            while not stop.is_set():
                for host, slug in hosts.items():
                    client = http.client.HTTPConnection("127.0.0.1", self.server_thread.port, timeout=10)
                    try:
                        client.request("GET", "/sitemap.xml", headers={"Host": host})
                        response = client.getresponse()
                        body = response.read().decode()
                        if response.status != 200 or "product-" + slug not in body or any(
                            "product-" + other in body for other in ("guard-a", "guard-b", "e2e-shop") if other != slug
                        ):
                            host_failures[host] += 1
                            failures.append((host, response.status, "wrong response or identity"))
                        else:
                            verified[host] += 1
                    except Exception as exc:
                        host_failures[host] += 1
                        failures.append((host, type(exc).__name__))
                    finally:
                        client.close()
                        counts[host] += 1
                stop.wait(0.04)

        worker = threading.Thread(target=sample, daemon=True)
        worker.start()

        def finish():
            stop.set()
            worker.join(30)
            report = {
                "hosts": {
                    host: {
                        "expected_slug": slug,
                        "requests": counts[host],
                        "identity_verified": verified[host],
                        "failures": host_failures[host],
                    }
                    for host, slug in hosts.items()
                },
                "total_failures": len(failures),
                "sample_failures": failures[:3],
            }
            print("CONTINUITY", counts, "failures", len(failures), failures[:3], flush=True)
            print("CONTINUITY_JSON", json.dumps(report, sort_keys=True), flush=True)
            self.assertFalse(worker.is_alive())
            self.assertEqual(failures, [])
            self.assertGreater(min(counts.values()), 0)
            self.assertEqual(verified, counts)
        self.addCleanup(finish)
        return stop, worker

    def provider_faults(self, store, owner, ops):
        """One timeout, then a confirmed first write and an ambiguous second write against loopback only."""
        from apps.stores.services import cloudflare_adapter as cf, domain_assist_service as assist
        from apps.stores.services import domain_provider_connection as conn, domain_verification_service as dvs
        from apps.stores.tests.test_cloudflare_adapter import FakeCloudflare, TOKEN, make_server

        domain = dvs.request_custom_domain(store=store, hostname="fault.example.com", actor=owner)
        dvs.begin_dns_verification(domain=domain, actor=owner)
        DomainInfrastructure.objects.update_or_create(domain=domain, defaults={"dns_last_summary": {"zone": "example.com"}})
        req = assist.start(assist.request_assist(domain=domain, actor=owner, method="scoped_api", consent=True), ops)
        fake = FakeCloudflare()
        preserved = fake.add("MX", "example.com", "mail.example.com")
        server = make_server(fake)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        conn.register_adapter("cloudflare", cf.CloudflareAdapter, {
            "provider": "cloudflare", "verified_on": timezone.now().date().isoformat(), "valid_until": "2099-12-31",
            "adapter_version": cf.CloudflareAdapter.adapter_version, "all_passed": True, "revoke_access_ok": True,
            "checks_passed": sorted(conn.REQUIRED_VERIFICATION_CHECKS), "zone": "rastisi-test.example",
            "reviewer": "local", "evidence_reference": "fault-injection",
        })
        self.addCleanup(conn.unregister_adapter, "cloudflare")
        transport = cf.Transport(timeout=3, insecure_endpoint=("127.0.0.1", server.server_address[1]))
        original = transport.request
        writes = []

        def flaky(method, path, headers, body):
            if method == "POST":
                writes.append(method)
                if len(writes) == 2:
                    return 500, {}, b'{"success":false,"errors":[]}'
            return original(method, path, headers, body)

        transport.request = flaky
        with mock.patch.dict(conn.REQUEST_ADAPTERS, {"cloudflare": mock.Mock(side_effect=TimeoutError)}):
            with self.assertRaises(conn.ProviderUnavailable):
                conn.panel_operation(req, ops, "cloudflare")
        self.assertFalse(fake.written())
        with mock.patch.dict(conn.REQUEST_ADAPTERS, {"cloudflare": lambda r: cf.CloudflareAdapter(TOKEN, transport=transport)}):
            self.assertEqual(conn.panel_operation(req, ops, "cloudflare"), "planned")
            req.refresh_from_db()
            digest = req.completion_evidence["proposal"]["hash"]
            assist.approve_replacement(req, owner, "cloudflare", digest)
            req.refresh_from_db()
            self.assertEqual(conn.panel_operation(req, ops, "cloudflare", execute=True, digest=digest), "partial")
        self.assertEqual(len(fake.written()), 1)
        self.assertEqual(fake.records[preserved]["content"], "mail.example.com")
        self.assertTrue(assist.has_unresolved_writes_for_domain(domain))
        self.assertFalse(StoreDomain.objects.get(pk=domain.pk).is_primary)
        print("PROVIDER timeout blocked, partial write journaled, MX preserved")

    def test_the_whole_journey(self):
        User = get_user_model()
        store = make_store("e2e-shop")  # a real shop: settings, footer, a vendor, a category and a product
        store.admin_subdomain = PANEL_HOST.split(".")[0]
        store.save(update_fields=["admin_subdomain"])
        owner = User.objects.create_user("e2e-owner", password="x", is_staff=True)
        OwnerProfile.objects.create(user=owner, full_name="E2E Owner", phone="09120000042")
        StoreMembership.objects.create(store=store, user=owner, role=StoreMembership.Role.OWNER,
                                       status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now())
        platform = StoreDomain.objects.create(store=store, hostname=PLATFORM_HOST, is_primary=True, domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN,
                                              verification_status=V.VERIFIED, verified_at=timezone.now())
        from apps.stores.services import domain_verification_service as dvs, netsafe
        controls = {"guard-a.example.com": "guard-a", "guard-b.example.com": "guard-b"}
        for host, slug in controls.items():
            StoreDomain.objects.create(store=make_store(slug), hostname=host, is_primary=True,
                                       domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN, verification_status=V.VERIFIED, verified_at=timezone.now())
        from apps.core import seo_policy
        self.assertTrue(seo_policy.is_non_public_host("old-shop.rastisi.localhost"))
        self.assertFalse(seo_policy.is_non_public_host(platform.hostname))
        pre_activation = Client(HTTP_HOST=platform.hostname).get("/sitemap.xml")
        self.assertEqual(pre_activation.status_code, 200)
        self.assertContains(pre_activation, "product-e2e-shop")
        self.assertNotContains(pre_activation, "product-guard-a")
        self.assertNotContains(pre_activation, "product-guard-b")
        from django.db import connection
        # The CI SQLite live server shares a single connection, unsafe for concurrent ORM calls.
        concurrent = connection.vendor == "postgresql"
        if concurrent:
            self.traffic(controls)
            previous, reader = self.traffic({platform.hostname: "e2e-shop"})
        else:
            print("Continuous HTTP requires PostgreSQL. SQLite runs the sequential lifecycle only.")
        panel = Client(HTTP_HOST=PANEL_HOST)
        panel.force_login(owner)
        self.assertEqual(panel.post("/admin-portal/settings/domain/add/", {"hostname": HOSTNAME}).status_code, 302)
        domain = StoreDomain.objects.get(hostname=HOSTNAME)
        def delayed_wrong_txt(host, expected):
            time.sleep(0.3)
            return False

        with mock.patch.object(dvs, "_txt_records_match", side_effect=delayed_wrong_txt):
            self.assertFalse(dvs.check_dns_verification(domain=domain, actor=owner))
        with mock.patch.object(dvs, "_txt_records_match", return_value=True):
            self.assertTrue(dvs.check_dns_verification(domain=domain, actor=owner))
        domain.refresh_from_db()
        for wrong in ({"A": ("192.0.2.1",)}, {"A": ("203.0.113.10",), "AAAA": ("2001:db8::1",)},
                      {"A": ("203.0.113.10",), "CNAME": ("foreign.example.com",)}):
            with mock.patch.object(dvs, "_resolve_record_strings", side_effect=lambda host, kind: wrong.get(kind, ())):
                dvs.refresh_custom_domain_readiness(domain=domain, actor=owner)
            domain.refresh_from_db()
            self.assertFalse(domain.is_primary)
            self.assertEqual(domain.routing_status, StoreDomain.RoutingStatus.NOT_CONNECTED)
        self.assertTrue(StoreDomain.objects.get(pk=platform.pk).is_primary)
        StoreDomain.objects.filter(pk=domain.pk).update(routing_status=StoreDomain.RoutingStatus.CONNECTED, routing_checked_at=timezone.now())
        domain.refresh_from_db()
        call_command("setup_domain_center_roles", stdout=io.StringIO())
        ops = User.objects.create_user("e2e-ops", password="x", is_staff=True)
        ops.groups.add(Group.objects.get(name="domain_ops_admin"))
        self.provider_faults(store, owner, ops)
        self.agent = agent_mod.Agent(self.cfg)  # the REAL agent with the real runner: real nginx, real certbot, real openssl

        # 1. provisioning: DB-durable operation -> spool -> agent -> Certbot/ACME (Pebble) -> Nginx -> proof of the served certificate
        workers_before = self.nginx_workers_info()
        pre_provision_pids = set(workers_before) if workers_before else None
        operation, created = provisioning.request_operation(domain=domain, kind=DomainOperation.Kind.PROVISION, actor=owner)
        self.assertTrue(created)
        self.drive_until(lambda: DomainOperation.objects.get(pk=operation.pk).status == DomainOperation.Status.SUCCEEDED)
        # Wait for all pre-provision Nginx workers (including the HTTP-only 503 generation) to finish shutting down.
        self.wait_for_reload_to_settle(previous_pids=pre_provision_pids)
        infra = DomainInfrastructure.objects.get(domain=domain)
        domain.refresh_from_db()
        self.assertEqual(infra.state, DomainInfrastructure.State.CERTIFICATE_READY)
        self.assertEqual(domain.tls_status, StoreDomain.TlsStatus.READY)
        self.assertFalse(domain.is_primary)  # provisioning prepares the edge; it never makes the domain the public address
        status, body, fingerprint = self.get_through_nginx("/")
        self.assertEqual(fingerprint, infra.certificate_fingerprint_sha256)  # the certificate Nginx SERVES is the one the database recorded
        self.assertEqual(status, 503)  # pre-activation: neutral answer from the real application behind Nginx
        self.assertNotIn(store.name, body)

        # 2. before activation only the signed identity proof is answered (that is what the readiness check consumes)
        nonce = uuid.uuid4().hex
        proof_status, proof_body, _ = self.get_through_nginx(f"{DOMAIN_CHECK_PATH}?nonce={nonce}")
        self.assertEqual(proof_status, 200)
        self.assertEqual(json.loads(proof_body)["proof"], domain_identity_proof(HOSTNAME, store, nonce))
        self.assertEqual(http_status(self, f"/anything", host=HOSTNAME), 301)  # plain HTTP is redirected by the agent's own template

        # Only the DNS answer and local port mapping are synthetic. Verify real TLS, SNI, fingerprint and signed nonce.
        policy = netsafe.ProbePolicy(resolver=lambda host: ["127.0.0.1"], extra_allowed_networks=("127.0.0.1/32",),
                                     ca_file=str(self.root_pem))
        pinned = netsafe._connect_pinned
        with mock.patch.object(netsafe, "default_policy", return_value=policy), \
                mock.patch.object(netsafe, "_connect_pinned", side_effect=lambda ip, port, timeout: pinned(ip, self.https_port, timeout)), \
                mock.patch.object(dvs, "check_dns_routing", return_value=dvs.DnsRoutingCheck(True, True, (), (), "", "", "")):
            dvs.refresh_custom_domain_readiness(domain=domain, actor=owner)
        domain.refresh_from_db()
        self.assertTrue(dvs.custom_domain_is_ready_for_activation(domain))
        if concurrent:
            previous.set()
            reader.join(30)
        self.assertTrue(StoreDomain.objects.get(pk=platform.pk).is_primary)

        # 3. the owner's final confirmation (OTP) on the merchant panel activates exactly this domain
        panel = Client(HTTP_HOST=PANEL_HOST)
        panel.force_login(owner)
        with mock.patch("apps.portal.services.owner_otp_service.request_otp", lambda **kw: None), \
                mock.patch("apps.portal.services.owner_otp_service.verify_otp", lambda *, phone, purpose, code: code == OTP), \
                mock.patch("apps.portal.services.step_up_service.is_step_up_required", lambda action: True):
            started = panel.post(f"/admin-portal/settings/domain/{domain.pk}/activate/")
            self.assertEqual(started["Location"], "/admin-portal/settings/domain/activate/confirm/")
            done = panel.post("/admin-portal/settings/domain/activate/confirm/", {"code": OTP})
            self.assertEqual(done.status_code, 302)
        domain.refresh_from_db()
        self.assertTrue(domain.is_primary)

        # 4. the storefront is now served over HTTPS, through the agent-managed Nginx, with the real certificate
        status, body, fingerprint_after = self.get_through_nginx("/sitemap.xml")
        self.assertEqual(status, 200)
        self.assertIn(HOSTNAME, body)
        self.assertEqual(fingerprint_after, fingerprint)

        # 5. operator suspension takes effect on the very next request: no reload, no config change; restoring brings it back.
        #    A dynamically admitted host that lost eligibility looks exactly like an unknown host (400): it does not reveal a registered domain.
        reloads_before = self.count_nginx_reloads()
        center.suspend(domain, ops, "e2e")
        self.assertEqual(self.get_through_nginx("/sitemap.xml")[0], 400)
        self.assertEqual(self.count_nginx_reloads(), reloads_before)
        center.restore(domain, ops)
        self.assertEqual(self.get_through_nginx("/sitemap.xml")[0], 200)

        # 6. disconnection: the previous platform address is restored and the edge config is removed through the same pipeline
        outcome = center.disconnect(domain, ops)
        self.assertTrue(outcome["restored_primary"])
        with self.assertRaises(center.ActionError):
            center.reconnect(domain, ops)
        self.agent = agent_mod.Agent(self.cfg)  # restart with the same on-disk spool before processing REMOVE
        removal = DomainOperation.objects.get(domain=domain, kind=DomainOperation.Kind.REMOVE)
        self.drive_until(lambda: DomainOperation.objects.get(pk=removal.pk).status == DomainOperation.Status.SUCCEEDED)
        self.assertFalse(os.path.exists(self.cfg.conf_path(HOSTNAME)))
        self.wait_until_nothing_is_served()  # no certificate is served for the name any more (the old workers may need a moment to leave)
        platform.refresh_from_db()
        self.assertTrue(platform.is_primary)
        self.assertTrue(DomainInfrastructure.objects.get(domain=domain).suspended_at)  # and it stays disconnected: nothing auto-restores it


        fallback = Client(HTTP_HOST=platform.hostname).get("/sitemap.xml")
        self.assertEqual(fallback.status_code, 200)
        self.assertContains(fallback, "product-e2e-shop")
        self.assertNotContains(fallback, "product-guard-a")
        self.assertNotContains(fallback, "product-guard-b")
        if concurrent:
            from django.db import connections

            def late_result():
                try:
                    provisioning.apply_result(removal, {"op_id": str(removal.operation_id), "status": "succeeded"})
                finally:
                    connections.close_all()

            with ThreadPoolExecutor(max_workers=1) as pool:
                late = pool.submit(late_result)
                center.merchant_reconnect_domain(store=store, domain=domain, actor=owner)
                late.result(timeout=20)
        else:
            center.merchant_reconnect_domain(store=store, domain=domain, actor=owner)
        self.assertTrue(StoreDomain.objects.get(pk=platform.pk).is_primary)
        self.assertFalse(StoreDomain.objects.get(pk=domain.pk).is_primary)
        self.assertIsNone(DomainInfrastructure.objects.get(domain=domain).suspended_at)
        after_reconnect = Client(HTTP_HOST=platform.hostname).get("/sitemap.xml")
        self.assertEqual(after_reconnect.status_code, 200)
        self.assertContains(after_reconnect, "product-e2e-shop")
        self.assertNotContains(after_reconnect, "product-guard-a")
        self.assertNotContains(after_reconnect, "product-guard-b")


def http_status(test, path, *, host):
    import http.client

    if hasattr(test, "wait_for_reload_to_settle"):
        test.wait_for_reload_to_settle()
    conn = http.client.HTTPConnection("127.0.0.1", test.http_port, timeout=5)
    try:
        conn.request("GET", path, headers={"Host": host})
        response = conn.getresponse()
        response.read()
        return response.status
    finally:
        conn.close()
