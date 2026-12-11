"""Final owner confirmation of a custom domain is a production POLICY, not a preference.

What is proven here: no configuration can switch the OTP off for this action; only the store's CURRENT owner can obtain a grant and only a
CURRENT owner can consume one; a grant is single-use, short-lived, bound to its actor, store, domain and host name, and replaying the OTP or the
grant is refused. Development-only OTP shortcuts (``RASTISI_DEV_OTP_CODE``) live in the OTP delivery layer and are untouched."""

from datetime import timedelta
from pathlib import Path

from django.contrib.auth import get_user_model
from django.contrib.sessions.middleware import SessionMiddleware
from django.core.cache import cache
from django.test import RequestFactory, TestCase
from django.utils import timezone

from apps.core.models import AuditLogEntry
from apps.portal.models import MANDATORY_STEP_UP_ACTIONS, PlatformConfiguration
from apps.portal.services import domain_activation_flow as flow
from apps.portal.services import step_up_service
from apps.portal.services.platform_config_service import PlatformConfigurationError, get_platform_configuration, update_platform_configuration
from apps.stores.models import DomainActivationGrant, Store, StoreDomain, StoreMembership
from apps.stores.services import domain_verification_service as dvs
from apps.stores.tests.test_domain_activation_and_adoption import _ready
from apps.stores.tests.test_dynamic_host_admission import add_domain

User = get_user_model()
ROOT = Path(__file__).resolve().parents[3]
ACTION = dvs.ACTIVATION_STEP_UP_ACTION


def member(store, user, role, status=StoreMembership.MembershipStatus.ACTIVE):
    extra = {"accepted_at": timezone.now()} if status == StoreMembership.MembershipStatus.ACTIVE else {}
    if status == StoreMembership.MembershipStatus.REVOKED:
        extra["revoked_at"] = timezone.now()
    return StoreMembership.objects.create(store=store, user=user, role=role, status=status, **extra)


class PolicyBase(TestCase):
    def setUp(self):
        cache.clear()
        self.store = Store.objects.create(name="Policy", slug="policy-store", status=Store.Status.ACTIVE)
        self.other_store = Store.objects.create(name="Other", slug="policy-other", status=Store.Status.ACTIVE)
        StoreDomain.objects.create(
            store=self.store, hostname="policy-store.rastisi.ir", is_primary=True, domain_type=StoreDomain.DomainType.GENERATED_TRIAL,
            verification_status=StoreDomain.VerificationStatus.VERIFIED, verified_at=timezone.now())
        self.domain = _ready(add_domain(self.store, "shop.example.com"))
        self.owner = User.objects.create_user(username="pol-owner", password="x-Strong-pass-1")
        self.admin = User.objects.create_user(username="pol-admin", password="x-Strong-pass-1")
        self.analyst = User.objects.create_user(username="pol-analyst", password="x-Strong-pass-1")
        self.superuser = User.objects.create_user(username="pol-super", password="x-Strong-pass-1", is_staff=True, is_superuser=True)
        self.foreign_owner = User.objects.create_user(username="pol-foreign", password="x-Strong-pass-1")
        self.owner_membership = member(self.store, self.owner, StoreMembership.Role.OWNER)
        member(self.store, self.admin, StoreMembership.Role.ADMINISTRATOR)
        member(self.store, self.analyst, StoreMembership.Role.ANALYST)
        member(self.other_store, self.foreign_owner, StoreMembership.Role.OWNER)

    def request(self, user, *, verified_for=None):
        """A request whose session may hold a verified OTP for ``verified_for`` (a domain), as after a correct code."""
        request = RequestFactory().get("/")
        SessionMiddleware(lambda r: None).process_request(request)
        request.session.save()
        request.user = user
        if verified_for is not None:
            step_up_service._mark_verified(request, action=ACTION, target=dvs.activation_step_up_target(self.store, verified_for))
        return request

    def grant(self, **kw):
        base = dict(store=self.store, domain=self.domain, hostname=self.domain.hostname, actor=self.owner, reference=dvs.GRANT_REFERENCE_OTP,
                    expires_at=timezone.now() + timedelta(minutes=10))
        base.update(kw)
        return DomainActivationGrant.objects.create(**base)

    def activate(self, grant, actor=None):
        return dvs.activate_custom_domain(store=self.store, domain=self.domain, actor=actor or self.owner, grant=grant)

    def assertNotActivated(self):
        self.domain.refresh_from_db()
        self.assertFalse(self.domain.is_primary)


