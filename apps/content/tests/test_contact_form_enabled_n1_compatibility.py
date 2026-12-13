from django.db import connection
from django.test import TestCase

from apps.content.models import ContentPage
from apps.stores.models import Store


class ContentPageContactFormN1CompatibilityTests(TestCase):
    def setUp(self):
        self.store = Store.objects.get(slug="akhlaghi")
        self.page = ContentPage.objects.create(
            store=self.store,
            title="Existing contact page",
            slug="existing-contact-n1-page",
            contact_form_enabled=True,
        )

    def test_contact_form_enabled_declares_false_database_default(self):
        field = ContentPage._meta.get_field("contact_form_enabled")
        self.assertFalse(field.default)
        self.assertFalse(field.db_default)
        self.assertFalse(field.null)

    def test_raw_insert_omitting_contact_form_enabled_uses_database_default(self):
        # Simulate the N-1 application: issue an INSERT that does not know
        # about contact_form_enabled and therefore omits that column.
        field_to_omit = ContentPage._meta.get_field("contact_form_enabled")
        primary_key = ContentPage._meta.pk
        fields = [
            field
            for field in ContentPage._meta.local_concrete_fields
            if not field.primary_key
            and field.attname != field_to_omit.attname
            and not getattr(field, "generated", False)
        ]

        columns = [connection.ops.quote_name(field.column) for field in fields]
        select_values = []
        params = []
        replacements = {
            "title": "N-1 inserted contact page",
            "slug": "n1-inserted-contact-page",
        }
        for field in fields:
            if field.attname in replacements:
                select_values.append("%s")
                params.append(replacements[field.attname])
            else:
                select_values.append(connection.ops.quote_name(field.column))

        table = connection.ops.quote_name(ContentPage._meta.db_table)
        pk_column = connection.ops.quote_name(primary_key.column)
        omitted_column = connection.ops.quote_name(field_to_omit.column)
        sql = (
            f"INSERT INTO {table} ({', '.join(columns)}) "
            f"SELECT {', '.join(select_values)} FROM {table} "
            f"WHERE {pk_column} = %s "
            f"RETURNING {pk_column}, {omitted_column}"
        )
        params.append(self.page.pk)

        with connection.cursor() as cursor:
            cursor.execute(sql, params)
            inserted = cursor.fetchone()

        self.assertIsNotNone(inserted)
        self.assertFalse(inserted[1])

        self.page.refresh_from_db()
        self.assertTrue(self.page.contact_form_enabled)
