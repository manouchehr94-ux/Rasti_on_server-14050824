from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.utils import timezone

from apps.content.models import ContentPage, StoreContactMessage
from apps.stores.models import Store


class ContactMessageRetentionTests(TestCase):
    def test_retention_is_store_scoped_and_requires_explicit_apply(self):
        store = Store.objects.get(slug="akhlaghi")
        other_store = Store.objects.create(name="Other store", slug="retention-other")
        page = ContentPage.objects.create(store=store, title="Contact", slug="contact-retention")
        other_page = ContentPage.objects.create(store=other_store, title="Contact", slug="contact-retention")
        fields = {"name": "Visitor", "email": "visitor@example.com", "body": "Message"}
        old = page.contact_messages.create(**fields)
        recent = page.contact_messages.create(**fields)
        foreign = other_page.contact_messages.create(**fields)
        StoreContactMessage.objects.filter(pk__in=[old.pk, foreign.pk]).update(
            created_at=timezone.now() - timezone.timedelta(days=31),
        )

        output = StringIO()
        call_command("cleanup_contact_messages", store=store.slug, retention_days=30, stdout=output)
        self.assertIn("Matching contact messages: 1", output.getvalue())
        self.assertTrue(StoreContactMessage.objects.filter(pk=old.pk).exists())
        call_command("cleanup_contact_messages", store=store.slug, retention_days=30, apply=True, stdout=output)
        self.assertIn("Deleted contact messages: 1", output.getvalue())
        self.assertCountEqual(StoreContactMessage.objects.values_list("pk", flat=True), [recent.pk, foreign.pk])

    def test_invalid_policy_is_rejected(self):
        for days in (0, 3651):
            with self.subTest(days=days):
                with self.assertRaises(CommandError):
                    call_command("cleanup_contact_messages", store="akhlaghi", retention_days=days, apply=True)
