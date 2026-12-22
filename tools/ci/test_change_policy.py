import change_policy
"""Exercise classification and documentation checks against real Git objects."""
from pathlib import Path
import json
import os
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from change_policy import FULL_JOBS, REHEARSAL, assess_gate, classify, git, independent_review_required, reviewed_by_owner
from documentation_checks import check

POLICY_SCRIPT = Path(__file__).with_name("change_policy.py").resolve()


class RepositoryTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        cwd = Path.cwd()
        os.chdir(temp.name)
        self.addCleanup(os.chdir, cwd)
        git("init", "-q", "-b", "main")
        git("config", "user.email", "ci@example.invalid")
        git("config", "user.name", "CI")
        Path("docs").mkdir()
        self.write("README.md", "# Readme\n")
        self.write("docs/PROJECT_STATUS.md", "# وضعیت\n")
        self.write("app.py", "version = 1\n")
        self.base = self.record()
        git("switch", "-q", "-c", "candidate")

    def write(self, path, text):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def record(self):
        git("add", "-A")
        git("commit", "-qm", "fixture")
        return self.head()

    @staticmethod
    def head():
        return git("rev-parse", "HEAD").decode().strip()

    def candidate(self, *, new_base=None):
        head = self.record()
        git("switch", "-q", "main")
        if new_base is not None:
            new_base()
        base = self.head()
        git("merge", "--quiet", "--no-ff", "-m", "integrate", head)
        return dict(event="pull_request", base=base, head=head, tested=self.head(), base_ref="main")

    def process(self):
        event = self.candidate()
        decision = classify(**event)
        self.assertEqual(decision.route, "docs")
        return check(event["base"], event["tested"], decision.changes, git)

    def test_documentation_url_link_anchor_and_reference(self):
        self.write("README.md", """# Readme
[1]: docs/PROJECT_STATUS.md#وضعیت
[وضعیت][1]
[صفحه](docs/PROJECT_STATUS.md)
[جهانی](https://example.invalid)
```text
[ignored](nonexistent.txt)
```
""")
        self.assertEqual(self.process(), [])

    def test_broken_local_link_and_hidden_sensitive_value(self):
        value = "gh" + "p_" + ("aB2" * 12)
        self.write("README.md", f"# Readme\n[private]({value})\n[missing](./missing.md)\n")
        problems = self.process()
        self.assertTrue(any("broken local Markdown link" in p for p in problems))
        self.assertTrue(any("possible secret" in p for p in problems))
        self.assertNotIn(value, str(problems))

    def test_documentation_generic_secret_assignment_inside_code(self):
        value = "Kv2" * 7
        self.write("README.md", f"# Readme\n~~~text\nSERVICE_PASSWORD = '{value}'\n~~~\n")
        self.assertIn("README.md:3: possible secret or oversized line", self.process())

    def test_invalid_utf8(self):
        Path("README.md").write_bytes(b"# invalid \xff\n")
        self.assertTrue(any("invalid UTF-8" in p for p in self.process()))

    def test_missing_heading_and_unclosed_fence(self):
        self.write("README.md", "Markdown\n```sh\n")
        self.assertTrue(any("missing heading or unclosed code fence" in p for p in self.process()))

    def test_removed_link_target(self):
        self.write("README.md", "# Readme\n[status](docs/PROJECT_STATUS.md)\n")
        self.record()
        git("branch", "-f", "main", "HEAD")
        Path("docs/PROJECT_STATUS.md").unlink()
        self.assertTrue(any("inbound link" in p for p in self.process()))

    def test_renamed_heading_breaks_reference_in_an_unchanged_document(self):
        self.write("README.md", "# Readme\n[status][guide]\n[guide]: docs/PROJECT_STATUS.md#وضعیت\n")
        git("branch", "-f", "main", self.record())
        self.write("docs/PROJECT_STATUS.md", "# گزارش تازه\n")
        self.assertIn("docs/PROJECT_STATUS.md: removed anchor still has an inbound link (line 3)", self.process())

    def test_removed_explicit_anchor_breaks_markdown_link(self):
        self.write("README.md", "# Readme\n[status](docs/PROJECT_STATUS.md#stable)\n")
        self.write("docs/PROJECT_STATUS.md", '# Status\n<a id="stable"></a>\n')
        git("branch", "-f", "main", self.record())
        self.write("docs/PROJECT_STATUS.md", "# Status\n")
        self.assertIn("docs/PROJECT_STATUS.md: removed anchor still has an inbound link (line 2)", self.process())

    def test_updated_inbound_link_and_unrelated_existing_invalid_link(self):
        self.write("README.md", "# Readme\n[status](docs/PROJECT_STATUS.md#وضعیت)\n")
        self.write("docs/legacy.md", "# Legacy\n[old](PROJECT_STATUS.md#already-missing)\n")
        git("branch", "-f", "main", self.record())
        self.write("README.md", "# Readme\n[status](docs/PROJECT_STATUS.md#new-heading)\n")
        self.write("docs/PROJECT_STATUS.md", "# New heading\n")
        self.assertEqual(self.process(), [])

    def test_unlinked_heading_can_be_removed(self):
        self.write("docs/PROJECT_STATUS.md", "# New status\n")
        self.assertEqual(self.process(), [])

    def test_renames_between_two_allowed_paths_are_delete_and_add(self):
        Path("docs/PROJECT_STATUS.md").rename("docs/RELEASE_WORKFLOW.md")
        decision = classify(**self.candidate())
        self.assertEqual(decision.route, "docs")
        self.assertEqual({c.status for c in decision.changes}, {"D", "A"})

    def test_rename_outside_allowlist(self):
        Path("README.md").rename("OTHER.md")
        self.assertEqual(classify(**self.candidate()).route, "full")

    def test_docs_with_python(self):
        self.write("README.md", "# Changed\n")
        self.write("app.py", "version = 2\n")
        self.assertEqual(classify(**self.candidate()).route, "full")

    def test_unknown_paths_use_full(self):
        for path in ("static/site.css", "apps/content/README.md", "tests/data/receipt.md", ".github/workflows/ci.yml",
                     "tools/ci/change_policy.py", "tools/qa/test_gate.py",
                     "apps/demo/tests/test_example.py", "docs/not-on-allowlist.md"):
            with self.subTest(path=path):
                git("switch", "-q", "candidate")
                git("reset", "--hard", self.base)
                git("branch", "-f", "main", self.base)
                self.write(path, "test change\n")
                self.assertEqual(classify(**self.candidate()).route, "full")

    def test_symlink_at_approved_path_routes_full(self):
        Path("README.md").unlink()
        Path("README.md").symlink_to("app.py")
        self.assertEqual(classify(**self.candidate()).route, "full")

    def test_gitlink_at_approved_path_routes_full(self):
        Path("README.md").unlink()
        git("update-index", "--add", "--cacheinfo", f"160000,{self.base},README.md")
        git("commit", "-qm", "switch to gitlink")
        head = self.head()
        git("switch", "-q", "main")
        git("merge", "-q", "--no-ff", head, "-m", "integrate")
        decision = classify(event="pull_request", base=self.base, head=head, tested=self.head(), base_ref="main")
        self.assertEqual(decision.route, "full")

    def test_actual_diff_agrees_after_base_moves(self):
        self.write("README.md", "# Changed\n")

        def move_base():
            self.write("app.py", "version = 2\n")
            self.record()

        self.assertEqual(classify(**self.candidate(new_base=move_base)).route, "docs")

    def test_wrong_head_and_checkout_are_full(self):
        self.write("README.md", "# Changed\n")
        event = self.candidate()
        self.assertEqual(classify(**{**event, "head": event["base"]}).route, "full")
        self.assertEqual(classify(**{**event, "tested": event["head"]}).route, "full")

    def test_incomplete_git_protocol_and_git_error_are_full(self):
        self.write("README.md", "# Changed\n")
        event = self.candidate()
        for raw in (b":100644 100644 01 01 M\0README.md", b"\0", b"unrecognized\0README.md\0"):
            with self.subTest(raw=raw), patch("change_policy.git", side_effect=lambda *a: raw if a[0] == "diff" else git(*a)):
                self.assertEqual(classify(**event).route, "full")
        with patch("change_policy.git", side_effect=subprocess.CalledProcessError(1, "git")):
            self.assertEqual(classify(**event).route, "full")

    def test_main_push_and_manual_nightly_release(self):
        self.write("README.md", "# Changed\n")
        head = self.record()
        event = dict(event="push", base=self.base, head=head, tested=head, base_ref="main")
        self.assertEqual(classify(**event).route, "docs")
        self.assertEqual(classify(**{**event, "base_ref": "release/deploy"}).route, "full")
        for trigger in ("schedule", "workflow_dispatch", "workflow_call"):
            self.assertEqual(classify(**{**event, "event": trigger}).route, "full")
        self.assertEqual(classify(**event, release=True).route, "full")

    def test_agents_fast_with_independent_content_review(self):
        self.write("AGENTS.md", "# Changes to instructions\n")
        result = classify(**self.candidate())
        self.assertEqual(result.route, "docs")
        self.assertTrue(independent_review_required(result.changes))


    def test_independent_review_rerun_on_diverged_pr_reads_new_review(self):
        self.write("AGENTS.md", "# Policy instructions\n")

        def move_base():
            self.write("app.py", "version = 2\n")
            self.record()

        event = self.candidate(new_base=move_base)
        git("switch", "--detach", event["base"])
        payload = {
            "pull_request": {
                "base": {"sha": event["base"]}, "head": {"sha": event["head"]},
                "user": {"login": "author"},
            },
            "repository": {"owner": {"login": "owner"}},
        }
        self.write("event.json", json.dumps(payload))
        env = {**os.environ, "GITHUB_EVENT_NAME": "pull_request_target",
               "GITHUB_EVENT_PATH": str(Path("event.json").resolve()), "GITHUB_STEP_SUMMARY": ""}
        args = [sys.executable, "-I", "-B", str(POLICY_SCRIPT), "reviews",
                "--merge", event["tested"], "--reviews", "reviews.json"]
        approval = {"user": {"login": "owner"}, "state": "APPROVED", "commit_id": event["head"]}
        for reviews, expected in (([], 1), ([approval], 0), ([{**approval, "commit_id": event["base"]}], 1)):
            self.write("reviews.json", json.dumps(reviews))
            result = subprocess.run(args, env=env, capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, expected, result.stdout + result.stderr)


