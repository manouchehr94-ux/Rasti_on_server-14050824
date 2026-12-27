"""The original acceptance scenarios A, B, C, D and G as INTEGRATED journeys (no network, no real provider).

``docs/domains/ACCEPTANCE_MATRIX.md`` maps every original scenario (A to J) to the tests that cover it. Most of the pieces were tested one by one
(DNS classification, the monitor, the pipeline, the assisted workflow). These journeys connect them the way production does, with the real code
at every seam and only the outside world faked:

* DNS is a mutable fake zone (``Zone``): the customer, or the provider workflow, "publishes" records into it, and the real monitor
  (``domain_monitor_service.run_due``, the same call ``process_domain_edge`` makes every minute) reads it through the real classifier.
* Provisioning runs through the real spool and the real edge agent code with a fake nginx/certbot/openssl runner (``EdgeHarness``).
* The provider workflow talks to the local fake of Cloudflare's API.

Nothing is activated automatically: every journey ends at the certificate being ready and the domain NOT public (the owner's OTP is the only
way to activate; ``test_domain_activation_policy`` covers that gate).
"""

import io
import os
from unittest import mock
from unittest.mock import patch

from django.core.management import call_command
from django.test import Client, override_settings
from django.utils import timezone

from apps.stores.models import DomainAssistRequest, DomainInfrastructure, DomainOperation, Store, StoreDomain
from apps.stores.services import cloudflare_adapter as cf
from apps.stores.services import dns_diagnostics as dd
from apps.stores.services import domain_assist_service as assist
from apps.stores.services import domain_monitor_service as monitor
from apps.stores.services import domain_provider_connection as conn
from apps.stores.services import domain_provider_guides as guides
from apps.stores.services import domain_provisioning_service as svc
from apps.stores.services import domain_verification_service as dvs
from apps.stores.services import host_admission
from apps.stores.tests.test_cloudflare_adapter import TOKEN, FakeCloudflare, make_server
from apps.stores.tests.test_dns_diagnostics import HOST, NS1, NS2, OURS, VNAME, FakeClient, zone
from apps.stores.tests.test_domain_center import user
from apps.stores.tests.test_domain_monitor import TXT_PATCH
from apps.stores.tests.test_domain_provisioning import T0, EdgeHarness, Infra

V = StoreDomain.VerificationStatus
M = DomainAssistRequest.Method
EA = DomainAssistRequest.ExternalAccess
CUSTOMER_TOKEN = "0123456789abcdef0123456789abcdef"
TXT_VALUE = f"rastisi-verify={CUSTOMER_TOKEN}"


class Zone:
    """The customer's DNS zone as the internet sees it. ``txt`` and ``a`` are what has been published so far."""

    def __init__(self, ns=(NS1, NS2)):
        self.ns, self.txt, self.a = ns, (), ()

    def client(self):
        return zone(FakeClient(), ns=self.ns, a=self.a, txt=self.txt)

    def mirror(self, fake):
        """What a provider's zone holds, as DNS would serve it (used when the platform's own workflow wrote the records)."""
        self.txt = tuple(r["content"] for r in fake.records.values() if r["type"] == "TXT" and r["name"] == VNAME)
        self.a = tuple(r["content"] for r in fake.records.values() if r["type"] == "A" and r["name"] == HOST)


