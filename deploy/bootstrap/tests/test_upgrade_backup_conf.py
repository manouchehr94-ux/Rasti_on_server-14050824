"""Contract of the backup-v5.conf upgrade: add what is missing, never change what exists, be idempotent, be reversible."""

import os
import pwd
import shutil
import stat
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "deploy" / "bootstrap"))
import bootstrap_common as K  # noqa: E402
import upgrade_backup_conf as U  # noqa: E402

ORIGINAL = """# /etc/rastisi/backup-v5.conf  (owner note: keep this comment)
[backup]
env_file = /etc/rastisi/rc-20261111.env
state_dir = /var/lib/rastisi-backup-v5/state
media_root = /srv/rastisi/shared
restic_repository = /var/lib/rastisi-backup-v5/repository
restic_password_file = /var/lib/rastisi-backup-v5/private/password
config_files = /etc/rastisi/rc-20261111.env
check_read_data_subset = 100%
min_free_percent = 20
host_label = rastisi-prod
"""


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="conf-"))
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.me = pwd.getpwuid(os.getuid()).pw_name
        self.conf = self.tmp / "etc/rastisi/backup-v5.conf"
        self.conf.parent.mkdir(parents=True)
        self.conf.write_text(ORIGINAL, encoding="utf-8")
        self.conf.chmod(0o640)
        for rel in ("etc/rastisi/rc-20261111.env", "etc/rastisi/deploy.conf", "srv/rastisi/state/active.json", "srv/rastisi/state/history.jsonl"):
            f = self.tmp / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("x", encoding="utf-8")
            f.chmod(0o644)

    def plan(self, text=None):
        return U.plan(text if text is not None else self.conf.read_text(encoding="utf-8"), app_user=self.me, root=str(self.tmp))

    def keys(self, text):
        return {k: v["value"] for k, v in K.read_keys(text, "backup").items()}


class PlanTests(Case):
    def test_adds_every_missing_key_with_the_handover_values(self):
        keys = self.keys(self.plan()["text"])
        for key, value in {"active_release_file": "/srv/rastisi/state/active.json", "deploy_lock_file": "/srv/rastisi/state/deploy.lock",
                           "tmp_dir": "/var/lib/rastisi-backup-v5/tmp", "pg_bin_dir": "/usr/lib/postgresql/16/bin", "min_free_mb": "512",
                           "alert_free_percent": "25", "retention_mode": "plan-only", "keep_sets": "3", "run_restore_drill_on_run": "yes",
                           "require_restore_for_release": "yes", "release_max_age_minutes": "90", "require_independent_scratch": "yes"}.items():
            self.assertEqual(keys[key], value, key)

    def test_existing_values_are_never_changed_even_when_they_differ(self):
        result = self.plan()
        keys = self.keys(result["text"])
        self.assertEqual(keys["min_free_percent"], "20")              # the wish was 15; a human decides
        self.assertEqual(result["report"]["kept_different"]["min_free_percent"], {"existing": "20", "wanted": "15"})
        self.assertEqual(keys["check_read_data_subset"], "100%")
        self.assertEqual(keys["host_label"], "rastisi-prod")

    def test_every_original_line_survives_in_order_and_the_comment_is_kept(self):
        new_lines = self.plan()["text"].splitlines()
        original = [l for l in ORIGINAL.splitlines() if not l.startswith("config_files")]
        positions = [new_lines.index(l) for l in original]
        self.assertEqual(positions, sorted(positions))
        self.assertEqual(new_lines[0], ORIGINAL.splitlines()[0])

    def test_config_files_keeps_existing_entries_first_and_adds_only_verified_files(self):
        (self.tmp / "srv/rastisi/state/history.jsonl").unlink()
        result = self.plan()
        listed = K.parse_list(self.keys(result["text"])["config_files"])
        self.assertEqual(listed[0], "/etc/rastisi/rc-20261111.env")
        self.assertIn("/etc/rastisi/deploy.conf", listed)
        self.assertIn("/srv/rastisi/state/active.json", listed)
        self.assertNotIn("/srv/rastisi/state/history.jsonl", listed)
        self.assertTrue(any("history.jsonl" in p for p in result["report"]["problems"]))

    def test_an_unreadable_file_is_not_added(self):
        if os.geteuid() == 0:
            self.skipTest("root can read everything; the readability check cannot refuse")
        (self.tmp / "etc/rastisi/deploy.conf").chmod(0o000)
        result = self.plan()
        self.assertNotIn("/etc/rastisi/deploy.conf", K.parse_list(self.keys(result["text"])["config_files"]))

    def test_a_duplicate_key_is_refused_not_guessed(self):
        with self.assertRaises(K.ConfError):
            self.plan(ORIGINAL + "min_free_percent = 99\n")

    def test_a_missing_backup_section_is_refused(self):
        with self.assertRaises(K.ConfError):
            self.plan("[other]\na = b\n")

    def test_existing_apply_mode_retention_is_reported_and_left_alone(self):
        result = self.plan(ORIGINAL + "retention_mode = apply\n")
        self.assertEqual(self.keys(result["text"])["retention_mode"], "apply")
        self.assertTrue(any("retention_mode" in p and "apply" in p for p in result["report"]["problems"]))

    def test_an_empty_value_counts_as_missing_and_is_filled(self):
        result = self.plan(ORIGINAL + "tmp_dir =\n")
        self.assertEqual(self.keys(result["text"])["tmp_dir"], "/var/lib/rastisi-backup-v5/tmp")

    def test_plan_is_idempotent(self):
        first = self.plan()
        second = self.plan(first["text"])
        self.assertFalse(second["changed"])
        self.assertEqual(second["text"], first["text"])

    def test_the_result_is_always_valid_ini(self):
        K.validate_ini(self.plan()["text"], "backup")


class ApplyTests(Case):
    def test_apply_keeps_mode_makes_a_backup_and_second_apply_is_a_noop(self):
        before = self.conf.read_bytes()
        result = self.plan()
        backup = U.apply(self.conf, result)
        self.assertEqual(backup.read_bytes(), before)
        self.assertEqual(stat.S_IMODE(self.conf.stat().st_mode), 0o640)
        again = U.apply(self.conf, self.plan())
        self.assertIsNone(again)

    def test_rollback_restores_the_exact_bytes(self):
        before = self.conf.read_bytes()
        backup = U.apply(self.conf, self.plan())
        self.assertNotEqual(self.conf.read_bytes(), before)
        U.rollback(self.conf, backup)
        self.assertEqual(self.conf.read_bytes(), before)

    def test_plan_only_is_the_default_and_writes_nothing(self):
        before = self.conf.read_bytes()
        rc = U.main(["--conf", str(self.conf), "--app-user", self.me, "--root", str(self.tmp)])
        self.assertEqual(rc, 0)
        self.assertEqual(self.conf.read_bytes(), before)
        self.assertEqual([p.name for p in self.conf.parent.iterdir() if ".bak" in p.name], [])

    def test_a_failed_write_leaves_the_original_untouched(self):
        before = self.conf.read_bytes()
        result = self.plan()
        original_replace = os.replace

        def boom(*a, **k):
            raise OSError("disk full")

        os.replace = boom
        try:
            with self.assertRaises(OSError):
                U.apply(self.conf, result)
        finally:
            os.replace = original_replace
        self.assertEqual(self.conf.read_bytes(), before)
        self.assertEqual([p.name for p in self.conf.parent.iterdir() if p.name.endswith(".new")], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
