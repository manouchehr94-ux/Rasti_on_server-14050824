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


if __name__ == "__main__":
    unittest.main(verbosity=2)