class Onboarding(EdgeHarness):
    """A claimed domain whose records are published over time; the monitor and the pipeline do everything else."""

    def setUp(self):
        super().setUp()
        self.dns = Zone()
        self.domain_row = StoreDomain.objects.create(
            store=self.store, hostname=HOST, domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN, verification_status=V.PENDING,
            verification_token=CUSTOMER_TOKEN, verification_requested_at=timezone.now(),
        )

    def infra(self):
        return DomainInfrastructure.objects.get(domain=self.domain_row)

    def reload(self):
        self.domain_row.refresh_from_db()
        return self.domain_row

    def minute(self, at):
        """What cron does once: the DNS monitor, then the edge cycle. TXT ownership lookups read the fake zone (never the internet)."""
        with mock.patch(TXT_PATCH, side_effect=lambda hostname, expected: expected in self.dns.txt):
            counts = monitor.run_due(self.dns.client(), now=at)
        self.assertEqual(counts["errors"], 0, f"the monitor raised: {counts}")
        self.tick(at)
        return counts

    def next_check(self):
        return self.infra().dns_next_check_at

    def assert_ready_but_not_public(self):
        domain = self.reload()
        infra = self.infra()
        self.assertEqual((domain.verification_status, domain.routing_status), (V.PROVED, StoreDomain.RoutingStatus.CONNECTED))
        self.assertEqual(infra.state, Infra.CERTIFICATE_READY)
        self.assertEqual(infra.dns_monitor_state, "ready")
        self.assertFalse(domain.is_primary, "onboarding prepares the domain; only the owner's confirmation makes it public")
        self.assertEqual(DomainOperation.objects.filter(domain=domain, kind=DomainOperation.Kind.PROVISION, status=DomainOperation.Status.SUCCEEDED).count(), 1)

    def publish_by_hand_until_ready(self):
        """A customer who adds the two records in their own provider panel, one after the other, and never touches RastiSi again."""
        monitor.start_monitoring(self.domain_row, now=T0)
        self.minute(T0)                                                    # nothing published yet
        self.assertEqual(self.reload().verification_status, V.PENDING)
        self.assertEqual(self.infra().dns_monitor_state, "waiting")
        self.assertFalse(DomainOperation.objects.exists())
        self.dns.txt = (TXT_VALUE,)                                        # the ownership record is published
        self.minute(self.next_check())
        self.assertEqual(self.reload().verification_status, V.PROVED, "the TXT proves ownership")
        self.assertEqual(self.infra().dns_last_issue_code, dd.A_INCORRECT, "the routing record is the only thing still missing")
        self.assertFalse(DomainOperation.objects.exists(), "nothing is provisioned before the domain also points at the platform")
        self.dns.a = (OURS,)                                               # the routing record is published
        self.minute(self.next_check())


class ScenarioBManualProviderTests(Onboarding):
    """B. Manual DNS provider (a known provider the platform cannot automate): the customer publishes the two records by hand."""

    def setUp(self):
        super().setUp()
        self.dns = Zone(ns=("ns1.parspack.co", "ns2.parspack.co"))

    def test_the_customer_publishes_the_records_by_hand_and_the_platform_does_everything_else(self):
        self.publish_by_hand_until_ready()
        self.assert_ready_but_not_public()
        infra = self.infra()
        self.assertEqual((infra.dns_provider_code, infra.dns_provider_confidence), ("parspack", "medium"))

    def test_the_guidance_is_honest_about_what_is_verified_and_nothing_automates_this_provider(self):
        self.publish_by_hand_until_ready()
        infra = self.infra()
        records = [{"type": "TXT", "host": "_rastisi-verify", "host_full": VNAME, "value": TXT_VALUE},
                   {"type": "A", "host": "@", "host_full": HOST, "value": OURS}]
        view = guides.build_view(hostname=HOST, customer_choice="", detected_code=infra.dns_provider_code,
                                 detected_confidence=infra.dns_provider_confidence, records=records)
        self.assertEqual((view["code"], view["how"]), ("parspack", "detected"))
        self.assertFalse(view["verified"], "no official documentation of this provider was read: the guide must not claim to be verified")
        self.assertEqual(view["screenshots"], [])
        self.assertEqual([(r["type"], r["value"]) for r in view["field_map"]], [("TXT", TXT_VALUE), ("A", OURS)])
        self.assertFalse(conn.automation_available("parspack"), "the platform has no adapter for this provider")
        self.assertIn(TXT_VALUE, view["ticket_text"])
        self.assertIn(OURS, view["ticket_text"])


