"""Phase 6 in the merchant panel and in the Domain Management Center: permissions, tenant scoping, no credentials, one active request."""

import io

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.messages import get_messages
from django.core.management import call_command
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.dashboard.tests.test_permission_enforcement import PermissionEnforcementTestCase
from apps.stores.models import DomainAssistRequest, Store, StoreDomain
from apps.stores.services import domain_assist_service as assist

V = StoreDomain.VerificationStatus
HOST = f"assist-a.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
PAGE = "/admin-portal/settings/?section=domain"
TARGETS = dict(RASTISI_CUSTOM_DOMAIN_A_TARGETS=("203.0.113.10",), RASTISI_CUSTOM_DOMAIN_CNAME_TARGET="")


@override_settings(ALLOWED_HOSTS=[HOST, "testserver"], **TARGETS)
class MerchantAssistViewTests(PermissionEnforcementTestCase):
    def setUp(self):
        super().setUp()
        StoreDomain.objects.create(store=self.store, hostname=HOST, is_primary=True, domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN,
                                   verification_status=V.VERIFIED, verified_at=timezone.now())
        self.store.admin_subdomain = HOST.split(".")[0]
        self.store.save(update_fields=["admin_subdomain"])
        self.client = Client(HTTP_HOST=HOST)
        self.domain = StoreDomain.objects.create(store=self.store, hostname="assist.example.com", domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN,
                                                 verification_status=V.PENDING, verification_requested_at=timezone.now(), verification_token="a" * 32)
        self.other = Store.objects.create(name="Other", slug="assist-other", status=Store.Status.ACTIVE)
        self.foreign = StoreDomain.objects.create(store=self.other, hostname="foreign-assist.example.com", domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN)

    def url(self, name, domain=None):
        route = {"": "settings-domain-assist", "/message/": "settings-domain-assist-message", "/cancel/": "settings-domain-assist-cancel"}[name]
        return reverse(f"dashboard:{route}", args=[(domain or self.domain).pk])

    def msgs(self, response):
        return [str(m) for m in get_messages(response.wsgi_request)]

    def ask(self, **data):
        payload = {"method": "delegated_access", "consent": "on", "note": "کمک می‌خواهم"}
        payload.update(data)
        return self.client.post(self.url(""), payload)

    def test_the_owner_requests_help_and_the_page_shows_the_scope_and_the_conversation(self):
        self._login(self.owner)
        self.assertRedirects(self.ask(), PAGE, fetch_redirect_response=False)
        req = DomainAssistRequest.objects.get(domain=self.domain)
        self.assertEqual((req.store_id, req.requested_by_id, req.status), (self.store.id, self.owner.id, "requested"))
        html = self.client.get(PAGE).content.decode()
        for marker in ('data-testid="domain-assist"', 'data-assist-status="requested"', 'data-testid="assist-scope"', "_rastisi-verify.assist.example.com",
                       'data-testid="assist-messages"', 'data-testid="assist-cancel"'):
            self.assertIn(marker, html)
        self.assertNotIn("a" * 32, html.split('data-testid="assist-scope"')[1].split("</section>")[0])  # the scope list never prints the token

    def test_the_request_form_is_offered_only_when_help_makes_sense_and_carries_the_consent_text(self):
        self._login(self.owner)
        StoreDomain.objects.filter(pk=self.domain.pk).update(verification_status=V.VERIFIED, verified_at=timezone.now(), is_primary=False)
        # a verified, not-yet-connected domain: action_required -> help is offered
        html = self.client.get(PAGE).content.decode()
        self.assertIn('data-testid="assist-request"', html)
        self.assertIn('name="consent"', html)
        for method in ("delegated_access", "scoped_api", "screen_session"):
            self.assertIn(f'value="{method}"', html)
        self.assertNotIn("temporary", html.lower().split('data-testid="assist-request"')[1].split("</form>")[0])

    def test_consent_is_required_and_a_credential_in_the_note_is_refused_without_storing_anything(self):
        self._login(self.owner)
        no_consent = self.ask(consent="")
        self.assertTrue(any("تأیید" in m for m in self.msgs(no_consent)))
        leaked = self.ask(note="password: hunter2")
        self.assertIn(assist.CREDENTIAL_REFUSAL, self.msgs(leaked))
        self.assertEqual(DomainAssistRequest.objects.count(), 0)

    def test_messages_and_cancellation_work_only_on_the_active_request_of_this_store(self):
        self._login(self.owner)
        self.ask()
        self.client.post(self.url("/message/"), {"message": "ساعت ۱۰ در دسترس هستم"})
        self.assertEqual(DomainAssistRequest.objects.get().messages.filter(role="customer").count(), 1)
        refused = self.client.post(self.url("/message/"), {"message": "token: abc"})
        self.assertIn(assist.CREDENTIAL_REFUSAL, self.msgs(refused))
        self.assertEqual(DomainAssistRequest.objects.get().messages.filter(role="customer").count(), 1)
        self.client.post(self.url("/cancel/"))
        req = DomainAssistRequest.objects.get()
        self.assertEqual(req.status, "cancelled")
        self.assertEqual(self.client.post(self.url("/cancel/")).status_code, 404)  # nothing active any more
        self.assertEqual(self.client.post(self.url("/message/"), {"message": "سلام"}).status_code, 404)

    def test_another_stores_domain_is_not_reachable(self):
        self._login(self.owner)
        for name in ("", "/message/", "/cancel/"):
            self.assertEqual(self.client.post(self.url(name, self.foreign), {"method": "delegated_access", "consent": "on", "message": "x"}).status_code, 404)
        self.assertEqual(DomainAssistRequest.objects.count(), 0)

    def test_members_without_domain_manage_and_anonymous_visitors_cannot_use_any_action(self):
        for who in (self.analyst, self.content_editor):
            self._login(who)
            for name in ("", "/message/", "/cancel/"):
                response = self.client.post(self.url(name), {"method": "delegated_access", "consent": "on", "message": "x"})
                self.assertIn(response.status_code, (302, 403), (who.username, name))
        self.assertEqual(DomainAssistRequest.objects.count(), 0)
        self.client.logout()
        self.assertEqual(self.client.post(self.url(""), {"method": "delegated_access", "consent": "on"}).status_code, 302)
        self.assertEqual(DomainAssistRequest.objects.count(), 0)

    def test_actions_are_post_only(self):
        self._login(self.owner)
        for name in ("", "/message/", "/cancel/"):
            self.assertEqual(self.client.get(self.url(name)).status_code, 405, name)

    def test_a_second_request_while_one_is_active_is_refused(self):
        self._login(self.owner)
        self.ask()
        again = self.ask()
        self.assertTrue(any("در جریان" in m for m in self.msgs(again)))
        self.assertEqual(DomainAssistRequest.objects.count(), 1)

    def test_a_member_who_cannot_manage_domains_sees_status_but_no_form(self):
        req = assist.request_assist(domain=self.domain, actor=self.owner, method="delegated_access", consent=True)
        self._login(self.analyst)
        response = self.client.get(PAGE)
        if response.status_code == 200:
            html = response.content.decode()
            self.assertNotIn('data-testid="assist-cancel"', html)
            self.assertNotIn('name="consent"', html)
        self.assertEqual(DomainAssistRequest.objects.get(pk=req.pk).status, "requested")


    @override_settings(ALLOWED_HOSTS=[HOST, "platformadmins.rastisi.localhost", "testserver"])
    def test_owner_reviews_live_plan_and_operator_executes_only_that_plan(self):
        from unittest.mock import patch
        from apps.stores.models import DomainInfrastructure
        from apps.stores.services import cloudflare_adapter as cf, domain_provider_connection as conn
        from apps.stores.tests.test_cloudflare_adapter import FakeCloudflare, TOKEN, make_server

        self._login(self.owner)
        # Use a distinct domain ID for this longer journey so other cases keep their full rate-limit budget.
        self.domain = StoreDomain.objects.create(store=self.store, hostname="review.example.com",
            domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN, verification_status=V.PENDING,
            verification_requested_at=timezone.now(), verification_token="b" * 32)
        self.assertContains(self.client.get(PAGE), 'value="scoped_api" disabled')
        fake = FakeCloudflare()
        old = fake.add("A", self.domain.hostname, "198.51.100.7")
        server = make_server(fake)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        conn.register_adapter("cloudflare", cf.CloudflareAdapter, {
            "provider": "cloudflare", "verified_on": timezone.now().date().isoformat(), "valid_until": "2099-12-31",
            "adapter_version": cf.CloudflareAdapter.adapter_version, "all_passed": True, "revoke_access_ok": True,
            "checks_passed": sorted(conn.REQUIRED_VERIFICATION_CHECKS), "zone": "rastisi-test.example",
            "reviewer": "test", "evidence_reference": "local-fake",
        })
        self.addCleanup(conn.unregister_adapter, "cloudflare")

        def factory(request):
            self.assertEqual(request.pk, req.pk)
            transport = cf.Transport(timeout=3, insecure_endpoint=("127.0.0.1", server.server_address[1]))
            return cf.CloudflareAdapter(TOKEN, transport=transport, sleeper=lambda s: None)

        with patch.dict(conn.REQUEST_ADAPTERS, {"cloudflare": factory}):
            self.assertContains(self.client.get(PAGE), 'value="scoped_api" required')
            self.ask(method="scoped_api")
            req = DomainAssistRequest.objects.get(domain=self.domain)
            call_command("setup_domain_center_roles", stdout=io.StringIO())
            operator = get_user_model().objects.create_user("test-specialist", is_staff=True)
            operator.groups.add(Group.objects.get(name="domain_support_specialist"))
            center = Client(HTTP_HOST="platformadmins.rastisi.localhost")
            center.force_login(operator)
            url = f"/domain-center/{self.domain.pk}/"
            center.post(url, {"action": "assist_start"})
            DomainInfrastructure.objects.update_or_create(domain=self.domain, defaults={"dns_last_summary": {"zone": "example.com"}})
            self.assertContains(self.client.get(PAGE), 'data-testid="confirm-zone"')
            review = self.url("") + "review/"
            self.client.post(review, {"request_id": req.pk, "zone": "example.com", "consent": "on"})
            req.refresh_from_db()
            self.assertEqual(req.approved_zone, "example.com")
            data = {"request_id": req.pk, "provider": "cloudflare"}
            with patch.dict(conn.REQUEST_ADAPTERS, {}, clear=True):
                self.assertNotContains(center.get(url), 'value="assist_plan"')
                center.post(url, dict(data, action="assist_plan"))
                self.assertEqual(fake.log, [])
            self.assertContains(center.get(url), 'value="assist_plan"')
            center.post(url, dict(data, action="assist_plan"))
            req.refresh_from_db()
            digest = req.completion_evidence["proposal"]["hash"]
            page = self.client.get(PAGE)
            for value in (digest, "198.51.100.7", "203.0.113.10"):
                self.assertContains(page, value)
            self._login(self.administrator)
            self.assertEqual(self.client.post(review, dict(data, digest=digest, consent="on")).status_code, 403)
            self._login(self.owner)
            execute = dict(data, action="assist_execute", digest=digest)
            center.post(url, execute)
            self.assertFalse(fake.written())
            result = self.client.post(review, dict(data, digest=digest, consent="on"))
            req.refresh_from_db()
            self.assertIn("replacement_approval", req.completion_evidence, self.msgs(result))
            fake.records[old]["content"] = "198.51.100.8"
            center.post(url, execute)
            self.assertFalse(fake.written())
            center.post(url, dict(data, action="assist_plan"))
            req.refresh_from_db()
            digest = req.completion_evidence["proposal"]["hash"]
            result = self.client.post(review, dict(data, digest=digest, consent="on"))
            req.refresh_from_db()
            self.assertIn("replacement_approval", req.completion_evidence, self.msgs(result))
            center.post(url, dict(execute, digest=digest))
            self.assertEqual(fake.records[old]["content"], "203.0.113.10")
            req.refresh_from_db()
            item = next(i for i in req.completion_evidence["journal"] if i["operation"] == "update")
            item["status"] = "ambiguous"
            req.save(update_fields=["completion_evidence"])
            check = dict(action="assist_readback", request_id=req.pk, key=item["idempotency_key"],
                         mode="provider", resolution="committed", note="direct zone check")
            fake.records[old]["ttl"] += 1
            center.post(url, check)
            self.assertTrue(assist.has_unresolved_writes_for_domain(self.domain))
            fake.records[old]["ttl"] -= 1
            center.post(url, check)
            req.refresh_from_db()
            entry = next(i for i in req.completion_evidence["journal"] if i["operation"] == "update")
            self.assertEqual(entry["status"], "committed", entry)
            self.assertEqual(entry["readback"]["record_id"], old)
            self.assertEqual(entry["readback"]["source"], "provider_readback")
            self.assertFalse(StoreDomain.objects.get(pk=self.domain.pk).is_primary)
            self.assertEqual(StoreDomain.objects.get(store=self.store, is_primary=True).hostname, HOST)


