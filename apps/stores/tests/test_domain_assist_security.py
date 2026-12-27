"""Assisted-connection security contract: who may change what, where, with which value; completion evidence; external-access honesty;
customer instructions; and the guarded provider workflow (against a local FAKE of Cloudflare's API: no real provider is involved)."""

import json
import uuid
from datetime import timedelta

from django.utils import timezone

from apps.core.models import AuditLogEntry
from apps.portal.models import PlatformAuditLogEntry
from apps.stores.models import DomainAssistRequest, DomainInfrastructure, StoreDomain
from apps.stores.services import cloudflare_adapter as cf
from apps.stores.services import domain_assist_service as assist
from apps.stores.services import domain_center_service as center
from apps.stores.services import domain_provider_connection as conn
from apps.stores.services.dns_provider_adapters import REGISTRY, AdapterError, DnsRecord
from apps.stores.tests.test_cloudflare_adapter import TOKEN, FakeCloudflare, make_server
from apps.stores.tests.test_domain_assist import AssistBase
from apps.stores.tests.test_domain_center import user

S = DomainAssistRequest.Status
EA = DomainAssistRequest.ExternalAccess
TOKEN_VALUE = "rastisi-verify=0123456789abcdef0123456789abcdef"
TXT_NAME = "_rastisi-verify.shop.example.com"
OURS = "203.0.113.10"


class SecBase(AssistBase):
    def setUp(self):
        super().setUp()
        DomainInfrastructure.objects.create(domain=self.d, dns_last_summary={"zone": "example.com"})
        self.other_specialist = user("support2", group="domain_support_specialist")

    def active(self, **kw):
        return assist.start(self.create(**kw), self.support)

    def write(self, req, who, operation, record, *, zone="example.com", previous=None):
        with assist.guarded_write(req, who, operation, record, previous, zone=zone) as written:
            written["record_id"] = record.record_id or "00000000000000000000000000000001"

    def refusals(self, reason):
        return AuditLogEntry.objects.filter(action_code="store.domain_assist_write_refused", metadata__reason=reason).count()