class ScenarioCUnknownProviderTests(Onboarding):
    """C. Unknown DNS provider: nothing about the provider is known, so nothing provider-specific is shown, and the journey still completes."""

    def test_an_unrecognised_provider_completes_by_the_same_path(self):
        self.publish_by_hand_until_ready()
        self.assert_ready_but_not_public()
        self.assertEqual(self.infra().dns_provider_code, "", "no provider was identified")

    def test_the_generic_guide_and_the_support_ticket_carry_the_exact_records_and_the_customers_own_choice_wins(self):
        self.publish_by_hand_until_ready()
        records = [{"type": "TXT", "host": "_rastisi-verify", "host_full": VNAME, "value": TXT_VALUE},
                   {"type": "A", "host": "@", "host_full": HOST, "value": OURS}]
        infra = self.infra()
        view = guides.build_view(hostname=HOST, customer_choice="", detected_code=infra.dns_provider_code,
                                 detected_confidence=infra.dns_provider_confidence, records=records)
        self.assertEqual((view["code"], view["how"], view["verified"]), (guides.UNKNOWN_CODE, "none", False))
        self.assertIn(TXT_VALUE, view["ticket_text"])
        chosen = guides.build_view(hostname=HOST, customer_choice="cloudflare", detected_code="", detected_confidence="", records=records)
        self.assertEqual((chosen["code"], chosen["how"]), ("cloudflare", "customer"))
        owner_reported = guides.build_view(hostname=HOST, customer_choice="", detected_code="parspack", detected_confidence="low", records=records)
        self.assertEqual(owner_reported["code"], guides.UNKNOWN_CODE, "a low-confidence (owner-reported) detection is never used")


class AssistScenarios(Onboarding):
    """Common fixtures of the two assisted journeys."""

    def setUp(self):
        super().setUp()
        call_command("setup_domain_center_roles", stdout=io.StringIO())
        self.merchant = user("scenario-merchant", staff=True)
        self.support = user("scenario-support", group="domain_support_specialist")
        DomainInfrastructure.objects.create(domain=self.domain_row, dns_last_summary={"zone": "example.com"})

    def active_request(self):
        req = assist.request_assist(domain=self.domain_row, actor=self.merchant, method=M.DELEGATED_ACCESS, consent=True,
                                    note="I bought the domain from a local company and cannot edit its records")
        return assist.start(req, self.support)


