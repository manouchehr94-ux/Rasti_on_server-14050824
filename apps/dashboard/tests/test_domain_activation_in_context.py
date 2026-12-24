"""U-02 / REVIEW-02: the final owner confirmation (OTP) stays inside the merchant panel, is bound to the exact domain, single-use,
owner-only, and never leaves the panel through a caller-supplied URL. The OTP transport is faked; the session logic is real."""

from datetime import timedelta
from unittest import mock

from django.conf import settings
from django.contrib.messages import get_messages
from django.test import Client, override_settings
from django.utils import timezone

from apps.dashboard.tests.test_permission_enforcement import PermissionEnforcementTestCase
from apps.portal.models import OwnerOtpChallenge, OwnerProfile
from apps.stores.models import DomainActivationGrant, StoreDomain

HOST = f"ctx-act.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
PAGE = "/admin-portal/settings/?section=domain"
CONFIRM = "/admin-portal/settings/domain/activate/confirm/"
V = StoreDomain.VerificationStatus
OTP = "portal.services.owner_otp_service"


@override_settings(ALLOWED_HOSTS=[HOST, "testserver"], RASTISI_CUSTOM_DOMAIN_A_TARGETS=("203.0.113.10",), RASTISI_CUSTOM_DOMAIN_CNAME_TARGET="")
class InContextActivationTests(PermissionEnforcementTestCase):
    def setUp(self):
        super().setUp()
        now = timezone.now()
        StoreDomain.objects.create(store=self.store, hostname=HOST, is_primary=True, domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN,
                                   verification_status=V.VERIFIED, verified_at=now)
        self.store.admin_subdomain = HOST.split(".")[0]
        self.store.save(update_fields=["admin_subdomain"])
        self.domain = StoreDomain.objects.create(
            store=self.store, hostname="ctx-shop.example.com", domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN,
            verification_status=V.VERIFIED, verified_at=now, routing_status=StoreDomain.RoutingStatus.CONNECTED, routing_checked_at=now,
            tls_status=StoreDomain.TlsStatus.READY, tls_checked_at=now,
        )
        self.second = StoreDomain.objects.create(
            store=self.store, hostname="ctx-second.example.com", domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN,
            verification_status=V.VERIFIED, verified_at=now, routing_status=StoreDomain.RoutingStatus.CONNECTED, routing_checked_at=now,
            tls_status=StoreDomain.TlsStatus.READY, tls_checked_at=now,
        )
        from apps.stores.tests.test_domain_activation_and_adoption import _ready
        _ready(self.domain)
        _ready(self.second)
        OwnerProfile.objects.create(user=self.owner, full_name="Owner", phone="09120000001")
        OwnerProfile.objects.create(user=self.administrator, full_name="Admin", phone="09120000002")
        self.client = Client(HTTP_HOST=HOST)
        self.sent = []
        self.valid_code = "123456"
        self._patch("apps.portal.services.owner_otp_service.request_otp", lambda **kw: self.sent.append(kw))
        self._patch("apps.portal.services.owner_otp_service.verify_otp", lambda *, phone, purpose, code: code == self.valid_code)
        self._patch("apps.portal.services.step_up_service.is_step_up_required", lambda action: True)

    def _patch(self, target, fake):
        patcher = mock.patch(target, side_effect=fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def msgs(self, response):
        return [str(m) for m in get_messages(response.wsgi_request)]

    def start(self, domain=None):
        return self.client.post(f"/admin-portal/settings/domain/{(domain or self.domain).pk}/activate/")

    def test_the_whole_confirmation_happens_on_the_panel_and_returns_to_the_domain_page(self):
        self._login(self.owner)
        first = self.start()
        self.assertEqual(first.status_code, 302)
        self.assertEqual(first["Location"], CONFIRM)  # never the owner portal host
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0]["phone"], "09120000001")
        page = self.client.get(CONFIRM)
        self.assertEqual(page.status_code, 200)
        self.assertIn("ctx-shop.example.com", page.content.decode())
        self.assertFalse(any("base_platform" in (t.name or "") for t in page.templates))  # not the unrelated owner-portal chrome
        done = self.client.post(CONFIRM, {"code": self.valid_code})
        self.assertEqual(done.status_code, 302)
        self.assertEqual(done["Location"], PAGE)
        self.domain.refresh_from_db()
        self.assertTrue(self.domain.is_primary)
        grant = DomainActivationGrant.objects.get(domain=self.domain)
        self.assertEqual((grant.actor, grant.reference), (self.owner, "otp_step_up"))
        self.assertIsNotNone(grant.consumed_at)

    def test_a_wrong_code_stays_on_the_confirmation_page_and_activates_nothing(self):
        self._login(self.owner)
        self.start()
        bad = self.client.post(CONFIRM, {"code": "000000"})
        self.assertEqual(bad.status_code, 200)
        self.assertTrue(any("نادرست" in m for m in self.msgs(bad)))
        self.domain.refresh_from_db()
        self.assertFalse(self.domain.is_primary)
        self.assertEqual(DomainActivationGrant.objects.count(), 0)

    def test_one_otp_activates_exactly_one_domain_and_cannot_be_replayed_for_another(self):
        self._login(self.owner)
        self.start()
        self.client.post(CONFIRM, {"code": self.valid_code})
        self.assertTrue(StoreDomain.objects.get(pk=self.domain.pk).is_primary)
        # the same session now tries the OTHER domain: a fresh challenge is required, the old verification is gone
        again = self.start(self.second)
        self.assertEqual(again["Location"], CONFIRM)
        self.assertFalse(StoreDomain.objects.get(pk=self.second.pk).is_primary)
        self.assertEqual(len(self.sent), 2)
        # and a direct visit of the confirm page without a challenge does nothing
        self.client.logout()
        self._login(self.owner)
        self.assertEqual(self.client.get(CONFIRM)["Location"], PAGE)

    def test_a_pending_otp_cannot_be_redirected_to_a_different_domain_by_tampering(self):
        self._login(self.owner)
        self.start()
        tampered = self.client.post(CONFIRM, {"code": self.valid_code, "domain_id": self.second.pk, "next": "https://evil.example.com/"})
        self.assertEqual(tampered["Location"], PAGE)  # the domain comes from the server-side challenge; no caller-supplied return URL
        self.assertTrue(StoreDomain.objects.get(pk=self.domain.pk).is_primary)
        self.assertFalse(StoreDomain.objects.get(pk=self.second.pk).is_primary)

    def test_only_the_store_owner_can_confirm_not_an_administrator_with_domain_manage(self):
        self._login(self.administrator)
        response = self.start()
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.client.get(CONFIRM).status_code, 403)
        self.domain.refresh_from_db()
        self.assertFalse(self.domain.is_primary)

    def test_other_roles_are_denied_and_anonymous_is_redirected_to_login(self):
        for user in (self.catalog_manager, self.analyst):
            self._login(user)
            self.assertEqual(self.start().status_code, 403)
        self.client.logout()
        self.assertEqual(self.start().status_code, 302)
        self.assertEqual(self.sent, [])

    def test_csrf_is_enforced_on_the_start_and_confirm_posts(self):
        strict = Client(HTTP_HOST=HOST, enforce_csrf_checks=True)
        strict.force_login(self.owner)
        self.assertEqual(strict.post(f"/admin-portal/settings/domain/{self.domain.pk}/activate/").status_code, 403)
        self.assertEqual(strict.post(CONFIRM, {"code": self.valid_code}).status_code, 403)
        self.assertEqual(self.sent, [])

    def test_a_domain_that_stopped_being_ready_is_refused_even_after_a_correct_code(self):
        self._login(self.owner)
        self.start()
        StoreDomain.objects.filter(pk=self.domain.pk).update(tls_status=StoreDomain.TlsStatus.NOT_READY)
        result = self.client.post(CONFIRM, {"code": self.valid_code})
        self.assertEqual(result["Location"], PAGE)
        self.assertFalse(StoreDomain.objects.get(pk=self.domain.pk).is_primary)
        self.assertEqual(DomainActivationGrant.objects.filter(domain=self.domain, consumed_at__isnull=False).count(), 0)

    def test_a_grant_issued_for_an_expired_window_is_not_usable(self):
        from apps.stores.services import domain_verification_service as dvs

        self._login(self.owner)
        self.start()
        self.client.post(CONFIRM, {"code": "000000"})
        grant = DomainActivationGrant.objects.create(
            store=self.store, domain=self.second, hostname=self.second.hostname, actor=self.owner, reference="otp_step_up",
            expires_at=timezone.now() - timedelta(seconds=1),
        )
        with self.assertRaises(dvs.DomainVerificationError):
            dvs.activate_custom_domain(store=self.store, domain=self.second, actor=self.owner, grant=grant)

    def test_the_panel_button_posts_in_context_and_no_longer_hands_over_to_the_portal(self):
        self._login(self.owner)
        html = self.client.get(PAGE).content.decode()
        self.assertIn('data-testid="domain-act-activate"', html)
        self.assertIn(f"/admin-portal/settings/domain/{self.domain.pk}/activate/", html)
        self.assertNotIn('href="https://rastisi', html.split('data-testid="domain-act-activate"')[0][-400:])

    def test_a_platform_policy_that_says_step_up_is_not_required_cannot_waive_the_owners_final_confirmation(self):
        """Production policy: custom-domain activation ALWAYS needs the owner's OTP. Even if ``is_step_up_required`` were made to answer False
        (a configuration mistake, a mock, a stored value), no grant is issued and nothing is activated without the code."""
        self._login(self.owner)
        with mock.patch("apps.portal.services.step_up_service.is_step_up_required", return_value=False):
            result = self.start()
        self.assertEqual(result["Location"], "/admin-portal/settings/domain/activate/confirm/")      # a challenge, not a grant
        self.assertEqual(DomainActivationGrant.objects.filter(domain=self.domain).count(), 0)
        self.assertFalse(StoreDomain.objects.get(pk=self.domain.pk).is_primary)
        self.assertEqual(len(self.sent), 1)                                                          # the OTP was sent to the owner
        self.assertNotIn("step_up_not_required", set(DomainActivationGrant.objects.values_list("reference", flat=True)))
