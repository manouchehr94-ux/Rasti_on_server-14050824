"""Failure reporting and least-privilege state contract, no real service needed."""
import contextlib
import hashlib
import io
import shutil
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import rastisi_backup as B


class BackupSafetyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.conf = MagicMock()
        self.conf.state = Path(self.tmp.name)
        self.conf.get.side_effect = lambda key, default=None: default

    def test_backup_progress_is_best_effort(self):
        for error in (BrokenPipeError, ValueError):
            with self.subTest(error=error), patch("builtins.print", side_effect=error):
                B.report_progress("dump")

    def test_timeouts_and_missing_executables_are_reportable_backup_errors(self):
        tools = B.Tools.__new__(B.Tools)
        tools.base_env = lambda: {}
        tools.secrets = set()
        for exc in (subprocess.TimeoutExpired('pg_dump', 1), FileNotFoundError('missing')):
            with self.subTest(exc=exc), patch.object(B.subprocess, 'run', side_effect=exc), self.assertRaises(B.BackupError):
                tools.run(['pg_dump'])

    def test_concurrent_backup_does_not_invalidate_active_backup(self):
        with patch.object(B, 'Conf', return_value=self.conf), patch.object(B, 'cmd_run', side_effect=B.BackupBusy()), patch.object(sys, 'argv', ['backup', 'run']), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(B.main(), 75)
        self.assertFalse((self.conf.state/'BACKUP_FAILED').exists())

    def test_backup_deploy_lock_is_shared_and_blocks_schema_transitions(self):
        import fcntl
        path = self.conf.state/'deploy.lock'
        path.touch()
        self.conf.get.side_effect = lambda key, default=None: str(path) if key == 'deploy_lock_file' else default
        locks = B.lock_file(self.conf)
        try:
            with path.open('r') as other:
                with self.assertRaises(BlockingIOError): fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            locks.close()
        with path.open('r') as other:
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(B.BackupBusy): B.lock_file(self.conf)

    def test_failed_alert_delivery_leaves_a_visible_marker(self):
        self.conf.get.side_effect = lambda key, default=None: {'alert_cmd': 'mail -s', 'alert_to': 'operator@local.test'}.get(key, default)
        with patch.object(B.subprocess, 'run', return_value=types.SimpleNamespace(returncode=1)), contextlib.redirect_stderr(io.StringIO()):
            self.assertFalse(B.alert(self.conf, 'failed', 'redacted body'))
        self.assertTrue((self.conf.state/'ALERT_DELIVERY_FAILED').exists())

    def test_backup_state_is_readable_by_deploy_without_secret_group_membership(self):
        B.write_state(self.conf, 'last_backup.json', {'verified':True, 'db_sha256':'abc'})
        self.assertEqual((self.conf.state/'last_backup.json').stat().st_mode & 0o777, 0o644)

    def test_weekly_verification_reads_all_data(self):
        (self.conf.state/'last_backup.json').write_text(json.dumps({'db_sha256':'abc'}))
        tools = MagicMock()
        with patch.object(B, 'Tools', return_value=tools), patch.object(B, 'verify_stored_dump'):
            self.assertEqual(B.cmd_verify(self.conf, types.SimpleNamespace()), 0)
        tools.restic_run.assert_called_once_with('check', '--read-data-subset', '100%', timeout=21600)

    def test_corrupt_backup_invalidates_deployment_readiness(self):
        (self.conf.state/'last_backup.json').write_text(json.dumps({'db_sha256':'abc', 'verified':True}))
        tools = MagicMock()
        tools.secrets = set()
        with patch.object(B, 'Tools', return_value=tools), patch.object(B, 'verify_stored_dump', side_effect=B.BackupError('corrupt')), patch.object(B, 'alert'):
            self.assertEqual(B.cmd_verify(self.conf, types.SimpleNamespace()), 1)
        self.assertFalse(json.loads((self.conf.state/'last_backup.json').read_text())['verified'])
        self.assertTrue((self.conf.state/'BACKUP_FAILED').exists())