class ScenarioAFullyAutomatedSupportedProviderTests(AssistScenarios):
    """A. A provider the platform can automate. The workflow exists and is guarded: it is UNAVAILABLE to customers until a real, dated
    verification record exists. Here a test registers one for the local fake of Cloudflare's API and shows the whole journey."""

    def setUp(self):
        super().setUp()
        self.fake = FakeCloudflare()
        self.server = make_server(self.fake)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(conn.unregister_adapter, "cloudflare")
        self.dns = Zone(ns=("ada.ns.cloudflare.com", "bob.ns.cloudflare.com"))

    def adapter(self):
        transport = cf.Transport(timeout=3, insecure_endpoint=("127.0.0.1", self.server.server_address[1]))
        return cf.CloudflareAdapter(TOKEN, transport=transport, sleeper=lambda s: None)

    def test_customers_get_no_automation_without_a_real_verification_and_nothing_is_read_from_the_provider(self):
        self.assertFalse(conn.automation_available("cloudflare"))
        req = self.active_request()
        with self.assertRaises(conn.ProviderUnavailable):
            conn.connect(req, self.support, self.adapter())
        self.assertEqual(self.fake.log, [], "the provider was not even contacted")

    def test_with_a_verified_adapter_the_records_the_workflow_writes_are_what_the_monitor_reads_and_the_edge_is_prepared(self):
        conn.register_adapter("cloudflare", cf.CloudflareAdapter, {
            "provider": "cloudflare",
            "verified_on": "2026-12-20",
            "valid_until": "2099-12-31",
            "adapter_version": cf.CloudflareAdapter.adapter_version,
            "all_passed": True, "revoke_access_ok": True,
            "checks_passed": sorted(conn.REQUIRED_VERIFICATION_CHECKS),
            "zone": "rastisi-test.example",
            "reviewer": "reviewer-a",
            "evidence_reference": "run-0001",
        })
        mx = self.fake.add("MX", "example.com", "10 mail.example.com")          # an unrelated record that must survive
        req = self.active_request()
        outcome = conn.connect(req, self.support, self.adapter())
        self.assertEqual((outcome.status, outcome.verified), ("complete", True))
        self.assertEqual(self.fake.records[mx]["content"], "10 mail.example.com")
        # the DNS the world sees now is exactly what the provider holds; the real monitor takes it from here
        self.dns.mirror(self.fake)
        self.assertEqual((self.dns.txt, self.dns.a), ((TXT_VALUE,), (OURS,)))
        monitor.start_monitoring(self.domain_row, now=T0)
        self.minute(T0)
        self.assert_ready_but_not_public()
        self.assertEqual(self.infra().dns_provider_code, "cloudflare")
        # the specialist's closure rests on what the platform observed; the credential that was used is never reported as revoked
        done = assist.complete(req, self.support, "connected")
        self.assertEqual(done.status, DomainAssistRequest.Status.COMPLETED)
        self.assertTrue(done.completion_evidence["ownership_verified"])
        self.assertEqual(done.external_access, EA.REVOCATION_REQUIRED)


class ScenarioDAssistedConnectionTests(AssistScenarios):
    """D. Assisted connection: a specialist helps a customer who cannot edit DNS. No credential is accepted and no provider write happens."""

    def test_the_specialist_sends_the_exact_records_the_customer_publishes_them_and_the_closure_rests_on_observed_evidence(self):
        req = self.active_request()
        with self.assertRaises(assist.AssistError):
            assist.complete(req, self.support, "done")                          # nothing observed yet: refused without a written reason
        sent = assist.send_instructions(req, self.support)
        body = sent.messages.order_by("-id").first().body
        self.assertIn(TXT_VALUE, body)
        self.assertIn(OURS, body)
        self.dns.txt, self.dns.a = (TXT_VALUE,), (OURS,)                         # the customer follows the message
        monitor.start_monitoring(self.domain_row, now=T0)
        self.minute(T0)
        self.assert_ready_but_not_public()
        done = assist.complete(req, self.support, "connected")
        self.assertEqual(done.status, DomainAssistRequest.Status.COMPLETED)
        self.assertEqual(done.external_access, EA.NOT_USED, "no external access was used, so none needs revoking")
        self.assertTrue(done.completion_evidence["ownership_verified"] and done.completion_evidence["routing_connected"])
        self.assertEqual(done.completion_evidence.get("writes", []), [], "no provider write happened")


