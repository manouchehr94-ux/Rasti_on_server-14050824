"""Phase 6: «Let RastiSi connect my domain for me». Scope, expiry, no credentials anywhere, permissions, audit, conversation."""

from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.core.models import AuditLogEntry
from apps.portal.models import PlatformAuditLogEntry
from apps.stores.models import DomainAssistMessage, DomainAssistRequest, Store, StoreDomain
from apps.stores.services import domain_assist_service as assist
from apps.stores.services import domain_center_service as center
from apps.stores.tests.test_domain_center import CenterBase, user

Req = DomainAssistRequest
S = DomainAssistRequest.Status
M = DomainAssistRequest.Method
TOKEN = "rastisi-verify=0123456789abcdef0123456789abcdef"


class AssistBase(CenterBase):
    def setUp(self):
        super().setUp()
        self.merchant = user("assist-merchant", staff=True)  # a store-side actor: the service trusts the view's DOMAIN_MANAGE check
        self.d = self.domain("shop.example.com", verified=False, verification_status=StoreDomain.VerificationStatus.PENDING, verification_requested_at=timezone.now(), verification_token="0123456789abcdef0123456789abcdef")

    def create(self, **kw):
        args = dict(domain=self.d, actor=self.merchant, method=M.DELEGATED_ACCESS, consent=True, note="دامنه را از یک شرکت داخلی خریده‌ام")
        args.update(kw)
        return assist.request_assist(**args)


class RequestCreationTests(AssistBase):
    def test_a_request_authorizes_exactly_the_listed_records_for_72_hours_and_is_audited(self):
        now = timezone.now()
        req = self.create(now=now)
        self.assertEqual((req.status, req.method, req.hostname), (S.REQUESTED, M.DELEGATED_ACCESS, "shop.example.com"))
        self.assertEqual(req.expires_at, now + timedelta(hours=72))
        self.assertEqual(
            [(s["type"], s["name"]) for s in req.scope],
            [("TXT", "_rastisi-verify.shop.example.com"), ("A", "shop.example.com"), ("AAAA", "shop.example.com"), ("CNAME", "shop.example.com")],
        )
        self.assertEqual(req.messages.count(), 1)
        self.assertEqual(req.messages.get().role, "system")
        self.assertTrue(AuditLogEntry.objects.filter(store=self.store, action_code="store.domain_assist_requested").exists())
        self.assertTrue(PlatformAuditLogEntry.objects.filter(action_code="platform_admin.domain_assist_requested").exists())

    def test_consent_a_valid_method_and_a_suitable_domain_are_required(self):
        for kwargs, fragment in (
            ({"consent": False}, "تأیید کنید"), ({"method": "temporary_credentials"}, "معتبر نیست"), ({"method": ""}, "معتبر نیست"),
        ):
            with self.subTest(kwargs), self.assertRaises(assist.AssistError) as ctx:
                self.create(**kwargs)
            self.assertIn(fragment, str(ctx.exception))
        retired = self.domain("old.example.com", retired_at=timezone.now())
        with self.assertRaises(assist.AssistError):
            self.create(domain=retired)
        active = self.domain("live.example.com", primary=True)
        with self.assertRaises(assist.AssistError) as ctx:
            self.create(domain=active)
        self.assertIn("فعال", str(ctx.exception))
        Store.objects.filter(pk=self.store.pk).update(status=Store.Status.SUSPENDED)
        with self.assertRaises(assist.AssistError):
            self.create()
        self.assertEqual(Req.objects.count(), 0)

    def test_only_one_request_can_be_active_per_domain_and_a_closed_one_does_not_block(self):
        first = self.create()
        with self.assertRaises(assist.AssistError):
            self.create()
        assist.cancel(first, self.merchant)
        second = self.create()
        self.assertNotEqual(first.pk, second.pk)
        self.assertEqual(Req.objects.filter(domain=self.d, status__in=Req.ACTIVE_STATUSES).count(), 1)

    def test_a_platform_subdomain_is_not_eligible(self):
        trial = StoreDomain.objects.create(store=self.store, hostname="x.rastisi.ir", domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN,
                                           verification_status=StoreDomain.VerificationStatus.VERIFIED, verified_at=timezone.now())
        with self.assertRaises(assist.AssistError):
            self.create(domain=trial)


