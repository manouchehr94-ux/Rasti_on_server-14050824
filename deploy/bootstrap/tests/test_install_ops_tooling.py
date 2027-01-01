"""The transactional installer against a fake host tree, including a failure injected at every step and crashes without cleanup.

The 'host' is a temporary directory laid out like the production server (old tooling, old backup script, old units, the existing
backup-v5.conf, a deploy lock). Every test that fails or crashes compares the complete host tree before and after.
"""

import hashlib
import json
import os
import shutil
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "deploy" / "bootstrap"))
import bootstrap_common as K  # noqa: E402
import install_ops_tooling as I  # noqa: E402


def snapshot(root: Path) -> dict:
    """Every file under root: relative path -> (sha256, mode); every directory -> mode; symlinks -> target."""
    state = {}
    for path in sorted(root.rglob("*")):
        rel = str(path.relative_to(root))
        if rel.startswith("var/lib/rastisi-bootstrap"):
            continue                                   # the transaction record itself is expected to appear
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode):
            state[rel] = ("link", os.readlink(str(path)))
        elif stat.S_ISDIR(info.st_mode):
            state[rel] = ("dir", stat.S_IMODE(info.st_mode))
        else:
            state[rel] = (K.sha256_file(path), stat.S_IMODE(info.st_mode))
    return state


class HostCase(unittest.TestCase):
    def setUp(self):
        self.work = Path(tempfile.mkdtemp(prefix="bootstrap-"))
        self.addCleanup(shutil.rmtree, str(self.work), True)
        self.host_root = self.work / "host"
        self.source = self.work / "source"
        (self.source / "deploy").mkdir(parents=True)
        for sub in ("release", "backup", "bootstrap"):
            shutil.copytree(str(REPO / "deploy" / sub), str(self.source / "deploy" / sub), ignore=shutil.ignore_patterns("tests", "__pycache__", "selftest", "stubs"))
        manifest_text = I.build_manifest(self.source)
        self.manifest = self.work / "manifest.sha256"
        self.manifest.write_text(manifest_text, encoding="utf-8")
        self.manifest_sha = hashlib.sha256(manifest_text.encode()).hexdigest()
        self.build_host()
        self.out = []

    # ------------------------------------------------------------------------------------------------------ the old host
    def build_host(self):
        h = self.host_root
        lib = h / "usr/local/lib/rastisi"
        (lib / "smoke.d").mkdir(parents=True)
        for name in ("rastisi_common.py", "rastisi_release.py", "rastisi_gate.py", "migration_guard.py"):
            (lib / name).write_text("# OLD %s\n" % name, encoding="utf-8")
        (lib / "TOOLING_VERSION").write_text("5-resumable-offline-review-cancel\n", encoding="utf-8")
        (lib / "smoke.d" / "20-auth-forms.py").write_text("# OLD smoke\n", encoding="utf-8")
        (h / "usr/local/lib/rastisi-backup").mkdir(parents=True)
        (h / "usr/local/lib/rastisi-backup/rastisi_backup.py").write_text("# OLD backup script\nprint('old')\n", encoding="utf-8")
        (h / "etc/systemd/system").mkdir(parents=True)
        (h / "etc/systemd/system/rastisi-backup.service").write_text("[Service]\n# OLD unit\n", encoding="utf-8")
        (h / "etc/rastisi").mkdir(parents=True)
        (h / "etc/rastisi/rc-20261111.env").write_text("DATABASE_URL=postgres://u:pw-not-real@h/db\n", encoding="utf-8")
        (h / "etc/rastisi/deploy.conf").write_text("[rastisi]\nbackup_mode = laptop\n", encoding="utf-8")
        (h / "etc/rastisi/backup-v5.conf").write_text(
            "[backup]\nenv_file = /etc/rastisi/rc-20261111.env\nstate_dir = /var/lib/rastisi-backup-v5/state\nmedia_root = /srv/rastisi/shared\n"
            "restic_repository = /var/lib/rastisi-backup-v5/repository\nrestic_password_file = /var/lib/rastisi-backup-v5/private/password\n"
            "config_files = /etc/rastisi/rc-20261111.env\ncheck_read_data_subset = 100%\n", encoding="utf-8")
        (h / "etc/rastisi/backup-v5.conf").chmod(0o640)
        (h / "srv/rastisi/state").mkdir(parents=True)
        (h / "srv/rastisi/state/deploy.lock").write_text("", encoding="utf-8")
        (h / "srv/rastisi/state/active.json").write_text(json.dumps({"sha": "9" * 40, "current": "r1"}), encoding="utf-8")
        (h / "var/lib/rastisi-backup-v5").mkdir(parents=True)
        for p in (h / "etc/rastisi").iterdir():
            if p.is_file() and p.suffix != ".conf":
                p.chmod(0o644)

    def host(self):
        return I.Host(str(self.host_root), real=False, app_user="nobody", deploy_user="nobody")

    def run_install(self, *, apply=True, txn="t1"):
        return I.run_transaction(self.host(), self.source, self.manifest, self.manifest_sha, apply=apply, txn_id=txn, out=self.out.append)

    def rollback(self, txn="t1"):
        return I.rollback_directory(self.host(), self.host_root / "var/lib/rastisi-bootstrap" / txn, self.source, self.manifest, self.manifest_sha, out=self.out.append)

    def lock_inode(self):
        return os.stat(str(self.host_root / "srv/rastisi/state/deploy.lock")).st_ino


