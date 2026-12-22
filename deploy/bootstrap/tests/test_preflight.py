"""The consolidated preflight against a fake host tree with stub binaries (psql, restic, systemctl, pg_dump ...).

It must be read-only, must never print a secret, and must say BLOCKED for every condition the handover lists as unresolved.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "deploy" / "bootstrap"))
import preflight as P  # noqa: E402

SECRET = "S3cr3t-NOT-REAL-9f8e7d"
ACTIVE = "96b599604e87" + "c60f8e43aa48a63b73d4f4662b8d"[:28]
LIVE_START = "2026-12-01 03:00:00+00"
SCRATCH_START = "2026-12-05 11:30:00+00"


def write(path: Path, text: str, mode: int = 0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(mode)


class FakeHost(unittest.TestCase):
    live_size = 800 * 1024 * 1024

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="preflight-"))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.root = self.tmp / "host"
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        import pwd

        self.me = pwd.getpwuid(os.getuid()).pw_name          # never depend on $USER being set
        saved = P.RESERVE_PERCENT
        P.RESERVE_PERCENT = 1.0                               # a shared CI runner may be fairly full; the maths is tested explicitly
        self.addCleanup(setattr, P, "RESERVE_PERCENT", saved)
        self.build()

    # -------------------------------------------------------------------------------------------------------------- stubs
    def stub(self, name: str, script: str):
        path = self.bin / name
        path.write_text("#!/bin/sh\n" + script, encoding="utf-8")
        path.chmod(0o755)

    def build_stubs(self, *, scratch_same_cluster=False, scratch_super=False, db_fails=False, engine_pid=None, timer_enabled=False, app_active=True):
        live = "%d|16.13|%s|5432" % (self.live_size, LIVE_START)
        scratch = "16.13|%s|%s|%s,true" % (LIVE_START if scratch_same_cluster else SCRATCH_START, "5432" if scratch_same_cluster else "5433", "true" if scratch_super else "false")
        self.stub("psql", '''
case "$PGPORT" in
  5432) %s ;;
  5433) echo '%s' ;;
  *) echo "psql: connection refused" >&2; exit 2 ;;
esac
''' % ('echo "psql: FATAL: password authentication failed for user" >&2; exit 2' if db_fails else "echo '%s'" % live, scratch))
        for tool in ("pg_dump", "pg_restore"):
            self.stub(tool, 'echo "%s (PostgreSQL) 16.13"\n' % tool)
        # psql also answers --version
        self.stub("psql", 'if [ "$1" = "--version" ]; then echo "psql (PostgreSQL) 16.13"; exit 0; fi\n' + (self.bin / "psql").read_text().split("\n", 1)[1])
        self.stub("restic", 'echo "restic 0.16.4 compiled with go1.22 on linux/amd64"\n')
        self.stub("systemctl", '''
case "$1" in
  is-active) %s ;;
  is-enabled) %s ;;
  *) exit 1 ;;
esac
''' % ('echo active' if app_active else 'echo inactive; exit 3', 'echo enabled' if timer_enabled else 'echo disabled; exit 1'))
        self.stub("timedatectl", 'echo yes\n')
        self.stub("sudo", 'exit 1\n')

    # ----------------------------------------------------------------------------------------------------------- the host
    def build(self, **stub_kw):
        r = self.root
        write(r / "etc/rastisi/rc-20261111.env", "DJANGO_SECRET_KEY=%s\nDATABASE_URL=postgresql://appuser:%s@127.0.0.1:5432/rastisi_rc\n" % (SECRET, SECRET), 0o644)
        write(r / "etc/rastisi/deploy.conf", "[rastisi]\nbase_dir = /srv/rastisi\napp_user = rastisi\nservice = rastisi-rc-20261111.service\nenv_file = /etc/rastisi/rc-20261111.env\nport = 18082\nbackup_mode = laptop\n", 0o644)
        write(r / "etc/rastisi/backup-v5.conf", "\n".join([
            "[backup]", "env_file = /etc/rastisi/rc-20261111.env", "state_dir = /var/lib/rastisi-backup-v5/state", "media_root = /srv/rastisi/shared",
            "restic_repository = /var/lib/rastisi-backup-v5/repository", "restic_password_file = /var/lib/rastisi-backup-v5/private/password",
            "config_files = /etc/rastisi/rc-20261111.env", "check_read_data_subset = 100%",
            "drill_admin_env_file = /etc/rastisi/backup/drill-scratch.env", ""]), 0o644)
        write(r / "etc/rastisi/backup/drill-scratch.env", "PGHOST=127.0.0.1\nPGPORT=5433\nPGUSER=rastisi_drill\nPGPASSWORD=%s\n" % SECRET, 0o600)
        write(r / "var/lib/rastisi-backup-v5/private/password", SECRET, 0o600)
        (r / "var/lib/rastisi-backup-v5/repository/keys").mkdir(parents=True)
        write(r / "var/lib/rastisi-backup-v5/repository/config", "x")
        write(r / "var/lib/rastisi-backup-v5/repository/data/aa", "x" * (50 * 1024 * 1024))
        (r / "var/lib/rastisi-backup-v5/state").mkdir(parents=True)
        write(r / "var/lib/rastisi-backup-v5/state/last_backup.json", json.dumps({"verified": True, "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 3600))}))
        (r / "var/lib/rastisi-backup-v5/tmp").mkdir()
        write(r / "srv/rastisi/shared/media/a.jpg", "m" * (100 * 1024 * 1024))
        (r / "srv/rastisi/releases/20261208T000000Z-96b599604e87/app").mkdir(parents=True)
        (r / "srv/rastisi/current").symlink_to("releases/20261208T000000Z-96b599604e87")
        write(r / "srv/rastisi/state/active.json", json.dumps({"current": "20261208T000000Z-96b599604e87", "sha": ACTIVE, "previous": "legacy-aaaaaaaaaaaa", "rollback_safe_to_previous": True}))
        write(r / "srv/rastisi/state/history.jsonl", "{}\n")
        write(r / "srv/rastisi/state/deploy.lock", "")
        lib = r / "usr/local/lib/rastisi"
        write(lib / "TOOLING_VERSION", "5-resumable-offline-review-cancel\n")
        write(lib / "rastisi_gate.py", "# gate\n")
        write(r / "usr/local/lib/rastisi-backup/rastisi_backup.py", "# backup\n")
        self.build_stubs(**stub_kw)

    def args(self, *extra):
        return P.build_parser().parse_args(
            ["--root", str(self.root), "--app-user", self.me, "--no-github", "--proc-root", str(self.tmp / "proc"), "--source", str(REPO),
             "--size-budget-seconds", "30"] + list(extra))

    def run_pf(self, *extra):
        old = os.environ["PATH"]
        os.environ["PATH"] = "%s:%s" % (self.bin, old)
        try:
            return P.run_all(self.args(*extra))
        finally:
            os.environ["PATH"] = old

    def status(self, report, cid):
        found = [r for r in report["results"] if r["id"] == cid]
        self.assertTrue(found, "no check %s in %s" % (cid, [r["id"] for r in report["results"]]))
        return found[0]["status"]


class HealthyHost(FakeHost):
    def test_a_correctly_prepared_host_has_no_failures_only_the_expected_findings(self):
        # the host in the handover: scratch cluster provisioned, laptop mode, nothing from the new tooling installed yet
        report = self.run_pf()
        failures = [(r["id"], r["message"]) for r in report["results"] if r["status"] == P.FAIL]
        self.assertEqual(failures, [], failures)
        self.assertIn(report["verdict"], ("READY", "READY_WITH_WARNINGS"))
        self.assertEqual(report["active_sha"], ACTIVE)
        self.assertEqual(self.status(report, "active.json"), P.PASS)
        self.assertEqual(self.status(report, "scratch.independence"), P.PASS)
        self.assertEqual(self.status(report, "scratch.role"), P.PASS)
        self.assertEqual(self.status(report, "deploy.lock"), P.PASS)
        self.assertEqual(self.status(report, "restic.integrity"), P.PASS)

    def test_no_secret_value_ever_appears_in_the_output_or_json(self):
        report = self.run_pf()
        text = P.render(report) + json.dumps(report)
        self.assertNotIn(SECRET, text)
        for forbidden in ("postgresql://appuser", "DJANGO_SECRET_KEY", "PGPASSWORD="):
            self.assertNotIn(forbidden, text)

    def test_the_preflight_changes_nothing_on_the_host(self):
        def tree():
            out = {}
            for p in sorted(self.root.rglob("*")):
                info = p.lstat()
                out[str(p.relative_to(self.root))] = (info.st_mode, info.st_size, int(info.st_mtime_ns))
            return out
        before = tree()
        self.run_pf()
        self.assertEqual(tree(), before)

    def test_missing_evidence_before_the_first_v5_backup_is_a_warning_not_a_block(self):
        report = self.run_pf()
        self.assertIn(self.status(report, "backup.release-evidence"), (P.WARN, P.SKIP))

    def test_the_expected_active_prefix_is_enforced(self):
        report = self.run_pf("--expect-active-prefix", "ffffffffffff")
        self.assertEqual(self.status(report, "active.json"), P.FAIL)
        self.assertEqual(report["verdict"], "BLOCKED")


class BlockingConditions(FakeHost):
    def test_a_deployment_holding_the_lock_blocks(self):
        import fcntl

        fd = os.open(str(self.root / "srv/rastisi/state/deploy.lock"), os.O_RDONLY)
        fcntl.flock(fd, fcntl.LOCK_EX)
        self.addCleanup(os.close, fd)
        report = self.run_pf()
        self.assertEqual(self.status(report, "deploy.lock"), P.FAIL)
        self.assertEqual(report["verdict"], "BLOCKED")

    def test_an_incident_or_in_progress_marker_blocks(self):
        for marker in ("INCIDENT", "in_progress.json"):
            write(self.root / "srv/rastisi/state" / marker, "{}")
            report = self.run_pf()
            self.assertEqual(self.status(report, "marker." + marker), P.FAIL, marker)
            (self.root / "srv/rastisi/state" / marker).unlink()

    def test_a_running_release_engine_blocks(self):
        proc = self.tmp / "proc" / "4242"
        proc.mkdir(parents=True)
        (proc / "cmdline").write_bytes(b"python3\0/usr/local/lib/rastisi/rastisi_release.py\0activate\0")
        report = self.run_pf()
        self.assertEqual(self.status(report, "running-engines"), P.FAIL)

    def test_active_json_without_a_valid_sha_blocks(self):
        write(self.root / "srv/rastisi/state/active.json", json.dumps({"current": "x", "sha": "abc"}))
        report = self.run_pf()
        self.assertEqual(self.status(report, "active.json"), P.FAIL)

    def test_current_symlink_disagreeing_with_active_json_blocks(self):
        (self.root / "srv/rastisi/current").unlink()
        (self.root / "srv/rastisi/releases/other").mkdir()
        (self.root / "srv/rastisi/current").symlink_to("releases/other")
        report = self.run_pf()
        self.assertEqual(self.status(report, "current-link"), P.FAIL)

    def test_both_backup_conf_files_present_blocks(self):
        write(self.root / "etc/rastisi/backup.conf", "[backup]\n")
        report = self.run_pf()
        self.assertEqual(self.status(report, "backup.conf.ambiguity"), P.FAIL)

    def test_a_partial_restic_subset_blocks(self):
        conf = self.root / "etc/rastisi/backup-v5.conf"
        conf.write_text(conf.read_text().replace("check_read_data_subset = 100%", "check_read_data_subset = 5%"))
        self.assertEqual(self.status(self.run_pf(), "restic.integrity"), P.FAIL)

    def test_failure_markers_block(self):
        write(self.root / "var/lib/rastisi-backup-v5/state/RESTORE_DRILL_FAILED", "x")
        self.assertEqual(self.status(self.run_pf(), "backup.markers"), P.FAIL)

    def test_missing_restic_repository_blocks(self):
        shutil.rmtree(str(self.root / "var/lib/rastisi-backup-v5/repository"))
        self.assertEqual(self.status(self.run_pf(), "restic.repository"), P.FAIL)

    def test_loose_password_file_permissions_block(self):
        (self.root / "var/lib/rastisi-backup-v5/private/password").chmod(0o644)
        self.assertEqual(self.status(self.run_pf(), "restic.password-file"), P.FAIL)

    def test_service_not_active_blocks(self):
        self.build_stubs(app_active=False)
        self.assertEqual(self.status(self.run_pf(), "service.app"), P.FAIL)

    def test_an_enabled_backup_timer_is_surfaced(self):
        self.build_stubs(timer_enabled=True)
        report = self.run_pf()
        self.assertEqual(self.status(report, "timer.rastisi-backup.timer"), P.WARN)


class ScratchReadiness(FakeHost):
    def test_no_scratch_configuration_blocks(self):
        conf = self.root / "etc/rastisi/backup-v5.conf"
        conf.write_text(conf.read_text().replace("drill_admin_env_file = /etc/rastisi/backup/drill-scratch.env\n", ""))
        report = self.run_pf()
        self.assertEqual(self.status(report, "scratch.config"), P.FAIL)
        self.assertEqual(report["verdict"], "BLOCKED")

    def test_scratch_env_file_that_does_not_exist_blocks(self):
        (self.root / "etc/rastisi/backup/drill-scratch.env").unlink()
        self.assertEqual(self.status(self.run_pf(), "scratch.config"), P.FAIL)

    def test_scratch_env_file_with_loose_permissions_blocks(self):
        (self.root / "etc/rastisi/backup/drill-scratch.env").chmod(0o644)
        self.assertEqual(self.status(self.run_pf(), "scratch.config"), P.FAIL)

    def test_scratch_without_an_explicit_port_blocks(self):
        write(self.root / "etc/rastisi/backup/drill-scratch.env", "PGHOST=127.0.0.1\nPGUSER=rastisi_drill\nPGPASSWORD=x\n", 0o600)
        self.assertEqual(self.status(self.run_pf(), "scratch.config"), P.FAIL)

    def test_scratch_on_the_live_port_blocks(self):
        write(self.root / "etc/rastisi/backup/drill-scratch.env", "PGHOST=localhost\nPGPORT=5432\nPGUSER=rastisi_drill\nPGPASSWORD=x\n", 0o600)
        self.assertEqual(self.status(self.run_pf(), "scratch.independence"), P.FAIL)

    def test_scratch_using_the_application_role_blocks(self):
        write(self.root / "etc/rastisi/backup/drill-scratch.env", "PGHOST=127.0.0.1\nPGPORT=5433\nPGUSER=appuser\nPGPASSWORD=x\n", 0o600)
        self.assertEqual(self.status(self.run_pf(), "scratch.independence"), P.FAIL)

    def test_a_scratch_server_that_is_secretly_the_live_cluster_blocks(self):
        self.build_stubs(scratch_same_cluster=True)
        self.assertEqual(self.status(self.run_pf(), "scratch.independence"), P.FAIL)

    def test_a_superuser_drill_role_blocks(self):
        self.build_stubs(scratch_super=True)
        self.assertEqual(self.status(self.run_pf(), "scratch.role"), P.FAIL)


class StorageMath(FakeHost):
    def test_enough_space_passes_and_reports_headroom(self):
        report = self.run_pf()
        reqs = [r for r in report["results"] if r["id"].startswith("storage.requirement")]
        self.assertTrue(reqs)
        for r in reqs:
            self.assertIn("headroom", r["data"])

    def test_a_huge_database_makes_the_requirement_fail(self):
        self.live_size = 10 ** 15                       # a petabyte: certainly more than any test volume has free
        self.build_stubs()
        report = self.run_pf()
        self.assertTrue(any(r["status"] == P.FAIL for r in report["results"] if r["id"].startswith("storage.requirement")))
        self.assertEqual(report["verdict"], "BLOCKED")

    def test_without_database_size_capacity_is_not_claimed(self):
        report = self.run_pf("--no-db")
        self.assertEqual(self.status(report, "storage.requirement"), P.WARN)

    def test_a_database_that_cannot_be_queried_blocks(self):
        self.build_stubs(db_fails=True)
        self.assertEqual(self.status(self.run_pf(), "database.size"), P.FAIL)

    def test_the_requirement_formula_matches_the_backup_tool(self):
        # backup tool: scratch needs 2*dump + media + 32 MiB, repository growth dump + media (worst case, no deduplication)
        src = (REPO / "deploy/backup/rastisi_backup.py").read_text()
        self.assertIn("computed_req = int((size * 2) + media_bytes + (32 * 1024 * 1024))", src)
        self.assertIn("check_disk_space(conf, repo_local, required_bytes=int(size + media_bytes), label=\"repository\")", src)
        # and the preflight uses the same numbers
        pf = (REPO / "deploy/bootstrap/preflight.py").read_text()
        self.assertIn("need_repo = dump_estimate + media_bytes", pf)
        self.assertIn("need_tmp = 2 * dump_estimate + media_bytes + 32 * MIB", pf)


class SudoScope(FakeHost):
    """Model sudo policy listing separately for web, worker and target accounts."""

    BRIDGE = "/usr/bin/python3 -I /usr/local/lib/rastisi/rastisi_gate_local.py"
    BACKUP = "/usr/bin/python3 -I /usr/local/lib/rastisi/ops_backup_bridge.py"

    def sudo_allowing(self, *allowed, web=False):
        commands = ["rastisi-ops rastisi-deploy " + a for a in allowed]
        commands.append("rastisi-ops " + self.me + " " + self.BACKUP)
        if web:
            commands.append(self.me + " rastisi-deploy " + self.BRIDGE)
        cases = "\n".join('  "%s") exit 0 ;;' % a for a in commands)
        self.stub("sudo", 'shift 3\ncaller="$1"; shift 2\ntarget="$1"; shift\ncase "$caller $target $*" in\n%s\n  *) exit 1 ;;\nesac\n' % cases)

    def post(self):
        return self.run_pf("--stage", "post")

    def test_exact_bridges_only_pass(self):
        self.sudo_allowing(self.BRIDGE)
        report = self.post()
        self.assertEqual(self.status(report, "worker.sudo-bridge"), P.PASS)
        self.assertEqual(self.status(report, "worker.backup-bridge"), P.PASS)
        self.assertEqual(self.status(report, "worker.web-denied"), P.PASS)
        self.assertEqual(self.status(report, "worker.sudo-scope"), P.PASS)

    def test_web_permission_blocks_even_if_worker_is_allowed(self):
        self.sudo_allowing(self.BRIDGE, web=True)
        self.assertEqual(self.status(self.post(), "worker.web-denied"), P.FAIL)

    def test_no_release_rule_fails(self):
        self.sudo_allowing()
        self.assertEqual(self.status(self.post(), "worker.sudo-bridge"), P.FAIL)

    def test_extra_arguments_fail(self):
        self.sudo_allowing(self.BRIDGE, self.BRIDGE + " version")
        self.assertEqual(self.status(self.post(), "worker.sudo-scope"), P.FAIL)

    def test_release_engine_direct_access_fails(self):
        self.sudo_allowing(self.BRIDGE, "/usr/bin/python3 /usr/local/lib/rastisi/rastisi_release.py activate")
        self.assertEqual(self.status(self.post(), "worker.sudo-scope"), P.FAIL)

    def test_shell_access_fails(self):
        self.sudo_allowing(self.BRIDGE, "/bin/sh -c id")
        self.assertEqual(self.status(self.post(), "worker.sudo-scope"), P.FAIL)

    def test_blanket_rule_fails(self):
        self.stub("sudo", "exit 0\n")
        self.assertEqual(self.status(self.post(), "worker.sudo-scope"), P.FAIL)


class Stages(FakeHost):
    def test_post_stage_requires_the_worker_prerequisites(self):
        report = self.run_pf("--stage", "post")
        self.assertEqual(report["verdict"], "BLOCKED")
        self.assertEqual(self.status(report, "worker.runtime-dir"), P.FAIL)
        self.assertEqual(self.status(report, "worker.env-file"), P.FAIL)
        self.assertEqual(self.status(report, "worker.sudo-bridge"), P.FAIL)

    def test_exit_codes_follow_the_verdict(self):
        report = self.run_pf()
        self.assertIn(report["verdict"], ("READY", "READY_WITH_WARNINGS"), [(r["id"], r["message"]) for r in report["results"] if r["status"] == P.FAIL])
        env = dict(os.environ, PATH="%s:%s" % (self.bin, os.environ["PATH"]))
        proc = subprocess.run([sys.executable, str(REPO / "deploy/bootstrap/preflight.py"), "--root", str(self.tmp / "nothing"), "--no-github", "--no-db"],
                              capture_output=True, text=True, env=env)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("VERDICT: BLOCKED", proc.stdout)


class OwnerSignerOrigin(FakeHost):
    """Regression tests for RASTISI_OWNER_AUTH_ORIGIN / RASTISI_OWNER_AUTH_RP_ID and staging-marker enforcement."""

    def write_signer_env(self, text: str):
        write(self.root / "etc/rastisi/owner-signer.env", text, 0o640)

    def mark_isolated_staging(self, mode: int = 0o640):
        env_path = self.root / "etc/rastisi/rc-20261111.env"
        current = env_path.read_text(encoding="utf-8")
        write(env_path, current + "RASTISI_STAGING_ISOLATED=1\n", mode)

    def test_production_default_accepts_example_env_file(self):
        example = (REPO / "deploy/bootstrap/examples/owner-signer.env.example").read_text(encoding="utf-8")
        self.write_signer_env(example)
        report = self.run_pf("--stage", "post")
        self.assertEqual(self.status(report, "owner-signer.origin"), P.PASS)

    def test_production_default_rejects_legacy_mismatched_var_names(self):
        self.write_signer_env(
            "RASTISI_OWNER_ORIGIN=https://platformadmins.rastisi.ir\n"
            "RASTISI_OWNER_RP_ID=platformadmins.rastisi.ir\n"
        )
        report = self.run_pf("--stage", "post")
        self.assertEqual(self.status(report, "owner-signer.origin"), P.FAIL)

    def test_production_default_rejects_non_production_origin_without_override(self):
        self.write_signer_env(
            "RASTISI_OWNER_AUTH_ORIGIN=https://staging-admin.rastisi.local\n"
            "RASTISI_OWNER_AUTH_RP_ID=staging-admin.rastisi.local\n"
        )
        report = self.run_pf("--stage", "post")
        self.assertEqual(self.status(report, "owner-signer.origin"), P.FAIL)

    def test_production_cannot_bypass_origin_check_with_cli_overrides(self):
        self.write_signer_env(
            "RASTISI_OWNER_AUTH_ORIGIN=https://staging-admin.rastisi.local\n"
            "RASTISI_OWNER_AUTH_RP_ID=staging-admin.rastisi.local\n"
        )
        report = self.run_pf(
            "--stage", "post",
            "--expect-owner-origin", "https://staging-admin.rastisi.local",
            "--expect-owner-rp-id", "staging-admin.rastisi.local",
        )
        self.assertEqual(self.status(report, "owner-signer.origin"), P.FAIL)

    def test_production_sentinel_blocks_staging_override_even_with_env_marker(self):
        self.mark_isolated_staging()
        write(self.root / "etc/rastisi/PRODUCTION_HOST", "1\n", 0o644)
        self.write_signer_env(
            "RASTISI_OWNER_AUTH_ORIGIN=https://staging-admin.rastisi.local\n"
            "RASTISI_OWNER_AUTH_RP_ID=staging-admin.rastisi.local\n"
        )
        report = self.run_pf(
            "--stage", "post",
            "--expect-owner-origin", "https://staging-admin.rastisi.local",
            "--expect-owner-rp-id", "staging-admin.rastisi.local",
        )
        self.assertEqual(self.status(report, "owner-signer.origin"), P.FAIL)

    def test_group_writable_staging_marker_is_rejected(self):
        self.mark_isolated_staging(mode=0o660)
        self.write_signer_env(
            "RASTISI_OWNER_AUTH_ORIGIN=https://staging-admin.rastisi.local\n"
            "RASTISI_OWNER_AUTH_RP_ID=staging-admin.rastisi.local\n"
        )
        report = self.run_pf(
            "--stage", "post",
            "--expect-owner-origin", "https://staging-admin.rastisi.local",
            "--expect-owner-rp-id", "staging-admin.rastisi.local",
        )
        self.assertEqual(self.status(report, "owner-signer.origin"), P.FAIL)

    def test_production_default_rejects_http_origin(self):
        self.write_signer_env(
            "RASTISI_OWNER_AUTH_ORIGIN=http://platformadmins.rastisi.ir\n"
            "RASTISI_OWNER_AUTH_RP_ID=platformadmins.rastisi.ir\n"
        )
        report = self.run_pf("--stage", "post")
        self.assertEqual(self.status(report, "owner-signer.origin"), P.FAIL)

    def test_staging_override_passes_only_with_verified_isolated_staging_marker(self):
        self.mark_isolated_staging()
        self.write_signer_env(
            "RASTISI_OWNER_AUTH_ORIGIN=https://staging-admin.rastisi.local\n"
            "RASTISI_OWNER_AUTH_RP_ID=staging-admin.rastisi.local\n"
        )
        report = self.run_pf(
            "--stage", "post",
            "--expect-owner-origin", "https://staging-admin.rastisi.local",
            "--expect-owner-rp-id", "staging-admin.rastisi.local",
        )
        self.assertEqual(self.status(report, "owner-signer.origin"), P.PASS)

    def test_staging_override_passes_with_parent_rp_id_suffix(self):
        self.mark_isolated_staging()
        self.write_signer_env(
            "RASTISI_OWNER_AUTH_ORIGIN=https://admin.staging.rastisi.local\n"
            "RASTISI_OWNER_AUTH_RP_ID=staging.rastisi.local\n"
        )
        report = self.run_pf(
            "--stage", "post",
            "--expect-owner-origin", "https://admin.staging.rastisi.local",
            "--expect-owner-rp-id", "staging.rastisi.local",
        )
        self.assertEqual(self.status(report, "owner-signer.origin"), P.PASS)

    def test_staging_override_still_rejects_http_origin(self):
        self.mark_isolated_staging()
        self.write_signer_env(
            "RASTISI_OWNER_AUTH_ORIGIN=http://staging-admin.rastisi.local\n"
            "RASTISI_OWNER_AUTH_RP_ID=staging-admin.rastisi.local\n"
        )
        report = self.run_pf(
            "--stage", "post",
            "--expect-owner-origin", "http://staging-admin.rastisi.local",
            "--expect-owner-rp-id", "staging-admin.rastisi.local",
        )
        self.assertEqual(self.status(report, "owner-signer.origin"), P.FAIL)

    def test_staging_override_rejects_mismatched_rp_id_or_path(self):
        self.mark_isolated_staging()
        self.write_signer_env(
            "RASTISI_OWNER_AUTH_ORIGIN=https://staging-admin.rastisi.local/admin\n"
            "RASTISI_OWNER_AUTH_RP_ID=staging-admin.rastisi.local\n"
        )
        report = self.run_pf(
            "--stage", "post",
            "--expect-owner-origin", "https://staging-admin.rastisi.local/admin",
            "--expect-owner-rp-id", "staging-admin.rastisi.local",
        )
        self.assertEqual(self.status(report, "owner-signer.origin"), P.FAIL)

        self.write_signer_env(
            "RASTISI_OWNER_AUTH_ORIGIN=https://staging-admin.rastisi.local\n"
            "RASTISI_OWNER_AUTH_RP_ID=other.example\n"
        )
        report2 = self.run_pf(
            "--stage", "post",
            "--expect-owner-origin", "https://staging-admin.rastisi.local",
            "--expect-owner-rp-id", "other.example",
        )
        self.assertEqual(self.status(report2, "owner-signer.origin"), P.FAIL)




class PostInstallFailClosed(FakeHost):
    """Post-install preflight must fail closed for every required runtime, signer, trust, socket, and enrollment check."""

    def setup_post_host(
        self,
        *,
        worker_enabled=True,
        worker_active=True,
        signer_enabled=True,
        signer_active=True,
        heartbeat_age=5,
        include_heartbeat=True,
        include_allowed_signers=True,
        allowed_signers_content="rastisi-owner ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKeyMaterialForPreflight\n",
        allowed_signers_mode=0o644,
        include_socket=True,
        socket_mode=0o660,
        socket_is_regular_file=False,
        include_credentials=True,
        credentials_payload=None,
        credentials_mode=0o600,
    ):
        import socket as sock_mod

        def unit_case(en, ac):
            return ("echo enabled; exit 0" if en else "echo disabled; exit 1"), ("echo active; exit 0" if ac else "echo inactive; exit 3")

        w_en, w_ac = unit_case(worker_enabled, worker_active)
        s_en, s_ac = unit_case(signer_enabled, signer_active)
        self.stub("systemctl", f"""