class NoCredentialsTests(AssistBase):
    SECRETS = (
        "password: hunter2", "Password = abc", "my pwd=zzz", "رمز: 123456", "رمز عبور : abc", "پسورد: x", "توکن: abc", "api key: q", "API_KEY=abc",
        "otp: 123", "-----BEGIN " + "PRIVATE KEY-----\nMIIE", "cf-token ghp_ABCDEFGHIJKLMNOP", "sk-live_abcdefghijklmnop",
        "abcdefghijklmnopqrstuvwxyz0123456789ABCD", "cookie: sessionid=1", "Authorization: Bearer x", "کد تأیید: 123456",
    )

    def test_secret_looking_text_is_refused_everywhere_text_is_accepted(self):
        req = self.create()
        staff = self.support
        for index, text in enumerate(self.SECRETS):
            with self.subTest(text):
                with self.assertRaises(assist.AssistError) as ctx:
                    self.create(domain=self.domain(f"n{index}.example.com"), note=text)
                self.assertEqual(str(ctx.exception), assist.CREDENTIAL_REFUSAL)
                with self.assertRaises(assist.AssistError):
                    assist.customer_message(req, self.merchant, text)
                with self.assertRaises(assist.AssistError):
                    assist.ask_customer(req, staff, text)
        stored = " ".join(DomainAssistMessage.objects.values_list("body", flat=True)) + " " + " ".join(Req.objects.values_list("customer_note", flat=True))
        for text in self.SECRETS:
            self.assertNotIn(text, stored)

    def test_ordinary_text_and_the_public_ownership_value_are_accepted(self):
        req = self.create(note=f"رکورد {TOKEN} را اضافه کردم و دامنه در شرکت میزبانی من است")
        assist.customer_message(req, self.merchant, "ساعت ۱۰ صبح در دسترس هستم؛ لطفاً تماس بگیرید.")
        self.assertIn(TOKEN, req.customer_note)

    def test_nothing_in_the_data_model_can_hold_a_credential(self):
        for model in (Req, DomainAssistMessage):
            names = {f.name for f in model._meta.get_fields()}
            for forbidden in ("password", "passwd", "secret", "credential", "api_key", "cookie", "otp"):
                self.assertFalse([n for n in names if forbidden in n], (model.__name__, forbidden))
        self.assertNotIn("temporary_credentials", Req.Method.values)  # a method that would need credentials is not offered at all
        self.assertEqual(set(Req.Method.values), {"delegated_access", "scoped_api", "screen_session"})

    def test_audit_trails_carry_statuses_and_record_types_never_message_text(self):
        req = self.create(note="یادداشت خصوصی مشتری")
        assist.customer_message(req, self.merchant, "پیام خصوصی مشتری")
        blob = repr(list(AuditLogEntry.objects.values())) + repr(list(PlatformAuditLogEntry.objects.values()))
        self.assertNotIn("یادداشت خصوصی مشتری", blob)
        self.assertNotIn("پیام خصوصی مشتری", blob)