class WriteAuthorizationTests(SecBase):
    def test_an_authorized_create_is_recorded_as_evidence_without_any_value(self):
        req = self.active()
        self.write(req, self.support, "create", DnsRecord("TXT", TXT_NAME, TOKEN_VALUE))
        self.write(req, self.support, "create", DnsRecord("A", "shop.example.com", OURS, record_id="a" * 32))
        req.refresh_from_db()
        writes = req.completion_evidence["writes"]
        self.assertEqual([(w["operation"], w["type"], w["name"]) for w in writes], [("create", "TXT", TXT_NAME), ("create", "A", "shop.example.com")])
        self.assertNotIn(TOKEN_VALUE, json.dumps(req.completion_evidence))
        self.assertTrue(AuditLogEntry.objects.filter(action_code="store.domain_assist_provider_write").count() == 2)

    def test_every_condition_is_enforced_and_every_refusal_is_audited(self):
        req = self.active()
        cases = (
            ("wrong_zone", dict(zone="evil.com"), "create", DnsRecord("A", "shop.example.com", OURS)),
            ("outside_zone", {}, "create", DnsRecord("A", "shop.other.com", OURS)),
            ("out_of_scope", {}, "create", DnsRecord("A", "www.shop.example.com", OURS)),
            ("out_of_scope", {}, "create", DnsRecord("MX", "shop.example.com", "10 mail.evil.test")),
            ("out_of_scope", {}, "create", DnsRecord("TXT", "shop.example.com", TOKEN_VALUE)),
            ("value_not_expected", {}, "create", DnsRecord("A", "shop.example.com", "198.51.100.66")),
            ("value_not_expected", {}, "create", DnsRecord("TXT", TXT_NAME, "rastisi-verify=ffffffffffffffffffffffffffffffff")),
            ("value_not_expected", {}, "update", DnsRecord("A", "shop.example.com", "198.51.100.66", record_id="b" * 32)),
            ("operation", {}, "replace", DnsRecord("A", "shop.example.com", OURS)),
            ("delete_not_created_here", {}, "delete", DnsRecord("A", "shop.example.com", OURS, record_id="c" * 32)),
        )
        for reason, extra, operation, record in cases:
            with self.subTest(reason=reason, record=record.type, operation=operation):
                before = self.refusals(reason)
                with self.assertRaises(assist.ScopeViolation):
                    self.write(req, self.support, operation, record, **extra)
                self.assertEqual(self.refusals(reason), before + 1)
        req.refresh_from_db()
        self.assertEqual((req.completion_evidence or {}).get("writes", []), [])        # nothing was recorded as written

    def test_only_the_assigned_specialist_or_a_supervisor_may_write(self):
        req = self.active()
        record = DnsRecord("A", "shop.example.com", OURS)
        for who in (self.other_specialist, self.readonly, self.auditor, self.nobody):
            with self.subTest(who=who.username), self.assertRaises(assist.ScopeViolation):
                self.write(req, who, "create", record)
        self.assertGreaterEqual(self.refusals("not_assigned"), 4)
        self.write(req, self.ops, "create", record)             # the supervisor (all center permissions)
        self.write(req, self.owner, "update", DnsRecord("A", "shop.example.com", OURS, record_id="d" * 32))     # the platform superuser

    def test_a_specialist_cannot_take_over_or_act_on_a_request_assigned_to_someone_else(self):
        req = self.active()
        for action in (lambda: assist.start(req, self.other_specialist), lambda: assist.ask_customer(req, self.other_specialist, "سلام"),
                       lambda: assist.complete(req, self.other_specialist, evidence_override_reason="not mine to close"),
                       lambda: assist.decline(req, self.other_specialist, "نه"), lambda: assist.send_instructions(req, self.other_specialist),
                       lambda: assist.mark_external_access_in_use(req, self.other_specialist)):
            with self.assertRaises(assist.AssistError):
                action()
        assist.ask_customer(req, self.ops, "من سرپرستم")          # a supervisor may

    def test_a_delete_is_allowed_only_for_a_record_this_request_created(self):
        req = self.active()
        self.write(req, self.support, "create", DnsRecord("A", "shop.example.com", OURS, record_id="e" * 32))
        self.write(req, self.support, "delete", DnsRecord("A", "shop.example.com", OURS, record_id="e" * 32))
        with self.assertRaises(assist.ScopeViolation):
            self.write(req, self.support, "delete", DnsRecord("A", "shop.example.com", OURS, record_id="f" * 32))

    def test_no_write_is_possible_while_the_zone_was_never_confirmed_by_a_dns_check(self):
        DomainInfrastructure.objects.filter(domain=self.d).update(dns_last_summary={})
        req = self.active()
        self.assertEqual(req.approved_zone, "")
        with self.assertRaises(assist.ScopeViolation):
            self.write(req, self.support, "create", DnsRecord("A", "shop.example.com", OURS))
        self.assertEqual(self.refusals("zone_unconfirmed"), 1)

    def test_a_zone_that_does_not_contain_the_hostname_is_never_recorded_as_approved(self):
        DomainInfrastructure.objects.filter(domain=self.d).update(dns_last_summary={"zone": "other.org"})
        self.assertEqual(self.active(domain=self.d).approved_zone, "")

    def test_writes_stop_when_the_request_is_cancelled_closed_or_expired(self):
        record = DnsRecord("A", "shop.example.com", OURS)
        req = self.active()
        assist.cancel(req, self.merchant)
        with self.assertRaises(assist.ScopeViolation):
            self.write(req, self.support, "create", record)
        self.assertEqual(self.refusals("inactive"), 1)
        now = timezone.now()
        other = self.domain("late.example.com")
        DomainInfrastructure.objects.create(domain=other, dns_last_summary={"zone": "example.com"})
        late = self.create(domain=other, now=now - timedelta(hours=100))
        late = Req_assign_start(late, self.support)
        with self.assertRaises(assist.ScopeViolation):
            with assist.guarded_write(late, self.support, "create", DnsRecord("A", "late.example.com", OURS), zone="example.com"):
                pass
        self.assertEqual(self.refusals("expired"), 1)

    def test_a_failure_inside_the_write_records_nothing_and_keeps_the_request_usable(self):
        req = self.active()
        with self.assertRaises(RuntimeError):
            with assist.guarded_write(req, self.support, "create", DnsRecord("A", "shop.example.com", OURS), zone="example.com"):
                raise RuntimeError("provider failed")
        req.refresh_from_db()
        self.assertEqual((req.completion_evidence or {}).get("writes", []), [])
        self.assertEqual(req.status, S.IN_PROGRESS)

    def test_the_authorization_is_re_read_from_the_database_at_every_write(self):
        req = self.active()
        self.write(req, self.support, "create", DnsRecord("A", "shop.example.com", OURS))
        DomainAssistRequest.objects.filter(pk=req.pk).update(assigned_to=self.other_specialist)    # reassigned behind the caller's back
        with self.assertRaises(assist.ScopeViolation):
            self.write(req, self.support, "create", DnsRecord("A", "shop.example.com", OURS))
        StoreDomain.objects.filter(pk=self.d.pk).update(retired_at=timezone.now(), is_primary=False)
        with self.assertRaises(assist.ScopeViolation):
            self.write(req, self.other_specialist, "create", DnsRecord("A", "shop.example.com", OURS))


