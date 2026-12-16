"""Regression tests for SerializedRollbackSafeMixin test database isolation."""

from django.test import TransactionTestCase

from apps.core.tests.serialized_rollback import SerializedRollbackSafeMixin
from apps.stores.models import Store


class SerializedRollbackStoreCollisionRegressionTests(SerializedRollbackSafeMixin, TransactionTestCase):
    """Verify SerializedRollbackSafeMixin cleanly restores migration-seeded rows without Store/ContentType collisions.

    Reproduces the exact failure mode from ``tenant_content`` CI runs where a preceding plain
    ``TransactionTestCase`` (e.g. ``TransactionSafeFileLifecycleTests``) flushed the test DB with
    ``post_migrate`` and re-seeded ``Store(slug='akhlaghi')`` (creating a fresh ``admin_subdomain``
    row with a new primary key), causing Django's ``deserialize_db_from_string()`` to raise
    ``IntegrityError: UNIQUE constraint failed: stores_store.admin_subdomain``.
    """

    serialized_rollback = True

    def test_fixture_setup_succeeds_after_dirty_reseeded_store_and_content_types(self):
        from apps.content.models import FooterSettings
        from apps.core.models import ShopSettings

        # Simulate a preceding plain TransactionTestCase flushing with post_migrate and re-seeding
        # Store("akhlaghi") with a conflicting admin_subdomain under a different primary key.
        Store.objects.all().delete()
        reseeded = Store.objects.create(
            slug="akhlaghi",
            name="Akhlaghi Reseeded",
            status=Store.Status.ACTIVE,
        )
        ShopSettings.provision_for(reseeded)
        FooterSettings.provision_for(reseeded)
        self.assertTrue(Store.objects.filter(slug="akhlaghi").exists())

        # Replaying _fixture_setup() must flush the isolated test DB without post_migrate and
        # deterministically restore the original migration-seeded snapshot without IntegrityError.
        self._fixture_setup()

        stores = list(Store.objects.filter(slug="akhlaghi"))
        self.assertEqual(len(stores), 1)
        self.assertTrue(stores[0].admin_subdomain)
