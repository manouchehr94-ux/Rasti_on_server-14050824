import importlib
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from django.apps import apps as global_apps
from django.test import TestCase

from apps.stores.models import Store

_migration_0002 = importlib.import_module(
    "apps.stores.migrations.0002_create_akhlaghi_store"
)

_ISOLATED_MIGRATION_SCRIPT = """
import os, sys
import django
from django.conf import settings

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "shop_core.settings")
django.setup()

from django.db import connections
connections.databases["default"]["NAME"] = sys.argv[1]
connection = connections["default"]
from django.db.migrations.executor import MigrationExecutor

assert connection.vendor == "sqlite", connection.vendor
assert connection.settings_dict["NAME"] == sys.argv[1], connection.settings_dict["NAME"]

executor = MigrationExecutor(connection)

# 1. Migrate a genuinely empty database forward to 0001_initial.
executor.migrate([("stores", "0001_initial")])
executor.loader.build_graph()
state_at_0001 = executor.loader.project_state(("stores", "0001_initial"))
store_model_0001 = state_at_0001.apps.get_model("stores", "Store")

# 2. The Akhlaghi Store does not yet exist.
assert not store_model_0001.objects.filter(slug="akhlaghi").exists(), "akhlaghi existed at 0001"

# 3. Migrate forward to 0002_create_akhlaghi_store.
executor.migrate([("stores", "0002_create_akhlaghi_store")])
executor.loader.build_graph()
state_at_0002 = executor.loader.project_state(("stores", "0002_create_akhlaghi_store"))
store_model_0002 = state_at_0002.apps.get_model("stores", "Store")
membership_model_0002 = state_at_0002.apps.get_model("stores", "StoreMembership")

# 4. Exactly one Store exists with the expected fields.
stores = store_model_0002.objects.filter(slug="akhlaghi")
assert stores.count() == 1, f"expected 1 akhlaghi store, got {stores.count()}"
store = stores.get()
assert store.name == "Akhlaghi", f"unexpected name: {store.name!r}"
assert store.status == "active", f"unexpected status: {store.status!r}"

# 5. No StoreMembership was created — proving no arbitrary User was ever selected as Owner.
assert not membership_model_0002.objects.filter(store=store).exists(), "unexpected StoreMembership"
print("ISOLATED_MIGRATION_0002_OK")
"""


class AkhlaghiSeedMigrationRunPythonIdempotencyTests(TestCase):
    """RunPython-function idempotency test only — NOT a migration test.

    This calls ``create_akhlaghi_store`` directly against the current,
    already-migrated global app registry. It proves the forward function
    itself is idempotent (calling it twice does not duplicate the Store);
    it does not exercise Django's migration executor, migration history, or
    historical model state at all. See
    ``AkhlaghiSeedMigrationExecutorTests`` below for the real,
    history-driven migration test.
    """

    def test_rerunning_the_runpython_function_does_not_duplicate_the_store(self):
        before_count = Store.objects.filter(slug="akhlaghi").count()
        self.assertEqual(before_count, 1)

        _migration_0002.create_akhlaghi_store(global_apps, schema_editor=None)

        after_count = Store.objects.filter(slug="akhlaghi").count()
        self.assertEqual(after_count, 1)


class AkhlaghiSeedMigrationExecutorTests(unittest.TestCase):
    """Real, ``MigrationExecutor``-driven test of the 0002 data migration.

    Later stores migrations (e.g. Architecture A ownership history guards in
    0030–0035) are intentionally irreversible in production, so reversing the
    shared test database back to zero is neither valid nor safe. Instead, this
    test runs Django's real ``MigrationExecutor`` against a fresh, empty
    isolated SQLite database in a child process (with ``DATABASE_URL`` pointing
    to the temporary file), driving the historical graph forward through
    ``stores.0001_initial`` and ``stores.0002_create_akhlaghi_store`` without
    rewriting production migrations or mutating the shared test database.
    """

    def test_migration_creates_exactly_one_akhlaghi_store_with_no_membership(self):
        repo_root = Path(__file__).resolve().parents[3]
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = str(Path(tmpdir) / "isolated_0002.sqlite3")
            env = dict(os.environ)
            env["DJANGO_SETTINGS_MODULE"] = "shop_core.settings"
            env.pop("DATABASE_URL", None)
            proc = subprocess.run(
                [sys.executable, "-c", _ISOLATED_MIGRATION_SCRIPT, db_path],
                cwd=str(repo_root),
                env=env,
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(
                proc.returncode,
                0,
                f"Isolated 0002 migration test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
            )
            self.assertIn("ISOLATED_MIGRATION_0002_OK", proc.stdout)