def Req_assign_start(req, specialist):
    return assist.start(req, specialist, now=req.consented_at)


class CompletionAndExternalAccessTests(SecBase):
    def test_a_request_is_not_completed_without_observed_evidence_unless_the_reason_is_recorded(self):
        req = self.active()
        with self.assertRaises(assist.AssistError):
            assist.complete(req, self.support, "انجام شد")
        with self.assertRaises(assist.AssistError):
            assist.complete(req, self.support, "انجام شد", evidence_override_reason="کوتاه")
        done = assist.complete(req, self.support, "انجام شد", evidence_override_reason="customer confirmed by phone, DNS not yet visible")
        self.assertEqual(done.status, S.COMPLETED)
        self.assertEqual(done.completion_evidence["closed_without_evidence"], "customer confirmed by phone, DNS not yet visible")
        self.assertFalse(done.completion_evidence["ownership_verified"])

    def test_observed_ownership_or_routing_is_recorded_as_the_evidence(self):
        StoreDomain.objects.filter(pk=self.d.pk).update(
            verification_status=StoreDomain.VerificationStatus.VERIFIED, verified_at=timezone.now(), verification_token="")
        req = self.active()
        done = assist.complete(req, self.support, "انجام شد")
        evidence = done.completion_evidence
        self.assertTrue(evidence["ownership_verified"])
        self.assertNotIn("closed_without_evidence", evidence)
        self.assertEqual(evidence["provider_writes"], 0)

    def test_closing_a_request_with_an_external_access_in_use_never_claims_it_was_revoked(self):
        for closer in (
            lambda r: assist.complete(r, self.support, "x", evidence_override_reason="closed for the test, without DNS evidence"),
            lambda r: assist.cancel(r, self.merchant), lambda r: assist.decline(r, self.support, "ممکن نیست"),
        ):
            req = self.active(domain=self.fresh_domain())
            assist.mark_external_access_in_use(req, self.support)
            self.assertEqual(DomainAssistRequest.objects.get(pk=req.pk).external_access, EA.IN_USE)
            closed = closer(req)
            closed.refresh_from_db()
            self.assertEqual(closed.external_access, EA.REVOCATION_REQUIRED)
            self.assertNotEqual(closed.external_access, EA.REVOKED_CONFIRMED)
            notice = assist._revocation_notice(closed)
            self.assertTrue(notice)
            self.assertIn(notice, closed.messages.order_by("-id").first().body)    # the customer is told they must revoke it themselves

    def fresh_domain(self):
        host = f"x{StoreDomain.objects.count()}.example.com"
        domain = self.domain(host, verified=False, verification_status=StoreDomain.VerificationStatus.PENDING,
                             verification_requested_at=timezone.now(), verification_token=uuid.uuid4().hex)
        DomainInfrastructure.objects.create(domain=domain, dns_last_summary={"zone": "example.com"})
        return domain

    def test_a_request_that_never_used_an_external_access_has_nothing_to_revoke(self):
        req = self.active()
        done = assist.cancel(req, self.merchant)
        self.assertEqual(done.external_access, EA.NOT_USED)
        self.assertEqual(assist._revocation_notice(done), "")
        with self.assertRaises(assist.AssistError):
            assist.confirm_external_access_revoked(done, self.merchant)

    def test_only_the_customer_can_confirm_revocation_and_only_after_the_request_ended(self):
        req = self.active()
        assist.mark_external_access_in_use(req, self.support)
        with self.assertRaises(assist.AssistError):
            assist.confirm_external_access_revoked(req, self.merchant)          # still active
        assist.cancel(req, self.merchant)
        self.assertIn(req.pk, [r.pk for r in assist.pending_revocations()])
        confirmed = assist.confirm_external_access_revoked(req, self.merchant)
        self.assertEqual(confirmed.external_access, EA.REVOKED_CONFIRMED)
        self.assertNotIn(req.pk, [r.pk for r in assist.pending_revocations()])
        self.assertTrue(AuditLogEntry.objects.filter(action_code="store.domain_assist_external_access_revoked_by_customer", metadata__attested=True).exists())
        platform_event = PlatformAuditLogEntry.objects.get(
            action_code="platform_admin.domain_assist_customer_revoked_access",
            object_type="DomainAssistRequest", object_id=str(req.pk), actor=self.merchant,
        )
        self.assertIs(platform_event.metadata["attested"], True)
        self.assertEqual(platform_event.metadata["original_action"], "external_access_revoked_by_customer")
        self.assertEqual(platform_event.metadata["store"], req.store.slug)
        with self.assertRaises(assist.AssistError):
            assist.confirm_external_access_revoked(req, self.merchant)           # nothing left to confirm

    def test_the_expiry_sweep_marks_an_unrevoked_access_as_revocation_required(self):
        now = timezone.now()
        req = self.create(now=now - timedelta(hours=100))
        req = assist.assign(req, self.support, self.support, now=now - timedelta(hours=99))
        assist.mark_external_access_in_use(req, self.support, now=now - timedelta(hours=98))
        self.assertEqual(assist.expire_due(now=now), 1)
        req.refresh_from_db()
        self.assertEqual((req.status, req.external_access), (S.EXPIRED, EA.REVOCATION_REQUIRED))

    def test_marking_the_external_access_in_use_twice_changes_nothing(self):
        req = self.active()
        assist.mark_external_access_in_use(req, self.support)
        assist.mark_external_access_in_use(req, self.support)       # idempotent
        self.assertEqual(DomainAssistRequest.objects.get(pk=req.pk).external_access, EA.IN_USE)