class ConversationAndLifecycleTests(AssistBase):
    def test_the_full_happy_path_with_a_question_and_a_reply(self):
        req = self.create()
        req = assist.assign(req, self.support, self.support)
        self.assertEqual((req.status, req.assigned_to), (S.ASSIGNED, self.support))
        req = assist.start(req, self.support)
        self.assertEqual(req.status, S.IN_PROGRESS)
        req = assist.ask_customer(req, self.support, "دامنه نزد کدام شرکت ثبت شده است؟")
        self.assertEqual(req.status, S.AWAITING_CUSTOMER)
        assist.customer_message(req, self.merchant, "نزد یک شرکت ایرانی")
        req.refresh_from_db()
        self.assertEqual(req.status, S.IN_PROGRESS)  # the customer's reply hands the ball back
        req = assist.complete(req, self.support, "رکوردها اضافه شد", evidence_override_reason="closed in a test without observed DNS")
        self.assertEqual((req.status, req.closure_note), (S.COMPLETED, "رکوردها اضافه شد"))
        self.assertIsNotNone(req.closed_at)
        roles = list(req.messages.values_list("role", flat=True))
        self.assertEqual(roles.count("customer"), 1)
        self.assertEqual(roles.count("specialist"), 1)
        self.assertGreaterEqual(roles.count("system"), 3)
        with self.assertRaises(assist.AssistError):
            assist.start(req, self.support)  # a closed request is final

    def test_decline_needs_a_reason_and_closes_access(self):
        req = self.create()
        with self.assertRaises(assist.AssistError):
            assist.decline(req, self.support, "")
        req = assist.decline(req, self.support, "این روش برای سرویس شما ممکن نیست")
        self.assertEqual(req.status, S.DECLINED)
        self.assertIn("ممکن نیست", req.messages.last().body)

    def test_illegal_transitions_are_refused(self):
        req = self.create()
        with self.assertRaises(assist.AssistError):
            assist.complete(req, self.support, evidence_override_reason="closed in a test without observed DNS")       # never started
        with self.assertRaises(assist.AssistError):
            assist.ask_customer(req, self.support, "سلام")  # REQUESTED -> AWAITING_CUSTOMER is not allowed
        req.refresh_from_db()
        self.assertEqual(req.status, S.REQUESTED)

    def test_staff_actions_need_the_specific_permissions(self):
        req = self.create()
        for call in (
            lambda: assist.assign(req, self.readonly, self.support), lambda: assist.start(req, self.readonly),
            lambda: assist.ask_customer(req, self.auditor, "سلام"), lambda: assist.complete(req, self.nobody),
            lambda: assist.decline(req, self.readonly, "x"), lambda: assist.cancel(req, self.readonly, by_customer=False),
        ):
            with self.assertRaises(center.PermissionDenied):
                call()
        req.refresh_from_db()
        self.assertEqual((req.status, req.assigned_to), (S.REQUESTED, None))

    def test_only_a_center_operator_can_be_assigned(self):
        req = self.create()
        with self.assertRaises(assist.AssistError):
            assist.assign(req, self.ops, self.readonly)
        with self.assertRaises(assist.AssistError):
            assist.assign(req, self.ops, None)

    def test_the_conversation_is_bounded(self):
        req = self.create()
        with self.assertRaises(assist.AssistError):
            assist.customer_message(req, self.merchant, "x" * 1001)
        with self.assertRaises(assist.AssistError):
            assist.customer_message(req, self.merchant, "   ")
        for _ in range(assist.MAX_MESSAGES):
            try:
                assist.customer_message(req, self.merchant, "پیام")
            except assist.AssistError:
                break
        self.assertLessEqual(req.messages.count(), assist.MAX_MESSAGES)
        with self.assertRaises(assist.AssistError):
            assist.customer_message(req, self.merchant, "پیام بعدی")


