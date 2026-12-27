"""Section 12 — custom domain DNS verification. A domain is NEVER marked
verified by anything other than a real (here, mocked) DNS TXT lookup; a
failed/absent lookup always leaves it retryable, never silently verified."""

from datetime import timedelta
from unittest.mock import patch

import dns.resolver
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.stores.models import Store, StoreDomain
from apps.stores.services.domain_verification_service import (
    DomainVerificationError,
    activate_custom_domain,
    begin_dns_verification,
    check_dns_routing,
    check_dns_verification,
    check_ssl_connection,
    custom_domain_connection_instructions,
    custom_domain_is_ready_for_activation,
    refresh_custom_domain_readiness,
    request_custom_domain,
    verification_record_name,
)
from apps.stores.services.platform_code_service import generate_unique_platform_code

User = get_user_model()


class _FakeTXTRecord:
    def __init__(self, *chunks):
        self.strings = [chunk.encode() for chunk in chunks]


def _resolve_target():
    return "apps.stores.services.domain_verification_service.dns.resolver.resolve"


class DomainVerificationTestCase(TestCase):
    def setUp(self):
        self.store = Store.objects.create(
            name="فروشگاه دامنه", slug="domain-verify-store", status=Store.Status.ACTIVE,
            platform_code=generate_unique_platform_code(), admin_subdomain="domain-verify-store",
        )
        self.trial_domain = StoreDomain.objects.create(
            store=self.store, hostname=f"{self.store.platform_code}.rastisi.ir", is_primary=True,
            domain_type=StoreDomain.DomainType.GENERATED_TRIAL,
            verification_status=StoreDomain.VerificationStatus.VERIFIED, verified_at=timezone.now(),
        )
        self.actor = User.objects.create_user(username="09121280011", password="a-very-strong-pass-1")
        from apps.stores.models import StoreMembership

        StoreMembership.objects.create(store=self.store, user=self.actor, role=StoreMembership.Role.OWNER,
                                       status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now())


class RequestCustomDomainTests(DomainVerificationTestCase):
    def test_creates_unverified_custom_domain(self):
        domain = request_custom_domain(store=self.store, hostname="shop.example.com", actor=self.actor)
        self.assertEqual(domain.domain_type, StoreDomain.DomainType.CUSTOM_DOMAIN)
        self.assertEqual(domain.verification_status, StoreDomain.VerificationStatus.UNVERIFIED)
        self.assertFalse(domain.is_primary)

    def test_rejects_hostname_already_registered_elsewhere(self):
        request_custom_domain(store=self.store, hostname="shop.example.com", actor=self.actor)
        other_store = Store.objects.create(
            name="فروشگاه دیگر دامنه", slug="domain-verify-other", status=Store.Status.ACTIVE,
            platform_code=generate_unique_platform_code(), admin_subdomain="domain-verify-other",
        )
        with self.assertRaises(DomainVerificationError):
            request_custom_domain(store=other_store, hostname="shop.example.com", actor=self.actor)

    def test_rejects_a_rastisi_subdomain_as_a_custom_domain(self):
        with self.assertRaises(DomainVerificationError):
            request_custom_domain(store=self.store, hostname="somelabel.rastisi.ir", actor=self.actor)


class BeginDnsVerificationTests(DomainVerificationTestCase):
    def test_sets_pending_with_a_token(self):
        domain = request_custom_domain(store=self.store, hostname="shop.example.com", actor=self.actor)
        domain = begin_dns_verification(domain=domain, actor=self.actor)
        self.assertEqual(domain.verification_status, StoreDomain.VerificationStatus.PENDING)
        self.assertTrue(domain.verification_token)
        self.assertIsNotNone(domain.verification_requested_at)

    def test_rejects_a_non_custom_domain(self):
        with self.assertRaises(DomainVerificationError):
            begin_dns_verification(domain=self.trial_domain, actor=self.actor)

    def test_rejects_an_already_verified_domain(self):
        domain = request_custom_domain(store=self.store, hostname="shop.example.com", actor=self.actor)
        domain.verification_status = StoreDomain.VerificationStatus.VERIFIED
        domain.verified_at = self.trial_domain.created_at
        domain.save()
        with self.assertRaises(DomainVerificationError):
            begin_dns_verification(domain=domain, actor=self.actor)


