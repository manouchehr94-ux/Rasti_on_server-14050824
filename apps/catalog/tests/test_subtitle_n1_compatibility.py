from decimal import Decimal

from django.db import connection
from django.test import TestCase

from apps.catalog.models import Category, Product, Vendor
from apps.stores.models import Store


class ProductSubtitleN1CompatibilityTests(TestCase):
    def setUp(self):
        self.store = Store.objects.get(slug="akhlaghi")
        self.vendor = Vendor.objects.create(
            store=self.store,
            name="N-1 subtitle compatibility vendor",
            slug="n1-subtitle-vendor",
        )
        self.category = Category.objects.create(
            store=self.store,
            name="N-1 subtitle compatibility category",
            slug="n1-subtitle-category",
        )
        self.product = Product.objects.create(
            store=self.store,
            vendor=self.vendor,
            category=self.category,
            name="Existing subtitle product",
            slug="existing-subtitle-product",
            sku="N1-SUBTITLE-EXISTING",
            price=Decimal("1000"),
            subtitle="preserve existing subtitle",
        )

    def test_subtitle_field_declares_empty_string_database_default(self):
        field = Product._meta.get_field("subtitle")
        self.assertEqual(field.default, "")
        self.assertEqual(field.db_default, "")
        self.assertFalse(field.null)

    def test_raw_insert_omitting_subtitle_uses_database_default(self):
        # Create a row using SQL that deliberately omits the subtitle column.
        # All other concrete fields are copied from a valid row so the test
        # exercises the database DEFAULT rather than Django's Python default.
        subtitle_field = Product._meta.get_field("subtitle")
        primary_key = Product._meta.pk
        fields = [
            field
            for field in Product._meta.local_concrete_fields
            if not field.primary_key
            and field.attname != subtitle_field.attname
            and not getattr(field, "generated", False)
        ]

        columns = [connection.ops.quote_name(field.column) for field in fields]
        select_values = []
        params = []

        replacements = {
            "name": "N-1 inserted product",
            "slug": "n1-inserted-product",
            "sku": "N1-SUBTITLE-INSERTED",
        }
        for field in fields:
            if field.attname in replacements:
                select_values.append("%s")
                params.append(replacements[field.attname])
            else:
                select_values.append(connection.ops.quote_name(field.column))

        table = connection.ops.quote_name(Product._meta.db_table)
        pk_column = connection.ops.quote_name(primary_key.column)
        subtitle_column = connection.ops.quote_name(subtitle_field.column)
        sql = (
            f"INSERT INTO {table} ({', '.join(columns)}) "
            f"SELECT {', '.join(select_values)} FROM {table} "
            f"WHERE {pk_column} = %s "
            f"RETURNING {pk_column}, {subtitle_column}"
        )
        params.append(self.product.pk)

        with connection.cursor() as cursor:
            cursor.execute(sql, params)
            inserted = cursor.fetchone()

        self.assertIsNotNone(inserted)
        self.assertEqual(inserted[1], "")

        self.product.refresh_from_db()
        self.assertEqual(self.product.subtitle, "preserve existing subtitle")