@override_settings(RASTISI_DYNAMIC_HOST_ADMISSION_ENABLED=True, ALLOWED_HOSTS=["testserver"], RASTISI_ADMIN_DOMAIN_SUFFIX="rastisi.ir")
class ScenarioGUnauthorizedClaimTests(Onboarding):
    """G. Someone claims a domain they do not control: they must get no traffic, no certificate and no edge configuration, and nothing in
    DNS short of the ownership record the platform issued can change that."""

    def setUp(self):
        super().setUp()
        self.actor = user("claimant", staff=True)
        self.victim = Store.objects.create(name="Victim", slug="victim-store", status=Store.Status.ACTIVE)

        from apps.stores.models import StoreMembership
        from django.utils import timezone
        StoreMembership.objects.create(store=self.victim, user=self.actor, role="owner", status="active", accepted_at=timezone.now())

    def nothing_is_exposed(self):
        self.assertFalse(DomainOperation.objects.exists(), "no provisioning was requested")
        self.assertEqual(os.listdir(f"{self.tmp}/spool/pending"), [], "no job reached the agent")
        self.assertFalse(os.path.exists(self.cfg.conf_path(HOST)), "no edge configuration exists")
        self.assertEqual(host_admission.evaluate(HOST, statically_allowed=False).outcome, host_admission.REJECT)
        reply = Client().get("/robots.txt", HTTP_HOST=HOST)
        self.assertEqual(reply.status_code, 400, "the name is refused exactly like an unknown name: it does not reveal a pending claim")
        self.assertNotEqual(self.reload().verification_status, V.VERIFIED)

    def test_pointing_dns_at_the_platform_without_the_ownership_record_proves_nothing(self):
        monitor.start_monitoring(self.domain_row, now=T0)
        self.dns.a = (OURS,)                                                      # the claimant can point a name they do not own... only if they control its DNS
        for _ in range(3):
            self.minute(self.next_check() or T0)
        self.assertEqual(self.infra().dns_last_issue_code, dd.TXT_MISSING)
        self.assertEqual(self.reload().verification_status, V.PENDING)
        self.nothing_is_exposed()
        with self.assertRaises(svc.ProvisioningError) as refused:
            svc.request_operation(domain=self.reload(), kind=DomainOperation.Kind.PROVISION, now=T0)
        self.assertEqual(refused.exception.code, "ownership_not_verified")

    def test_an_ownership_record_with_the_wrong_value_proves_nothing(self):
        monitor.start_monitoring(self.domain_row, now=T0)
        self.dns.a = (OURS,)
        self.dns.txt = ("rastisi-verify=ffffffffffffffffffffffffffffffff",)       # a token that belongs to some other claim
        self.minute(T0)
        self.assertEqual(self.infra().dns_last_issue_code, dd.TXT_WRONG_VALUE)
        self.assertEqual(self.reload().verification_status, V.PENDING)
        self.nothing_is_exposed()

    def test_a_name_that_is_already_claimed_cannot_be_claimed_again_by_another_store(self):
        taken = dvs.request_custom_domain(store=self.store, hostname="claimed.example.org", actor=self.actor)
        with self.assertRaises(dvs.DomainVerificationError):
            dvs.request_custom_domain(store=self.victim, hostname="claimed.example.org", actor=self.actor)
        self.assertEqual(StoreDomain.objects.filter(hostname="claimed.example.org").count(), 1)
        self.assertEqual(StoreDomain.objects.get(hostname="claimed.example.org").store_id, taken.store_id)
        # A fresh unverified claim cannot be blindly overwritten without proof,
        # but the rightful owner CAN immediately prove DNS control via a store-bound takeover TXT record.
        self.assertNotEqual(StoreDomain.objects.get(hostname="claimed.example.org").verification_status, V.VERIFIED)
        challenge = dvs.build_takeover_challenge(store=self.victim, hostname="claimed.example.org", actor=self.actor)
        with patch.object(dvs, "_txt_records_match", side_effect=lambda h, val: h == "claimed.example.org" and val == challenge.expected_value):
            reclaimed = dvs.claim_unverified_domain_with_proof(store=self.victim, hostname="claimed.example.org", actor=self.actor, challenge_id=challenge.challenge_id, token=challenge.token)
        self.assertEqual(reclaimed.store_id, self.victim.pk)
        self.assertEqual(reclaimed.verification_status, V.PROVED)
        self.assertFalse(reclaimed.is_primary)

    def test_the_legitimate_holder_of_the_token_is_verified_by_the_same_path(self):
        monitor.start_monitoring(self.domain_row, now=T0)
        self.dns.txt, self.dns.a = (TXT_VALUE,), (OURS,)
        self.minute(T0)
        self.assert_ready_but_not_public()
        self.assertEqual(host_admission.evaluate(HOST, statically_allowed=False).outcome, host_admission.PRE_ACTIVATION,
                         "verified and prepared, but not served to the public until the owner confirms")