class CheckDnsVerificationTests(DomainVerificationTestCase):
    def _pending_domain(self):
        domain = request_custom_domain(store=self.store, hostname="shop.example.com", actor=self.actor)
        return begin_dns_verification(domain=domain, actor=self.actor)

    def test_requires_a_pending_challenge(self):
        domain = request_custom_domain(store=self.store, hostname="shop.example.com", actor=self.actor)
        with self.assertRaises(DomainVerificationError):
            check_dns_verification(domain=domain, actor=self.actor)

    def test_matching_txt_record_verifies(self):
        domain = self._pending_domain()
        expected_name = verification_record_name(domain.hostname)
        with patch(_resolve_target()) as mock_resolve:
            mock_resolve.return_value = [_FakeTXTRecord(f"rastisi-verify={domain.verification_token}")]
            result = check_dns_verification(domain=domain, actor=self.actor)
        mock_resolve.assert_called_once()
        self.assertEqual(mock_resolve.call_args[0][0], expected_name)
        self.assertTrue(result)
        domain.refresh_from_db()
        self.assertEqual(domain.verification_status, StoreDomain.VerificationStatus.PROVED)
        self.assertIsNotNone(domain.ownership_period.verified_at)
        self.assertIsNone(domain.verified_at)

    def test_txt_record_split_across_multiple_strings_is_reassembled(self):
        domain = self._pending_domain()
        token = domain.verification_token
        with patch(_resolve_target()) as mock_resolve:
            mock_resolve.return_value = [_FakeTXTRecord(f"rastisi-verify={token[:10]}", token[10:])]
            result = check_dns_verification(domain=domain, actor=self.actor)
        self.assertTrue(result)

    def test_wrong_token_value_does_not_verify(self):
        domain = self._pending_domain()
        with patch(_resolve_target()) as mock_resolve:
            mock_resolve.return_value = [_FakeTXTRecord("rastisi-verify=wrong-token")]
            result = check_dns_verification(domain=domain, actor=self.actor)
        self.assertFalse(result)
        domain.refresh_from_db()
        self.assertEqual(domain.verification_status, StoreDomain.VerificationStatus.PENDING)

    def test_dns_lookup_failure_never_verifies(self):
        domain = self._pending_domain()
        with patch(_resolve_target()) as mock_resolve:
            mock_resolve.side_effect = dns.resolver.NXDOMAIN()
            result = check_dns_verification(domain=domain, actor=self.actor)
        self.assertFalse(result)
        domain.refresh_from_db()
        self.assertEqual(domain.verification_status, StoreDomain.VerificationStatus.PENDING)
        self.assertIsNone(domain.verified_at)

    def test_no_txt_records_at_all_never_verifies(self):
        domain = self._pending_domain()
        with patch(_resolve_target()) as mock_resolve:
            mock_resolve.return_value = []
            result = check_dns_verification(domain=domain, actor=self.actor)
        self.assertFalse(result)


def _auth(store, domain, actor):
    from apps.stores.models import DomainActivationGrant

    return DomainActivationGrant.objects.create(
        store=store, domain=domain, hostname=domain.hostname, actor=actor, reference="otp_step_up", expires_at=timezone.now() + timedelta(minutes=10),
    )


