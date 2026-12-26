"""Phase 8: continuous post-activation health. Confirmation by consecutive observations, de-duplicated notices, escalation, recovery,
certificate-expiry series, eligibility, scheduling and failure isolation. All probes are fakes: nothing here touches a network."""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import override_settings
from django.utils import timezone

from apps.dashboard.tests.test_permission_enforcement import PermissionEnforcementTestCase
from apps.notifications.models import NotificationEvent
from apps.stores.models import DomainInfrastructure, Store, StoreDomain
from apps.stores.services import dns_diagnostics as dd
from apps.stores.services import domain_health_service as health
from apps.stores.services import domain_identity_service as identity
from apps.stores.services import netsafe

V = StoreDomain.VerificationStatus
OURS = "203.0.113.10"
T0 = timezone.now().replace(microsecond=0)
FP = "f" * 64


def tls(ok=True, days=60, fp=FP, category=""):
    expires = T0 + timedelta(days=days) if days is not None else None
    return netsafe.TlsProbeResult(ok, expires, fp if ok else "", OURS if ok else "", "" if ok else (category or "connect_failed"), "")


class Fake:
    """Programmable probes. Every call is recorded; nothing is real."""

    def __init__(self):
        self.tls_result = tls()
        self.identity_result = identity.IdentityResult(True, identity.OK)
        self.dns = dd.DomainDiscovery(hostname="shop.example.com", zone="example.com", ns_names=("a.ns.example",), terminal_a=(OURS,))
        self.dns_raises = False
        self.calls = {"tls": 0, "identity": 0, "discover": 0}
        self.raise_for = set()

    def probes(self):
        def _tls(host):
            self.calls["tls"] += 1
            if host in self.raise_for:
                raise RuntimeError("probe crashed")
            return self.tls_result

        def _identity(domain):
            self.calls["identity"] += 1
            return self.identity_result

        def _discover(host, client, **kw):
            self.calls["discover"] += 1
            if self.dns_raises:
                raise RuntimeError("resolver down")
            return self.dns

        return health.Probes(tls=_tls, identity=_identity, discover=_discover)


@override_settings(RASTISI_CUSTOM_DOMAIN_A_TARGETS=(OURS,), RASTISI_CUSTOM_DOMAIN_CNAME_TARGET="")
class HealthBase(PermissionEnforcementTestCase):
    def setUp(self):
        super().setUp()
        self.platform = get_user_model().objects.create_user("health-platform", password="x", is_staff=True, is_superuser=True)
        self.fake = Fake()
        self.domain = self.make("shop.example.com")

    def make(self, hostname, **kw):
        fields = dict(store=self.store, hostname=hostname, domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN, verification_status=V.VERIFIED,
                      verified_at=T0, is_primary=True, routing_status=StoreDomain.RoutingStatus.CONNECTED, tls_status=StoreDomain.TlsStatus.READY)
        fields.update(kw)
        if fields.get("is_primary"):
            StoreDomain.objects.filter(store=fields["store"], is_primary=True).update(is_primary=False)
        return StoreDomain.objects.create(**fields)

    def make_elsewhere(self, hostname, **kw):
        """A primary, verified domain in its OWN store (a store has at most one primary domain)."""
        store = Store.objects.create(name=hostname, slug=hostname.replace(".", "-"), status=Store.Status.ACTIVE)
        return self.make(hostname, store=store, **kw)

    def check(self, minutes=0, domain=None):
        return health.check_domain(domain or self.domain, None, probes=self.fake.probes(), now=T0 + timedelta(minutes=minutes))

    def infra(self, domain=None):
        return DomainInfrastructure.objects.get(domain=domain or self.domain)

    def events(self, key):
        return NotificationEvent.objects.filter(type_key=key)

    def go_bad(self, *, tls_ok=False, identity_ok=True, code=identity.WRONG_STATUS):
        self.fake.tls_result = tls(tls_ok)
        self.fake.identity_result = identity.IdentityResult(identity_ok, identity.OK if identity_ok else code)


