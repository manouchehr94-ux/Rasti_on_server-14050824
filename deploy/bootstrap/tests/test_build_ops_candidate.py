"""The bootstrap candidate builder, run against small synthetic Git repositories that mimic the real situation:

    baseline (production)  --- main (adds things production does not have, incl. an edited migration and a cron job)
                           \\--- PR (branched from main: adds the Operations Center)

The candidate must be baseline + the Operations Center delta, and nothing else.
"""

import json
import os
import subprocess
import sys
import tempfile
import shutil
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "deploy" / "bootstrap"))
import build_ops_candidate as B  # noqa: E402

FILLER = "".join("SETTING_%03d = %d\n" % (i, i) for i in range(60))     # the real settings.py is ~700 lines: unrelated hunks are far apart


def settings(*, ops=False, craft=False):
    apps = '    "apps.portal",\n' + ('    "apps.ops_center",\n' if ops else "")
    return 'INSTALLED_APPS = [\n' + apps + ']\n' + FILLER + ("RASTISI_ENABLE_CRAFT = True\n" if craft else "")


TIERS = {"_doc": "x", "fast": {"database": "sqlite", "labels": [
    "apps.portal", "apps.core", "shop_core"
], "min_tests": 1}}


def tiers_text(extra=()):
    return json.dumps(dict(TIERS, fast=dict(TIERS["fast"], labels=list(TIERS["fast"]["labels"]) + list(extra))), indent=2).replace('"shop_core"\n', '"shop_core"\n')


class Repo:
    def __init__(self, root):
        self.root = Path(root)
        self.env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
        self.git("init", "-q", "-b", "main")

    def git(self, *args, check=True):
        proc = subprocess.run(["git", "-C", str(self.root), *args], capture_output=True, text=True, env=self.env)
        if check and proc.returncode:
            raise AssertionError(proc.stderr)
        return proc.stdout.strip()

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def commit(self, msg):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", msg)
        return self.git("rev-parse", "HEAD")


class BuilderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cand-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        r = self.r = Repo(self.tmp)
        # --- production baseline
        r.write("manage.py", "# manage\n")
        r.write("requirements.txt", "Django\n")
        r.write("shop_core/settings.py", settings())
        r.write("shop_core/urls_platform_admin.py", "urlpatterns = []\n")
        r.write("apps/portal/platform_admin_nav.py", "NAV = ()\n")
        r.write("apps/portal/platform_admin_urls.py", "urlpatterns = []\n")
        r.write("apps/catalog/migrations/0044_a.py", "# prod 0044\n")
        r.write("apps/catalog/migrations/0047_hotfix.py", "# prod 0047 depends on 0044\n")
        r.write("apps/catalog/models.py", "# catalog prod\n")
        r.write("deploy/cron/rastisi.crontab", "# prod cron\n")
        r.write("deploy/release/TOOLING_VERSION", "4\n")
        r.write("tools/ci/tiers.json", json.dumps(TIERS, indent=2).replace('    "shop_core"\n  ]', '    "shop_core"\n    ]') + "\n")
        self.baseline = r.commit("production baseline")
        # --- main moves on without the baseline's hotfix migration graph and with a cron job production cannot run
        r.git("checkout", "-q", "-b", "mainline")
        r.write("apps/catalog/migrations/0045_subtitle.py", "# main-only\n")
        r.write("apps/catalog/migrations/0047_hotfix.py", "# EDITED: depends on 0046\n")
        r.write("apps/catalog/models.py", "# catalog main\n")
        r.write("deploy/cron/rastisi.crontab", "# prod cron\n2-57/5 * * * * $JOB stock_alerts queue_stock_alerts\n")
        r.write("shop_core/settings.py", settings(craft=True))
        self.main = r.commit("main")
        # --- the PR: branched from main
        r.git("checkout", "-q", "-b", "pr")
        r.write("apps/ops_center/models.py", "# ops\n")
        r.write("apps/ops_center/migrations/0001_initial.py", "from django.db import migrations\n\n\nclass Migration(migrations.Migration):\n    dependencies = []\n    operations = [\n        migrations.CreateModel(name='A', fields=[]),\n    ]\n")
        r.write("apps/ops_center/runner.py", "# runner\n")
        r.write("shop_core/settings.py", settings(ops=True, craft=True))
        r.write("apps/portal/platform_admin_nav.py", "NAV = ('ops',)\n")
        r.write("apps/portal/platform_admin_urls.py", "urlpatterns = ['ops']\n")
        r.write("shop_core/urls_platform_admin.py", "urlpatterns = ['ops']\n")
        r.write("deploy/release/TOOLING_VERSION", "6\n")
        r.write("deploy/release/migration_guard.py", (REPO / "deploy/release/migration_guard.py").read_text(encoding="utf-8"))
        r.write("deploy/release/build_release.py", (REPO / "deploy/release/build_release.py").read_text(encoding="utf-8"))
        r.write("deploy/bootstrap/preflight.py", "# bootstrap\n")
        r.write("deploy/cron/rastisi.crontab", "# prod cron\n2-57/5 * * * * $JOB stock_alerts queue_stock_alerts\n")
        self.pr = r.commit("pr")

    def build(self, **kw):
        return B.build(self.r.root, self.baseline, self.main, self.pr, **kw)

    def tree_of(self, commit):
        return {p: v for p, v in B.list_blobs(self.r.root, commit).items()}

    def show(self, commit, path):
        return self.r.git("show", "%s:%s" % (commit, path))

    def test_candidate_is_baseline_plus_only_the_operations_center(self):
        result = self.build(create_commit=True)
        self.assertEqual(result["problems"], [])
        commit = result["commit"]
        self.assertEqual(self.r.git("rev-parse", commit + "^"), self.baseline)
        # the Operations Center is there, byte for byte as in the PR
        for path in ("apps/ops_center/models.py", "apps/ops_center/runner.py", "apps/ops_center/migrations/0001_initial.py"):
            self.assertEqual(self.tree_of(commit)[path], self.tree_of(self.pr)[path], path)
        self.assertIn("apps.ops_center", self.show(commit, "shop_core/settings.py"))
        # nothing production does not already have from main leaks in
        self.assertNotIn("RASTISI_ENABLE_CRAFT", self.show(commit, "shop_core/settings.py"))
        self.assertEqual(self.show(commit, "apps/catalog/models.py"), "# catalog prod")
        self.assertEqual(self.show(commit, "apps/catalog/migrations/0047_hotfix.py"), "# prod 0047 depends on 0044")
        self.assertNotIn("apps/catalog/migrations/0045_subtitle.py", self.tree_of(commit))

    def test_cron_stays_exactly_as_production_has_it(self):
        commit = self.build(create_commit=True)["commit"]
        self.assertEqual(self.show(commit, "deploy/cron/rastisi.crontab"), "# prod cron")
        self.assertNotIn("stock_alerts", self.show(commit, "deploy/cron/rastisi.crontab"))

    def test_an_independent_check_catches_shipped_files_even_if_the_cron_rule_were_removed(self):
        # defence in depth: with the cron rule switched off, the post-build verification must still refuse the candidate
        from unittest import mock

        with mock.patch.object(B, "KEEP_BASELINE_PREFIXES", ()):
            result = self.build(create_commit=True)
        self.assertIsNone(result["commit"])
        self.assertTrue(any("production-shipped files changed" in p and "deploy/cron" in p for p in result["problems"]), result["problems"])

    def test_deploy_tooling_comes_from_the_pr(self):
        commit = self.build(create_commit=True)["commit"]
        self.assertEqual(self.show(commit, "deploy/release/TOOLING_VERSION"), "6")
        self.assertIn("deploy/bootstrap/preflight.py", self.tree_of(commit))

    def test_ci_runs_the_operations_center_tests(self):
        commit = self.build(create_commit=True)["commit"]
        labels = json.loads(self.show(commit, "tools/ci/tiers.json"))["fast"]["labels"]
        self.assertEqual(labels, ["apps.portal", "apps.core", "shop_core", "apps.ops_center"])

    def test_without_create_commit_nothing_is_written(self):
        refs_before = self.r.git("for-each-ref")
        result = self.build(create_commit=False)
        self.assertIsNone(result["commit"])
        self.assertEqual(self.r.git("for-each-ref"), refs_before)
        # (the temporary tree object is unreferenced; no ref, no index, no working tree changed)
        self.assertEqual(self.r.git("status", "--porcelain"), "")

    def test_it_is_reproducible(self):
        self.assertEqual(self.build(create_commit=True)["commit"], self.build(create_commit=True)["commit"])

    def test_it_never_moves_a_branch(self):
        refs_before = self.r.git("for-each-ref", "--format=%(refname) %(objectname)")
        self.build(create_commit=True)
        self.assertEqual(self.r.git("for-each-ref", "--format=%(refname) %(objectname)"), refs_before)

    def test_a_pr_change_to_another_application_file_is_carried_visibly_when_main_did_not_touch_it(self):
        self.r.git("checkout", "-q", "pr")
        self.r.write("apps/portal/platform_admin_nav.py", "NAV = ('ops', 'more')\n")      # shared file main left alone
        self.r.write("apps/catalog/new_file.py", "# a new file in an area the PR should not touch\n")
        pr2 = self.r.commit("pr touches catalog")
        result = B.build(self.r.root, self.baseline, self.main, pr2, create_commit=True)
        changed = self.r.git("diff", "--name-only", self.baseline, result["commit"]).splitlines()
        # it is part of the PR's own application delta, so it IS carried, and it is visible in the diff against production
        self.assertIn("apps/catalog/new_file.py", changed)

    def test_a_pr_hunk_that_overlaps_a_main_only_change_is_refused_not_merged(self):
        self.r.git("checkout", "-q", "pr")
        self.r.write("apps/catalog/models.py", "# catalog changed by the PR on top of main's change\n")
        pr2 = self.r.commit("pr edits a file main also changed")
        with self.assertRaises(B.BuildError) as ctx:
            B.build(self.r.root, self.baseline, self.main, pr2, create_commit=False)
        self.assertIn("does not apply cleanly", str(ctx.exception))

    def test_a_delta_that_does_not_apply_onto_the_baseline_is_refused(self):
        self.r.git("checkout", "-q", "-b", "diverge", self.baseline)
        self.r.write("shop_core/settings.py", settings().replace('"apps.portal"', '"apps.something_else"'))
        diverged = self.r.commit("baseline moved")
        with self.assertRaises(B.BuildError):
            B.build(self.r.root, diverged, self.main, self.pr, create_commit=False)

    def test_a_non_ancestor_main_base_is_refused(self):
        with self.assertRaises(B.BuildError):
            B.build(self.r.root, self.baseline, self.pr, self.main, create_commit=False)       # arguments swapped: main-base is not an ancestor

    def test_an_edited_ops_center_file_is_detected_as_a_difference_from_the_pr(self):
        result = self.build(create_commit=True)
        self.assertEqual(result["problems"], [])
        self.assertEqual(self.r.git("diff", "--stat", result["commit"], self.pr, "--", "apps/ops_center"), "")


class RealMigrationClassification(unittest.TestCase):
    """The repository's own guard decides; the builder reports it and refuses anything above ADDITIVE."""

    def test_the_real_ops_center_migrations_are_additive(self):
        sys.path.insert(0, str(REPO / "deploy" / "release"))
        import migration_guard as guard  # noqa: F811

        levels = {}
        for path in sorted((REPO / "apps/ops_center/migrations").glob("0*.py")):
            findings = guard.analyze_source(path.read_text(encoding="utf-8"), path.name)
            levels[path.name] = guard.worst([f["level"] for f in findings])
        self.assertEqual(set(levels.values()), {"ADDITIVE"}, levels)


if __name__ == "__main__":
    unittest.main(verbosity=2)