class ActivateCustomDomainTests(DomainVerificationTestCase):
    def _verified_domain(self):
        domain = request_custom_domain(store=self.store, hostname="shop.example.com", actor=self.actor)
        domain = begin_dns_verification(domain=domain, actor=self.actor)
        with patch(_resolve_target()) as mock_resolve:
            mock_resolve.return_value = [_FakeTXTRecord(f"rastisi-verify={domain.verification_token}")]
            check_dns_verification(domain=domain, actor=self.actor)
        domain.refresh_from_db()
        domain.routing_status = StoreDomain.RoutingStatus.CONNECTED
        domain.routing_checked_at = timezone.now()
        domain.tls_status = StoreDomain.TlsStatus.READY
        domain.tls_checked_at = timezone.now()
        domain.save(update_fields=[
            "routing_status", "routing_checked_at",
            "tls_status", "tls_checked_at", "updated_at",
        ])
        domain.refresh_from_db()
        from apps.stores.models import DomainInfrastructure

        from datetime import timedelta
        now_id = timezone.now()
        StoreDomain.objects.filter(pk=domain.pk).update(tls_certificate_expires_at=now_id + timedelta(days=60))
        domain.refresh_from_db()
        infra, _ = DomainInfrastructure.objects.get_or_create(domain=domain)
        summary = dict(infra.dns_last_summary or {})
        summary["identity_check"] = {
            "ok": True,
            "code": "ok",
            "checked_at": now_id.isoformat(),
            "store_id": domain.store_id,
            "hostname": domain.hostname,
            "edge_generation": int(infra.edge_generation),
            "cert_fingerprint": "ab"*32,
        }
        infra.dns_last_summary = summary
        infra.save(update_fields=["dns_last_summary", "updated_at"])
        return domain

    def test_real_certificate_and_fresh_identity_are_required(self):
        from apps.stores.services import domain_verification_service as dvs
        domain = self._verified_domain()
        infra = domain.infrastructure
        ev = infra.dns_last_summary["identity_check"]
        for changes in ({"cert_fingerprint": ""}, {"cert_fingerprint": "ef"*32},
                        {"checked_at": (timezone.now()+timedelta(days=1)).isoformat()},
                        {"checked_at": "2020-01-01"}, {"edge_generation": "not-an-int"}):
            with self.subTest(changes=changes):
                infra.certificate_fingerprint_sha256 = "ab"*32
                infra.dns_last_summary = {"identity_check": {**ev, "cert_fingerprint": "ab"*32, **changes}}
                infra.save()
                self.assertFalse(dvs.custom_domain_is_ready_for_activation(domain))

    def test_activation_rechecks_entitlement(self):
        from apps.subscriptions.services import enforcement
        domain = self._verified_domain()
        grant = _auth(self.store, domain, self.actor)
        with patch.object(enforcement, "enforce_feature", side_effect=enforcement.FeatureNotAvailable("domains_custom")):
            with self.assertRaises(DomainVerificationError):
                activate_custom_domain(store=self.store, domain=domain, actor=self.actor, grant=grant)
        grant.refresh_from_db()
        self.assertIsNone(grant.consumed_at)

    def test_requires_verified_status(self):
        domain = request_custom_domain(store=self.store, hostname="shop.example.com", actor=self.actor)
        with self.assertRaises(DomainVerificationError):
            activate_custom_domain(store=self.store, domain=domain, actor=self.actor, grant=_auth(self.store, domain, self.actor))

    def test_activation_preserves_trial_fallback_when_no_permanent_handle_exists(self):
        """Updated contract (PR #51 fallback continuity): a generated-trial-only store
        must preserve its verified GENERATED_TRIAL domain as a live non-primary platform
        fallback so disconnect/suspension never strands the store."""
        domain = self._verified_domain()
        activated = activate_custom_domain(store=self.store, domain=domain, actor=self.actor, grant=_auth(self.store, domain, self.actor))
        self.assertTrue(activated.is_primary)

        self.trial_domain.refresh_from_db()
        self.assertFalse(self.trial_domain.is_primary)
        self.assertIsNone(self.trial_domain.retired_at)

    def test_activation_preserves_permanent_rastisi_handle_as_live_alias(self):
        self.trial_domain.is_primary = False
        self.trial_domain.retired_at = timezone.now()
        self.trial_domain.save(update_fields=["is_primary", "retired_at", "updated_at"])
        permanent = StoreDomain.objects.create(
            store=self.store,
            hostname="digilool.rastisi.ir",
            is_primary=True,
            domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN,
            verification_status=StoreDomain.VerificationStatus.VERIFIED,
            verified_at=timezone.now(),
        )

        domain = self._verified_domain()
        activated = activate_custom_domain(store=self.store, domain=domain, actor=self.actor, grant=_auth(self.store, domain, self.actor))

        self.assertTrue(activated.is_primary)
        permanent.refresh_from_db()
        self.assertFalse(permanent.is_primary)
        self.assertIsNone(permanent.retired_at)

    def test_rejects_a_domain_belonging_to_another_store(self):
        other_store = Store.objects.create(
            name="فروشگاه دیگر فعال‌سازی", slug="domain-verify-activate-other", status=Store.Status.ACTIVE,
            platform_code=generate_unique_platform_code(), admin_subdomain="domain-verify-activate-other",
        )
        domain = self._verified_domain()
        with self.assertRaises(DomainVerificationError):
            activate_custom_domain(store=other_store, domain=domain, actor=self.actor, grant=_auth(other_store, domain, self.actor))


    def test_requires_connected_dns_readiness(self):
        domain = self._verified_domain()
        domain.routing_status = StoreDomain.RoutingStatus.NOT_CONNECTED
        domain.save(update_fields=["routing_status", "updated_at"])
        with self.assertRaisesRegex(DomainVerificationError, "آماده"):
            activate_custom_domain(store=self.store, domain=domain, actor=self.actor, grant=_auth(self.store, domain, self.actor))

    def test_requires_tls_readiness(self):
        domain = self._verified_domain()
        domain.tls_status = StoreDomain.TlsStatus.NOT_READY
        domain.save(update_fields=["tls_status", "updated_at"])
        with self.assertRaisesRegex(DomainVerificationError, "آماده"):
            activate_custom_domain(store=self.store, domain=domain, actor=self.actor, grant=_auth(self.store, domain, self.actor))

    @override_settings(RASTISI_CUSTOM_DOMAIN_READINESS_MAX_AGE_SECONDS=60)
    def test_rejects_stale_readiness(self):
        domain = self._verified_domain()
        stale = timezone.now() - timedelta(minutes=5)
        domain.routing_checked_at = stale
        domain.tls_checked_at = stale
        domain.save(update_fields=[
            "routing_checked_at", "tls_checked_at", "updated_at",
        ])
        self.assertFalse(custom_domain_is_ready_for_activation(domain))
        with self.assertRaisesRegex(DomainVerificationError, "آماده"):
            activate_custom_domain(store=self.store, domain=domain, actor=self.actor, grant=_auth(self.store, domain, self.actor))


