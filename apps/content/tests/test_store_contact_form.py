from django.conf import settings
from django.core.cache import caches
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from apps.content.models import ContentPage, StoreContactMessage
from apps.stores.models import Store


class StoreContactFormTests(TestCase):
    def setUp(self):
        limiter_cache = caches[settings.RASTISI_RATE_LIMIT_CACHE_ALIAS]
        limiter_cache.clear()
        self.addCleanup(limiter_cache.clear)
        self.store = Store.objects.get(slug="akhlaghi")
        self.page = ContentPage.objects.create(
            store=self.store, slug="store-contact-test", title="تماس",
            status=ContentPage.Status.PUBLISHED, published_at=timezone.now(),
            contact_form_enabled=True,
        )
        self.url = reverse("content:page-contact-submit", kwargs={"slug": self.page.slug})
        self.detail_url = reverse("content:page-detail", kwargs={"slug": self.page.slug})
        self.payload = {"name": "مشتری آزمایشی", "email": "visitor@example.com", "body": "پیام", "consent": "on"}

    def test_submission_requires_csrf_and_redirects_after_one_write(self):
        client = Client(enforce_csrf_checks=True)
        self.assertEqual(client.post(self.url, self.payload).status_code, 403)
        self.assertFalse(StoreContactMessage.objects.exists())
        self.assertContains(client.get(self.detail_url), 'name="csrfmiddlewaretoken"')
        response = client.post(self.url, {**self.payload, "csrfmiddlewaretoken": client.cookies["csrftoken"].value})
        self.assertRedirects(response, self.detail_url)
        entry = StoreContactMessage.objects.get()
        self.assertEqual((entry.page_id, entry.body), (self.page.pk, "پیام"))
        self.assertEqual(StoreContactMessage.objects.count(), 1)

    def test_invalid_or_unconsented_message_is_not_saved(self):
        self.assertEqual(self.client.post(self.url, {**self.payload, "consent": ""}).status_code, 400)
        self.assertEqual(self.client.post(self.url, {**self.payload, "body": "a" * 3001}).status_code, 400)
        self.assertFalse(StoreContactMessage.objects.exists())

    def test_disabling_form_blocks_direct_submissions(self):
        self.page.contact_form_enabled = False
        self.page.save(update_fields=["contact_form_enabled"])
        self.assertNotContains(self.client.get(self.detail_url), "content-contact-form\"")
        self.assertEqual(self.client.post(self.url, self.payload).status_code, 404)
        self.assertFalse(StoreContactMessage.objects.exists())

    def test_draft_or_foreign_store_never_accepts_a_message(self):
        self.page.status = ContentPage.Status.DRAFT
        self.page.save(update_fields=["status"])
        self.assertEqual(self.client.post(self.url, self.payload).status_code, 404)
        other = Store.objects.create(name="فروشگاه دیگر", slug="contact-other")
        self.page.status = ContentPage.Status.PUBLISHED
        self.page.store = other
        self.page.save(update_fields=["status", "store"])
        self.assertEqual(self.client.post(self.url, self.payload).status_code, 404)
        self.assertFalse(StoreContactMessage.objects.exists())

    def test_abusive_repeat_submissions_are_rate_limited(self):
        for _ in range(6):
            self.assertEqual(self.client.post(self.url, self.payload).status_code, 302)
        self.assertEqual(self.client.post(self.url, self.payload).status_code, 429)
        self.assertEqual(self.page.contact_messages.count(), 6)