class InstructionTests(SecBase):
    def test_instructions_are_the_exact_records_derived_from_stored_state(self):
        req = self.active()
        sent = assist.send_instructions(req, self.support)
        body = sent.messages.order_by("-id").first().body
        self.assertIn("TXT", body)
        self.assertIn(TOKEN_VALUE, body)
        self.assertIn(OURS, body)
        self.assertEqual(sent.status, S.AWAITING_CUSTOMER)
        self.assertLessEqual(len(body), 1000)
        self.assertTrue(AuditLogEntry.objects.filter(action_code="store.domain_assist_instructions_sent").exists())

    def test_nothing_is_sent_when_nothing_remains_and_never_after_the_request_ended(self):
        StoreDomain.objects.filter(pk=self.d.pk).update(
            verification_status=StoreDomain.VerificationStatus.VERIFIED, verified_at=timezone.now(), verification_token="",
            routing_status=StoreDomain.RoutingStatus.CONNECTED)
        req = self.active()
        with self.assertRaises(assist.AssistError):
            assist.send_instructions(req, self.support)
        assist.cancel(req, self.merchant)
        with self.assertRaises(assist.AssistError):
            assist.send_instructions(req, self.support)

    def test_a_reader_cannot_send_instructions(self):
        req = self.active()
        with self.assertRaises(center.PermissionDenied):
            assist.send_instructions(req, self.readonly)