@override_settings(
    RASTISI_CUSTOM_DOMAIN_A_TARGETS=("203.0.113.10",),
    RASTISI_CUSTOM_DOMAIN_CNAME_TARGET="domains.rastisi.ir",
)
class CheckDnsRoutingTests(TestCase):
    def test_connection_instructions_expose_configured_targets(self):
        result = custom_domain_connection_instructions("shop.example.com")
        self.assertTrue(result["configured"])
        self.assertEqual(result["a_targets"], ("203.0.113.10",))
        self.assertEqual(result["cname_target"], "domains.rastisi.ir")

    def test_matching_a_record_is_connected(self):
        def resolver(hostname, record_type, lifetime):
            if record_type == "A":
                return ["203.0.113.10"]
            raise dns.resolver.NoAnswer()

        with patch(_resolve_target(), side_effect=resolver):
            result = check_dns_routing("example.com")
        self.assertTrue(result.connected)

    def test_matching_cname_is_connected(self):
        class _Cname:
            target = "domains.rastisi.ir."

        def resolver(hostname, record_type, lifetime):
            if record_type in ("A", "AAAA"):
                raise dns.resolver.NoAnswer()
            if record_type == "CNAME":
                return [_Cname()]
            raise AssertionError(record_type)

        with patch(_resolve_target(), side_effect=resolver):
            result = check_dns_routing("shop.example.com")
        self.assertTrue(result.connected)
        self.assertEqual(result.observed_cname, "domains.rastisi.ir")

    def test_wrong_records_are_not_connected(self):
        def resolver(hostname, record_type, lifetime):
            if record_type == "A":
                return ["198.51.100.44"]
            raise dns.resolver.NoAnswer()

        with patch(_resolve_target(), side_effect=resolver):
            result = check_dns_routing("example.com")
        self.assertFalse(result.connected)