class StateMachineTests(HealthBase):
    def test_observation_after_generation_change_is_discarded(self):
        from unittest.mock import patch
        infra = DomainInfrastructure.objects.create(domain=self.domain)
        def rotate(*args, **kwargs):
            DomainInfrastructure.objects.filter(pk=infra.pk).update(edge_generation=9)
            return health.Observation(health.HEALTHY, health.OK)
        with patch.object(health, "observe", side_effect=rotate):
            self.check()
        infra.refresh_from_db()
        self.assertIsNone(infra.health_checked_at)

    def test_a_healthy_domain_is_recorded_scheduled_and_silent(self):
        self.check()
        infra = self.infra()
        self.assertEqual((infra.health_state, infra.health_failures, infra.health_issue_code), ("healthy", 0, ""))
        self.assertEqual(infra.health_next_check_at, T0 + health.CHECK_EVERY_HEALTHY)
        self.assertFalse(NotificationEvent.objects.filter(type_key__startswith="domain.").exists())

    def test_isolated_failures_never_alert_and_a_good_check_resets_the_count(self):
        self.check(0)
        self.go_bad()
        self.check(5)
        self.check(10)
        self.assertEqual(self.infra().health_state, "healthy")
        self.assertEqual(self.infra().health_failures, 2)
        self.go_bad(tls_ok=True)
        self.check(15)
        self.assertEqual(self.infra().health_failures, 0)
        self.go_bad()
        self.check(20)
        self.check(25)
        self.assertEqual(self.infra().health_state, "healthy")  # 2 + 2 failures separated by a success are not 3 in a row
        self.assertFalse(self.events("domain.down").exists())

    def test_three_consecutive_failures_confirm_an_outage_notify_the_owner_once_and_speed_up_checking(self):
        self.check(0)
        self.go_bad()
        for minute in (5, 10, 15):
            self.check(minute)
        infra = self.infra()
        self.assertEqual((infra.health_state, infra.health_issue_code), ("down", health.TLS_UNREACHABLE))
        self.assertEqual(infra.health_next_check_at, T0 + timedelta(minutes=15) + health.CHECK_EVERY_UNHEALTHY)
        down = self.events("domain.down").get()
        self.assertEqual(down.store_id, self.store.id)
        self.assertIn("shop.example.com", down.summary)
        self.assertNotIn(OURS, down.summary + down.title + down.details)  # no address, token or stack trace in a customer notice
        self.assertEqual(set(down.inbox_items.values_list("user__username", flat=True)), {"perm-owner"})  # DOMAIN_MANAGE is owner-level
        for minute in (20, 25, 30):
            self.check(minute)
        self.assertEqual(self.events("domain.down").count(), 1)  # the same incident never notifies twice within a day

    def test_a_long_outage_sends_one_reminder_per_day_and_escalates_once_to_the_platform(self):
        self.go_bad()
        for minute in (0, 5, 10):
            self.check(minute)
        self.assertFalse(self.events("platform.domain_incident").exists())
        self.check(70)  # the incident is more than an hour old
        self.check(75)
        escalated = self.events("platform.domain_incident").get()
        self.assertIn("shop.example.com", escalated.summary)
        self.assertEqual(escalated.severity, 4)
        self.assertEqual(set(escalated.inbox_items.values_list("user__username", flat=True)), {"health-platform"})
        self.check(60 * 24 + 10)
        self.check(60 * 24 + 15)
        self.assertEqual(self.events("domain.down").count(), 2)           # the first notice plus exactly one reminder for day two
        self.assertEqual(self.events("platform.domain_incident").count(), 1)

    def test_recovery_needs_two_good_checks_is_announced_once_and_clears_the_incident(self):
        self.go_bad()
        for minute in (0, 5, 10):
            self.check(minute)
        self.fake.tls_result, self.fake.identity_result = tls(), identity.IdentityResult(True, identity.OK)
        self.check(15)
        self.assertEqual(self.infra().health_state, "down")                  # one good check is not recovery yet
        self.assertFalse(self.events("domain.recovered").exists())
        self.check(20)
        infra = self.infra()
        self.assertEqual((infra.health_state, infra.health_failures, infra.health_issue_code), ("healthy", 0, ""))
        self.assertIsNone(infra.health_incident_started_at)
        self.check(25)
        self.assertEqual(self.events("domain.recovered").count(), 1)
        # a NEW incident later is a new series of notices
        self.go_bad()
        for minute in (60, 65, 70):
            self.check(minute)
        self.assertEqual(self.events("domain.down").count(), 2)

    def test_identity_problems_are_degraded_and_a_foreign_store_is_down(self):
        self.go_bad(tls_ok=True, identity_ok=False, code=identity.WRONG_STATUS)
        for minute in (0, 5, 10):
            self.check(minute)
        self.assertEqual((self.infra().health_state, self.infra().health_issue_code), ("degraded", health.IDENTITY_PROBLEM))
        self.assertEqual(self.events("domain.degraded").count(), 1)
        self.go_bad(tls_ok=True, identity_ok=False, code=identity.WRONG_STORE)
        for minute in (15, 20, 25):
            self.check(minute)
        self.assertEqual(self.infra().health_state, "down")
        self.assertEqual(self.events("domain.down").count(), 1)  # degraded -> down is its own notice in the SAME incident

    def test_partial_dns_drift_while_the_site_still_answers_is_degraded_never_down(self):
        self.fake.dns = dd.DomainDiscovery(hostname="shop.example.com", zone="example.com", ns_names=("a.ns.example",), terminal_a=(OURS, "198.51.100.7"))
        for minute in (0, 5, 10):
            self.check(minute + 61 * (minute // 5))  # an hour apart so the DNS step runs each time
        infra = self.infra()
        self.assertEqual((infra.health_state, infra.health_issue_code), ("degraded", health.DNS_CHANGED))
        self.assertIn("بعضی بازدیدکنندگان", self.events("domain.degraded").get().summary)

    def test_a_failure_of_our_own_dns_step_is_inconclusive_and_never_a_verdict(self):
        self.fake.dns_raises = True
        for minute in range(0, 40, 5):
            self.check(minute * 13)
        self.assertEqual(self.infra().health_state, "healthy")
        self.assertFalse(NotificationEvent.objects.filter(type_key__startswith="domain.").exists())

    def test_dns_is_compared_hourly_not_every_check(self):
        self.check(0)
        self.check(15)
        self.check(30)
        self.assertEqual(self.fake.calls["discover"], 1)
        self.check(61)
        self.assertEqual(self.fake.calls["discover"], 2)
        self.assertEqual(self.fake.calls["tls"], 4)


class CertificateExpiryTests(HealthBase):
    def test_managed_fingerprint_mismatch_is_down(self):
        DomainInfrastructure.objects.create(domain=self.domain, certificate_fingerprint_sha256="b" * 64)
        self.assertEqual(self.check().state, health.DOWN)
        self.assertEqual(self.infra().health_issue_code, health.TLS_UNREACHABLE)

    def test_incomplete_or_expired_certificate_never_reports_healthy(self):
        from dataclasses import replace
        for result in (tls(days=None), tls(days=-1), tls(fp=""), replace(tls(), certificate_expires_at=T0.replace(tzinfo=None))):
            with self.subTest(result=result):
                self.fake.tls_result = result
                self.assertNotEqual(self.check().state, health.HEALTHY)

    def test_each_threshold_announces_once_per_exact_certificate(self):
        self.fake.tls_result = tls(days=6)
        self.check(0)
        self.check(15)
        notices = self.events("domain.certificate_expiring")
        self.assertEqual(notices.count(), 1)                         # the 7-day bucket, once
        self.fake.tls_result = tls(days=2.5)
        self.check(30)
        self.assertEqual(notices.count(), 2)                         # the 3-day bucket
        self.fake.tls_result = tls(days=0.5)
        self.check(45)
        self.assertEqual(notices.count(), 3)                         # the 1-day bucket
        self.check(60)
        self.assertEqual(notices.count(), 3)
        self.fake.tls_result = tls(days=80, fp="a" * 64)             # renewed: nothing, and a future series starts fresh
        self.check(75)
        self.assertEqual(notices.count(), 3)
        self.fake.tls_result = tls(days=6, fp="a" * 64)
        self.check(90)
        self.assertEqual(notices.count(), 4)

    def test_a_certificate_with_plenty_of_life_is_silent(self):
        self.fake.tls_result = tls(days=45)
        self.check()
        self.assertFalse(self.events("domain.certificate_expiring").exists())

    def test_an_expired_certificate_is_reported_as_such_when_the_handshake_fails(self):
        self.fake.tls_result = netsafe.TlsProbeResult(False, T0 - timedelta(days=1), FP, "", "certificate_invalid", "")
        for minute in (0, 5, 10):
            self.check(minute)
        self.assertEqual(self.infra().health_issue_code, health.CERT_EXPIRED)
        self.assertIn("منقضی", self.events("domain.down").get().summary)


class EligibilityAndSchedulingTests(HealthBase):
    def test_only_active_verified_unsuspended_custom_domains_of_active_stores_are_probed(self):
        other = self.make("other.example.com", is_primary=False)
        retired = self.make("old.example.com", is_primary=False, retired_at=T0)
        unverified = self.make("new.example.com", is_primary=False, verification_status=V.PENDING, verified_at=None, verification_requested_at=T0, verification_token="pendingtoken0001")
        suspended_store = Store.objects.create(name="Susp", slug="health-susp", status=Store.Status.SUSPENDED)
        on_suspended_store = self.make("store-suspended.example.com", store=suspended_store)
        other_store = Store.objects.create(name="Other", slug="health-other", status=Store.Status.ACTIVE)
        suspended = self.make("susp.example.com", store=other_store)       # a primary, verified domain whose routing is suspended
        DomainInfrastructure.objects.create(domain=suspended, suspended_at=T0, suspension_reason="operator")
        counts = health.run_due(None, now=T0, probes=self.fake.probes())
        # the healthy primary is checked; the suspended one is excluded in SQL, so it never occupies a slot of a run (it used to be selected and
        # skipped on every run while staying due forever)
        self.assertEqual((counts["checked"], counts["skipped"], counts["selected"]), (1, 0, 1))
        for domain in (other, retired, unverified, on_suspended_store):
            self.assertFalse(DomainInfrastructure.objects.filter(domain=domain, health_state__in=("healthy", "degraded", "down")).exists(), domain.hostname)
        self.assertEqual(DomainInfrastructure.objects.get(domain=suspended).health_state, "")
        self.assertEqual(self.fake.calls["tls"], 1)

    def test_a_domain_that_stopped_being_eligible_is_skipped_by_a_direct_check(self):
        StoreDomain.objects.filter(pk=self.domain.pk).update(retired_at=T0, is_primary=False)
        self.assertIsNone(self.check())
        self.assertEqual(self.fake.calls["tls"], 0)

    def test_due_domains_are_checked_oldest_first_within_the_limit_and_not_due_ones_are_left(self):
        domains = [self.domain] + [self.make_elsewhere(f"d{i}.example.com") for i in range(1, 4)]
        DomainInfrastructure.objects.create(domain=domains[1], health_next_check_at=T0 + timedelta(hours=1))   # not due yet
        counts = health.run_due(None, now=T0, limit=2, probes=self.fake.probes())
        self.assertEqual(counts["checked"], 2)
        self.assertEqual(self.fake.calls["tls"], 2)
        self.assertIsNone(DomainInfrastructure.objects.get(domain=domains[1]).health_checked_at)
        counts = health.run_due(None, now=T0, limit=10, probes=self.fake.probes())
        self.assertEqual(counts["checked"], 1)                     # the two checked a moment ago are not due again; the remaining one is
        self.assertEqual(self.fake.calls["tls"], 3)

    def test_one_crashing_probe_never_stops_the_others(self):
        broken = self.make_elsewhere("broken.example.com")
        self.fake.raise_for = {"broken.example.com"}
        counts = health.run_due(None, now=T0, probes=self.fake.probes())
        self.assertEqual((counts["errors"], counts["checked"]), (1, 1))
        self.assertEqual(self.infra(self.domain).health_state, "healthy")
        self.assertEqual(self.infra(broken).health_next_check_at, T0 + health.CHECK_EVERY_UNHEALTHY)  # retried soon, not forgotten

    def test_the_default_probes_use_the_safe_network_boundary_only(self):
        probes = health.Probes()
        self.assertIs(probes.tls, netsafe.probe_tls)
        self.assertIs(probes.identity, identity.verify_storefront_identity)
        self.assertIs(probes.discover, dd.discover)

    def test_summary_counts_by_state(self):
        self.go_bad()
        for minute in (0, 5, 10):
            self.check(minute)
        counts = health.summary(now=T0 + timedelta(minutes=10))
        self.assertEqual((counts["down"], counts["healthy"], counts["never_checked"]), (1, 0, 0))


class NoSideEffectsTests(HealthBase):
    def test_an_outage_changes_nothing_about_the_shop_the_domain_or_the_edge(self):
        before = (StoreDomain.objects.values().get(pk=self.domain.pk), Store.objects.values().get(pk=self.store.pk))
        self.go_bad()
        for minute in (0, 5, 10, 70):
            self.check(minute)
        self.domain.refresh_from_db()
        after = (StoreDomain.objects.values().get(pk=self.domain.pk), Store.objects.values().get(pk=self.store.pk))
        for row_before, row_after in zip(before, after):
            row_before.pop("updated_at", None), row_after.pop("updated_at", None)
            self.assertEqual(row_before, row_after)
        self.assertTrue(self.domain.is_primary)
        self.assertFalse(self.infra().suspended_at)
        from apps.stores.models import DomainOperation

        self.assertFalse(DomainOperation.objects.exists())  # monitoring never queues edge work


class IncidentAccuracyTests(HealthBase):
    """The monitor must not clear an incident it has not actually verified, and must date an incident from its first bad observation."""

    def drift(self):
        self.fake.dns = dd.DomainDiscovery(hostname="shop.example.com", zone="example.com", ns_names=("a.ns.example",), terminal_a=(OURS, "198.51.100.7"))

    def clean(self):
        self.fake.dns = dd.DomainDiscovery(hostname="shop.example.com", zone="example.com", ns_names=("a.ns.example",), terminal_a=(OURS,))

    def open_dns_incident(self):
        self.drift()
        for minute in (0, 61, 122):  # an hour apart: the DNS comparison runs each time
            self.check(minute)
        self.assertEqual((self.infra().health_state, self.infra().health_issue_code), ("degraded", health.DNS_CHANGED))

    def test_an_incident_is_dated_from_its_first_bad_observation_not_from_its_confirmation(self):
        self.check(0)
        self.go_bad()
        for minute in (5, 10, 15):
            self.check(minute)
        infra = self.infra()
        self.assertEqual(infra.health_state, "down")
        self.assertEqual(infra.health_incident_started_at, T0 + timedelta(minutes=5))   # the third failure confirmed it at minute 15
        self.assertEqual(self.events("domain.down").count(), 1)

    def test_a_good_observation_between_failures_restarts_the_incident_clock(self):
        self.check(0)
        self.go_bad()
        self.check(5)
        self.check(10)
        self.go_bad(tls_ok=True)
        self.check(15)
        self.assertIsNone(self.infra().health_failure_started_at)
        self.go_bad()
        for minute in (20, 25, 30):
            self.check(minute)
        self.assertEqual(self.infra().health_incident_started_at, T0 + timedelta(minutes=20))

    def test_an_open_dns_incident_repeats_the_dns_comparison_on_every_check_not_hourly(self):
        self.open_dns_incident()
        before = self.fake.calls["discover"]
        self.check(125)
        self.check(130)
        self.assertEqual(self.fake.calls["discover"], before + 2)

    def test_inconclusive_dns_results_neither_clear_nor_worsen_an_open_dns_incident(self):
        self.open_dns_incident()
        self.fake.dns_raises = True
        for minute in (125, 130, 135, 140):
            self.check(minute)
        infra = self.infra()
        self.assertEqual((infra.health_state, infra.health_issue_code, infra.health_ok_streak), ("degraded", health.DNS_CHANGED, 0))
        self.assertFalse(self.events("domain.recovered").exists())
        self.assertEqual(infra.health_next_check_at, T0 + timedelta(minutes=140) + health.CHECK_EVERY_UNHEALTHY)

    def test_only_conclusive_good_dns_observations_recover_a_dns_incident(self):
        self.open_dns_incident()
        self.fake.dns_raises = True
        self.check(125)
        self.fake.dns_raises = False
        self.clean()
        self.check(130)
        self.assertEqual(self.infra().health_state, "degraded")     # one conclusive good observation is not enough
        self.check(135)
        self.assertEqual(self.infra().health_state, "healthy")
        self.assertEqual(self.events("domain.recovered").count(), 1)

    def test_inconclusive_dns_observations_preserve_down_and_reset_recovery_streak(self):
        # Reproduction 1: DOWN (TLS_UNREACHABLE) -> DEGRADED/IDENTITY_PROBLEM -> 2x inconclusive HEALTHY (via observe() DNS exception)
        self.check(0)
        self.go_bad()
        for minute in (5, 10, 15):
            self.check(minute)
        self.assertEqual((self.infra().health_state, self.infra().health_issue_code), ("down", health.TLS_UNREACHABLE))
        self.go_bad(tls_ok=True, identity_ok=False, code=identity.WRONG_STATUS)
        self.check(20)
        self.assertEqual((self.infra().health_state, self.infra().health_ok_streak), ("down", 0))
        self.go_bad(tls_ok=True, identity_ok=True)
        self.fake.dns_raises = True
        self.check(80)    # observe() raises in DNS discovery -> Observation(HEALTHY, inconclusive=True)
        self.assertEqual((self.infra().health_state, self.infra().health_ok_streak), ("down", 0))
        self.check(85)
        self.assertEqual((self.infra().health_state, self.infra().health_ok_streak), ("down", 0))
        self.assertFalse(self.events("domain.recovered").exists())
        # Once DNS is conclusive, recovery requires RECOVER_THRESHOLD consecutive conclusive healthy checks
        self.fake.dns_raises = False
        self.clean()
        self.check(90)
        self.assertEqual((self.infra().health_state, self.infra().health_ok_streak), ("down", 1))
        self.check(95)
        self.assertEqual((self.infra().health_state, self.infra().health_ok_streak), ("healthy", 2))
        self.assertEqual(self.events("domain.recovered").count(), 1)

    def test_inconclusive_dns_between_conclusive_healthy_checks_resets_down_recovery_streak(self):
        # Reproduction 2: DOWN (DNS_CHANGED) -> 1 conclusive healthy -> 1 inconclusive DNS (observe()) -> 1 conclusive healthy
        self.check(0)
        self.go_bad()
        for minute in (5, 10, 15):
            self.check(minute)
        self.fake.tls_result = tls()
        self.fake.identity_result = identity.IdentityResult(True, identity.OK)
        self.fake.dns = dd.DomainDiscovery(hostname="shop.example.com", zone="example.com", ns_names=("a.ns.example",), terminal_a=(OURS, "198.51.100.7"))
        self.check(80)
        self.assertEqual((self.infra().health_state, self.infra().health_issue_code), ("down", health.DNS_CHANGED))
        # First conclusive healthy observation -> streak 1, still DOWN
        self.clean()
        self.check(85)
        self.assertEqual((self.infra().health_state, self.infra().health_ok_streak), ("down", 1))
        # Inconclusive DNS observation via observe() -> preserves DOWN and resets streak to 0
        self.fake.dns_raises = True
        self.check(90)
        self.assertEqual((self.infra().health_state, self.infra().health_ok_streak), ("down", 0))
        # Next conclusive healthy observation -> streak is only 1, MUST NOT recover yet
        self.fake.dns_raises = False
        self.clean()
        self.check(95)
        self.assertEqual((self.infra().health_state, self.infra().health_ok_streak), ("down", 1))
        self.assertFalse(self.events("domain.recovered").exists())
        # Second consecutive conclusive healthy observation -> now recovers to HEALTHY
        self.check(100)
        self.assertEqual((self.infra().health_state, self.infra().health_ok_streak), ("healthy", 2))
        self.assertEqual(self.events("domain.recovered").count(), 1)

    def test_an_older_observation_is_never_folded_over_a_newer_one(self):
        self.check(10)
        before = self.infra()
        stale = health.Observation(health.DOWN, health.TLS_UNREACHABLE)
        self.assertIsNone(health.apply_observation(self.domain, stale, now=T0 + timedelta(minutes=5)))
        after = self.infra()
        self.assertEqual((after.health_state, after.health_failures, after.health_checked_at), (before.health_state, 0, before.health_checked_at))

    def test_a_claim_keeps_an_overlapping_run_from_observing_the_same_domain(self):
        self.assertTrue(health._claim(self.domain, T0))
        self.assertFalse(health._claim(self.domain, T0 + timedelta(minutes=1)))
        self.assertEqual(health.select_due(T0 + timedelta(minutes=9), 10), [])
        self.assertEqual([d.pk for d in health.select_due(T0 + health.CLAIM_LEASE + timedelta(minutes=1), 10)], [self.domain.pk])  # a crashed run's lease expires