class ProviderWorkflowTests(SecBase):
    """The adapter-backed workflow against a local fake of the provider's API."""

    def setUp(self):
        super().setUp()
        self.fake = FakeCloudflare()
        self.server = make_server(self.fake)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(conn.unregister_adapter, "cloudflare")

    def adapter(self):
        transport = cf.Transport(timeout=3, insecure_endpoint=("127.0.0.1", self.server.server_address[1]))
        return cf.CloudflareAdapter(TOKEN, transport=transport, sleeper=lambda s: None)

    def verify_and_register(self):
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

    def test_no_provider_is_available_to_customers_and_nothing_is_even_read_from_the_provider(self):
        self.assertEqual(REGISTRY, {})
        self.assertEqual(conn.automation_status("cloudflare"), {"available": False, "reason": "not_registered", "verified_on": "", "support_level": "generic_guidance"})
        req = self.active()
        for call in (lambda: conn.plan(req, self.adapter()), lambda: conn.connect(req, self.support, self.adapter())):
            with self.assertRaises(conn.ProviderUnavailable):
                call()
        self.assertEqual(self.fake.log, [])
        self.assertEqual(self.fake.written(), [])

    def test_inconsistent_verification_evidence_fails_closed(self):
        self.verify_and_register()
        good = conn.VERIFICATION_RECORDS["cloudflare"]
        for change in ({"dry_run": "true"}, {"status": "failed"}, {"revoke_access_ok": False},
                       {"leftovers": ["pending"]}, {"reviewer": None}):
            with self.subTest(change=change):
                conn.VERIFICATION_RECORDS["cloudflare"] = {**good, **change}
                self.assertFalse(conn.automation_available("cloudflare"))
                with self.assertRaises(ValueError):
                    conn.register_adapter("cloudflare", cf.CloudflareAdapter, {**good, **change})
        conn.VERIFICATION_RECORDS["cloudflare"] = {"provider": "cloudflare"}
        self.assertFalse(conn.automation_available("cloudflare"))

    def test_registration_requires_a_complete_dated_verification_record(self):
        good = {
            "provider": "cloudflare",
            "verified_on": "2026-12-20",
            "valid_until": "2099-12-31",
            "adapter_version": cf.CloudflareAdapter.adapter_version,
            "all_passed": True, "revoke_access_ok": True,
            "checks_passed": sorted(conn.REQUIRED_VERIFICATION_CHECKS),
            "zone": "z.example",
            "reviewer": "r",
            "evidence_reference": "run-1",
        }
        for broken in ({k: v for k, v in good.items() if k != key} for key in good):
            with self.subTest(missing=set(good) - set(broken)), self.assertRaises(ValueError):
                conn.register_adapter("cloudflare", cf.CloudflareAdapter, broken)
        with self.assertRaises(ValueError):
            conn.register_adapter("cloudflare", cf.CloudflareAdapter, {**good, "verified_on": "yesterday"})
        with self.assertRaises(ValueError):
            conn.register_adapter("cloudflare", cf.CloudflareAdapter, {**good, "provider": "other"})
        self.assertEqual(REGISTRY, {})
        self.verify_and_register()
        self.assertTrue(conn.automation_available("cloudflare"))

    def test_the_plan_is_read_only_and_the_credential_is_discarded(self):
        self.verify_and_register()
        mx = self.fake.add("MX", "example.com", "10 mail.example.com")
        adapter = self.adapter()
        outcome = conn.plan(self.active(), adapter)
        self.assertEqual(outcome.status, "planned")
        self.assertEqual([(a, t) for a, t, _n in outcome.steps], [("create", "A"), ("create", "TXT")])
        self.assertEqual(self.fake.written(), [])
        self.assertEqual(self.fake.records[mx]["content"], "10 mail.example.com")
        with self.assertRaises(AdapterError):
            adapter.list_records("example.com")              # the token is forgotten

    def test_connect_applies_only_the_minimum_leaves_unrelated_records_and_records_evidence(self):
        self.verify_and_register()
        mx = self.fake.add("MX", "example.com", "10 mail.example.com")
        spf = self.fake.add("TXT", "example.com", "v=spf1 include:_spf.example.net ~all")
        www = self.fake.add("A", "www.example.com", "192.0.2.5")
        snapshot = {k: dict(v) for k, v in self.fake.records.items()}
        req = self.active()
        outcome = conn.connect(req, self.support, self.adapter())
        self.assertEqual((outcome.status, outcome.verified), ("complete", True))
        self.assertEqual([e[0] for e in self.fake.written()], ["POST", "POST"])
        for kept in (mx, spf, www):
            self.assertEqual(self.fake.records[kept], snapshot[kept])
        created = {(r["type"], r["name"], r["content"]) for k, r in self.fake.records.items() if k not in snapshot}
        self.assertEqual(created, {("TXT", TXT_NAME, TOKEN_VALUE), ("A", "shop.example.com", OURS)})
        req.refresh_from_db()
        self.assertEqual(len(req.completion_evidence["writes"]), 2)
        self.assertEqual(req.external_access, EA.IN_USE)
        closed = assist.cancel(req, self.merchant)
        self.assertEqual(closed.external_access, EA.REVOCATION_REQUIRED)       # the credential was used: closing does not claim it was revoked

    def test_a_second_run_changes_nothing(self):
        self.verify_and_register()
        req = self.active()
        conn.connect(req, self.support, self.adapter())
        written = len(self.fake.written())
        again = conn.connect(req, self.support, self.adapter())
        self.assertEqual((again.status, again.steps), ("complete", []))
        self.assertEqual(len(self.fake.written()), written)

    def test_a_zone_other_than_the_one_the_customer_approved_is_refused_before_any_write(self):
        self.verify_and_register()
        req = self.active()
        DomainAssistRequest.objects.filter(pk=req.pk).update(approved_zone="other.org")
        req.refresh_from_db()
        with self.assertRaises(conn.ProviderUnavailable):
            conn.connect(req, self.support, self.adapter())
        self.assertEqual(self.fake.written(), [])

    def test_a_specialist_who_is_not_assigned_cannot_use_a_credential_on_the_request(self):
        self.verify_and_register()
        req = self.active()
        with self.assertRaises(assist.AssistError):
            conn.connect(req, self.other_specialist, self.adapter())
        self.assertEqual(self.fake.written(), [])

    def test_a_cancelled_request_authorizes_no_write_even_with_a_valid_adapter(self):
        self.verify_and_register()
        req = self.active()
        assist.cancel(req, self.merchant)
        with self.assertRaises(assist.AssistError):
            conn.connect(req, self.support, self.adapter())
        self.assertEqual(self.fake.written(), [])

    def test_a_conflict_stops_the_plan_for_a_human_decision_and_writes_nothing(self):
        self.verify_and_register()
        self.fake.add("CNAME", "shop.example.com", "other.example.net")
        outcome = conn.connect(self.active(), self.support, self.adapter())
        self.assertEqual(outcome.status, "blocked")
        self.assertTrue(outcome.conflicts)
        self.assertEqual(self.fake.written(), [])

    def test_operator_hash_alone_cannot_replace_customer_endpoint(self):
        self.verify_and_register()
        self.fake.add("A", "shop.example.com", "198.51.100.7")
        req = self.active()
        digest = conn.plan(req, self.adapter(), allow_endpoint_replace=True).plan_hash
        outcome = conn.connect(req, self.support, self.adapter(), allow_endpoint_replace=True, expected_plan_hash=digest)
        self.assertEqual(outcome.status, "blocked")
        self.assertFalse(self.fake.written())

    def test_zone_discovery_refuses_subclass_before_io(self):
        self.verify_and_register()
        class Other(cf.CloudflareAdapter):
            def find_zone(self, hostname):
                raise AssertionError("unapproved adapter reached")
        with self.assertRaises(conn.ProviderUnavailable):
            conn.discover_zone(self.active(), Other(TOKEN))

    def test_a_wrong_existing_record_is_updated_in_place_after_its_identity_is_confirmed(self):
        self.verify_and_register()
        old = self.fake.add("A", "shop.example.com", "198.51.100.7")
        req = self.active()
        # Without expected_plan_hash, replacement consent is refused
        unscoped = conn.connect(req, self.support, self.adapter(), allow_endpoint_replace=True)
        self.assertEqual((unscoped.status, unscoped.error_category), ("blocked", "replacement_requires_plan_hash"))
        planned = conn.plan(req, self.adapter(), allow_endpoint_replace=True)
        self.assertEqual(planned.status, "planned")
        from apps.stores.models import StoreMembership
        from apps.stores.services.domain_verification_service import DomainVerificationError
        with self.assertRaises(DomainVerificationError):
            assist.approve_replacement(req, self.support, "cloudflare", planned.plan_hash)
        StoreMembership.objects.update_or_create(store=self.store, user=self.merchant,
            defaults={"role": "owner", "status": "active", "accepted_at": timezone.now()})
        assist.approve_replacement(req, self.merchant, "cloudflare", planned.plan_hash)
        outcome = conn.connect(req, self.support, self.adapter(), allow_endpoint_replace=True, expected_plan_hash=planned.plan_hash)
        self.assertEqual(outcome.status, "complete")
        self.assertEqual(self.fake.records[old]["content"], OURS)
        self.assertIn("PATCH", [e[0] for e in self.fake.written()])
        self.assertNotIn("DELETE", [e[0] for e in self.fake.written()])

    def test_a_partial_failure_is_reported_exactly_and_the_rollback_removes_only_what_this_run_created(self):
        self.verify_and_register()
        keep = self.fake.add("A", "www.example.com", "192.0.2.5")
        adapter = self.adapter()
        original = adapter.transport.request
        posts = {"n": 0}

        def flaky(method, path, headers, body):
            if method == "POST":
                posts["n"] += 1
                if posts["n"] == 2:
                    return 500, {}, b'{"success":false,"errors":[]}'
            return original(method, path, headers, body)

        adapter.transport.request = flaky
        req = self.active()
        outcome = conn.connect(req, self.support, adapter, rollback_on_partial=True)
        self.assertEqual((outcome.status, len(outcome.applied), len(outcome.not_applied)), ("partial", 1, 1))
        self.assertEqual(outcome.rollback_status, "complete")
        self.assertEqual(list(self.fake.records), [keep])                  # the created TXT is gone, the unrelated record is untouched
        req.refresh_from_db()
        self.assertEqual([w["operation"] for w in req.completion_evidence["writes"]], ["create", "delete"])

    def test_a_record_changed_by_someone_else_after_it_was_written_is_not_removed_by_the_rollback(self):
        self.verify_and_register()
        adapter = self.adapter()
        original = adapter.transport.request
        state = {"posts": 0}

        def flaky(method, path, headers, body):
            if method == "POST":
                state["posts"] += 1
                if state["posts"] == 2:
                    for record in self.fake.records.values():
                        record["content"] = "someone-else-edited-this"
                    return 500, {}, b'{"success":false,"errors":[]}'
            return original(method, path, headers, body)

        adapter.transport.request = flaky
        outcome = conn.connect(self.active(), self.support, adapter, rollback_on_partial=True)
        self.assertEqual((outcome.status, outcome.rollback_status), ("partial", "blocked"))
        self.assertEqual([r["content"] for r in self.fake.records.values()], ["someone-else-edited-this"])
        self.assertEqual([e[0] for e in self.fake.written()].count("DELETE"), 0)