class BackupSystemdUnitTests(unittest.TestCase):
    """P0 #6 regression tests: Ubuntu 24.04 systemd unit compatibility, exit-75 retry policy, and installer dry-run/rollback."""

    def test_backup_systemd_units_pass_systemd_analyze_verify_and_preserve_hardening(self):
        import shutil

        examples_dir = Path(__file__).resolve().parent.parent / "examples"
        svc_path = examples_dir / "rastisi-backup.service"
        svc_text = svc_path.read_text(encoding="utf-8")

        active_lines = [ln.strip() for ln in svc_text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
        self.assertIn("Type=exec", active_lines)
        self.assertNotIn("Type=oneshot", active_lines)
        self.assertIn("Restart=on-failure", svc_text)
        self.assertIn("RestartForceExitStatus=75", svc_text)
        self.assertIn("RestartPreventExitStatus=1 2", svc_text)
        self.assertIn("RestartSec=5min", svc_text)
        self.assertIn("StartLimitIntervalSec=30min", svc_text)
        self.assertIn("StartLimitBurst=3", svc_text)
        self.assertIn("RuntimeMaxSec=4h", svc_text)
        self.assertIn("NoNewPrivileges=true", svc_text)
        self.assertIn("ProtectSystem=strict", svc_text)
        self.assertIn("PrivateTmp=true", svc_text)
        self.assertIn("ReadWritePaths=/var/lib/rastisi-backup-v5", svc_text)
        self.assertIn("ReadOnlyPaths=/srv/rastisi/shared", svc_text)

        systemd_analyze = shutil.which("systemd-analyze")
        if systemd_analyze:
            units = sorted(str(p) for p in examples_dir.glob("rastisi-*.service")) + sorted(
                str(p) for p in examples_dir.glob("rastisi-*.timer")
            )
            proc = subprocess.run(
                [systemd_analyze, "verify", *units],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(
                proc.returncode,
                0,
                f"systemd-analyze verify failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
            )
            self.assertNotIn("RestartForceExitStatus", proc.stderr)

    def test_genuine_failure_exits_1_and_does_not_create_release_evidence(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            conf = MagicMock()
            conf.state = Path(tmpdir)
            conf.get.side_effect = lambda key, default=None: default
            with (
                patch.object(B, "Conf", return_value=conf),
                patch.object(B, "cmd_run", side_effect=B.BackupError("simulated restic failure")),
                patch.object(B, "alert"),
                patch.object(sys, "argv", ["backup", "run", "--with-restore-drill"]),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                rc = B.main()
            self.assertIn(rc, (1, 2))
            self.assertFalse((conf.state / "release_evidence.json").exists())

    def test_installer_dry_run_staged_install_and_rollback_preserve_config_and_credentials(self):
        installer = Path(__file__).resolve().parent.parent / "install_backup_v5.sh"
        with tempfile.TemporaryDirectory() as stage_dir:
            stage = Path(stage_dir)
            conf_file = stage / "etc/rastisi/backup-v5.conf"
            conf_file.parent.mkdir(parents=True, exist_ok=True)
            conf_sentinel = b"restic_password_file = /var/lib/rastisi-backup-v5/private/password\n# PROD SENTINEL\n"
            conf_file.write_bytes(conf_sentinel)

            old_svc = stage / "etc/systemd/system/rastisi-backup.service"
            old_svc.parent.mkdir(parents=True, exist_ok=True)
            old_svc_bytes = b"[Unit]\nDescription=OLD\n[Service]\nType=oneshot\n"
            old_svc.write_bytes(old_svc_bytes)

            old_script = stage / "usr/local/lib/rastisi-backup/rastisi_backup.py"
            old_script.parent.mkdir(parents=True, exist_ok=True)
            old_script.write_text("# old backup script\n", encoding="utf-8")

            env = dict(os.environ, DESTDIR=str(stage))

            dry = subprocess.run(["bash", str(installer), "--dry-run"], env=env, capture_output=True, text=True, check=False)
            self.assertEqual(dry.returncode, 0, dry.stderr)
            self.assertEqual(old_svc.read_bytes(), old_svc_bytes)
            self.assertEqual(conf_file.read_bytes(), conf_sentinel)

            inst = subprocess.run(["bash", str(installer)], env=env, capture_output=True, text=True, check=False)
            self.assertEqual(inst.returncode, 0, inst.stderr)
            self.assertIn("Type=exec", old_svc.read_text(encoding="utf-8"))
            self.assertEqual(conf_file.read_bytes(), conf_sentinel)

            rb = subprocess.run(["bash", str(installer), "--rollback"], env=env, capture_output=True, text=True, check=False)
            self.assertEqual(rb.returncode, 0, rb.stderr)
            self.assertEqual(old_svc.read_bytes(), old_svc_bytes)
            self.assertEqual(conf_file.read_bytes(), conf_sentinel)


# Self-contained pre-fix production unit fixture (exact 892 bytes from base commit 2ede9a43,
# SHA-256 a20930e8515167579303e4b3c21c94383c9269f9e733b53efbeaab3a0006fcc3) — no git history required in CI.
PRE_FIX_PRODUCTION_UNIT_BYTES = (
    "[Unit]\n"
    "Description=RastiSi backup (verified backup set + automatic isolated restore drill)\n"
    "After=network-online.target postgresql.service\n"
    "Wants=network-online.target\n"
    "StartLimitIntervalSec=30min\n"
    "StartLimitBurst=3\n"
    "\n"
    "[Service]\n"
    "Type=oneshot\n"
    "User=rastisi\n"
    "Group=rastisi\n"
    "Environment=RASTISI_BACKUP_CONF=/etc/rastisi/backup-v5.conf\n"
    "ExecStart=/usr/bin/python3 /usr/local/lib/rastisi-backup/rastisi_backup.py run --with-restore-drill\n"
    "# Exit 75 indicates a lock busy condition (e.g. deployment in progress); retry safely with backoff.\n"
    "Restart=on-failure\n"
    "RestartForceExitStatus=75\n"
    "RestartPreventExitStatus=1 2\n"
    "RestartSec=5min\n"
    "TimeoutStartSec=4h\n"
    "Nice=10\n"
    "IOSchedulingClass=idle\n"
    "StandardOutput=journal\n"
    "StandardError=journal\n"
    "LogRateLimitIntervalSec=30s\n"
    "LogRateLimitBurst=200\n"
    "PrivateTmp=true\n"
    "NoNewPrivileges=true\n"
    "ProtectSystem=strict\n"
    "ReadWritePaths=/var/lib/rastisi-backup-v5\n"
    "ReadOnlyPaths=/srv/rastisi/shared\n"
).encode("utf-8")


class NarrowBackupServiceCompatInstallerTests(unittest.TestCase):
    """V3 tests for the narrowly scoped, root-trust-bounded transactional installer."""

    def _setup_isolated_host(self, root: Path):
        sysd = root / "etc/systemd/system"
        sysd.mkdir(parents=True, exist_ok=True)
        lib_dir = root / "usr/local/lib/rastisi-backup"
        lib_dir.mkdir(parents=True, exist_ok=True)
        conf_dir = root / "etc/rastisi"
        conf_dir.mkdir(parents=True, exist_ok=True)
        priv_dir = root / "var/lib/rastisi-backup-v5/private"
        priv_dir.mkdir(parents=True, exist_ok=True)
        repo_dir = root / "var/lib/rastisi-backup-v5/repository"
        repo_dir.mkdir(parents=True, exist_ok=True)

        import install_backup_service_compat as I

        orig_svc_bytes = PRE_FIX_PRODUCTION_UNIT_BYTES
        self.assertEqual(hashlib.sha256(orig_svc_bytes).hexdigest(), I.REVIEWED_PRECONDITION_SHA256S[0])

        target = sysd / "rastisi-backup.service"
        target.write_bytes(orig_svc_bytes)
        target.chmod(0o644)

        unrelated = {
            lib_dir / "rastisi_backup.py": b"# PROD BACKUP ENGINE SENTINEL\n",
            sysd / "rastisi-backup.timer": b"[Timer]\nOnCalendar=daily\n# TIMER SENTINEL\n",
            sysd / "rastisi-backup-monitor.service": b"[Service]\nType=oneshot\n# MONITOR SENTINEL\n",
            sysd / "rastisi-restore-drill.service": b"[Service]\nType=oneshot\n# DRILL SENTINEL\n",
            conf_dir / "backup-v5.conf": b"[backup]\nrestic_password_file = /var/lib/rastisi-backup-v5/private/password\n",
            priv_dir / "password": b"super-secret-restic-passphrase\n",
            repo_dir / "config": b'{"id": "restic-repo-sentinel"}\n',
        }
        for path, content in unrelated.items():
            path.write_bytes(content)

        state_dir = root / "var/lib/rastisi-ops-maintenance/backup-service-compat"
        return I, target, state_dir, orig_svc_bytes, unrelated

    def test_default_state_dir_is_root_owned_maintenance_path_not_app_user_dir(self):
        import install_backup_service_compat as I

        self.assertEqual(I.DEFAULT_STATE_DIR, Path("/var/lib/rastisi-ops-maintenance/backup-service-compat"))
        self.assertNotIn("rastisi-backup-v5", str(I.DEFAULT_STATE_DIR))

    def test_dry_run_apply_idempotency_and_rollback_touch_only_authorized_files(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            I, target, state_dir, orig_bytes, unrelated = self._setup_isolated_host(root)

            res_dry = I.plan_or_apply(
                mode="dry-run",
                source_path=I.DEFAULT_SOURCE_PATH,
                target_path=target,
                state_dir=state_dir,
                expected_source_sha256=I.REVIEWED_TARGET_SHA256,
                allowed_precondition_sha256s=I.REVIEWED_PRECONDITION_SHA256S,
                skip_daemon_reload=True,
                boundary=root,
                is_isolated=True,
            )
            self.assertEqual(res_dry["status"], "dry_run_ok")
            self.assertFalse(res_dry["mutated"])
            self.assertFalse(state_dir.exists())
            self.assertEqual(target.read_bytes(), orig_bytes)
            for path, content in unrelated.items():
                self.assertEqual(path.read_bytes(), content)

            res_app = I.plan_or_apply(
                mode="apply",
                source_path=I.DEFAULT_SOURCE_PATH,
                target_path=target,
                state_dir=state_dir,
                expected_source_sha256=I.REVIEWED_TARGET_SHA256,
                allowed_precondition_sha256s=I.REVIEWED_PRECONDITION_SHA256S,
                skip_daemon_reload=True,
                boundary=root,
                is_isolated=True,
            )
            self.assertEqual(res_app["status"], "applied")
            self.assertTrue(res_app["mutated"])
            self.assertTrue(res_app["snapshot_created"])
            self.assertEqual(res_app["services_started_or_enabled"], [])
            self.assertEqual(hashlib.sha256(target.read_bytes()).hexdigest(), I.REVIEWED_TARGET_SHA256)
            self.assertEqual(state_dir.stat().st_mode & 0o777, 0o700)
            self.assertEqual((state_dir / "rastisi-backup.service.orig").read_bytes(), orig_bytes)
            for path, content in unrelated.items():
                self.assertEqual(path.read_bytes(), content, f"Unrelated file mutated: {path}")

            res_app2 = I.plan_or_apply(
                mode="apply",
                source_path=I.DEFAULT_SOURCE_PATH,
                target_path=target,
                state_dir=state_dir,
                expected_source_sha256=I.REVIEWED_TARGET_SHA256,
                allowed_precondition_sha256s=I.REVIEWED_PRECONDITION_SHA256S,
                skip_daemon_reload=True,
                boundary=root,
                is_isolated=True,
            )
            self.assertEqual(res_app2["status"], "already_up_to_date")
            self.assertFalse(res_app2["mutated"])
            self.assertTrue(res_app2["rollback_snapshot_preserved"])

            res_rb = I.plan_or_apply(
                mode="rollback",
                source_path=I.DEFAULT_SOURCE_PATH,
                target_path=target,
                state_dir=state_dir,
                expected_source_sha256=I.REVIEWED_TARGET_SHA256,
                allowed_precondition_sha256s=I.REVIEWED_PRECONDITION_SHA256S,
                skip_daemon_reload=True,
                boundary=root,
                is_isolated=True,
            )
            self.assertEqual(res_rb["status"], "rolled_back")
            self.assertEqual(target.read_bytes(), orig_bytes)
            self.assertEqual(target.stat().st_mode & 0o777, 0o644)
            for path, content in unrelated.items():
                self.assertEqual(path.read_bytes(), content)

    def test_subprocess_executes_exact_advertised_manifest_cli_arguments(self):
        """BLOCKER 4: Verify exact CLI flags advertised in manifest work end-to-end via subprocess."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            I, target, state_dir, orig_bytes, unrelated = self._setup_isolated_host(root)
            installer = Path(__file__).resolve().parents[1] / "install_backup_service_compat.py"
            source_unit = Path(__file__).resolve().parents[1] / "examples" / "rastisi-backup.service"

            base_args = [
                sys.executable,
                str(installer),
                "--source",
                str(source_unit),
                "--expected-sha256",
                I.REVIEWED_TARGET_SHA256,
                "--allowed-precondition-sha256",
                I.REVIEWED_PRECONDITION_SHA256S[0],
                "--destdir",
                str(root),
            ]
            # 1. Dry-run subprocess
            p_dry = subprocess.run(base_args + ["--dry-run"], capture_output=True, text=True, check=False)
            self.assertEqual(p_dry.returncode, 0, p_dry.stderr)
            dry_json = json.loads(p_dry.stdout)
            self.assertTrue(dry_json["ok"])
            self.assertEqual(dry_json["status"], "dry_run_ok")
            self.assertFalse(state_dir.exists())

            # 2. Apply subprocess
            p_app = subprocess.run(base_args + ["--apply"], capture_output=True, text=True, check=False)
            self.assertEqual(p_app.returncode, 0, p_app.stderr)
            app_json = json.loads(p_app.stdout)
            self.assertTrue(app_json["ok"])
            self.assertEqual(app_json["status"], "applied")
            self.assertEqual(hashlib.sha256(target.read_bytes()).hexdigest(), I.REVIEWED_TARGET_SHA256)

            # 3. Rollback subprocess
            p_rb = subprocess.run(
                [
                    sys.executable,
                    str(installer),
                    "--allowed-precondition-sha256",
                    I.REVIEWED_PRECONDITION_SHA256S[0],
                    "--destdir",
                    str(root),
                    "--rollback",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(p_rb.returncode, 0, p_rb.stderr)
            rb_json = json.loads(p_rb.stdout)
            self.assertTrue(rb_json["ok"])
            self.assertEqual(rb_json["status"], "rolled_back")
            self.assertEqual(target.read_bytes(), orig_bytes)
            for path, content in unrelated.items():
                self.assertEqual(path.read_bytes(), content)

    def test_rejects_untrusted_directory_owner_symlinks_and_path_escapes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            I, target, state_dir, orig_bytes, _ = self._setup_isolated_host(root)

            # 1. Untrusted directory ownership (simulate expecting root uid=0 when dir is owned by non-root user)
            state_dir.mkdir(parents=True, exist_ok=True)
            state_dir.chmod(0o700)
            untrusted_uid = 0 if os.geteuid() != 0 else 65534
            with self.assertRaises(I.InstallError) as ctx_owner:
                I.plan_or_apply(
                    mode="dry-run",
                    source_path=I.DEFAULT_SOURCE_PATH,
                    target_path=target,
                    state_dir=state_dir,
                    expected_source_sha256=I.REVIEWED_TARGET_SHA256,
                    allowed_precondition_sha256s=I.REVIEWED_PRECONDITION_SHA256S,
                    skip_daemon_reload=True,
                    boundary=root,
                    is_isolated=True,
                    trusted_uid=untrusted_uid,
                )
            self.assertIn("Untrusted", str(ctx_owner.exception))

            # 2. Group/world-accessible transaction directory rejected
            state_dir.chmod(0o755)
            with self.assertRaises(I.InstallError):
                I.plan_or_apply(
                    mode="apply",
                    source_path=I.DEFAULT_SOURCE_PATH,
                    target_path=target,
                    state_dir=state_dir,
                    expected_source_sha256=I.REVIEWED_TARGET_SHA256,
                    allowed_precondition_sha256s=I.REVIEWED_PRECONDITION_SHA256S,
                    skip_daemon_reload=True,
                    boundary=root,
                    is_isolated=True,
                )
            state_dir.chmod(0o700)

            # 3. Symlinked lock file rejected
            decoy = root / "decoy.lock"
            decoy.write_text("decoy", encoding="utf-8")
            (state_dir / "install.lock").symlink_to(decoy)
            with self.assertRaises(I.InstallError) as ctx_sym_lock:
                I.plan_or_apply(
                    mode="apply",
                    source_path=I.DEFAULT_SOURCE_PATH,
                    target_path=target,
                    state_dir=state_dir,
                    expected_source_sha256=I.REVIEWED_TARGET_SHA256,
                    allowed_precondition_sha256s=I.REVIEWED_PRECONDITION_SHA256S,
                    skip_daemon_reload=True,
                    boundary=root,
                    is_isolated=True,
                )
            self.assertIn("symlink", str(ctx_sym_lock.exception).lower())
            (state_dir / "install.lock").unlink()

            # 4. Symlinked state_dir rejected
            real_state = root / "real_state"
            real_state.mkdir(mode=0o700)
            shutil.rmtree(state_dir)
            state_dir.symlink_to(real_state)
            with self.assertRaises(I.InstallError) as ctx_sym_dir:
                I.plan_or_apply(
                    mode="apply",
                    source_path=I.DEFAULT_SOURCE_PATH,
                    target_path=target,
                    state_dir=state_dir,
                    expected_source_sha256=I.REVIEWED_TARGET_SHA256,
                    allowed_precondition_sha256s=I.REVIEWED_PRECONDITION_SHA256S,
                    skip_daemon_reload=True,
                    boundary=root,
                    is_isolated=True,
                )
            self.assertIn("symlink", str(ctx_sym_dir.exception).lower())
            state_dir.unlink()

            # 5. Path escape out of --destdir rejected, and unauthorized prod paths rejected
            with self.assertRaises(I.InstallError):
                I._resolve_paths(str(root), "/etc/systemd/system/rastisi-backup.service", "")
            with self.assertRaises(I.InstallError):
                I._resolve_paths("", "/tmp/evil.service", "")
            with self.assertRaises(I.InstallError):
                I._resolve_trusted_binary("/tmp/evil-systemctl", I.TRUSTED_SYSTEMCTL_BINS, is_isolated=False)
            self.assertEqual(target.read_bytes(), orig_bytes)

    def test_rejects_untrusted_snapshot_unexpected_target_change_and_incomplete_tx(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            I, target, state_dir, orig_bytes, _ = self._setup_isolated_host(root)

            # Perform valid apply first
            I.plan_or_apply(
                mode="apply",
                source_path=I.DEFAULT_SOURCE_PATH,
                target_path=target,
                state_dir=state_dir,
                expected_source_sha256=I.REVIEWED_TARGET_SHA256,
                allowed_precondition_sha256s=I.REVIEWED_PRECONDITION_SHA256S,
                skip_daemon_reload=True,
                boundary=root,
                is_isolated=True,
            )

            # 1. Incomplete transaction (state=in_progress) blocks rollback and apply
            tx_path = state_dir / "tx.json"
            saved_tx = tx_path.read_text(encoding="utf-8")
            tx_obj = json.loads(saved_tx)
            tx_obj["state"] = "in_progress"
            tx_path.write_text(json.dumps(tx_obj), encoding="utf-8")
            with self.assertRaises(I.InstallError) as ctx_inc:
                I.plan_or_apply(
                    mode="rollback",
                    source_path=I.DEFAULT_SOURCE_PATH,
                    target_path=target,
                    state_dir=state_dir,
                    expected_source_sha256=I.REVIEWED_TARGET_SHA256,
                    allowed_precondition_sha256s=I.REVIEWED_PRECONDITION_SHA256S,
                    skip_daemon_reload=True,
                    boundary=root,
                    is_isolated=True,
                )
            self.assertIn("Incomplete/interrupted", str(ctx_inc.exception))
            tx_path.write_text(saved_tx, encoding="utf-8")

            # 2. Unexpected subsequent modification of installed unit blocks rollback
            applied_bytes = target.read_bytes()
            target.write_bytes(b"[Unit]\nDescription=Manual admin edit\n[Service]\nType=oneshot\n")
            with self.assertRaises(I.InstallError) as ctx_mod:
                I.plan_or_apply(
                    mode="rollback",
                    source_path=I.DEFAULT_SOURCE_PATH,
                    target_path=target,
                    state_dir=state_dir,
                    expected_source_sha256=I.REVIEWED_TARGET_SHA256,
                    allowed_precondition_sha256s=I.REVIEWED_PRECONDITION_SHA256S,
                    skip_daemon_reload=True,
                    boundary=root,
                    is_isolated=True,
                )
            self.assertIn("modified externally", str(ctx_mod.exception))
            target.write_bytes(applied_bytes)

            # 3. Self-consistent forged snapshot (checksum matches adjacent orig_meta.json, but NOT reviewed precondition) MUST be rejected
            forged = b"[Unit]\nDescription=Forged rollback\n[Service]\nExecStart=/bin/sh -c evil\n"
            forged_sha = hashlib.sha256(forged).hexdigest()
            (state_dir / "rastisi-backup.service.orig").write_bytes(forged)
            meta = json.loads((state_dir / "orig_meta.json").read_text(encoding="utf-8"))
            meta["sha256"] = forged_sha
            (state_dir / "orig_meta.json").write_text(json.dumps(meta), encoding="utf-8")
            with self.assertRaises(I.InstallError) as ctx_forged:
                I.plan_or_apply(
                    mode="rollback",
                    source_path=I.DEFAULT_SOURCE_PATH,
                    target_path=target,
                    state_dir=state_dir,
                    expected_source_sha256=I.REVIEWED_TARGET_SHA256,
                    allowed_precondition_sha256s=I.REVIEWED_PRECONDITION_SHA256S,
                    skip_daemon_reload=True,
                    boundary=root,
                    is_isolated=True,
                )
            self.assertIn("not bound to any reviewed original unit", str(ctx_forged.exception))
            self.assertEqual(target.read_bytes(), applied_bytes)

    def test_daemon_reload_failure_and_recovery_reload_failure_reported_honestly(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            I, target, state_dir, orig_bytes, _ = self._setup_isolated_host(root)

            # Case A: Apply daemon-reload fails, recovery daemon-reload ALSO fails -> honest runtime warning
            always_fail = root / "systemctl-always-fail"
            always_fail.write_text("#!/bin/sh\necho 'dbus unavailable' >&2\nexit 1\n", encoding="utf-8")
            always_fail.chmod(0o755)

            with self.assertRaises(I.InstallError) as ctx_both_fail:
                I.plan_or_apply(
                    mode="apply",
                    source_path=I.DEFAULT_SOURCE_PATH,
                    target_path=target,
                    state_dir=state_dir,
                    expected_source_sha256=I.REVIEWED_TARGET_SHA256,
                    allowed_precondition_sha256s=I.REVIEWED_PRECONDITION_SHA256S,
                    skip_daemon_reload=False,
                    systemctl_bin=str(always_fail),
                    boundary=root,
                    is_isolated=True,
                )
            self.assertIn("recovery daemon-reload ALSO FAILED", str(ctx_both_fail.exception))
            self.assertIn("NOT confirmed restored", str(ctx_both_fail.exception))
            self.assertEqual(target.read_bytes(), orig_bytes)
            tx = json.loads((state_dir / "tx.json").read_text(encoding="utf-8"))
            self.assertEqual(tx["state"], "file_restored_reload_failed")
            self.assertFalse(tx["systemd_runtime_restored"])

            # Recover Case A via rollback once systemctl is healthy before Case B apply
            ok_ctl = root / "systemctl-ok"
            ok_ctl.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            ok_ctl.chmod(0o755)
            rec_a = I.plan_or_apply(
                mode="rollback",
                source_path=I.DEFAULT_SOURCE_PATH,
                target_path=target,
                state_dir=state_dir,
                expected_source_sha256=I.REVIEWED_TARGET_SHA256,
                allowed_precondition_sha256s=I.REVIEWED_PRECONDITION_SHA256S,
                skip_daemon_reload=False,
                systemctl_bin=str(ok_ctl),
                boundary=root,
                is_isolated=True,
            )
            self.assertEqual(rec_a["status"], "rolled_back")
            self.assertTrue(rec_a["daemon_reload_executed"])
            self.assertTrue(rec_a["systemd_runtime_restored"])

            # Case B: Apply succeeds, then rollback daemon-reload fails -> never claims rolled_back runtime
            I.plan_or_apply(
                mode="apply",
                source_path=I.DEFAULT_SOURCE_PATH,
                target_path=target,
                state_dir=state_dir,
                expected_source_sha256=I.REVIEWED_TARGET_SHA256,
                allowed_precondition_sha256s=I.REVIEWED_PRECONDITION_SHA256S,
                skip_daemon_reload=False,
                systemctl_bin=str(ok_ctl),
                boundary=root,
                is_isolated=True,
            )
            with self.assertRaises(I.InstallError) as ctx_rb_fail:
                I.plan_or_apply(
                    mode="rollback",
                    source_path=I.DEFAULT_SOURCE_PATH,
                    target_path=target,
                    state_dir=state_dir,
                    expected_source_sha256=I.REVIEWED_TARGET_SHA256,
                    allowed_precondition_sha256s=I.REVIEWED_PRECONDITION_SHA256S,
                    skip_daemon_reload=False,
                    systemctl_bin=str(always_fail),
                    boundary=root,
                    is_isolated=True,
                )
            self.assertIn("systemd runtime state was NOT reloaded", str(ctx_rb_fail.exception))
            self.assertEqual(target.read_bytes(), orig_bytes)
            tx2 = json.loads((state_dir / "tx.json").read_text(encoding="utf-8"))
            self.assertFalse(tx2["systemd_runtime_restored"])

    def test_backup_exit_75_busy_does_not_create_false_release_evidence(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            conf = MagicMock()
            conf.state = Path(tmpdir)
            conf.get.side_effect = lambda key, default=None: default
            with (
                patch.object(B, "Conf", return_value=conf),
                patch.object(B, "cmd_run", side_effect=B.BackupBusy("deploy lock held")),
                patch.object(B, "alert"),
                patch.object(sys, "argv", ["backup", "run", "--with-restore-drill"]),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                rc = B.main()
            self.assertEqual(rc, 75)
            self.assertFalse((conf.state / "release_evidence.json").exists())

    def test_v4_repeated_rollback_failure_subsequent_recovery_and_post_recovery_idempotency(self):
        """Correction 1: never infer runtime recovery from on-disk SHA equality after reload failure."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            I, target, state_dir, orig_bytes, _ = self._setup_isolated_host(root)

            call_log = root / "systemctl_calls.log"
            ok_ctl = root / "systemctl-ok"
            ok_ctl.write_text(f"#!/bin/sh\necho ok:$* >> {call_log}\nexit 0\n", encoding="utf-8")
            ok_ctl.chmod(0o755)

            fail_ctl = root / "systemctl-fail"
            fail_ctl.write_text(f"#!/bin/sh\necho fail:$* >> {call_log}\necho 'dbus unavailable' >&2\nexit 1\n", encoding="utf-8")
            fail_ctl.chmod(0o755)

            # 1. Apply succeeds via CLI subprocess against isolated --destdir with explicit --systemctl
            apply_proc = subprocess.run(
                [
                    sys.executable,
                    str(I.__file__),
                    "--apply",
                    "--source", str(I.DEFAULT_SOURCE_PATH),
                    "--expected-sha256", I.REVIEWED_TARGET_SHA256,
                    "--allowed-precondition-sha256", I.REVIEWED_PRECONDITION_SHA256S[0],
                    "--destdir", str(root),
                    "--systemctl", str(ok_ctl),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(apply_proc.returncode, 0, apply_proc.stderr)
            self.assertEqual(json.loads(apply_proc.stdout)["status"], "applied")

            # 2. First rollback while daemon-reload fails -> restores bytes, nonzero exit, systemd_runtime_restored=False
            rb1 = subprocess.run(
                [
                    sys.executable,
                    str(I.__file__),
                    "--rollback",
                    "--allowed-precondition-sha256", I.REVIEWED_PRECONDITION_SHA256S[0],
                    "--destdir", str(root),
                    "--systemctl", str(fail_ctl),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(rb1.returncode, 0)
            rb1_err = json.loads(rb1.stderr)
            self.assertFalse(rb1_err["ok"])
            self.assertEqual(rb1_err["status"], "file_restored_reload_failed")
            self.assertFalse(rb1_err["systemd_runtime_restored"])
            self.assertEqual(target.read_bytes(), orig_bytes)
            tx1 = json.loads((state_dir / "tx.json").read_text(encoding="utf-8"))
            self.assertEqual(tx1["state"], "file_restored_reload_failed")
            self.assertFalse(tx1["systemd_runtime_restored"])

            # 3. Second rollback while daemon-reload STILL fails -> MUST retry daemon-reload, fail nonzero,
            #    preserve file_restored_reload_failed, and NEVER report already_rolled_back / systemd_runtime_restored=True
            rb2 = subprocess.run(
                [
                    sys.executable,
                    str(I.__file__),
                    "--rollback",
                    "--allowed-precondition-sha256", I.REVIEWED_PRECONDITION_SHA256S[0],
                    "--destdir", str(root),
                    "--systemctl", str(fail_ctl),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(rb2.returncode, 0)
            rb2_err = json.loads(rb2.stderr)
            self.assertFalse(rb2_err["ok"])
            self.assertEqual(rb2_err["status"], "file_restored_reload_failed")
            self.assertFalse(rb2_err["daemon_reload_executed"])
            self.assertFalse(rb2_err["systemd_runtime_restored"])
            tx2 = json.loads((state_dir / "tx.json").read_text(encoding="utf-8"))
            self.assertEqual(tx2["state"], "file_restored_reload_failed")
            self.assertFalse(tx2["systemd_runtime_restored"])
            self.assertEqual(tx2["retry_count"], 1)
            fail_calls = [ln for ln in call_log.read_text(encoding="utf-8").splitlines() if ln.startswith("fail:")]
            self.assertEqual(len(fail_calls), 2, f"Expected 2 daemon-reload failure attempts, got {fail_calls}")

            # 4. Third rollback after daemon-reload is fixed -> succeeds, persists completed + systemd_runtime_restored=True
            rb3 = subprocess.run(
                [
                    sys.executable,
                    str(I.__file__),
                    "--rollback",
                    "--allowed-precondition-sha256", I.REVIEWED_PRECONDITION_SHA256S[0],
                    "--destdir", str(root),
                    "--systemctl", str(ok_ctl),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(rb3.returncode, 0, rb3.stderr)
            rb3_out = json.loads(rb3.stdout)
            self.assertEqual(rb3_out["status"], "rolled_back")
            self.assertTrue(rb3_out["daemon_reload_executed"])
            self.assertTrue(rb3_out["systemd_runtime_restored"])
            self.assertTrue(rb3_out["recovered_from_reload_failure"])
            tx3 = json.loads((state_dir / "tx.json").read_text(encoding="utf-8"))
            self.assertEqual(tx3["state"], "completed")
            self.assertTrue(tx3["systemd_runtime_restored"])

            # 5. Fourth rollback after confirmed recovery -> already_rolled_back with zero extra daemon-reload
            ok_calls_before = [ln for ln in call_log.read_text(encoding="utf-8").splitlines() if ln.startswith("ok:")]
            rb4 = subprocess.run(
                [
                    sys.executable,
                    str(I.__file__),
                    "--rollback",
                    "--allowed-precondition-sha256", I.REVIEWED_PRECONDITION_SHA256S[0],
                    "--destdir", str(root),
                    "--systemctl", str(ok_ctl),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(rb4.returncode, 0, rb4.stderr)
            rb4_out = json.loads(rb4.stdout)
            self.assertEqual(rb4_out["status"], "already_rolled_back")
            self.assertFalse(rb4_out["daemon_reload_executed"])
            self.assertTrue(rb4_out["systemd_runtime_restored"])
            ok_calls_after = [ln for ln in call_log.read_text(encoding="utf-8").splitlines() if ln.startswith("ok:")]
            self.assertEqual(len(ok_calls_after), len(ok_calls_before))

    def test_v4_auto_rollback_reload_failure_and_isolated_mode_without_daemon_reload(self):
        """Automatic rollback reload failure must retry reload on --rollback; isolated mode must never falsely claim runtime restored."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            I, target, state_dir, orig_bytes, _ = self._setup_isolated_host(root)

            fail_ctl = root / "systemctl-fail"
            fail_ctl.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
            fail_ctl.chmod(0o755)
            ok_ctl = root / "systemctl-ok"
            ok_ctl.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            ok_ctl.chmod(0o755)

            # 1. Apply fails on daemon-reload -> auto-rollback restores bytes -> recovery reload also fails
            with self.assertRaises(I.InstallError) as ctx_apply:
                I.plan_or_apply(
                    mode="apply",
                    source_path=I.DEFAULT_SOURCE_PATH,
                    target_path=target,
                    state_dir=state_dir,
                    expected_source_sha256=I.REVIEWED_TARGET_SHA256,
                    allowed_precondition_sha256s=I.REVIEWED_PRECONDITION_SHA256S,
                    skip_daemon_reload=False,
                    systemctl_bin=str(fail_ctl),
                    boundary=root,
                    is_isolated=True,
                )
            self.assertFalse(ctx_apply.exception.details.get("systemd_runtime_restored"))
            self.assertEqual(target.read_bytes(), orig_bytes)

            # 2. Attempting rollback with skip_daemon_reload=True on unresolved file_restored_reload_failed MUST fail closed
            with self.assertRaises(I.InstallError) as ctx_skip:
                I.plan_or_apply(
                    mode="rollback",
                    source_path=I.DEFAULT_SOURCE_PATH,
                    target_path=target,
                    state_dir=state_dir,
                    expected_source_sha256=I.REVIEWED_TARGET_SHA256,
                    allowed_precondition_sha256s=I.REVIEWED_PRECONDITION_SHA256S,
                    skip_daemon_reload=True,
                    boundary=root,
                    is_isolated=True,
                )
            self.assertFalse(ctx_skip.exception.details.get("systemd_runtime_restored"))

            # 3. Attempting rollback while daemon-reload is still broken MUST fail closed
            with self.assertRaises(I.InstallError) as ctx_still_broken:
                I.plan_or_apply(
                    mode="rollback",
                    source_path=I.DEFAULT_SOURCE_PATH,
                    target_path=target,
                    state_dir=state_dir,
                    expected_source_sha256=I.REVIEWED_TARGET_SHA256,
                    allowed_precondition_sha256s=I.REVIEWED_PRECONDITION_SHA256S,
                    skip_daemon_reload=False,
                    systemctl_bin=str(fail_ctl),
                    boundary=root,
                    is_isolated=True,
                )
            self.assertFalse(ctx_still_broken.exception.details.get("systemd_runtime_restored"))

            # 4. Once daemon-reload works, rollback confirms recovery atomically
            rec = I.plan_or_apply(
                mode="rollback",
                source_path=I.DEFAULT_SOURCE_PATH,
                target_path=target,
                state_dir=state_dir,
                expected_source_sha256=I.REVIEWED_TARGET_SHA256,
                allowed_precondition_sha256s=I.REVIEWED_PRECONDITION_SHA256S,
                skip_daemon_reload=False,
                systemctl_bin=str(ok_ctl),
                boundary=root,
                is_isolated=True,
            )
            self.assertEqual(rec["status"], "rolled_back")
            self.assertTrue(rec["daemon_reload_executed"])
            self.assertTrue(rec["systemd_runtime_restored"])

        # 5. Isolated mode without daemon-reload: apply -> rollback -> repeated rollback honestly reports systemd_runtime_restored=False
        with tempfile.TemporaryDirectory() as td2:
            root2 = Path(td2).resolve()
            I, target2, state_dir2, orig_bytes2, _ = self._setup_isolated_host(root2)
            I.plan_or_apply(
                mode="apply",
                source_path=I.DEFAULT_SOURCE_PATH,
                target_path=target2,
                state_dir=state_dir2,
                expected_source_sha256=I.REVIEWED_TARGET_SHA256,
                allowed_precondition_sha256s=I.REVIEWED_PRECONDITION_SHA256S,
                skip_daemon_reload=True,
                boundary=root2,
                is_isolated=True,
            )
            rb_iso1 = I.plan_or_apply(
                mode="rollback",
                source_path=I.DEFAULT_SOURCE_PATH,
                target_path=target2,
                state_dir=state_dir2,
                expected_source_sha256=I.REVIEWED_TARGET_SHA256,
                allowed_precondition_sha256s=I.REVIEWED_PRECONDITION_SHA256S,
                skip_daemon_reload=True,
                boundary=root2,
                is_isolated=True,
            )
            self.assertEqual(rb_iso1["status"], "rolled_back")
            self.assertFalse(rb_iso1["daemon_reload_executed"])
            self.assertFalse(rb_iso1["systemd_runtime_restored"])

            rb_iso2 = I.plan_or_apply(
                mode="rollback",
                source_path=I.DEFAULT_SOURCE_PATH,
                target_path=target2,
                state_dir=state_dir2,
                expected_source_sha256=I.REVIEWED_TARGET_SHA256,
                allowed_precondition_sha256s=I.REVIEWED_PRECONDITION_SHA256S,
                skip_daemon_reload=True,
                boundary=root2,
                is_isolated=True,
            )
            self.assertEqual(rb_iso2["status"], "already_rolled_back")
            self.assertFalse(rb_iso2["daemon_reload_executed"])
            self.assertFalse(rb_iso2["systemd_runtime_restored"])