cmd="$1"; unit="$2"
case "$cmd:$unit" in
  is-active:rastisi-rc-20261111.service) echo active; exit 0 ;;
  is-enabled:rastisi-ops-worker.service) {w_en} ;;
  is-active:rastisi-ops-worker.service) {w_ac} ;;
  is-enabled:rastisi-owner-signer.service) {s_en} ;;
  is-active:rastisi-owner-signer.service) {s_ac} ;;
  is-enabled:*.timer) echo disabled; exit 1 ;;
  *) echo unknown; exit 1 ;;
esac
""")

        runtime = self.root / "var/lib/rastisi-ops"
        (runtime / "artifacts").mkdir(parents=True, exist_ok=True)
        if include_heartbeat:
            ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - heartbeat_age))
            write(runtime / "runner_heartbeat.json", json.dumps({"worker_id": "worker-1", "updated_at": ts}), 0o640)

        signer_dir = self.root / "var/lib/rastisi-owner-signer"
        signer_dir.mkdir(parents=True, exist_ok=True)
        signer_dir.chmod(0o700)

        if include_allowed_signers:
            write(self.root / "etc/rastisi/owner_release_allowed_signers", allowed_signers_content, allowed_signers_mode)

        sock_path = self.root / "run/rastisi-owner-signer/control.sock"
        sock_path.parent.mkdir(parents=True, exist_ok=True)
        if include_socket:
            if socket_is_regular_file:
                write(sock_path, "not-a-socket", socket_mode)
            else:
                if sock_path.exists() or sock_path.is_symlink():
                    sock_path.unlink()
                s = sock_mod.socket(sock_mod.AF_UNIX, sock_mod.SOCK_STREAM)
                s.bind(str(sock_path))
                sock_path.chmod(socket_mode)
                self.addCleanup(s.close)

        if include_credentials:
            payload = credentials_payload if credentials_payload is not None else {
                "schema": 1,
                "credentials": [self._make_credential(alg=-7)],
            }
            raw_json = payload if isinstance(payload, str) else json.dumps(payload)
            write(signer_dir / "credentials.json", raw_json, credentials_mode)

    @staticmethod
    def _make_credential(*, alg=-7, cred_id=None, curve=None, sign_count=0, created_at="2026-12-13T00:00:00Z"):
        import base64
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa

        if alg == -7:
            priv = ec.generate_private_key(curve or ec.SECP256R1())
        elif alg == -8:
            priv = ed25519.Ed25519PrivateKey.generate()
        elif alg == -257:
            priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        else:
            priv = ec.generate_private_key(ec.SECP256R1())
        pem = priv.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        ).decode("ascii")
        cid = cred_id if cred_id is not None else base64.urlsafe_b64encode(os.urandom(32)).rstrip(b"=").decode("ascii")
        return {
            "credential_id": cid,
            "public_key_pem": pem,
            "algorithm": alg,
            "sign_count": sign_count,
            "created_at": created_at,
        }

    def test_healthy_post_install_checks_pass(self):
        self.setup_post_host()
        report = self.run_pf("--stage", "post")
        for cid in (
            "service.worker",
            "worker.heartbeat",
            "owner-signer.service",
            "owner-signer.allowed-signers",
            "owner-signer.socket",
            "owner-signer.authenticator-enrolled",
        ):
            self.assertEqual(self.status(report, cid), P.PASS, cid)

    def test_worker_not_enabled_or_not_active_fails_closed(self):
        self.setup_post_host(worker_enabled=False, worker_active=True)
        self.assertEqual(self.status(self.run_pf("--stage", "post"), "service.worker"), P.FAIL)

    def test_worker_enabled_but_inactive_fails_closed(self):
        self.setup_post_host(worker_enabled=True, worker_active=False)
        self.assertEqual(self.status(self.run_pf("--stage", "post"), "service.worker"), P.FAIL)

    def test_missing_worker_heartbeat_fails_closed(self):
        self.setup_post_host(include_heartbeat=False)
        self.assertEqual(self.status(self.run_pf("--stage", "post"), "worker.heartbeat"), P.FAIL)

    def test_stale_worker_heartbeat_fails_closed(self):
        self.setup_post_host(heartbeat_age=300)
        self.assertEqual(self.status(self.run_pf("--stage", "post"), "worker.heartbeat"), P.FAIL)

    def test_owner_signer_disabled_or_inactive_fails_closed(self):
        self.setup_post_host(signer_enabled=False, signer_active=True)
        self.assertEqual(self.status(self.run_pf("--stage", "post"), "owner-signer.service"), P.FAIL)

    def test_owner_signer_inactive_fails_closed(self):
        self.setup_post_host(signer_enabled=True, signer_active=False)
        self.assertEqual(self.status(self.run_pf("--stage", "post"), "owner-signer.service"), P.FAIL)

    def test_missing_allowed_signers_trust_file_fails_closed(self):
        self.setup_post_host(include_allowed_signers=False)
        self.assertEqual(self.status(self.run_pf("--stage", "post"), "owner-signer.allowed-signers"), P.FAIL)

    def test_empty_allowed_signers_trust_file_fails_closed(self):
        self.setup_post_host(allowed_signers_content="# empty\n")
        self.assertEqual(self.status(self.run_pf("--stage", "post"), "owner-signer.allowed-signers"), P.FAIL)

    def test_missing_owner_signer_socket_fails_closed(self):
        self.setup_post_host(include_socket=False)
        self.assertEqual(self.status(self.run_pf("--stage", "post"), "owner-signer.socket"), P.FAIL)

    def test_regular_file_masquerading_as_socket_fails_closed(self):
        self.setup_post_host(socket_is_regular_file=True)
        self.assertEqual(self.status(self.run_pf("--stage", "post"), "owner-signer.socket"), P.FAIL)

    def test_world_accessible_socket_fails_closed(self):
        self.setup_post_host(socket_mode=0o666)
        self.assertEqual(self.status(self.run_pf("--stage", "post"), "owner-signer.socket"), P.FAIL)

    def test_missing_credentials_file_fails_closed(self):
        self.setup_post_host(include_credentials=False)
        self.assertEqual(self.status(self.run_pf("--stage", "post"), "owner-signer.authenticator-enrolled"), P.FAIL)

    def test_empty_credentials_list_fails_closed(self):
        self.setup_post_host(credentials_payload={"schema": 1, "credentials": []})
        self.assertEqual(self.status(self.run_pf("--stage", "post"), "owner-signer.authenticator-enrolled"), P.FAIL)

    def test_loose_credentials_permissions_fail_closed(self):
        self.setup_post_host(credentials_mode=0o644)
        self.assertEqual(self.status(self.run_pf("--stage", "post"), "owner-signer.authenticator-enrolled"), P.FAIL)



    def test_valid_ed25519_and_rs256_credentials_pass_and_do_not_leak(self):
        c_ed = self._make_credential(alg=-8)
        c_rsa = self._make_credential(alg=-257)
        self.setup_post_host(credentials_payload={"schema": 1, "credentials": [c_ed, c_rsa]})
        report = self.run_pf("--stage", "post")
        self.assertEqual(self.status(report, "owner-signer.authenticator-enrolled"), P.PASS)
        rendered = P.render(report) + json.dumps(report)
        self.assertNotIn(c_ed["credential_id"], rendered)
        self.assertNotIn(c_ed["public_key_pem"], rendered)

    def test_fake_or_malformed_pem_is_rejected(self):
        bad = self._make_credential(alg=-7)
        bad["public_key_pem"] = "-----BEGIN PUBLIC KEY-----\nTEST\n-----END PUBLIC KEY-----\n"
        self.setup_post_host(credentials_payload={"schema": 1, "credentials": [bad]})
        self.assertEqual(self.status(self.run_pf("--stage", "post"), "owner-signer.authenticator-enrolled"), P.FAIL)

    def test_unsupported_algorithm_is_rejected(self):
        bad = self._make_credential(alg=-7)
        bad["algorithm"] = -35
        self.setup_post_host(credentials_payload={"schema": 1, "credentials": [bad]})
        self.assertEqual(self.status(self.run_pf("--stage", "post"), "owner-signer.authenticator-enrolled"), P.FAIL)

    def test_algorithm_and_key_type_mismatch_is_rejected(self):
        # Ed25519 key falsely tagged as ES256 (-7)
        bad = self._make_credential(alg=-8)
        bad["algorithm"] = -7
        self.setup_post_host(credentials_payload={"schema": 1, "credentials": [bad]})
        self.assertEqual(self.status(self.run_pf("--stage", "post"), "owner-signer.authenticator-enrolled"), P.FAIL)

    def test_wrong_ec_curve_for_es256_is_rejected(self):
        from cryptography.hazmat.primitives.asymmetric import ec
        bad = self._make_credential(alg=-7, curve=ec.SECP384R1())
        self.setup_post_host(credentials_payload={"schema": 1, "credentials": [bad]})
        self.assertEqual(self.status(self.run_pf("--stage", "post"), "owner-signer.authenticator-enrolled"), P.FAIL)

    def test_malformed_credential_id_is_rejected(self):
        for bad_cid in ("not+valid/base64==", "padded==", "with space", ""):
            bad = self._make_credential(alg=-7, cred_id=bad_cid)
            self.setup_post_host(credentials_payload={"schema": 1, "credentials": [bad]})
            self.assertEqual(self.status(self.run_pf("--stage", "post"), "owner-signer.authenticator-enrolled"), P.FAIL, bad_cid)

    def test_duplicate_credential_ids_are_rejected(self):
        c1 = self._make_credential(alg=-7)
        c2 = self._make_credential(alg=-8, cred_id=c1["credential_id"])
        self.setup_post_host(credentials_payload={"schema": 1, "credentials": [c1, c2]})
        self.assertEqual(self.status(self.run_pf("--stage", "post"), "owner-signer.authenticator-enrolled"), P.FAIL)

    def test_invalid_metadata_and_extra_fields_are_rejected(self):
        # Negative sign_count
        bad1 = self._make_credential(alg=-7, sign_count=-1)
        self.setup_post_host(credentials_payload={"schema": 1, "credentials": [bad1]})
        self.assertEqual(self.status(self.run_pf("--stage", "post"), "owner-signer.authenticator-enrolled"), P.FAIL)
        # Boolean sign_count
        bad2 = self._make_credential(alg=-7, sign_count=True)
        self.setup_post_host(credentials_payload={"schema": 1, "credentials": [bad2]})
        self.assertEqual(self.status(self.run_pf("--stage", "post"), "owner-signer.authenticator-enrolled"), P.FAIL)
        # Invalid created_at
        bad3 = self._make_credential(alg=-7, created_at="not-a-timestamp")
        self.setup_post_host(credentials_payload={"schema": 1, "credentials": [bad3]})
        self.assertEqual(self.status(self.run_pf("--stage", "post"), "owner-signer.authenticator-enrolled"), P.FAIL)
        # Extra unexpected key
        bad4 = self._make_credential(alg=-7)
        bad4["unexpected"] = "nope"
        self.setup_post_host(credentials_payload={"schema": 1, "credentials": [bad4]})
        self.assertEqual(self.status(self.run_pf("--stage", "post"), "owner-signer.authenticator-enrolled"), P.FAIL)
        # Duplicate JSON key
        raw_dup = '{"schema": 1, "schema": 1, "credentials": [' + json.dumps(self._make_credential(alg=-7)) + ']}'
        self.setup_post_host(credentials_payload=raw_dup)
        self.assertEqual(self.status(self.run_pf("--stage", "post"), "owner-signer.authenticator-enrolled"), P.FAIL)


if __name__ == "__main__":
    unittest.main(verbosity=2)


class OwnerSignerSshPolicyPreflightTests(unittest.TestCase):
    def _build_ssh_host(self, tmpdir: Path, *, methods: str = "ssh,webauthn", default_method: str = "ssh",
                        admin_dir_mode: int = 0o700, admin_sock_mode: int = 0o600,
                        create_cli: bool = True, create_creds: bool = False, bad_creds: bool = False):
        import socket as _sock
        root = tmpdir / "host"
        root.mkdir(parents=True, exist_ok=True)
        for rel in ("etc/rastisi", "var/lib/rastisi-owner-signer", "var/lib/rastisi-owner-grants",
                    "run/rastisi-owner-signer", "run/rastisi-owner-signer-admin", "usr/local/bin"):
            (root / rel).mkdir(parents=True, exist_ok=True)
        os.chmod(root / "var/lib/rastisi-owner-signer", 0o700)
        os.chmod(root / "var/lib/rastisi-owner-grants", 0o2750)
        os.chmod(root / "run/rastisi-owner-signer-admin", admin_dir_mode)

        env_lines = [
            f"RASTISI_OWNER_AUTH_METHODS={methods}",
            f"RASTISI_OWNER_AUTH_DEFAULT_METHOD={default_method}",
            "RASTISI_OWNER_AUTH_ORIGIN=https://platformadmins.rastisi.ir",
            "RASTISI_OWNER_AUTH_RP_ID=platformadmins.rastisi.ir",
            "RASTISI_OWNER_SIGNER_SOCKET=/run/rastisi-owner-signer/control.sock",
            "RASTISI_OWNER_SIGNER_ADMIN_SOCKET=/run/rastisi-owner-signer-admin/admin.sock",
        ]
        envf = root / "etc/rastisi/owner-signer.env"
        envf.write_text("\n".join(env_lines) + "\n", encoding="utf-8")
        os.chmod(envf, 0o640)

        allowed = root / "etc/rastisi/owner_release_allowed_signers"
        allowed.write_text("rastisi-owner ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKeyMaterialForPreflightOnly\n", encoding="utf-8")
        os.chmod(allowed, 0o644)

        web_s = _sock.socket(_sock.AF_UNIX, _sock.SOCK_STREAM)
        web_sock = root / "run/rastisi-owner-signer/control.sock"
        web_s.bind(str(web_sock))
        os.chmod(web_sock, 0o660)
        self.addCleanup(web_s.close)

        adm_s = _sock.socket(_sock.AF_UNIX, _sock.SOCK_STREAM)
        adm_sock = root / "run/rastisi-owner-signer-admin/admin.sock"
        adm_s.bind(str(adm_sock))
        os.chmod(adm_sock, admin_sock_mode)
        self.addCleanup(adm_s.close)

        if create_cli:
            cli = root / "usr/local/bin/rastisi-ops"
            cli.write_text("#!/bin/sh\nexec /usr/bin/python3 /usr/local/lib/rastisi/rastisi_ops_cli.py \"$@\"\n", encoding="utf-8")
            os.chmod(cli, 0o755)

        if create_creds or bad_creds:
            cf = root / "var/lib/rastisi-owner-signer/credentials.json"
            if bad_creds:
                cf.write_text('{"schema":1,"credentials":[{"credential_id":"YWJj","public_key_pem":"FAKE","algorithm":-7,"sign_count":0,"created_at":1700000000}]}', encoding="utf-8")
            else:
                cf.write_text('{"schema":1,"credentials":[]}', encoding="utf-8")
            os.chmod(cf, 0o600)

        return root

    def _run_check(self, root: Path):
        import pwd
        args = P.argparse.Namespace(
            stage="post", root=str(root), app_user=pwd.getpwuid(os.getuid()).pw_name, deploy_user=pwd.getpwuid(os.getuid()).pw_name,
            repo="manouchehr94-ux/Rasti_on_server-14050824", source=None, probe_github=False,
            expect_owner_origin=P.DEFAULT_OWNER_AUTH_ORIGIN, expect_owner_rp_id=P.DEFAULT_OWNER_AUTH_RP_ID,
        )
        c = P.Ctx(args)
        c.run = lambda argv, **kw: (0, "enabled\n" if "is-enabled" in argv else "active\n", "")
        P.check_owner_signer_prereqs(c)
        return {r["id"]: r for r in c.results}

    def test_ssh_enabled_passes_auth_ready_without_webauthn_enrollment(self):
        with tempfile.TemporaryDirectory() as td:
            root = self._build_ssh_host(Path(td))
            res = self._run_check(root)
            self.assertEqual(res["owner-signer.auth-policy"]["status"], P.PASS)
            self.assertEqual(res["owner-signer.admin-socket-dir"]["status"], P.PASS)
            self.assertEqual(res["owner-signer.admin-socket"]["status"], P.PASS)
            self.assertEqual(res["owner-signer.cli"]["status"], P.PASS)
            self.assertEqual(res["owner-signer.authenticator-enrolled"]["status"], P.WARN)
            self.assertEqual(res["owner-signer.auth-ready"]["status"], P.PASS)

    def test_ssh_enabled_still_fails_if_credentials_json_is_tampered(self):
        with tempfile.TemporaryDirectory() as td:
            root = self._build_ssh_host(Path(td), bad_creds=True)
            res = self._run_check(root)
            self.assertEqual(res["owner-signer.authenticator-enrolled"]["status"], P.FAIL)

    def test_unsafe_admin_socket_permissions_fail_closed(self):
        with tempfile.TemporaryDirectory() as td:
            root = self._build_ssh_host(Path(td), methods="ssh", default_method="ssh", admin_dir_mode=0o750, admin_sock_mode=0o660)
            res = self._run_check(root)
            self.assertEqual(res["owner-signer.admin-socket-dir"]["status"], P.FAIL)
            self.assertEqual(res["owner-signer.admin-socket"]["status"], P.FAIL)
            self.assertEqual(res["owner-signer.auth-ready"]["status"], P.FAIL)

    def test_invalid_auth_policy_fails_closed(self):
        with tempfile.TemporaryDirectory() as td:
            root = self._build_ssh_host(Path(td), methods="ssh,bogus", default_method="ssh")
            res = self._run_check(root)
            self.assertEqual(res["owner-signer.auth-policy"]["status"], P.FAIL)
            self.assertEqual(res["owner-signer.auth-ready"]["status"], P.FAIL)

    def test_live_root_probe_verifies_admin_status_and_ssh_ready(self):
        import pwd
        import socket as _sock
        import threading
        from unittest import mock

        with tempfile.TemporaryDirectory() as td:
            root = self._build_ssh_host(Path(td))
            # Replace dummy admin.sock with a live _AdminUnixServer responding to admin_status
            adm_sock = root / "run/rastisi-owner-signer-admin/admin.sock"
            adm_sock.unlink()

            class _FakeAdminSrv(_sock.socket):
                pass

            stop_flag = threading.Event()
            srv_sock = _sock.socket(_sock.AF_UNIX, _sock.SOCK_STREAM)
            srv_sock.bind(str(adm_sock))
            os.chmod(adm_sock, 0o600)
            srv_sock.listen(4)
            srv_sock.settimeout(0.1)

            def _serve():
                while not stop_flag.is_set():
                    try:
                        conn, _ = srv_sock.accept()
                    except _sock.timeout:
                        continue
                    except OSError:
                        break
                    with conn:
                        _ = conn.recv(4096)
                        conn.sendall(b'{"ok":true,"data":{"ready":true,"ssh_ready":true,"enabled_methods":["ssh","webauthn"]}}\n')

            t = threading.Thread(target=_serve, daemon=True)
            t.start()
            self.addCleanup(lambda: (stop_flag.set(), srv_sock.close(), t.join(timeout=1.0)))

            cur_user = pwd.getpwuid(os.getuid()).pw_name
            args = P.argparse.Namespace(
                stage="post", root="", app_user=cur_user, deploy_user=cur_user,
                repo="manouchehr94-ux/Rasti_on_server-14050824", source=None, probe_github=False,
                expect_owner_origin=P.DEFAULT_OWNER_AUTH_ORIGIN, expect_owner_rp_id=P.DEFAULT_OWNER_AUTH_RP_ID,
            )
            c = P.Ctx(args)
            c.p = lambda path_str: root / path_str.lstrip("/")
            seen_runuser = []

            def _fake_run(argv, **kw):
                if argv and argv[0] == "runuser":
                    seen_runuser.append((argv[2], argv[-1]))
                    # Positive expected for deploy-can-read-grants / signer-can-write-grants; negative (rc=1) for all others
                    if "/var/lib/rastisi-owner-grants" in argv[-1]:
                        return 0, "", ""
                    return 1, "", ""
                return 0, "enabled\n" if "is-enabled" in argv else "active\n", ""

            c.run = _fake_run
            orig_describe = P.K.describe
            def _fake_describe(path):
                d = orig_describe(path)
                if "rastisi-owner-signer" in str(path):
                    d["owner"] = "rastisi-owner-signer"
                elif "rastisi-ops" in str(path):
                    d["owner"] = "root"
                return d
            with mock.patch.object(P.os, "geteuid", return_value=0), mock.patch.object(P.K, "describe", side_effect=_fake_describe):
                P.check_owner_signer_prereqs(c)
            res = {r["id"]: r for r in c.results}
            self.assertEqual(res["owner-signer.root-admin-probe"]["status"], P.PASS)
            self.assertEqual(res["owner-signer.auth-ready"]["status"], P.PASS)
            self.assertEqual(res["owner-signer.web-cannot-access-admin-dir"]["status"], P.PASS)
            self.assertEqual(res["owner-signer.worker-cannot-access-admin-dir"]["status"], P.PASS)
            self.assertEqual(res["owner-signer.deploy-cannot-access-admin-dir"]["status"], P.PASS)
            self.assertGreaterEqual(len(seen_runuser), 11)

            # Non-root execution on real host fails closed at identity-audit
            c2 = P.Ctx(args)
            c2.p = lambda path_str: root / path_str.lstrip("/")
            c2.run = _fake_run
            with mock.patch.object(P.os, "geteuid", return_value=1000):
                P.check_owner_signer_prereqs(c2)
            res2 = {r["id"]: r for r in c2.results}
            self.assertEqual(res2["owner-signer.identity-audit"]["status"], P.FAIL)

            # Root execution when admin socket is down MUST fail closed on root-admin-probe and auth-ready
            stop_flag.set()
            srv_sock.close()
            t.join(timeout=1.0)
            c3 = P.Ctx(args)
            c3.p = lambda path_str: root / path_str.lstrip("/")
            c3.run = _fake_run
            with mock.patch.object(P.os, "geteuid", return_value=0), mock.patch.object(P.K, "describe", side_effect=_fake_describe):
                P.check_owner_signer_prereqs(c3)
            res3 = {r["id"]: r for r in c3.results}
            self.assertEqual(res3["owner-signer.root-admin-probe"]["status"], P.FAIL)
            self.assertEqual(res3["owner-signer.auth-ready"]["status"], P.FAIL)