class DryRunAndVerification(HostCase):
    def test_dry_run_changes_nothing_and_lists_every_step(self):
        before = snapshot(self.host_root)
        summary = self.run_install(apply=False)
        self.assertEqual(snapshot(self.host_root), before)
        self.assertFalse((self.host_root / "var/lib/rastisi-bootstrap").exists())
        self.assertEqual(len(summary["steps"]), len(I.STEPS))
        self.assertFalse(summary["applied"])

    def test_manifest_hash_must_match_the_independently_supplied_value(self):
        with self.assertRaises(I.InstallError):
            I.run_transaction(self.host(), self.source, self.manifest, "0" * 64, apply=False)

    def test_a_changed_source_file_is_refused_before_anything_moves(self):
        before = snapshot(self.host_root)
        (self.source / "deploy/backup/rastisi_backup.py").write_text("print('tampered')\n", encoding="utf-8")
        with self.assertRaises(I.InstallError) as ctx:
            self.run_install()
        self.assertIn("rastisi_backup.py", str(ctx.exception))
        self.assertEqual(snapshot(self.host_root), before)

    def test_an_extra_or_missing_file_in_the_manifest_is_refused(self):
        lines = self.manifest.read_text().splitlines()
        trimmed = self.work / "m2"
        trimmed.write_text("\n".join(lines[1:]) + "\n")
        with self.assertRaises(I.InstallError):
            I.run_transaction(self.host(), self.source, trimmed, hashlib.sha256(trimmed.read_bytes()).hexdigest(), apply=False)
        extra = self.work / "m3"
        extra.write_text("\n".join(lines) + "\n" + "a" * 64 + "  deploy/release/rastisi_release.py.evil\n")
        with self.assertRaises(I.InstallError):
            I.run_transaction(self.host(), self.source, extra, hashlib.sha256(extra.read_bytes()).hexdigest(), apply=False)

    def test_a_symlink_in_the_source_is_refused(self):
        target = self.source / "deploy/release/migration_guard.py"
        data = target.read_bytes()
        target.unlink()
        (self.work / "elsewhere.py").write_bytes(data)
        target.symlink_to(self.work / "elsewhere.py")
        with self.assertRaises(I.InstallError):
            self.run_install(apply=False)