HOST_PLATFORM = "platformadmins.rastisi.localhost"


@override_settings(ALLOWED_HOSTS=[HOST_PLATFORM, "testserver"], **TARGETS)
class CenterAssistActionTests(PermissionEnforcementTestCase):
    def setUp(self):
        super().setUp()
        call_command("setup_domain_center_roles", stdout=io.StringIO())
        User = get_user_model()
        self.ops = User.objects.create_user("assist-ops", password="a-very-strong-pass-1", is_staff=True)
        self.ops.groups.add(Group.objects.get(name="domain_ops_admin"))
        self.reader = User.objects.create_user("assist-reader", password="a-very-strong-pass-1", is_staff=True)
        self.reader.groups.add(Group.objects.get(name="domain_readonly_support"))
        self.domain = StoreDomain.objects.create(store=self.store, hostname="center-assist.example.com", domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN,
                                                 verification_status=V.VERIFIED, verified_at=timezone.now())
        self.req = assist.request_assist(domain=self.domain, actor=self.owner, method="screen_session", consent=True)
        self.client = Client(HTTP_HOST=HOST_PLATFORM)

    def act(self, who, action, **data):
        self.client.force_login(who)
        return self.client.post(f"/domain-center/{self.domain.pk}/", {"action": action, **data})

    def test_an_operator_runs_the_whole_flow_from_the_center(self):
        self.act(self.ops, "assist_assign", specialist_id=self.ops.pk)
        self.act(self.ops, "assist_start")
        self.act(self.ops, "assist_ask", message="دامنه نزد کدام شرکت است؟")
        self.req.refresh_from_db()
        self.assertEqual((self.req.status, self.req.assigned_to_id), ("awaiting_customer", self.ops.pk))
        page = self.client.get(f"/domain-center/{self.domain.pk}/").content.decode()
        for marker in ('data-testid="center-assist"', 'data-testid="center-assist-scope"', "center-assist.example.com", "دامنه نزد کدام شرکت است؟"):
            self.assertIn(marker, page)
        assist.customer_message(self.req, self.owner, "نزد یک شرکت ایرانی")
        self.act(self.ops, "assist_complete", note="انجام شد", override_reason="closed in a test without observed DNS")
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, "completed")

    def test_a_read_only_account_can_see_but_not_act_and_nothing_changes(self):
        self.client.force_login(self.reader)
        page = self.client.get(f"/domain-center/{self.domain.pk}/")
        self.assertEqual(page.status_code, 200)
        self.assertNotIn('name="action" value="assist_start"', page.content.decode())
        for action in ("assist_assign", "assist_start", "assist_ask", "assist_complete", "assist_decline", "assist_cancel"):
            self.assertEqual(self.act(self.reader, action, message="x", note="x", specialist_id=self.ops.pk).status_code, 403, action)
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, "requested")

    def test_a_credential_in_a_staff_question_is_refused_and_a_request_of_another_domain_is_never_touched(self):
        self.act(self.ops, "assist_start")
        response = self.act(self.ops, "assist_ask", message="رمز: 1234")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.req.messages.filter(role="specialist").count(), 0)
        other = StoreDomain.objects.create(store=self.store, hostname="no-request.example.com", domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN,
                                           verification_status=V.VERIFIED, verified_at=timezone.now())
        self.client.force_login(self.ops)
        self.client.post(f"/domain-center/{other.pk}/", {"action": "assist_complete"})
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, "in_progress")  # the action found no request on THAT domain and did nothing to this one

    def test_center_only_attests_old_ambiguous_request_without_provider(self):
        self.act(self.ops, "assist_start")
        entry = {"idempotency_key": "a"*64, "status": "ambiguous", "zone": "example.com",
                 "operation": "create", "type": "A", "name": self.domain.hostname}
        DomainAssistRequest.objects.filter(pk=self.req.pk).update(status="expired", completion_evidence={"journal": [entry]})
        url = f"/domain-center/{self.domain.pk}/"
        self.assertContains(self.client.get(url), 'value="assist_readback"')
        data = dict(request_id=self.req.pk, key="a"*64, resolution="failed", observed_at=timezone.now().isoformat(),
                    zone="example.com", type="A", name=self.domain.hostname, note="Checked fresh zone list")
        self.assertEqual(self.act(self.reader, "assist_readback", **data).status_code, 403)
        self.act(self.ops, "assist_readback", **data)
        self.req.refresh_from_db()
        self.assertTrue(assist.has_ambiguous_writes(self.req))
        self.act(self.ops, "assist_readback", absent="on", **data)
        self.req.refresh_from_db()
        self.assertTrue(assist.has_ambiguous_writes(self.req))
        saved = self.req.completion_evidence["journal"][0]
        self.assertEqual(saved["operator_attestation"]["source"], "operator_attestation")
        self.assertNotIn("readback", saved)
        self.assertNotContains(self.client.get(url), 'name="value_sha256"')
        self.act(self.ops, "assist_readback", mode="provider", absent="on", **data)
        self.req.refresh_from_db()
        self.assertTrue(assist.has_ambiguous_writes(self.req))
