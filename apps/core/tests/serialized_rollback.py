"""Order-independent ``serialized_rollback`` for ``TransactionTestCase`` classes.

Why this exists (root cause of recurring ``setUpClass`` / ``_fixture_setup`` IntegrityErrors)
---------------------------------------------------------------------------------------------
``serialized_rollback = True`` makes Django replay a snapshot of the migration-seeded rows (taken when the
test database was built) before each test of the class. A *plain* ``TransactionTestCase`` (no
``serialized_rollback``) flushes every table when it finishes and, unlike a serialized one, lets the flush
fire ``post_migrate`` (re-creating ``django_content_type`` / ``auth_permission`` rows with NEW primary
keys). Several plain ``TransactionTestCase`` classes (for example,
``apps.content.tests.test_homepage_media.TransactionSafeFileLifecycleTests``) also re-seed the default
``Store`` (``akhlaghi``), ``ShopSettings``, and ``FooterSettings`` inside ``_fixture_teardown()`` so later
non-serialized tests still see the default store.

If a ``serialized_rollback = True`` class then runs in the same worker process, Django's
``deserialize_db_from_string()`` replays the migration snapshot into a non-empty database and collides on
``UNIQUE (app_label, model)`` for ``django_content_type`` or ``UNIQUE constraint failed:
stores_store.admin_subdomain`` for ``stores_store``. Whether it happens depends solely on test ordering
across parallel workers.

Fix: before replaying the serialized snapshot on an isolated test database (identified by Django's
``_test_serialized_contents`` attribute, which only exists on test databases), flush that test database with
``inhibit_post_migrate=True`` so every table is deterministically empty without firing ``post_migrate``,
clear the ``ContentType`` cache, and let ``super()._fixture_setup()`` restore all migration-seeded rows
with their exact original primary keys. Tests only; no application code, production database, or schema is
involved.
"""

from django.core.management import call_command
from django.db import connections


class SerializedRollbackSafeMixin:
    """Put FIRST in the bases of a ``TransactionTestCase`` that sets ``serialized_rollback = True``."""

    serialized_rollback = True

    @classmethod
    def _fixture_setup(cls):
        from django.contrib.contenttypes.models import ContentType

        for db_name in cls._databases_names(include_mirrors=False):
            if hasattr(connections[db_name], "_test_serialized_contents"):
                call_command(
                    "flush",
                    verbosity=0,
                    interactive=False,
                    database=db_name,
                    reset_sequences=False,
                    allow_cascade=True,
                    inhibit_post_migrate=True,
                )
        ContentType.objects.clear_cache()
        super()._fixture_setup()