class SuccessfulInstall(HostCase):
    def test_install_puts_everything_in_place_without_enabling_or_starting_anything(self):
        lock_before = self.lock_inode()
        summary = self.run_install()
        self.assertTrue(summary["applied"])
        h = self.host_root
        lib = h / "usr/local/lib/rastisi"
        self.assertEqual((lib / "TOOLING_VERSION").read_text().strip(), (self.source / "deploy/release/TOOLING_VERSION").read_text().strip())
        for name in ("rastisi_gate_local.py", "local_gate_ssh.py", "remote_client.py", "backup_evidence.py"):
            self.assertTrue((lib / name).is_file(), name)
            self.assertEqual(stat.S_IMODE((lib / name).stat().st_mode) & 0o022, 0)
        self.assertEqual(stat.S_IMODE((lib / "run_current_job.sh").stat().st_mode), 0o755)
        # the previous tooling tree is retained, byte for byte, as the exchange sibling
        old = h / ("usr/local/lib/rastisi-tools-%s" % self.manifest_sha[:12])
        self.assertEqual((old / "TOOLING_VERSION").read_text().strip(), "5-resumable-offline-review-cancel")
        self.assertEqual((old / "rastisi_release.py").read_text(), "# OLD rastisi_release.py\n")
        self.assertNotIn("OLD", (h / "usr/local/lib/rastisi-backup/rastisi_backup.py").read_text())
        for unit in I.BACKUP_UNITS + (I.OPS_UNIT, I.OWNER_SIGNER_UNIT):
            self.assertTrue((h / "etc/systemd/system" / unit).is_file(), unit)
        self.assertTrue((h / "etc/sudoers.d/rastisi-ops-bridge").is_file())
        self.assertEqual(stat.S_IMODE((h / "etc/sudoers.d/rastisi-ops-bridge").stat().st_mode), 0o440)
        env = h / "etc/rastisi/ops-center.env"
        self.assertEqual(stat.S_IMODE(env.stat().st_mode), 0o640)
        self.assertNotIn("RASTISI_OPS_RUNNER_TOKEN", env.read_text())
        worker_env = h / "etc/rastisi/ops-worker.env"
        self.assertEqual(stat.S_IMODE(worker_env.stat().st_mode), 0o600)
        signer_env = h / "etc/rastisi/owner-signer.env"
        self.assertEqual(stat.S_IMODE(signer_env.stat().st_mode), 0o640)
        self.assertIn("RASTISI_OWNER_AUTH_ORIGIN=https://platformadmins.rastisi.ir", signer_env.read_text())
        self.assertIn("RASTISI_OWNER_AUTH_RP_ID=platformadmins.rastisi.ir", signer_env.read_text())
        self.assertRegex(worker_env.read_text(), r"RASTISI_OPS_RUNNER_TOKEN=[0-9a-f]{64}")
        for d in ("var/lib/rastisi-ops", "var/lib/rastisi-ops/artifacts"):
            self.assertEqual(stat.S_IMODE((h / d).stat().st_mode), 0o2750)
        self.assertEqual(stat.S_IMODE((h / "var/lib/rastisi-ops/portable-quarantine").stat().st_mode), 0o2770)
        self.assertEqual(stat.S_IMODE((h / "var/lib/rastisi-ops/portable-trusted").stat().st_mode), 0o2750)
        self.assertTrue((h / "etc/systemd/system/rastisi-rc-20261111.service.d/20-ops-center.conf").is_file())
        for d in ("var/lib/rastisi-ops", "var/lib/rastisi-ops/artifacts", "var/lib/rastisi-owner-signer", "var/lib/rastisi-backup-v5/tmp"):
            self.assertTrue((h / d).is_dir(), d)
        self.assertFalse((h / "var/lib/rastisi-ops/owner-grants").exists())
        self.assertFalse((h / "var/lib/rastisi-owner-grants").exists(), "grant transport is provisioned separately after the service account is verified")
        self.assertEqual(self.lock_inode(), lock_before, "the deployment lock inode must never change")
        # no timer was enabled: there is no wants/ symlink anywhere and the installer ran no systemctl enable
        self.assertEqual([p for p in (h / "etc/systemd").rglob("*.wants") if p.exists()], [])
        self.assertFalse(any("enable" in " ".join(c) or "start" in " ".join(c) for c in self.host().commands))
        # nothing the host owner had was lost: the backup-v5.conf keeps its original lines and mode
        conf = (h / "etc/rastisi/backup-v5.conf").read_text()
        self.assertIn("check_read_data_subset = 100%", conf)
        self.assertEqual(stat.S_IMODE((h / "etc/rastisi/backup-v5.conf").stat().st_mode), 0o640)
        self.assertIn("require_independent_scratch = yes", conf)

    def test_second_run_is_a_noop(self):
        self.run_install()
        after_first = snapshot(self.host_root)
        summary = self.run_install(txn="t2")
        self.assertTrue(summary.get("noop"))
        self.assertEqual(snapshot(self.host_root), after_first)

    def test_existing_ops_env_is_never_overwritten(self):
        env = self.host_root / "etc/rastisi/ops-center.env"
        env.write_text("RASTISI_GITHUB_TOKEN=owner-supplied-not-real\n", encoding="utf-8")
        env.chmod(0o640)
        self.run_install()
        self.assertEqual(env.read_text(), "RASTISI_GITHUB_TOKEN=owner-supplied-not-real\n")

    def test_manual_rollback_of_a_finished_install_restores_the_host_exactly(self):
        before = snapshot(self.host_root)
        self.run_install()
        self.assertNotEqual(snapshot(self.host_root), before)
        self.rollback()
        self.assertEqual(snapshot(self.host_root), before)

    def test_install_refuses_to_run_while_a_deployment_holds_the_lock(self):
        import fcntl

        lock = self.host_root / "srv/rastisi/state/deploy.lock"
        fd = os.open(str(lock), os.O_RDONLY)
        fcntl.flock(fd, fcntl.LOCK_EX)
        self.addCleanup(os.close, fd)
        before = snapshot(self.host_root)
        with self.assertRaises(I.InstallError) as ctx:
            self.run_install()
        self.assertIn("lock", str(ctx.exception))
        self.assertEqual(snapshot(self.host_root), before)



    def test_install_and_rollback_of_rastisi_ops_cli_and_review_tooling(self):
        summary = I.run_transaction(self.host(), self.source, self.manifest, self.manifest_sha, apply=True, out=lambda *a: None)
        self.assertTrue(summary["applied"])
        cli = self.host_root / "usr/local/bin/rastisi-ops"
        self.assertTrue(cli.is_file())
        self.assertEqual(stat.S_IMODE(cli.stat().st_mode), 0o755)
        self.assertIn("rastisi_ops_cli.py", cli.read_text(encoding="utf-8"))
        self.assertEqual((self.host_root / "usr/local/lib/rastisi/TOOLING_VERSION").read_text(encoding="utf-8").strip(), "22-unified-combined-review-carry-forward")
        lib = self.host_root / "usr/local/lib/rastisi"
        self.assertEqual(stat.S_IMODE((lib / "verify-offline-fence").stat().st_mode), 0o755)
        self.assertTrue((lib / "offline_controls/verify_host_fence.py").is_file())
        self.assertTrue((lib / "offline_service_gate.py").is_file())
        self.assertTrue((self.host_root / "usr/local/lib/rastisi/rastisi_ops_cli.py").is_file())

        I.rollback_directory(self.host(), Path(summary["transaction"]), self.source, self.manifest, self.manifest_sha, out=lambda *a: None)
        self.assertFalse(cli.exists())
        self.assertEqual((self.host_root / "usr/local/lib/rastisi/TOOLING_VERSION").read_text(encoding="utf-8").strip(), "5-resumable-offline-review-cancel")

    def test_web_dropin_loads_owner_signer_env(self):
        dropin = (REPO / "deploy/bootstrap/examples/web-dropin-ops-center.conf").read_text(encoding="utf-8")
        self.assertIn("EnvironmentFile=-/etc/rastisi/owner-signer.env", dropin)

    def test_verify_installed_catches_tampered_owner_signer_unit(self):
        self.run_install(apply=True)
        host = self.host()
        parsed = I.read_manifest(self.manifest)
        ctx = {"candidate_version": (self.source / "deploy/release/TOOLING_VERSION").read_text(encoding="utf-8").strip()}
        signer_unit = host.p("/etc/systemd/system/" + I.OWNER_SIGNER_UNIT)
        signer_unit.write_text(signer_unit.read_text(encoding="utf-8") + "# tampered\n", encoding="utf-8")
        with self.assertRaises(I.InstallError):
            I.verify_installed(host, self.source, parsed, ctx)