class ScopeAndExpiryTests(AssistBase):
    def active(self):
        req = self.create()
        return assist.start(req, self.support)

    def test_in_scope_records_are_authorized_for_an_operator(self):
        req = self.active()
        for rtype, name in (("TXT", "_rastisi-verify.shop.example.com"), ("a", "SHOP.example.com."), ("AAAA", "shop.example.com"), ("CNAME", "shop.example.com")):
            assist.authorize_change(req, self.support, rtype, name)  # no exception

    def test_everything_else_is_refused_and_every_refusal_is_audited(self):
        req = self.active()
        cases = (
            ("MX", "shop.example.com"), ("NS", "shop.example.com"), ("TXT", "shop.example.com"), ("TXT", "_dmarc.shop.example.com"),
            ("A", "example.com"), ("A", "other.example.com"), ("A", "evil.shop.example.com"), ("CNAME", "www.shop.example.com"),
            ("SOA", "example.com"), ("", ""), ("TXT", "_rastisi-verify.example.com"),
        )
        before = AuditLogEntry.objects.filter(action_code="store.domain_assist_scope_refused").count()
        for rtype, name in cases:
            with self.subTest(rtype=rtype, name=name), self.assertRaises(assist.ScopeViolation):
                assist.authorize_change(req, self.support, rtype, name)
        self.assertEqual(AuditLogEntry.objects.filter(action_code="store.domain_assist_scope_refused").count(), before + len(cases))

    def test_a_non_operator_cannot_authorize_even_an_in_scope_change(self):
        req = self.active()
        for who in (self.readonly, self.auditor, self.nobody):
            with self.assertRaises(assist.ScopeViolation):
                assist.authorize_change(req, who, "A", "shop.example.com")

    def test_authorization_ends_when_the_request_is_cancelled_completed_or_declined(self):
        for closer in (
            lambda r: assist.cancel(r, self.merchant), lambda r: assist.complete(r, self.support, evidence_override_reason="closed in a test without observed DNS"), lambda r: assist.decline(r, self.support, "ممکن نیست"),
        ):
            req = self.active()
            assist.authorize_change(req, self.support, "A", "shop.example.com")
            closer(req)
            with self.assertRaises(assist.ScopeViolation):
                assist.authorize_change(req, self.support, "A", "shop.example.com")
            self.d.refresh_from_db()

    def test_a_request_that_was_never_accepted_authorizes_nothing(self):
        req = self.create()  # REQUESTED: nobody has taken it yet
        with self.assertRaises(assist.ScopeViolation):
            assist.authorize_change(req, self.support, "A", "shop.example.com")

    def test_authorization_ends_at_the_expiry_time_even_before_the_cron_closes_the_row(self):
        now = timezone.now()
        req = self.create(now=now)
        assist.assign(req, self.ops, self.support, now=now)
        assist.authorize_change(req, self.support, "A", "shop.example.com", now=now + timedelta(hours=71))
        with self.assertRaises(assist.ScopeViolation):
            assist.authorize_change(req, self.support, "A", "shop.example.com", now=now + timedelta(hours=73))
        req.refresh_from_db()
        self.assertEqual(req.status, S.ASSIGNED)  # still marked active until the sweep runs: the time check alone protects

    def test_expire_due_closes_old_requests_once_and_tells_the_customer(self):
        now = timezone.now()
        old = self.create(now=now - timedelta(hours=100))
        fresh = self.create(domain=self.domain("fresh.example.com"), now=now)
        self.assertEqual(assist.expire_due(now=now), 1)
        self.assertEqual(assist.expire_due(now=now), 0)  # idempotent
        old.refresh_from_db()
        fresh.refresh_from_db()
        self.assertEqual((old.status, fresh.status), (S.EXPIRED, S.REQUESTED))
        self.assertIn("پایان یافت", old.messages.last().body)
        with self.assertRaises(assist.AssistError):
            assist.customer_message(old, self.merchant, "هنوز اینجا هستید؟")
        self.assertTrue(AuditLogEntry.objects.filter(action_code="store.domain_assist_expired").exists())

    def test_the_scope_is_fixed_at_creation_and_cannot_be_widened_later(self):
        req = self.active()
        stored = list(req.scope)
        renamed = StoreDomain.objects.get(pk=self.d.pk)
        renamed.hostname = "renamed.example.com"
        # A bound hostname cannot change, even through a direct model save.
        with self.assertRaisesMessage(IntegrityError, "Invalid domain binding"), transaction.atomic():
            renamed.save()
        renamed.refresh_from_db()
        self.assertEqual(renamed.hostname, "shop.example.com")
        req.refresh_from_db()
        self.assertEqual(req.scope, stored)
        with self.assertRaises(assist.ScopeViolation):
            assist.authorize_change(req, self.support, "A", "renamed.example.com")
