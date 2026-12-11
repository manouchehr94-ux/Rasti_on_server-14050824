"""provision_scratch_pg.sh with stub PostgreSQL binaries: a dry run changes nothing, --apply never leaks the password, and every guard refuses."""

import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "deploy/bootstrap/provision_scratch_pg.sh"


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="scratch-"))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.root = self.tmp / "root"
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.log = self.tmp / "calls.log"
        self.stdin_log = self.tmp / "psql-stdin.log"
        (self.root / "usr/lib/postgresql/16/bin").mkdir(parents=True)
        self.clusters = ""             # output of pg_lsclusters
        self.listeners = ""            # output of ss
        self.stubs()

    def stub(self, name, body):
        path = self.bin / name
        path.write_text("#!/bin/bash\n" + body, encoding="utf-8")
        path.chmod(0o755)

    def stubs(self):
        log = str(self.log)
        for name in ("pg_createcluster", "pg_ctlcluster"):
            self.stub(name, 'printf "%%s %%s\\n" "%s" "$*" >> "%s"\n' % (name, log))
        self.stub("pg_lsclusters", 'cat <<"EOF"\n%s\nEOF\n' % self.clusters)
        self.stub("ss", 'cat <<"EOF"\n%s\nEOF\n' % self.listeners)
        # runuser -u USER -- psql ... : record that psql ran and capture what came in on STDIN (the CREATE ROLE statement)
        self.stub("runuser", 'printf "runuser %%s\\n" "$*" >> "%s"\nshift 3\ncat > "%s"\n' % (log, self.stdin_log))
        # no extra output from a real openssl; deterministic so the test can search for it
        self.stub("openssl", 'echo 00112233445566778899aabbccddeeff0011223344556677\n')

    def run_script(self, *args, apply=False, env=None):
        full_env = dict(os.environ, PATH="%s:%s" % (self.bin, os.environ["PATH"]), RASTISI_PROVISION_ROOT=str(self.root))
        full_env.update(env or {})
        return subprocess.run(["bash", str(SCRIPT)] + (["--apply"] if apply else []) + list(args), capture_output=True, text=True, env=full_env)

    def tree(self):
        return sorted(str(p.relative_to(self.root)) for p in self.root.rglob("*"))


class DryRun(Case):
    def test_dry_run_changes_nothing_and_executes_nothing(self):
        before = self.tree()
        proc = self.run_script()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.tree(), before)
        self.assertFalse(self.log.exists(), "a dry run must not call pg_createcluster, pg_ctlcluster or psql")
        self.assertIn("DRY  pg_createcluster", proc.stdout)
        self.assertNotIn("00112233445566778899aabbccddeeff", proc.stdout + proc.stderr)


class Apply(Case):
    def test_apply_creates_the_env_file_with_a_private_password_and_never_prints_it(self):
        proc = self.run_script(apply=True)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        env_file = self.root / "etc/rastisi/backup/drill-scratch.env"
        self.assertTrue(env_file.is_file())
        self.assertEqual(stat.S_IMODE(env_file.stat().st_mode), 0o600)
        text = env_file.read_text()
        for line in ("PGHOST=127.0.0.1", "PGPORT=5433", "PGUSER=rastisi_drill"):
            self.assertIn(line, text)
        password = "00112233445566778899aabbccddeeff0011223344556677"
        self.assertIn("PGPASSWORD=" + password, text)
        # the password is in the file and in psql's STDIN, and nowhere else
        self.assertNotIn(password, proc.stdout + proc.stderr)
        self.assertNotIn(password, self.log.read_text(), "the password must never appear on a command line")
        self.assertIn(password, self.stdin_log.read_text())
        statement = self.stdin_log.read_text()
        self.assertIn("NOSUPERUSER", statement)
        self.assertIn("CREATEDB", statement)
        self.assertIn("NOCREATEROLE", statement)
        self.assertIn("NOREPLICATION", statement)

    def test_apply_creates_a_separate_cluster_and_never_calls_anything_on_the_live_one(self):
        self.run_script(apply=True)
        calls = self.log.read_text()
        self.assertIn("pg_createcluster 16 scratch --port 5433", calls)
        self.assertNotIn("main", calls)
        self.assertNotIn("5432", calls)
        for forbidden in ("stop", "reload", "drop", "pg_dropcluster"):
            self.assertNotIn(forbidden, calls)

    def test_the_cluster_config_listens_on_loopback_only(self):
        self.run_script(apply=True)
        conf = (self.root / "etc/postgresql/16/scratch/conf.d/rastisi-scratch.conf").read_text()
        self.assertIn("listen_addresses = '127.0.0.1'", conf)


class Guards(Case):
    def refuse(self, *args, expect="", **kw):
        before = self.tree()
        proc = self.run_script(*args, apply=True, **kw)
        self.assertNotEqual(proc.returncode, 0, proc.stdout)
        self.assertIn(expect, proc.stderr)
        self.assertEqual(self.tree(), before)
        self.assertFalse(self.log.exists(), "nothing may be executed when a guard refuses")

    def test_live_port_is_refused(self):
        self.refuse("--port", "5432", expect="different port")

    def test_existing_cluster_of_that_name_is_refused(self):
        self.clusters = "16 scratch 5434 online postgres /var/lib/postgresql/16/scratch /var/log/x"
        self.stubs()
        self.refuse(expect="already exists")

    def test_port_used_by_another_cluster_is_refused(self):
        self.clusters = "16 main 5433 online postgres /var/lib/postgresql/16/main /var/log/x"
        self.stubs()
        self.refuse(expect="already used")

    def test_a_listener_on_the_port_is_refused(self):
        self.listeners = "LISTEN 0 244 127.0.0.1:5433 0.0.0.0:*"
        self.stubs()
        self.refuse(expect="listens")

    def test_an_existing_env_file_is_never_overwritten(self):
        env_file = self.root / "etc/rastisi/backup/drill-scratch.env"
        env_file.parent.mkdir(parents=True)
        env_file.write_text("PGPASSWORD=keep-me-not-real\n")
        self.refuse(expect="never overwritten")
        self.assertEqual(env_file.read_text(), "PGPASSWORD=keep-me-not-real\n")

    def test_missing_server_binaries_are_refused(self):
        shutil.rmtree(str(self.root / "usr/lib/postgresql"))
        self.refuse(expect="server binaries")

    def test_invalid_names_are_refused(self):
        self.refuse("--role", "bad;role", expect="invalid")
        self.refuse("--cluster", "x y", expect="invalid")
        self.refuse("--app-user", "root", expect="invalid")


if __name__ == "__main__":
    unittest.main(verbosity=2)
