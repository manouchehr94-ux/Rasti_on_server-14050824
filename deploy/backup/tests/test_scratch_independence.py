"""The isolated restore drill must never run next to production data.

With ``require_independent_scratch = yes`` (set by the production configuration upgrade) the drill refuses to start unless it
targets a PostgreSQL server that is demonstrably not the live one, with its own role. No PostgreSQL or restic is needed here.
"""

import importlib.util
import tempfile
import types
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]


def _load(rel_path, mod_name):
    spec = importlib.util.spec_from_file_location(mod_name, REPO_ROOT / rel_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


B = _load("deploy/backup/rastisi_backup.py", "rastisi_backup_scratch_mod")


class FakeConf(dict):
    def get(self, key, default=None):
        value = dict.get(self, key)
        return value if value not in (None, "") else default

    def bool(self, key, default=False):
        return B.parse_bool(self.get(key), default)


class ScratchIndependenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tools = types.SimpleNamespace(
            pg_env={"PGHOST": "127.0.0.1", "PGPORT": "5432", "PGUSER": "rastisi", "PGPASSWORD": "live-not-a-secret"},
            secrets=set(),
        )

    def env_file(self, **values):
        path = Path(self.tmp.name) / "drill-scratch.env"
        path.write_text("".join("%s=%s\n" % item for item in values.items()), encoding="utf-8")
        return str(path)

    def resolve(self, **conf):
        return B._resolve_admin_env(FakeConf(conf), self.tools)

    def refused(self, **conf):
        with self.assertRaises(B.BackupError) as ctx:
            self.resolve(**conf)
        self.assertEqual(ctx.exception.category, "scratch_not_independent")
        return str(ctx.exception)

    def test_legacy_behaviour_is_unchanged_when_the_flag_is_off(self):
        env = self.resolve()
        self.assertEqual(env["PGPORT"], "5432")          # the live cluster: exactly what production must NOT keep

    def test_nothing_configured_is_refused(self):
        self.assertIn("neither", self.refused(require_independent_scratch="yes"))

    def test_env_file_without_an_explicit_port_is_refused(self):
        path = self.env_file(PGHOST="127.0.0.1", PGUSER="rastisi_drill", PGPASSWORD="x")
        self.assertIn("PGPORT", self.refused(require_independent_scratch="yes", drill_admin_env_file=path))

    def test_same_host_and_port_as_the_live_server_is_refused_even_with_another_spelling(self):
        for host in ("127.0.0.1", "localhost", "::1", ""):
            path = self.env_file(PGHOST=host or "localhost", PGPORT="5432", PGUSER="rastisi_drill", PGPASSWORD="x")
            self.assertIn("same host and port", self.refused(require_independent_scratch="yes", drill_admin_env_file=path), host)

    def test_reusing_the_application_role_is_refused(self):
        path = self.env_file(PGHOST="127.0.0.1", PGPORT="5433", PGUSER="rastisi", PGPASSWORD="x")
        self.assertIn("role", self.refused(require_independent_scratch="yes", drill_admin_env_file=path))

    def test_url_form_is_checked_the_same_way(self):
        self.assertIn("same host and port", self.refused(
            require_independent_scratch="yes", drill_admin_url="postgresql://rastisi_drill:x@127.0.0.1:5432/postgres"))

    def test_a_dedicated_server_on_another_port_with_its_own_role_is_accepted(self):
        path = self.env_file(PGHOST="127.0.0.1", PGPORT="5433", PGUSER="rastisi_drill", PGPASSWORD="x")
        env = self.resolve(require_independent_scratch="yes", drill_admin_env_file=path)
        self.assertEqual((env["PGPORT"], env["PGUSER"]), ("5433", "rastisi_drill"))

    def test_another_host_on_the_same_port_is_accepted(self):
        path = self.env_file(PGHOST="10.0.0.9", PGPORT="5432", PGUSER="rastisi_drill", PGPASSWORD="x")
        env = self.resolve(require_independent_scratch="yes", drill_admin_env_file=path)
        self.assertEqual(env["PGHOST"], "10.0.0.9")


if __name__ == "__main__":
    unittest.main(verbosity=2)
