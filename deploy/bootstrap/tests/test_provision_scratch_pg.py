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




class AdoptExisting(Case):
    def setUp(self):
        super().setUp()
        self.clusters = "16 main 5432 online postgres /var/lib/postgresql/16/main /var/log/m\n16 scratch 5433 online postgres /var/lib/postgresql/16/scratch /var/log/s"
        self.listeners = "LISTEN 0 244 127.0.0.1:5433 0.0.0.0:*"
        self.stubs()

    def test_adopt_dry_run_changes_nothing(self):
        before = self.tree()
        proc = self.run_script("--adopt-existing")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.tree(), before)
        self.assertFalse(self.log.exists())
        self.assertIn("adopt-existing", proc.stdout)

    def test_adopt_apply_reconciles_role_creates_env_and_wires_backup_conf_without_dropping_cluster(self):
        bconf = self.root / "etc/rastisi/backup-v5.conf"
        bconf.parent.mkdir(parents=True, exist_ok=True)
        bconf.write_text("[backup]\nenv_file = /etc/rastisi/rc-20261111.env\n", encoding="utf-8")

        proc = self.run_script("--adopt-existing", apply=True)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        calls = self.log.read_text()
        self.assertNotIn("pg_createcluster", calls)
        self.assertNotIn("pg_dropcluster", calls)
        self.assertNotIn("restart", calls)
        self.assertNotIn("5432", calls)
        env_file = self.root / "etc/rastisi/backup/drill-scratch.env"
        self.assertTrue(env_file.is_file())
        self.assertEqual(stat.S_IMODE(env_file.stat().st_mode), 0o600)
        pw = "00112233445566778899aabbccddeeff0011223344556677"
        self.assertIn("PGPASSWORD=" + pw, env_file.read_text())
        self.assertNotIn(pw, proc.stdout + proc.stderr)
        self.assertIn("NOSUPERUSER", self.stdin_log.read_text())
        self.assertIn("RAISE EXCEPTION", self.stdin_log.read_text())
        self.assertIn("drill_admin_env_file = /etc/rastisi/backup/drill-scratch.env", bconf.read_text())

    def test_adopt_preserves_existing_env_file_and_existing_backup_conf_setting(self):
        env_file = self.root / "etc/rastisi/backup/custom-scratch.env"
        env_file.parent.mkdir(parents=True, exist_ok=True)
        env_file.write_text("PGHOST=127.0.0.1\nPGPORT=5433\nPGUSER=rastisi_drill\nPGPASSWORD=existing\n", encoding="utf-8")
        env_file.chmod(0o600)
        bconf = self.root / "etc/rastisi/backup-v5.conf"
        bconf.write_text("[backup]\ndrill_admin_env_file = /etc/rastisi/backup/custom-scratch.env\n", encoding="utf-8")

        proc = self.run_script("--adopt-existing", apply=True)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("PGPASSWORD=existing", env_file.read_text())
        self.assertIn("custom-scratch.env", bconf.read_text())
        self.assertFalse(self.stdin_log.exists(), "must not overwrite role password when env file already exists")

    def test_adopt_starts_offline_scratch_cluster(self):
        self.clusters = "16 main 5432 online postgres /var/lib/postgresql/16/main /var/log/m\n16 scratch 5433 down postgres /var/lib/postgresql/16/scratch /var/log/s"
        self.listeners = ""
        self.stubs()
        proc = self.run_script("--adopt-existing", apply=True)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("pg_ctlcluster 16 scratch start", self.log.read_text())

    def test_adopt_refuses_non_loopback_listener(self):
        self.listeners = "LISTEN 0 244 0.0.0.0:5433 0.0.0.0:*"
        self.stubs()
        proc = self.run_script("--adopt-existing", apply=True)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("non-loopback", proc.stderr)

    def test_adopt_refuses_missing_cluster(self):
        self.clusters = "16 main 5432 online postgres /var/lib/postgresql/16/main /var/log/m"
        self.stubs()
        proc = self.run_script("--adopt-existing", apply=True)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("does not exist", proc.stderr)