class GateTests(unittest.TestCase):
    def results(self, value):
        return {job: {"result": "success" if job == "policy" else value}
                for job in ("policy", *FULL_JOBS, REHEARSAL)}

    def test_complete_fast_and_full_results(self):
        self.assertTrue(assess_gate("docs", self.results("skipped"), rehearsal="skip")[0])
        self.assertTrue(assess_gate("full", self.results("success"), rehearsal="run")[0])

    def test_reusable_release_requires_full_except_existing_rehearsal_rule(self):
        self.assertFalse(assess_gate("docs", self.results("skipped"), rehearsal="skip", release=True)[0])
        self.assertFalse(assess_gate("full", self.results("success"), rehearsal="run", release=True)[0])
        results = self.results("success")
        results[REHEARSAL] = {"result": "skipped"}
        self.assertTrue(assess_gate("full", results, rehearsal="skip", release=True)[0])

    def test_exact_release_requires_successful_rehearsal_when_requested(self):
        results = self.results("success")
        self.assertTrue(assess_gate("full", results, rehearsal="run", release=True, require_rehearsal=True)[0])
        self.assertFalse(assess_gate("full", results, rehearsal="skip", release=True, require_rehearsal=True)[0])
        results[REHEARSAL] = {"result": "skipped"}
        self.assertFalse(assess_gate("full", results, rehearsal="run", release=True, require_rehearsal=True)[0])
        self.assertFalse(assess_gate("full", results, rehearsal="skip", release=True, require_rehearsal=True)[0])

    def test_rehearsal_is_skipped_only_when_policy_explicitly_allows_it(self):
        results = self.results("success")
        results[REHEARSAL] = {"result": "skipped"}
        self.assertTrue(assess_gate("full", results, rehearsal="skip")[0])
        self.assertFalse(assess_gate("full", results, rehearsal="run")[0])
        self.assertFalse(assess_gate("full", results, rehearsal=None)[0])
        self.assertFalse(assess_gate("docs", self.results("skipped"), rehearsal="run")[0])
        results.pop(REHEARSAL)
        self.assertFalse(assess_gate("full", results, rehearsal="skip")[0])

    def test_failures_cancellations_missing_and_unexpected_skips_block(self):
        for value, label in (("failure", "FAILED"), ("cancelled", "CANCELLED"), (None, "NOT RUN"), ("skipped", "SKIPPED")):
            with self.subTest(value=value):
                results = self.results("success")
                results.pop("tests-tenant")
                if value:
                    results["tests-tenant"] = {"result": value}
                passed, summary = assess_gate("full", results, rehearsal="run")
                self.assertFalse(passed)
                self.assertIn(f"tests-tenant | {label} | expected SUCCESS", summary)

    def test_failed_docs_and_missing_route_fail(self):
        results = self.results("skipped")
        results["policy"] = {"result": "failure"}
        self.assertFalse(assess_gate("docs", results, rehearsal="skip")[0])
        self.assertFalse(assess_gate("", results, rehearsal="skip")[0])

    def test_review_exact_owner_and_head_only(self):
        head = "a" * 40
        args = dict(owner="owner", author="writer", head=head)
        good = {"user": {"login": "owner"}, "state": "APPROVED", "commit_id": head, "id": 1}
        self.assertTrue(reviewed_by_owner([good], **args))
        self.assertFalse(reviewed_by_owner([good], **{**args, "author": "owner"}))
        self.assertFalse(reviewed_by_owner([good], **{**args, "head": "b" * 40}))
        self.assertFalse(reviewed_by_owner([{**good, "user": {"login": "writer"}}], **args))
        for state in ("DISMISSED", "CHANGES_REQUESTED"):
            self.assertFalse(reviewed_by_owner([good, {**good, "state": state, "id": 2}], **args))