class FailureHandling(HostCase):
    """Inject a failure before, in the middle of, and after EVERY step; the host must return to its exact previous state."""

    def run_with_fault(self, spec, txn="f1"):
        with mock.patch.dict(os.environ, {"RASTISI_BOOTSTRAP_FAULT": spec}):
            return self.run_install(txn=txn)

    def test_a_failure_at_every_step_boundary_rolls_the_whole_host_back(self):
        before = snapshot(self.host_root)
        lock_before = self.lock_inode()
        for cls in I.STEPS:
            for when in ("before", "after"):
                with self.subTest(step=cls.name, when=when):
                    with self.assertRaises(I.InstallError):
                        self.run_with_fault("%s:%s" % (cls.name, when), txn="f-%s-%s" % (cls.name, when))
                    self.assertEqual(snapshot(self.host_root), before, "the host changed after a failure at %s %s" % (cls.name, when))
                    self.assertEqual(self.lock_inode(), lock_before)
                    # clean the leftover transaction directory so the next case starts from the same state
                    shutil.rmtree(str(self.host_root / "var/lib/rastisi-bootstrap"), ignore_errors=True)

    def test_a_failure_in_the_middle_of_the_unit_set_never_leaves_new_tooling_beside_old_units(self):
        before = snapshot(self.host_root)
        with self.assertRaises(I.InstallError):
            self.run_with_fault("systemd-units:mid")
        self.assertEqual(snapshot(self.host_root), before)
        self.assertEqual((self.host_root / "etc/systemd/system/rastisi-backup.service").read_text(), "[Service]\n# OLD unit\n")
        self.assertFalse((self.host_root / "etc/systemd/system/rastisi-ops-worker.service").exists())

    def test_the_tooling_exchange_is_the_last_step(self):
        self.assertIs(I.STEPS[-1], I.ExchangeTooling)

    def test_a_failure_right_after_the_exchange_exchanges_back(self):
        before = snapshot(self.host_root)
        with self.assertRaises(I.InstallError):
            self.run_with_fault("exchange-tooling:after")
        self.assertEqual(snapshot(self.host_root), before)
        self.assertEqual((self.host_root / "usr/local/lib/rastisi/TOOLING_VERSION").read_text().strip(), "5-resumable-offline-review-cancel")

    def test_a_crash_without_any_cleanup_is_recoverable_from_the_journal(self):
        before = snapshot(self.host_root)
        for cls in I.STEPS:
            for when in ("before", "after"):
                with self.subTest(step=cls.name, when=when):
                    txn = "c-%s-%s" % (cls.name, when)
                    with self.assertRaises(I.Crash):
                        self.run_with_fault("%s:%s:crash" % (cls.name, when), txn=txn)
                    # nothing ran the undo: the process 'died'. Now the operator rolls back from the journal.
                    self.rollback(txn)
                    self.assertEqual(snapshot(self.host_root), before, "rollback after a crash at %s %s left the host changed" % (cls.name, when))
                    shutil.rmtree(str(self.host_root / "var/lib/rastisi-bootstrap"), ignore_errors=True)

    def test_rollback_is_idempotent(self):
        before = snapshot(self.host_root)
        self.run_install()
        self.rollback()
        self.rollback()
        self.assertEqual(snapshot(self.host_root), before)

    def test_a_pre_existing_staging_directory_is_never_deleted(self):
        sibling = self.host_root / ("usr/local/lib/rastisi-tools-%s" % self.manifest_sha[:12])
        sibling.mkdir()
        (sibling / "keep.txt").write_text("not ours", encoding="utf-8")
        with self.assertRaises(I.InstallError):
            self.run_install()
        self.assertEqual((sibling / "keep.txt").read_text(), "not ours")

    def test_an_invalid_sudoers_rule_blocks_the_install(self):
        bad = self.source / "deploy/bootstrap/examples/sudoers-rastisi-ops-bridge"
        bad.write_text("@APP_USER@ ALL=(@DEPLOY_USER@) NOPASSWD: THIS IS NOT VALID (((\n", encoding="utf-8")
        manifest_text = I.build_manifest(self.source)
        self.manifest.write_text(manifest_text)
        sha = hashlib.sha256(manifest_text.encode()).hexdigest()
        if not shutil.which("visudo"):
            self.skipTest("visudo not available")
        before = snapshot(self.host_root)
        with self.assertRaises(I.InstallError) as ctx:
            I.run_transaction(self.host(), self.source, self.manifest, sha, apply=True, txn_id="bad", out=self.out.append)
        self.assertIn("sudoers", str(ctx.exception))
        self.assertEqual(snapshot(self.host_root), before)