class PolicyCannotBeSwitchedOffTests(PolicyBase):
    def test_custom_domain_activation_is_a_mandatory_step_up_action(self):
        self.assertEqual(MANDATORY_STEP_UP_ACTIONS, {"custom_domain_activate"})
        self.assertTrue(step_up_service.is_step_up_required(ACTION))

    def test_the_configuration_service_refuses_to_disable_it_and_changes_nothing(self):
        before = dict(get_platform_configuration().step_up_actions or {})
        with self.assertRaises(PlatformConfigurationError):
            update_platform_configuration(actor=None, step_up_actions={"custom_domain_activate": False})
        with self.assertRaises(PlatformConfigurationError):
            update_platform_configuration(actor=None, step_up_actions={"permanent_handle_claim": False, "custom_domain_activate": False})
        self.assertEqual(dict(PlatformConfiguration.objects.get(pk=get_platform_configuration().pk).step_up_actions or {}), before)

    def test_a_stored_false_value_has_no_effect_even_when_written_around_the_service(self):
        config = get_platform_configuration()
        PlatformConfiguration.objects.filter(pk=config.pk).update(step_up_actions={**config.step_up_actions, ACTION: False, "payment_method_change": False})
        cache.clear()
        self.assertTrue(step_up_service.is_step_up_required(ACTION))
        self.assertFalse(step_up_service.is_step_up_required("payment_method_change"))     # other actions still follow the configuration

    def test_other_actions_can_still_be_configured(self):
        update_platform_configuration(actor=None, step_up_actions={"permanent_handle_claim": False})
        self.assertFalse(step_up_service.is_step_up_required("permanent_handle_claim"))

    def test_with_the_stored_value_false_no_grant_is_issued_without_the_otp(self):
        config = get_platform_configuration()
        PlatformConfiguration.objects.filter(pk=config.pk).update(step_up_actions={**config.step_up_actions, ACTION: False})
        cache.clear()
        with self.assertRaises(dvs.DomainVerificationError):
            dvs.issue_activation_grant(self.request(self.owner), store=self.store, domain=self.domain, actor=self.owner)
        self.assertEqual(DomainActivationGrant.objects.count(), 0)

    def test_the_flow_starts_a_challenge_not_a_grant_even_if_the_policy_function_says_not_required(self):
        from unittest import mock

        with mock.patch.object(step_up_service, "is_step_up_required", return_value=False), \
                mock.patch.object(step_up_service, "begin_challenge") as begin:
            from apps.portal.models import OwnerProfile

            OwnerProfile.objects.create(user=self.owner, full_name="Owner", phone="09120000555")
            started = flow.start(self.request(self.owner), store=self.store, domain=self.domain, client_ip="127.0.0.1")
        self.assertEqual(started.status, flow.STARTED_CHALLENGE)
        begin.assert_called_once()
        self.assertEqual(DomainActivationGrant.objects.count(), 0)

    def test_the_retired_reference_does_not_exist_in_any_source_file(self):
        offenders = [str(p.relative_to(ROOT)) for p in (ROOT / "apps").rglob("*.py")
                     if "/tests/" not in p.as_posix() and "/migrations/" not in p.as_posix() and "step_up_not_required" in p.read_text(encoding="utf-8")]
        self.assertEqual(offenders, [])


class GrantIssuanceTests(PolicyBase):
    def test_the_owner_with_a_verified_otp_gets_exactly_one_bound_grant(self):
        grant = dvs.issue_activation_grant(self.request(self.owner, verified_for=self.domain), store=self.store, domain=self.domain, actor=self.owner)
        self.assertEqual((grant.reference, grant.actor_id, grant.store_id, grant.domain_id, grant.hostname),
                         (dvs.GRANT_REFERENCE_OTP, self.owner.pk, self.store.pk, self.domain.pk, "shop.example.com"))
        self.assertLessEqual(grant.expires_at - timezone.now(), dvs.ACTIVATION_GRANT_TTL)

    def test_no_verified_otp_means_no_grant(self):
        with self.assertRaises(dvs.DomainVerificationError):
            dvs.issue_activation_grant(self.request(self.owner), store=self.store, domain=self.domain, actor=self.owner)
        self.assertEqual(DomainActivationGrant.objects.count(), 0)

    def test_the_otp_cannot_be_replayed_for_a_second_grant(self):
        request = self.request(self.owner, verified_for=self.domain)
        dvs.issue_activation_grant(request, store=self.store, domain=self.domain, actor=self.owner)
        with self.assertRaises(dvs.DomainVerificationError):
            dvs.issue_activation_grant(request, store=self.store, domain=self.domain, actor=self.owner)
        self.assertEqual(DomainActivationGrant.objects.count(), 1)

    def test_an_otp_for_one_domain_never_authorizes_another(self):
        other = _ready(add_domain(self.store, "second.example.com"))
        request = self.request(self.owner, verified_for=other)
        with self.assertRaises(dvs.DomainVerificationError):
            dvs.issue_activation_grant(request, store=self.store, domain=self.domain, actor=self.owner)
        self.assertEqual(DomainActivationGrant.objects.count(), 0)

    def test_nobody_but_the_current_owner_can_obtain_a_grant_even_with_a_verified_otp(self):
        revoked = User.objects.create_user(username="pol-revoked", password="x-Strong-pass-1")
        member(self.store, revoked, StoreMembership.Role.OWNER, StoreMembership.MembershipStatus.REVOKED)
        invited = User.objects.create_user(username="pol-invited", password="x-Strong-pass-1")
        member(self.store, invited, StoreMembership.Role.ADMINISTRATOR, StoreMembership.MembershipStatus.INVITED)
        stranger = User.objects.create_user(username="pol-stranger", password="x-Strong-pass-1")
        for who in (self.admin, self.analyst, self.superuser, self.foreign_owner, revoked, invited, stranger):
            with self.subTest(who=who.username), self.assertRaises(dvs.DomainVerificationError):
                dvs.issue_activation_grant(self.request(who, verified_for=self.domain), store=self.store, domain=self.domain, actor=who)
        self.assertEqual(DomainActivationGrant.objects.count(), 0)

    def test_an_anonymous_actor_and_a_foreign_domain_are_refused(self):
        from django.contrib.auth.models import AnonymousUser

        with self.assertRaises(dvs.DomainVerificationError):
            dvs.issue_activation_grant(self.request(AnonymousUser(), verified_for=self.domain), store=self.store, domain=self.domain, actor=AnonymousUser())
        foreign = _ready(add_domain(self.other_store, "foreign.example.com"))
        with self.assertRaises(dvs.DomainVerificationError):
            dvs.issue_activation_grant(self.request(self.owner, verified_for=foreign), store=self.store, domain=foreign, actor=self.owner)

    def test_the_flow_refuses_a_non_owner_before_any_sms_is_sent(self):
        from unittest import mock

        with mock.patch.object(step_up_service, "begin_challenge") as begin, self.assertRaises(dvs.DomainVerificationError):
            flow.start(self.request(self.admin), store=self.store, domain=self.domain, client_ip="127.0.0.1")
        begin.assert_not_called()


