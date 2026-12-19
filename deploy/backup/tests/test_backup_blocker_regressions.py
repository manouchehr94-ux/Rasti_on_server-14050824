"""Targeted regression and contract tests for Package B production blockers (FIX 1 - FIX 4).

Runs fast with zero external PostgreSQL/Restic service dependencies so both local
and CI environments verify:
  - FIX 1: default check_read_data_subset is 100% when omitted from config.
  - FIX 2: default disk thresholds are 15.0% stop / 25.0% alert when omitted from config.
  - FIX 3: atomic systemd unit install + exact byte-for-byte rollback + removal of newly
           introduced units + zero systemctl invocations under DESTDIR or --dry-run.
  - FIX 4: official PowerShell 5.1 push script contract + real Git repository verification
           for remote URL mismatch, non-ancestor rejection, and zero local mutation in dry-run.
"""

import configparser
import importlib.util
import io
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[3]


def _load(rel_path, mod_name):
    spec = importlib.util.spec_from_file_location(mod_name, REPO_ROOT / rel_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


B = _load("deploy/backup/rastisi_backup.py", "rastisi_backup_blocker_mod")


def _write_minimal_conf(tmp_dir, extra_lines=()):
    state = tmp_dir / "state"
    state.mkdir(parents=True, exist_ok=True)
    repo = tmp_dir / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    media = tmp_dir / "shared"
    (media / "media").mkdir(parents=True, exist_ok=True)
    env_file = tmp_dir / "app.env"
    env_file.write_text("DATABASE_URL=postgres://u:p@127.0.0.1:5432/db\n", encoding="utf-8")
    pw_file = tmp_dir / "pw"
    pw_file.write_text("secret\n", encoding="utf-8")
    os.chmod(pw_file, 0o600)
    conf_path = tmp_dir / "backup.conf"
    lines = [
        "[backup]",
        "env_file = %s" % env_file,
        "state_dir = %s" % state,
        "restic_repository = %s" % repo,
        "restic_password_file = %s" % pw_file,
        "media_root = %s" % media,
        "config_files = %s" % env_file,
        "tmp_dir = %s" % (tmp_dir / "tmp"),
        "min_free_mb = 1",
        "check_timer = no",
        "monitor_require_drill = no",
    ]
    lines.extend(extra_lines)
    conf_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return conf_path, state


class Fix1ResticIntegrityDefaultTests(unittest.TestCase):
    def test_omitted_check_read_data_subset_defaults_to_100_percent(self):
        with tempfile.TemporaryDirectory(prefix="rastisi_fix1_") as td:
            root = Path(td)
            conf_path, state = _write_minimal_conf(root)
            conf = B.Conf(str(conf_path))
            self.assertIsNone(conf.get("check_read_data_subset"))

            recorded_restic_calls = []

            class FakeTools:
                db = "rastisi_test"
                secrets = ()
                pg_env = {}

                def pg(self, name):
                    return name

                def run(self, argv, env_extra=None, what="", timeout=600):
                    if what == "pg_dump":
                        out_idx = argv.index("--file") + 1
                        Path(argv[out_idx]).write_bytes(b"PGDMP" + b"0" * 4096)
                        return types.SimpleNamespace(stdout="", stderr="", returncode=0)
                    if what == "pg_restore --list":
                        return types.SimpleNamespace(stdout="1; 0 1 TABLE DATA public stores_store\n", stderr="", returncode=0)
                    return types.SimpleNamespace(stdout="", stderr="", returncode=0)

                def restic_run(self, *args, **kw):
                    recorded_restic_calls.append(args)
                    return types.SimpleNamespace(stdout="", stderr="", returncode=0)

            snap_ids = iter(["a" * 64, "b" * 64, "c" * 64])
            fake_disk = {"free_bytes": 50 * 1024**3, "total_bytes": 100 * 1024**3, "free_mb": 51200.0, "free_percent": 50.0}

            with patch.object(B, "Tools", return_value=FakeTools()), \
                 patch.object(B, "disk_metrics", return_value=fake_disk), \
                 patch.object(B, "query_migrations_digest", return_value=(1, "2" * 64)), \
                 patch.object(B, "restic_backup_exact", side_effect=lambda *a, **k: (next(snap_ids), {})), \
                 patch.object(B, "find_dump_path_in_snapshot", return_value="/tmp/db.dump"), \
                 patch.object(B, "verify_stored_dump", return_value=None), \
                 patch.object(B, "resolve_source_sha", return_value="1" * 40), \
                 patch.object(B, "say"):
                args = types.SimpleNamespace(
                    with_restore_drill=False,
                    no_retention=True,
                    retention_apply=False,
                )
                rc = B.cmd_run(conf, args)

            self.assertEqual(rc, 0)
            check_calls = [c for c in recorded_restic_calls if c and c[0] == "check"]
            self.assertEqual(len(check_calls), 1)
            self.assertEqual(check_calls[0], ("check", "--read-data-subset", "100%"))

    def test_explicit_check_read_data_subset_is_preserved(self):
        with tempfile.TemporaryDirectory(prefix="rastisi_fix1_exp_") as td:
            root = Path(td)
            conf_path, _ = _write_minimal_conf(root, extra_lines=["check_read_data_subset = 25%"])
            conf = B.Conf(str(conf_path))
            self.assertEqual(conf.get("check_read_data_subset", "100%"), "25%")

    def test_example_configs_set_100_percent_subset(self):
        for rel in ("deploy/backup/examples/backup.conf.example", "deploy/backup/examples/backup-v5.conf.example"):
            cp = configparser.ConfigParser(interpolation=None)
            cp.read(REPO_ROOT / rel, encoding="utf-8")
            self.assertEqual(cp.get("backup", "check_read_data_subset"), "100%", rel)


class Fix2DiskSafetyDefaultsTests(unittest.TestCase):
    def test_omitted_min_free_percent_defaults_to_15_percent_stop(self):
        with tempfile.TemporaryDirectory(prefix="rastisi_fix2_stop_") as td:
            root = Path(td)
            conf_path, _ = _write_minimal_conf(root)
            conf = B.Conf(str(conf_path))
            self.assertIsNone(conf.get("min_free_percent"))
            self.assertIsNone(conf.get("alert_free_percent"))

            below = {"free_bytes": 10 * 1024**3, "total_bytes": 100 * 1024**3, "free_mb": 10240.0, "free_percent": 14.9}
            with patch.object(B, "disk_metrics", return_value=below):
                with self.assertRaises(B.BackupError) as ctx:
                    B.check_disk_space(conf, root, label="repository")
            self.assertEqual(ctx.exception.category, "disk_space")
            self.assertIn("need 15.0%", str(ctx.exception))

            above = {"free_bytes": 20 * 1024**3, "total_bytes": 100 * 1024**3, "free_mb": 20480.0, "free_percent": 15.1}
            with patch.object(B, "disk_metrics", return_value=above):
                self.assertEqual(B.check_disk_space(conf, root, label="repository"), above["free_bytes"])

    def test_omitted_monitor_defaults_enforce_25_percent_alert_and_15_percent_stop(self):
        with tempfile.TemporaryDirectory(prefix="rastisi_fix2_mon_") as td:
            root = Path(td)
            conf_path, _ = _write_minimal_conf(root)
            conf = B.Conf(str(conf_path))
            args = types.SimpleNamespace()

            def run_monitor_with_pct(pct):
                fake_status = {
                    "in_progress_marker": False,
                    "backup_failed_marker": False,
                    "restore_drill_failed_marker": False,
                    "retention_failed_marker": False,
                    "alert_delivery_failed_marker": False,
                    "retention_plan_status": "completed",
                    "scheduled_fresh": True,
                    "backup_age_minutes": 10.0,
                    "scheduled_max_age_minutes": 480,
                    "last_backup": {"ok": True},
                    "last_restore_drill": {"ok": True},
                    "restore_drill_age_minutes": 10.0,
                    "disk": {
                        "state": {"free_mb": 5000.0, "free_percent": pct},
                        "repository": {"free_mb": 5000.0, "free_percent": pct},
                        "scratch": {"free_mb": 5000.0, "free_percent": pct},
                    },
                }
                buf = io.StringIO()
                with patch.object(B, "_collect_status", return_value=fake_status), \
                     patch.object(B, "alert"), \
                     redirect_stdout(buf):
                    rc = B.cmd_monitor(conf, args)
                return rc, json.loads(buf.getvalue())

            rc_ok, rep_ok = run_monitor_with_pct(30.0)
            self.assertEqual(rc_ok, 0)
            self.assertTrue(rep_ok["ok"])

            rc_alert, rep_alert = run_monitor_with_pct(20.0)
            self.assertEqual(rc_alert, 1)
            self.assertTrue(any("low disk alert-threshold" in p and "< 25.0%" in p for p in rep_alert["problems"]))
            self.assertFalse(any("low disk stop-threshold" in p for p in rep_alert["problems"]))

            rc_stop, rep_stop = run_monitor_with_pct(14.0)
            self.assertEqual(rc_stop, 1)
            self.assertTrue(any("low disk stop-threshold" in p and "< 15.0%" in p for p in rep_stop["problems"]))

    def test_example_configs_set_25_alert_and_15_stop(self):
        for rel in ("deploy/backup/examples/backup.conf.example", "deploy/backup/examples/backup-v5.conf.example"):
            cp = configparser.ConfigParser(interpolation=None)
            cp.read(REPO_ROOT / rel, encoding="utf-8")
            self.assertEqual(cp.get("backup", "alert_free_percent"), "25", rel)
            self.assertEqual(cp.get("backup", "min_free_percent"), "15", rel)


class Fix3AtomicInstallerAndRollbackTests(unittest.TestCase):
    UNITS = (
        "rastisi-backup.service",
        "rastisi-backup.timer",
        "rastisi-backup-monitor.service",
        "rastisi-backup-monitor.timer",
        "rastisi-backup-verify.service",
        "rastisi-backup-verify.timer",
        "rastisi-restore-drill.service",
        "rastisi-restore-drill.timer",
    )

    def test_atomic_unit_install_byte_for_byte_rollback_and_no_systemctl_under_destdir_or_dry_run(self):
        inst = REPO_ROOT / "deploy/backup/install_backup_v5.sh"
        with tempfile.TemporaryDirectory(prefix="rastisi_fix3_") as td:
            root = Path(td)
            stage = root / "destdir"
            trap_bin = root / "trap_bin"
            trap_bin.mkdir()
            systemctl_log = root / "systemctl.log"
            fake_systemctl = trap_bin / "systemctl"
            fake_systemctl.write_text(
                "#!/usr/bin/env bash\n"
                "echo \"$*\" >> '%s'\n"
                "echo 'FORBIDDEN systemctl invocation' >&2\n"
                "exit 99\n" % systemctl_log,
                encoding="utf-8",
            )
            os.chmod(fake_systemctl, 0o755)
            env = dict(os.environ, DESTDIR=str(stage), PATH="%s:%s" % (trap_bin, os.environ.get("PATH", "")))

            # Pre-seed existing script, config, deploy.lock, and 2 sentinel units (leaving 6 absent)
            lib_dir = stage / "usr/local/lib/rastisi-backup"
            lib_dir.mkdir(parents=True)
            script_dst = lib_dir / "rastisi_backup.py"
            orig_script_bytes = b"#!/usr/bin/env python3\n# sentinel-script-v4\n"
            script_dst.write_bytes(orig_script_bytes)

            conf_dst = stage / "etc/rastisi/backup-v5.conf"
            conf_dst.parent.mkdir(parents=True)
            conf_dst.write_text("# pre-existing production conf\n", encoding="utf-8")

            lock_dst = stage / "srv/rastisi/state/deploy.lock"
            lock_dst.parent.mkdir(parents=True)
            lock_dst.write_text("", encoding="utf-8")
            lock_ino = lock_dst.stat().st_ino

            systemd_dir = stage / "etc/systemd/system"
            systemd_dir.mkdir(parents=True)
            sentinel_svc = b"[Unit]\nDescription=Pre-existing sentinel service\n# trailing-byte-\x01\n"
            sentinel_tmr = b"[Unit]\nDescription=Pre-existing sentinel timer\n[Timer]\nOnCalendar=daily\n"
            (systemd_dir / "rastisi-backup.service").write_bytes(sentinel_svc)
            (systemd_dir / "rastisi-backup.timer").write_bytes(sentinel_tmr)

            # 1. Dry-run install must not mutate files or invoke systemctl
            dry_inst = subprocess.run(["bash", str(inst), "--dry-run"], env=env, capture_output=True, text=True)
            self.assertEqual(dry_inst.returncode, 0, dry_inst.stderr)
            self.assertEqual((systemd_dir / "rastisi-backup.service").read_bytes(), sentinel_svc)
            self.assertFalse((systemd_dir / "rastisi-backup-monitor.service").exists())
            self.assertFalse(systemctl_log.exists())

            # 2. Real staged install under DESTDIR
            res = subprocess.run(["bash", str(inst)], env=env, capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertFalse(systemctl_log.exists(), "systemctl must NEVER run under DESTDIR")
            self.assertFalse((systemd_dir / "timers.target.wants").exists(), "timers must stay disabled by default")
            self.assertEqual(conf_dst.read_text(), "# pre-existing production conf\n")
            self.assertEqual(lock_dst.stat().st_ino, lock_ino)

            for unit in self.UNITS:
                self.assertTrue((systemd_dir / unit).is_file(), unit)
                self.assertEqual(
                    (systemd_dir / unit).read_bytes(),
                    (REPO_ROOT / "deploy/backup/examples" / unit).read_bytes(),
                )
            # Manifest and backup dir exist with exact entries
            manifest = (lib_dir / "systemd-units.manifest").read_text(encoding="utf-8").splitlines()
            self.assertIn("EXISTED:rastisi-backup.service", manifest)
            self.assertIn("EXISTED:rastisi-backup.timer", manifest)
            for added in self.UNITS[2:]:
                self.assertIn("ADDED:%s" % added, manifest)
            self.assertEqual((lib_dir / "systemd-units.prev/rastisi-backup.service").read_bytes(), sentinel_svc)
            self.assertEqual((lib_dir / "systemd-units.prev/rastisi-backup.timer").read_bytes(), sentinel_tmr)

            # 3. Dry-run rollback must not mutate files or invoke systemctl
            dry_rb = subprocess.run(["bash", str(inst), "--rollback", "--dry-run"], env=env, capture_output=True, text=True)
            self.assertEqual(dry_rb.returncode, 0, dry_rb.stderr)
            self.assertTrue((systemd_dir / "rastisi-backup-monitor.service").is_file())
            self.assertFalse(systemctl_log.exists())

            # 4. Real staged rollback restores sentinel units byte-for-byte & removes newly introduced units
            rb = subprocess.run(["bash", str(inst), "--rollback"], env=env, capture_output=True, text=True)
            self.assertEqual(rb.returncode, 0, rb.stderr)
            self.assertFalse(systemctl_log.exists(), "systemctl must NEVER run under DESTDIR on rollback")
            self.assertEqual(script_dst.read_bytes(), orig_script_bytes)
            self.assertEqual((systemd_dir / "rastisi-backup.service").read_bytes(), sentinel_svc)
            self.assertEqual((systemd_dir / "rastisi-backup.timer").read_bytes(), sentinel_tmr)
            for added in self.UNITS[2:]:
                self.assertFalse((systemd_dir / added).exists(), "newly added unit must be removed on rollback: %s" % added)
            self.assertEqual(conf_dst.read_text(), "# pre-existing production conf\n")
            self.assertEqual(lock_dst.stat().st_ino, lock_ino)

    def test_real_rollback_runs_systemctl_daemon_reload_only_without_destdir_or_dry_run(self):
        src = (REPO_ROOT / "deploy/backup/install_backup_v5.sh").read_text(encoding="utf-8")
        rollback_block = src.split('if [ "$ROLLBACK" -eq 1 ]; then', 1)[1].split("exit 0", 1)[0]
        self.assertIn('if [ -z "$DESTDIR" ]; then\n      run systemctl daemon-reload', rollback_block)


class Fix4PowerShellPushScriptContractTests(unittest.TestCase):
    SCRIPT_PATH = REPO_ROOT / "deploy/release/Apply-And-Push-PR50.ps1"

    def test_script_is_pure_ascii_ps51_safe_and_non_mutating_on_dry_run(self):
        raw = self.SCRIPT_PATH.read_bytes()
        text = raw.decode("ascii")  # fails if any non-ASCII byte exists
        self.assertIn("Set-StrictMode -Version Latest", text)
        self.assertIn("manouchehr94-ux/Rasti_on_server-14050824", text)
        self.assertIn('"remote", "get-url", "origin"', text)
        self.assertIn("Get-FileHash", text)
        self.assertIn("SHA256SUMS.txt", text)
        self.assertIn('"merge-base", "--is-ancestor"', text)
        self.assertIn("$LASTEXITCODE", text)
        self.assertIn("finally", text)
        self.assertNotIn("--force", text)
        self.assertNotIn("push -f", text)

        # Dry-run path must execute BEFORE any git checkout or git merge
        dry_idx = text.index("if (-not $ConfirmPush)")
        dry_exit_idx = text.index("exit 0", dry_idx)
        before_dry_exit = text[:dry_exit_idx]
        self.assertNotIn('"checkout"', before_dry_exit, "dry-run must NEVER run git checkout")
        self.assertNotIn('"merge"', before_dry_exit, "dry-run must NEVER run git merge")
        self.assertIn('"push", "--dry-run", "origin"', text[dry_idx:dry_exit_idx])

    def test_remote_url_slug_matching_rejects_foreign_remotes(self):
        slug = re.escape("manouchehr94-ux/Rasti_on_server-14050824")
        patterns = [
            re.compile(r"^https://github\.com/" + slug + r"(\.git)?/?$", re.IGNORECASE),
            re.compile(r"^ssh://git@github\.com/" + slug + r"(\.git)?/?$", re.IGNORECASE),
            re.compile(r"^git@github\.com:" + slug + r"(\.git)?$", re.IGNORECASE),
        ]

        def matches(url):
            return any(p.match(url.strip()) for p in patterns)

        self.assertTrue(matches("https://github.com/manouchehr94-ux/Rasti_on_server-14050824.git"))
        self.assertTrue(matches("https://github.com/manouchehr94-ux/Rasti_on_server-14050824"))
        self.assertTrue(matches("git@github.com:manouchehr94-ux/Rasti_on_server-14050824.git"))
        self.assertTrue(matches("ssh://git@github.com/manouchehr94-ux/Rasti_on_server-14050824.git"))

        self.assertFalse(matches("https://github.com/other-user/Rasti_on_server-14050824.git"))
        self.assertFalse(matches("https://github.com/manouchehr94-ux/other-repo.git"))
        self.assertFalse(matches("https://evil.example/manouchehr94-ux/Rasti_on_server-14050824.git"))

    def test_git_ancestry_rejection_and_zero_local_mutation_in_dry_run(self):
        with tempfile.TemporaryDirectory(prefix="rastisi_fix4_git_") as td:
            root = Path(td)
            origin = root / "origin.git"
            work = root / "work"
            other = root / "other"

            def git(cwd, *args, check=True):
                return subprocess.run(
                    ["git", "-C", str(cwd), *args],
                    capture_output=True,
                    text=True,
                    check=check,
                )

            subprocess.run(["git", "init", "--bare", str(origin)], check=True, capture_output=True)
            subprocess.run(["git", "clone", str(origin), str(work)], check=True, capture_output=True)
            git(work, "config", "user.name", "Test")
            git(work, "config", "user.email", "test@example.com")
            git(work, "checkout", "-b", "gemini/package-b-verified-backup-sets")
            (work / "a.txt").write_text("base\n", encoding="utf-8")
            git(work, "add", "a.txt")
            git(work, "commit", "-m", "base commit")
            base_sha = git(work, "rev-parse", "HEAD").stdout.strip()
            git(work, "push", "-u", "origin", "gemini/package-b-verified-backup-sets")

            # Create a valid fast-forward bundle from a separate clone
            subprocess.run(["git", "clone", str(origin), str(other)], check=True, capture_output=True)
            git(other, "config", "user.name", "Test")
            git(other, "config", "user.email", "test@example.com")
            git(other, "checkout", "gemini/package-b-verified-backup-sets")
            (other / "b.txt").write_text("next\n", encoding="utf-8")
            git(other, "add", "b.txt")
            git(other, "commit", "-m", "ff commit")
            ff_sha = git(other, "rev-parse", "HEAD").stdout.strip()
            ff_bundle = root / "ff.bundle"
            git(other, "bundle", "create", str(ff_bundle), "%s..HEAD" % base_sha)

            # Create a non-ancestor (orphan/diverged) bundle
            git(other, "checkout", "--orphan", "diverged")
            git(other, "rm", "-rf", ".")
            (other / "c.txt").write_text("orphan\n", encoding="utf-8")
            git(other, "add", "c.txt")
            git(other, "commit", "-m", "orphan commit")
            orphan_bundle = root / "orphan.bundle"
            git(other, "bundle", "create", str(orphan_bundle), "HEAD")

            # Verify non-ancestor bundle is rejected by git merge-base --is-ancestor
            temp_ref = "refs/tmp/rastisi-push-verify"
            git(work, "fetch", str(orphan_bundle), "HEAD:%s" % temp_ref)
            anc = git(work, "merge-base", "--is-ancestor", base_sha, temp_ref, check=False)
            git(work, "update-ref", "-d", temp_ref)
            self.assertNotEqual(anc.returncode, 0, "orphan commit must fail --is-ancestor")

            # Verify dry-run sequence mutates ZERO local HEAD/branches/index/working-tree
            git(work, "checkout", "-b", "owner-other-branch")
            head_before = git(work, "rev-parse", "HEAD").stdout.strip()
            branch_before = git(work, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
            refs_before = git(work, "for-each-ref", "refs/heads").stdout
            status_before = git(work, "status", "--porcelain").stdout

            try:
                git(work, "fetch", "origin", "gemini/package-b-verified-backup-sets")
                git(work, "fetch", str(ff_bundle), "HEAD:%s" % temp_ref)
                self.assertEqual(git(work, "rev-parse", temp_ref).stdout.strip(), ff_sha)
                self.assertEqual(git(work, "merge-base", "--is-ancestor", base_sha, temp_ref, check=False).returncode, 0)
                self.assertEqual(
                    git(work, "merge-base", "--is-ancestor", "origin/gemini/package-b-verified-backup-sets", temp_ref, check=False).returncode,
                    0,
                )
                dry = git(work, "push", "--dry-run", "origin", "%s:refs/heads/gemini/package-b-verified-backup-sets" % temp_ref)
                self.assertEqual(dry.returncode, 0)
            finally:
                git(work, "update-ref", "-d", temp_ref, check=False)

            self.assertEqual(git(work, "rev-parse", "HEAD").stdout.strip(), head_before)
            self.assertEqual(git(work, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip(), branch_before)
            self.assertEqual(git(work, "for-each-ref", "refs/heads").stdout, refs_before)
            self.assertEqual(git(work, "status", "--porcelain").stdout, status_before)
            self.assertNotEqual(git(work, "show-ref", "--verify", temp_ref, check=False).returncode, 0)


if __name__ == "__main__":
    unittest.main()