class ExamplesAreSafe(unittest.TestCase):
    def test_sudoers_rules_are_worker_only_and_have_fixed_commands(self):
        text = (REPO / "deploy/bootstrap/examples/sudoers-rastisi-ops-bridge").read_text()
        rules = [l for l in text.splitlines() if l.strip() and not l.startswith("#") and not l.startswith("Defaults")]
        self.assertEqual(len(rules), 2)
        self.assertTrue(all(line.startswith("rastisi-ops ALL=") for line in rules))
        self.assertTrue(rules[0].endswith("NOPASSWD: /usr/bin/python3 -I /usr/local/lib/rastisi/rastisi_gate_local.py"))
        self.assertTrue(rules[1].endswith("NOPASSWD: /usr/bin/python3 -I /usr/local/lib/rastisi/ops_backup_bridge.py"))
        for line in rules:
            for forbidden in ("ALL=(ALL)", "NOPASSWD: ALL", "rastisi_release.py", "*", "/bin/sh", "/bin/bash", "systemctl"):
                self.assertNotIn(forbidden, line)

    def test_worker_unit_cannot_start_a_timer_or_run_as_root(self):
        text = (REPO / "deploy/bootstrap/examples/rastisi-ops-worker.service").read_text()
        self.assertIn("\nUser=rastisi-ops\n", text)
        self.assertIn("\nGroup=rastisi-ops\n", text)
        self.assertIn("SupplementaryGroups=rastisi", text)
        self.assertIn("EnvironmentFile=/etc/rastisi/ops-worker.env", text)
        self.assertNotIn("User=root", text)
        self.assertNotIn("rastisi-backup.timer", text)
        self.assertNotIn("NoNewPrivileges=yes", text)       # sudo needs setuid; documented in the unit
        self.assertIn("--exit-after-release", text)

    def test_owner_signer_unit_isolated_and_not_started_by_installer(self):
        text = (REPO / "deploy/bootstrap/examples/rastisi-owner-signer.service").read_text()
        self.assertIn("\nUser=rastisi-owner-signer\n", text)
        self.assertIn("\nGroup=rastisi\n", text)
        self.assertIn("SupplementaryGroups=rastisi-deploy", text)
        self.assertIn("NoNewPrivileges=yes", text)
        self.assertIn("RestrictAddressFamilies=AF_UNIX", text)
        self.assertIn("ExecStart=/usr/bin/python3 /usr/local/lib/rastisi/owner_signer_service.py serve", text)
        self.assertNotIn("systemctl", text)
        self.assertNotIn("User=root", text)

    def test_owner_signer_env_is_bound_to_the_platform_admin_origin(self):
        text = (REPO / "deploy/bootstrap/examples/owner-signer.env.example").read_text()
        self.assertIn("RASTISI_OWNER_AUTH_ORIGIN=https://platformadmins.rastisi.ir", text)
        self.assertIn("RASTISI_OWNER_AUTH_RP_ID=platformadmins.rastisi.ir", text)
        self.assertNotIn("RASTISI_OWNER_AUTH_ORIGIN=https://thermco.ir", text)



    def test_env_template_requires_signed_evidence_and_the_gate_transport(self):
        text = (REPO / "deploy/bootstrap/examples/ops-center.env.example").read_text()
        self.assertIn("RASTISI_CI_EVIDENCE_REQUIRE_HMAC=1", text)
        self.assertIn("RASTISI_RELEASE_TRANSPORT=gate", text)
        self.assertIn("RASTISI_OPS_MODE=production", text)
        self.assertRegex(text, r"(?m)^RASTISI_GITHUB_TOKEN=$")


if __name__ == "__main__":
    unittest.main(verbosity=2)