class VerificationAndSafetyGuards(Case):
    """Regression tests for shell-scoping of the runuser round-trip, loopback/listen_addresses checks, post-start listeners, and [backup] INI parsing."""

    def setup_verifying_stubs(
        self,
        *,
        server_info="2026-12-12 10:00:00+00|5433|127.0.0.1|127.0.0.1|false,true",
        readback_val="42",
        post_start_listeners=None,
    ):
        self.psql_log = self.tmp / "psql-verify.log"
        self.runuser_count_log = self.tmp / "runuser-verify-count.log"
        self.started_flag = self.tmp / "cluster-started"
        log = str(self.log)

        # pg_ctlcluster records call and marks cluster started
        self.stub("pg_ctlcluster", f'printf "pg_ctlcluster %s\n" "$*" >> "{log}"\ntouch "{self.started_flag}"\n')
        self.stub("pg_createcluster", f'printf "pg_createcluster %s\n" "$*" >> "{log}"\n')
        self.stub("pg_lsclusters", f'cat <<"EOF"\n{self.clusters}\nEOF\n')
        if post_start_listeners is not None:
            self.stub("ss", f'if [ -f "{self.started_flag}" ]; then\ncat <<"EOF"\n{post_start_listeners}\nEOF\nelse\ncat <<"EOF"\n{self.listeners}\nEOF\nfi\n')
        else:
            self.stub("ss", f'cat <<"EOF"\n{self.listeners}\nEOF\n')
        self.stub("openssl", 'echo 00112233445566778899aabbccddeeff0011223344556677\n')

        # Real-execution stub for runuser:
        # - For postgres: captures stdin SQL as before.
        # - For rastisi -- bash -s ...: actually executes bash -s with RASTISI_INSIDE_RUNUSER=rastisi so any psql outside runuser fails!
        self.stub("runuser", f"""
printf "runuser %s\n" "$*" >> "{log}"
user="$2"
shift 3
if [ "$user" = "postgres" ]; then
  cat > "{self.stdin_log}"
  exit 0
fi
printf "verify_session %s\n" "$user" >> "{self.runuser_count_log}"
RASTISI_INSIDE_RUNUSER="$user" "$@"
""")

        # Stub psql: FAILS if called outside RASTISI_INSIDE_RUNUSER=rastisi or without sourced PGHOST/PGPORT/PGUSER/PGPASSWORD
        self.stub("psql", f"""
if [ "${{RASTISI_INSIDE_RUNUSER:-}}" != "rastisi" ]; then
  echo "ERROR: psql executed OUTSIDE runuser -u rastisi!" >&2
  exit 99
fi
if [ -z "${{PGHOST:-}}" ] || [ -z "${{PGPORT:-}}" ] || [ -z "${{PGUSER:-}}" ] || [ -z "${{PGPASSWORD:-}}" ]; then
  echo "ERROR: psql executed without sourced scratch credentials!" >&2
  exit 98
fi
printf "inside=%s host=%s port=%s user=%s args=%s\n" "$RASTISI_INSIDE_RUNUSER" "$PGHOST" "$PGPORT" "$PGUSER" "$*" >> "{self.psql_log}"
case "$*" in
  *inet_server_addr*) echo "{server_info}" ;;
  *"SELECT id FROM _probe"*) echo "{readback_val}" ;;
  *) ;;
esac
""")

    def test_full_round_trip_executes_inside_single_runuser_session_with_no_password_leak(self):
        self.clusters = "16 main 5432 online postgres /var/lib/postgresql/16/main /var/log/m\n16 scratch 5433 online postgres /var/lib/postgresql/16/scratch /var/log/s"
        self.listeners = "LISTEN 0 244 127.0.0.1:5433 0.0.0.0:*"
        self.setup_verifying_stubs()

        proc = self.run_script("--adopt-existing", apply=True, env={"RASTISI_FORCE_VERIFY": "1"})
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        # Exactly ONE runuser verification session for rastisi
        sessions = self.runuser_count_log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(sessions, ["verify_session rastisi"])
        # All 5 psql invocations ran inside that session with sourced credentials
        psql_calls = self.psql_log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(psql_calls), 5, psql_calls)
        self.assertIn("inet_server_addr", psql_calls[0])
        self.assertIn("CREATE DATABASE", psql_calls[1])
        self.assertIn("INSERT INTO _probe VALUES (42)", psql_calls[2])
        self.assertIn("SELECT id FROM _probe", psql_calls[3])
        self.assertIn("DROP DATABASE", psql_calls[4])
        pw = "00112233445566778899aabbccddeeff0011223344556677"
        for text in (proc.stdout, proc.stderr, self.log.read_text(), self.psql_log.read_text()):
            self.assertNotIn(pw, text)

    def test_verification_refuses_non_loopback_inet_server_addr(self):
        self.clusters = "16 main 5432 online postgres /var/lib/postgresql/16/main /var/log/m\n16 scratch 5433 online postgres /var/lib/postgresql/16/scratch /var/log/s"
        self.listeners = "LISTEN 0 244 127.0.0.1:5433 0.0.0.0:*"
        self.setup_verifying_stubs(server_info="2026-12-12 10:00:00+00|5433|10.0.0.5|127.0.0.1|false,true")
        proc = self.run_script("--adopt-existing", apply=True, env={"RASTISI_FORCE_VERIFY": "1"})
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("inet_server_addr() must be loopback", proc.stderr)

    def test_verification_refuses_wildcard_listen_addresses(self):
        self.clusters = "16 main 5432 online postgres /var/lib/postgresql/16/main /var/log/m\n16 scratch 5433 online postgres /var/lib/postgresql/16/scratch /var/log/s"
        self.listeners = "LISTEN 0 244 127.0.0.1:5433 0.0.0.0:*"
        self.setup_verifying_stubs(server_info="2026-12-12 10:00:00+00|5433|127.0.0.1|*|false,true")
        proc = self.run_script("--adopt-existing", apply=True, env={"RASTISI_FORCE_VERIFY": "1"})
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("listen_addresses must be strictly", proc.stderr)

    def test_verification_refuses_wrong_probe_readback(self):
        self.clusters = "16 main 5432 online postgres /var/lib/postgresql/16/main /var/log/m\n16 scratch 5433 online postgres /var/lib/postgresql/16/scratch /var/log/s"
        self.listeners = "LISTEN 0 244 127.0.0.1:5433 0.0.0.0:*"
        self.setup_verifying_stubs(readback_val="0")
        proc = self.run_script("--adopt-existing", apply=True, env={"RASTISI_FORCE_VERIFY": "1"})
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("probe table readback expected 42", proc.stderr)

    def test_adopt_rechecks_listeners_after_starting_stopped_cluster(self):
        self.clusters = "16 main 5432 online postgres /var/lib/postgresql/16/main /var/log/m\n16 scratch 5433 down postgres /var/lib/postgresql/16/scratch /var/log/s"
        self.listeners = ""
        self.setup_verifying_stubs(post_start_listeners="LISTEN 0 244 0.0.0.0:5433 0.0.0.0:*")
        proc = self.run_script("--adopt-existing", apply=True, env={"RASTISI_FORCE_VERIFY": "1"})
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("post-start", proc.stderr)
        self.assertIn("non-loopback listener", proc.stderr)

    def test_adopt_refuses_unsafe_existing_scratch_conf_instead_of_keeping_it(self):
        self.clusters = "16 main 5432 online postgres /var/lib/postgresql/16/main /var/log/m\n16 scratch 5433 online postgres /var/lib/postgresql/16/scratch /var/log/s"
        self.listeners = "LISTEN 0 244 127.0.0.1:5433 0.0.0.0:*"
        self.setup_verifying_stubs()
        bad_conf = self.root / "etc/postgresql/16/scratch/conf.d/rastisi-scratch.conf"
        bad_conf.parent.mkdir(parents=True, exist_ok=True)
        bad_conf.write_text("listen_addresses = '*'\n", encoding="utf-8")
        proc = self.run_script("--adopt-existing", apply=True)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("does not strictly restrict listen_addresses", proc.stderr)

    def test_backup_conf_respects_section_and_verifies_configured_custom_env_file(self):
        self.clusters = "16 main 5432 online postgres /var/lib/postgresql/16/main /var/log/m\n16 scratch 5433 online postgres /var/lib/postgresql/16/scratch /var/log/s"
        self.listeners = "LISTEN 0 244 127.0.0.1:5433 0.0.0.0:*"
        self.setup_verifying_stubs()
        custom_env = self.root / "etc/rastisi/backup/custom-scratch.env"
        custom_env.parent.mkdir(parents=True, exist_ok=True)
        custom_env.write_text("PGHOST=127.0.0.1\nPGPORT=5433\nPGUSER=custom_drill\nPGPASSWORD=custom-secret\n", encoding="utf-8")
        custom_env.chmod(0o600)
        bconf = self.root / "etc/rastisi/backup-v5.conf"
        bconf.write_text("[other]\ndrill_admin_env_file = /tmp/wrong.env\n[backup]\ndrill_admin_env_file = /etc/rastisi/backup/custom-scratch.env\n", encoding="utf-8")

        proc = self.run_script("--adopt-existing", apply=True, env={"RASTISI_FORCE_VERIFY": "1"})
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        # Must NOT create default drill-scratch.env; must verify using custom_drill from custom-scratch.env
        self.assertFalse((self.root / "etc/rastisi/backup/drill-scratch.env").exists())
        self.assertIn("user=custom_drill", self.psql_log.read_text(encoding="utf-8"))
        self.assertNotIn("custom-secret", proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