if __name__ == "__main__":
    unittest.main()


class SoloOwnerPolicyConfirmationTests(unittest.TestCase):
    REPO = "manouchehr94-ux/Rasti_on_server-14050824"
    HEAD = "a" * 40
    HEAD2 = "b" * 40

    def test_exact_head_owner_comment_confirms_solo_owner_pr(self):
        comments = [
            {
                "id": 10,
                "created_at": "2026-12-21T10:00:00Z",
                "user": {"login": "manouchehr94-ux", "type": "User"},
                "author_association": "OWNER",
                "body": f"Reviewed diff.\nRASTISI-OWNER-CONFIRM-POLICY: {self.REPO}#70@{self.HEAD}",
            }
        ]
        ok, mode = change_policy.owner_policy_confirmed(
            [], comments, author="manouchehr94-ux", owner="manouchehr94-ux",
            repo=self.REPO, pr_number=70, head=self.HEAD,
        )
        self.assertTrue(ok)
        self.assertEqual(mode, "solo_owner_head_confirmation")

    def test_head_change_invalidates_solo_owner_confirmation(self):
        comments = [
            {
                "id": 10,
                "created_at": "2026-12-21T10:00:00Z",
                "user": {"login": "manouchehr94-ux", "type": "User"},
                "author_association": "OWNER",
                "body": f"RASTISI-OWNER-CONFIRM-POLICY: {self.REPO}#70@{self.HEAD}",
            }
        ]
        ok, mode = change_policy.owner_policy_confirmed(
            [], comments, author="manouchehr94-ux", owner="manouchehr94-ux",
            repo=self.REPO, pr_number=70, head=self.HEAD2,
        )
        self.assertFalse(ok)
        self.assertEqual(mode, "missing")

    def test_spoofed_non_owner_bot_quoted_or_wrong_pr_rejected(self):
        bad_comments = [
            # Wrong user
            {"id": 1, "created_at": "2026-12-21T10:00:00Z", "user": {"login": "attacker", "type": "User"},
             "author_association": "CONTRIBUTOR", "body": f"RASTISI-OWNER-CONFIRM-POLICY: {self.REPO}#70@{self.HEAD}"},
            # Bot masquerading
            {"id": 2, "created_at": "2026-12-21T10:01:00Z", "user": {"login": "manouchehr94-ux", "type": "Bot"},
             "author_association": "OWNER", "body": f"RASTISI-OWNER-CONFIRM-POLICY: {self.REPO}#70@{self.HEAD}"},
            # Missing OWNER association
            {"id": 3, "created_at": "2026-12-21T10:02:00Z", "user": {"login": "manouchehr94-ux", "type": "User"},
             "author_association": "COLLABORATOR", "body": f"RASTISI-OWNER-CONFIRM-POLICY: {self.REPO}#70@{self.HEAD}"},
            # Quoted line (not standalone)
            {"id": 4, "created_at": "2026-12-21T10:03:00Z", "user": {"login": "manouchehr94-ux", "type": "User"},
             "author_association": "OWNER", "body": f"> RASTISI-OWNER-CONFIRM-POLICY: {self.REPO}#70@{self.HEAD}"},
            # Wrong PR number
            {"id": 5, "created_at": "2026-12-21T10:04:00Z", "user": {"login": "manouchehr94-ux", "type": "User"},
             "author_association": "OWNER", "body": f"RASTISI-OWNER-CONFIRM-POLICY: {self.REPO}#69@{self.HEAD}"},
        ]
        ok, mode = change_policy.owner_policy_confirmed(
            [], bad_comments, author="manouchehr94-ux", owner="manouchehr94-ux",
            repo=self.REPO, pr_number=70, head=self.HEAD,
        )
        self.assertFalse(ok)
        self.assertEqual(mode, "missing")

    def test_later_owner_revoke_comment_cancels_confirmation(self):
        comments = [
            {"id": 10, "created_at": "2026-12-21T10:00:00Z", "user": {"login": "manouchehr94-ux", "type": "User"},
             "author_association": "OWNER", "body": f"RASTISI-OWNER-CONFIRM-POLICY: {self.REPO}#70@{self.HEAD}"},
            {"id": 11, "created_at": "2026-12-21T10:05:00Z", "user": {"login": "manouchehr94-ux", "type": "User"},
             "author_association": "OWNER", "body": f"RASTISI-OWNER-REVOKE-POLICY: {self.REPO}#70@{self.HEAD}"},
        ]
        ok, mode = change_policy.owner_policy_confirmed(
            [], comments, author="manouchehr94-ux", owner="manouchehr94-ux",
            repo=self.REPO, pr_number=70, head=self.HEAD,
        )
        self.assertFalse(ok)
        self.assertEqual(mode, "missing")

    def test_deleted_or_edited_owner_comment_is_rejected_on_reevaluation(self):
        # Deleted comment -> absent from GitHub API comments list
        ok, mode = change_policy.owner_policy_confirmed(
            [], [], author="manouchehr94-ux", owner="manouchehr94-ux",
            repo=self.REPO, pr_number=70, head=self.HEAD,
        )
        self.assertFalse(ok)
        self.assertEqual(mode, "missing")

        # Edited comment where directive was removed or altered
        edited_comments = [
            {
                "id": 10,
                "created_at": "2026-12-21T10:00:00Z",
                "user": {"login": "manouchehr94-ux", "type": "User"},
                "author_association": "OWNER",
                "body": f"Previously confirmed, now withdrawn (removed directive for {self.HEAD})",
            }
        ]
        ok, mode = change_policy.owner_policy_confirmed(
            [], edited_comments, author="manouchehr94-ux", owner="manouchehr94-ux",
            repo=self.REPO, pr_number=70, head=self.HEAD,
        )
        self.assertFalse(ok)
        self.assertEqual(mode, "missing")

    def test_invalid_pr_number_head_or_identity_fails_closed(self):
        valid_comment = [
            {
                "id": 10,
                "created_at": "2026-12-21T10:00:00Z",
                "user": {"login": "manouchehr94-ux", "type": "User"},
                "author_association": "OWNER",
                "body": f"RASTISI-OWNER-CONFIRM-POLICY: {self.REPO}#70@{self.HEAD}",
            }
        ]
        for kwargs in (
            {"owner": "manouchehr94-ux", "repo": self.REPO, "pr_number": 0, "head": self.HEAD},
            {"owner": "manouchehr94-ux", "repo": self.REPO, "pr_number": -5, "head": self.HEAD},
            {"owner": "manouchehr94-ux", "repo": self.REPO, "pr_number": 70, "head": "not-a-sha"},
            {"owner": "", "repo": self.REPO, "pr_number": 70, "head": self.HEAD},
            {"owner": "manouchehr94-ux", "repo": "", "pr_number": 70, "head": self.HEAD},
        ):
            ok, mode = change_policy.owner_policy_confirmed(
                [], valid_comment, author="manouchehr94-ux", **kwargs,
            )
            self.assertFalse(ok, kwargs)
            self.assertEqual(mode, "missing")


class PolicySourceWorkflowContractTests(unittest.TestCase):
    WORKFLOW_PATH = Path(__file__).resolve().parents[2] / ".github/workflows/ci-policy-source.yml"

    def test_workflow_keeps_only_pull_request_target_without_issue_comment_or_dispatch(self):
        text = self.WORKFLOW_PATH.read_text(encoding="utf-8")
        self.assertNotIn("issue_comment:", text)
        self.assertNotIn("workflow_dispatch:", text)
        self.assertIn("pull_request_target:", text)
        self.assertIn("branches: [main]", text)
        self.assertIn('[[ "$PR_NUMBER" =~ ^[1-9][0-9]*$ ]]', text)
        self.assertIn("ref: ${{ steps.pr.outputs.base_sha }}", text)
        self.assertNotIn("ref: ${{ steps.pr.outputs.head_sha }}", text)
        self.assertIn('context="CI Policy Source Review"', text)