class ActivationBoundaryTests(PolicyBase):
    def test_a_valid_grant_of_the_current_owner_activates_and_the_audit_names_the_authorization(self):
        self.activate(self.grant())
        self.domain.refresh_from_db()
        self.assertTrue(self.domain.is_primary)
        entry = AuditLogEntry.objects.filter(action_code="store.custom_domain_activated").latest("pk")
        self.assertEqual(entry.after["authorization"], dvs.GRANT_REFERENCE_OTP)

    def test_a_membership_revoked_after_the_grant_was_issued_cannot_activate_and_the_grant_is_not_burned(self):
        grant = self.grant()
        StoreMembership.objects.filter(pk=self.owner_membership.pk).update(status=StoreMembership.MembershipStatus.REVOKED, revoked_at=timezone.now())
        with self.assertRaises(dvs.DomainVerificationError):
            self.activate(grant)
        self.assertNotActivated()
        self.assertIsNone(DomainActivationGrant.objects.get(pk=grant.pk).consumed_at)

    def test_an_owner_who_was_demoted_after_the_grant_was_issued_cannot_activate(self):
        grant = self.grant()
        StoreMembership.objects.filter(pk=self.owner_membership.pk).update(role=StoreMembership.Role.ADMINISTRATOR)
        with self.assertRaises(dvs.DomainVerificationError):
            self.activate(grant)
        self.assertNotActivated()

    def test_a_non_owner_cannot_consume_a_grant_even_one_that_names_them(self):
        for who in (self.admin, self.analyst, self.superuser, self.foreign_owner):
            with self.subTest(who=who.username), self.assertRaises(dvs.DomainVerificationError):
                self.activate(self.grant(actor=who), actor=who)
        self.assertNotActivated()

    def test_a_grant_issued_to_the_owner_cannot_be_used_by_someone_else(self):
        grant = self.grant()
        with self.assertRaises(dvs.DomainVerificationError):
            self.activate(grant, actor=self.admin)
        self.assertNotActivated()

    def test_an_expired_grant_is_refused_and_so_is_one_that_expires_exactly_now(self):
        for delta in (timedelta(seconds=-1), timedelta(seconds=0)):
            with self.subTest(delta=delta), self.assertRaises(dvs.DomainVerificationError):
                self.activate(self.grant(expires_at=timezone.now() + delta))
        self.assertNotActivated()

    def test_a_grant_is_single_use(self):
        grant = self.grant()
        self.activate(grant)
        StoreDomain.objects.filter(pk=self.domain.pk).update(is_primary=False)
        with self.assertRaises(dvs.DomainVerificationError):
            self.activate(grant)
        self.assertNotActivated()

    def test_a_revoked_grant_is_refused(self):
        grant = self.grant()
        dvs.revoke_activation_grants(self.domain)
        with self.assertRaises(dvs.DomainVerificationError):
            self.activate(grant)
        self.assertNotActivated()

    def test_a_grant_without_the_otp_reference_is_refused_whatever_it_says(self):
        for reference in ("step_up_not_required", "test", "", "otp_step_up "):
            with self.subTest(reference=reference), self.assertRaises(dvs.DomainVerificationError):
                self.activate(self.grant(reference=reference))
        self.assertNotActivated()

    def test_a_grant_for_a_renamed_domain_or_another_store_is_refused(self):
        grant = self.grant(hostname="renamed.example.com")
        with self.assertRaises(dvs.DomainVerificationError):
            self.activate(grant)
        foreign_grant = self.grant(store=self.other_store)
        with self.assertRaises(dvs.DomainVerificationError):
            self.activate(foreign_grant)
        self.assertNotActivated()