@override_settings(
    RASTISI_CUSTOM_DOMAIN_A_TARGETS=("203.0.113.10",),
    RASTISI_CUSTOM_DOMAIN_CNAME_TARGET="",
)
class RefreshCustomDomainReadinessTests(DomainVerificationTestCase):
    def _verified_domain(self):
        domain = request_custom_domain(
            store=self.store, hostname="shop.example.com", actor=self.actor
        )
        domain.verification_status = StoreDomain.VerificationStatus.VERIFIED
        domain.verified_at = timezone.now()
        domain.save(update_fields=[
            "verification_status", "verified_at", "updated_at",
        ])
        return domain

    def test_connected_dns_and_tls_are_persisted_ready(self):
        from apps.stores.services.domain_verification_service import (
            DnsRoutingCheck,
            SslConnectionCheck,
        )
        domain = self._verified_domain()
        routing = DnsRoutingCheck(
            configured=True, connected=True,
            expected_a_targets=("203.0.113.10",),
            observed_a_targets=("203.0.113.10",),
            expected_cname="", observed_cname="", error="",
        )
        from types import SimpleNamespace
        from datetime import timedelta

        tls = SslConnectionCheck(
            reachable=True, certificate_expires_at=timezone.now() + timedelta(days=60), error="", fingerprint_sha256="ab"*32
        )
        with patch(
            "apps.stores.services.domain_verification_service.check_dns_routing",
            return_value=routing,
        ), patch(
            "apps.stores.services.domain_verification_service.check_ssl_connection",
            return_value=tls,
        ), patch(
            "apps.stores.services.domain_verification_service.check_storefront_identity",
            return_value=SimpleNamespace(ok=True, code="ok"),
        ):
            result = refresh_custom_domain_readiness(
                domain=domain, actor=self.actor
            )
        self.assertTrue(result.ready)
        domain.refresh_from_db()
        self.assertEqual(domain.routing_status, StoreDomain.RoutingStatus.CONNECTED)
        self.assertEqual(domain.tls_status, StoreDomain.TlsStatus.READY)

    def test_disconnected_dns_skips_tls_and_persists_not_connected(self):
        from apps.stores.services.domain_verification_service import DnsRoutingCheck
        domain = self._verified_domain()
        routing = DnsRoutingCheck(
            configured=True, connected=False,
            expected_a_targets=("203.0.113.10",),
            observed_a_targets=("198.51.100.44",),
            expected_cname="", observed_cname="", error="",
        )
        with patch(
            "apps.stores.services.domain_verification_service.check_dns_routing",
            return_value=routing,
        ), patch(
            "apps.stores.services.domain_verification_service.check_ssl_connection"
        ) as tls_check:
            result = refresh_custom_domain_readiness(
                domain=domain, actor=self.actor
            )
        self.assertFalse(result.ready)
        tls_check.assert_not_called()
        domain.refresh_from_db()
        self.assertEqual(domain.routing_status, StoreDomain.RoutingStatus.NOT_CONNECTED)
        self.assertEqual(domain.tls_status, StoreDomain.TlsStatus.UNCHECKED)


class CheckSslConnectionTests(TestCase):
    """The readiness TLS probe goes through ``netsafe``: it never reaches a prohibited address, never opens a socket by name,
    and never returns raw exception text. Real handshakes against a synthetic CA live in ``test_netsafe``."""

    def _policy(self, answers):
        from apps.stores.services import netsafe

        return netsafe.ProbePolicy(resolver=lambda host: answers)

    def test_successful_handshake_reports_reachable_with_expiry_and_fingerprint(self):
        from datetime import datetime, timezone as dt_tz

        from apps.stores.services import netsafe

        probe = netsafe.TlsProbeResult(True, datetime(2030, 1, 1, tzinfo=dt_tz.utc), "ab" * 32, "8.8.8.8", "", "")
        with patch("apps.stores.services.domain_verification_service.netsafe.probe_tls", return_value=probe):
            result = check_ssl_connection("shop.example.com")
        self.assertTrue(result.reachable)
        self.assertEqual(result.certificate_expires_at.year, 2030)
        self.assertEqual(result.error, "")
        self.assertEqual(result.fingerprint_sha256, "ab" * 32)

    def test_dns_pointing_at_an_internal_address_is_refused_without_any_connection(self):
        with patch("socket.create_connection", side_effect=AssertionError("must not connect")):
            result = check_ssl_connection("shop.example.com", self._policy(["169.254.169.254"]))
        self.assertFalse(result.reachable)
        self.assertEqual(result.category, "prohibited_destination")
        self.assertNotIn("169.254", result.error)
        self.assertIn("169.254.169.254", result.detail)  # operator-only field

    def test_connection_failure_reports_unreachable_without_raising_or_leaking(self):
        with patch("apps.stores.services.netsafe._connect_pinned", side_effect=OSError("Connection refused 10.1.2.3")):
            result = check_ssl_connection("not-configured-yet.example.com", self._policy(["8.8.8.8"]))
        self.assertFalse(result.reachable)
        self.assertIsNone(result.certificate_expires_at)
        self.assertEqual(result.category, "connect_failed")
        self.assertNotIn("10.1.2.3", result.error)

    def test_dns_failure_is_classified(self):
        result = check_ssl_connection("nx.example.com", self._policy([]))
        self.assertFalse(result.reachable)
        self.assertEqual(result.category, "dns_failure")
