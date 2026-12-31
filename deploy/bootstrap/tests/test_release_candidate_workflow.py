"""release-candidate.yml must stay a safe, faithful sibling of release.yml.

The Operations Center trusts a candidate only because this workflow ran on main:
- It must NEVER gain a deploy path, a production SSH key, or write/id-token permissions.
- Its plan, build, and ci jobs must never reference secrets or an environment, and must not
  drift away from the ones release.yml actually deploys.
- Its optional finalize-portable-receipt job runs ONLY after [plan, build, ci] succeed on
  refs/heads/main, under the dedicated protected 'release-receipt-signer' environment, with
  ONLY read permissions and ONLY the dedicated Ed25519 receipt signing secret.
- Its YAML structure and every embedded shell block must pass strict parser and bash -n checks.
"""

import re
import subprocess
import unittest
from pathlib import Path

import yaml

WORKFLOWS = Path(__file__).resolve().parents[3] / ".github" / "workflows"
CANDIDATE = (WORKFLOWS / "release-candidate.yml").read_text(encoding="utf-8")
RELEASE = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
CI_WORKFLOW = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")


def jobs(text):
    """name -> text of that job (from its '  name:' line to the next top-level job)."""
    start = text.index("\njobs:\n") + len("\njobs:\n")
    blocks, current, name = {}, [], None
    for line in text[start:].splitlines():
        match = re.match(r"^  ([a-z][a-z0-9_-]*):\s*$", line)
        if match:
            if name:
                blocks[name] = "\n".join(current).rstrip()
            name, current = match.group(1), [line]
        elif name is not None:
            current.append(line)
    if name:
        blocks[name] = "\n".join(current).rstrip()
    return blocks


def steps(block):
    """The list of '      - ' step texts of a job."""
    out, current = [], []
    for line in block.splitlines():
        if line.startswith("      - "):
            if current:
                out.append("\n".join(current))
            current = [line]
        elif current:
            current.append(line)
    if current:
        out.append("\n".join(current))
    return out


def step_named(block, title):
    found = [s for s in steps(block) if re.search(r"^\s+(- )?name: " + re.escape(title) + r"\s*$", s, re.M)]
    assert len(found) == 1, (title, len(found))
    return found[0]


def strip_comments(text):
    return "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))


class SafetyTests(unittest.TestCase):
    def test_it_cannot_deploy(self):
        job_map = jobs(CANDIDATE)
        self.assertEqual(sorted(job_map), ["build", "ci", "finalize-portable-receipt", "plan"])
        code = strip_comments(CANDIDATE)
        for forbidden in ("ssh", "remote_client", "DEPLOY_", "known_hosts", "rastisi_gate", "workflow_call:"):
            self.assertNotIn(forbidden, code, forbidden)
        self.assertNotRegex(code, r"(?m)^  deploy:")                       # no deploy job
        self.assertNotRegex(code, r"needs:.*\bdeploy\b")
        # Non-signing jobs must never declare an environment
        for name in ("plan", "build", "ci"):
            self.assertNotIn("environment:", strip_comments(job_map[name]), name)
        # finalize-portable-receipt is strictly gated behind [plan, build, ci], main, and dedicated signer environment
        signer_job = strip_comments(job_map["finalize-portable-receipt"])
        self.assertIn("environment: release-receipt-signer", signer_job)
        self.assertIn("needs: [plan, build, ci]", signer_job)
        self.assertIn("inputs.portable_mode == true && !failure() && !cancelled()", signer_job)
        self.assertIn('refs/heads/main', signer_job)

    def test_it_uses_no_secret_and_only_read_permissions(self):
        code = strip_comments(CANDIDATE)
        self.assertNotIn("write", code.replace("write_text", ""))
        self.assertRegex(CANDIDATE, r"(?m)^permissions:\n  contents: read\n  actions: read\n")
        self.assertNotIn("id-token", code)
        job_map = jobs(CANDIDATE)
        # plan, build, and ci must NEVER reference any secret
        for name in ("plan", "build", "ci"):
            self.assertNotIn("secrets.", strip_comments(job_map[name]), name)
        # finalize-portable-receipt may ONLY reference the dedicated Ed25519 receipt signing key
        signer_secrets = sorted(set(re.findall(r"secrets\.[A-Za-z0-9_]+", strip_comments(job_map["finalize-portable-receipt"]))))
        self.assertEqual(signer_secrets, ["secrets.RASTISI_CI_RECEIPT_SIGNING_KEY"])
        self.assertRegex(job_map["finalize-portable-receipt"], r"(?m)^    permissions:\n      contents: read\n      actions: read\n")

    def test_it_runs_only_on_demand(self):
        triggers = CANDIDATE[CANDIDATE.index("\non:\n"):CANDIDATE.index("\npermissions:")]
        self.assertIn("workflow_dispatch:", triggers)
        for forbidden in ("pull_request", "push:", "schedule", "workflow_run", "pull_request_target"):
            self.assertNotIn(forbidden, triggers, forbidden)

    def test_the_run_title_names_the_exact_commit(self):
        # the Operations Center identifies the run by this title; it comes from the workflow file on main, not from a caller
        self.assertIn("run-name: Release candidate ${{ inputs.sha }}", CANDIDATE)

    def test_actions_are_pinned_to_commits_like_in_release_yml(self):
        for line in CANDIDATE.splitlines():
            if "uses: actions/" in line:
                self.assertRegex(line, r"uses: actions/[a-z-]+@[0-9a-f]{40}", line)

    def test_workflow_yaml_and_shell_blocks_are_valid(self):
        """P0-11: Every modified workflow parses cleanly as YAML and every bash run block passes bash -n."""
        for wf_name in ("release-candidate.yml", "release.yml", "ci.yml"):
            parsed = yaml.safe_load((WORKFLOWS / wf_name).read_text(encoding="utf-8"))
            self.assertIsInstance(parsed, dict, wf_name)
            self.assertIn("jobs", parsed, wf_name)

        parsed_cand = yaml.safe_load(CANDIDATE)
        self.assertEqual(sorted(parsed_cand["jobs"].keys()), ["build", "ci", "finalize-portable-receipt", "plan"])
        shell_count = 0
        for job_id, job_def in parsed_cand["jobs"].items():
            for idx, step in enumerate(job_def.get("steps") or []):
                script = step.get("run")
                if not script:
                    continue
                shell_count += 1
                # Replace GitHub Actions expressions with safe shell placeholders for syntax checking
                sanitized = re.sub(r"\$\{\{[^}]*\}\}", "GHA_EXPR", script)
                proc = subprocess.run(["bash", "-n"], input=sanitized, text=True, capture_output=True)
                self.assertEqual(
                    proc.returncode,
                    0,
                    f"bash -n failed for job={job_id} step={idx} ({step.get('name')}): {proc.stderr}",
                )
        self.assertGreaterEqual(shell_count, 8)


class DriftTests(unittest.TestCase):
    def setUp(self):
        self.c, self.r = jobs(CANDIDATE), jobs(RELEASE)

    def test_the_ci_job_is_identical(self):
        self.assertEqual(self.c["ci"], self.r["ci"])
        self.assertIn("require_rehearsal: true", self.c["ci"])

    def test_the_build_job_is_release_ymls_build_job_plus_the_candidate_record(self):
        build_release_steps = steps(self.r["build"])
        build_candidate_steps = steps(self.c["build"])
        self.assertEqual(build_candidate_steps[:len(build_release_steps)], build_release_steps)
        self.assertEqual(len(build_candidate_steps), len(build_release_steps) + 2)
        header_c = self.c["build"].split("    steps:")[0]
        header_r = self.r["build"].split("    steps:")[0]
        self.assertEqual(header_c, header_r)

    def test_the_plan_steps_that_decide_what_is_allowed_are_identical(self):
        def without_closing_sentence(text):
            # the ONE deliberate difference: the summary's last line says what happens next (release.yml waits for approval)
            return "\n".join(l for l in text.splitlines() if "Nothing has been deployed" not in l)

        for title in ("The commit must come from an allowed release branch",
                      "The commit being replaced must be an ancestor (no unrelated history)",
                      "Migration report",
                      "Refuse online releases requiring an offline migration plan"):
            self.assertEqual(without_closing_sentence(step_named(self.c["plan"], title)),
                             without_closing_sentence(step_named(self.r["plan"], title)), title)
        self.assertIn("This workflow never deploys", step_named(self.c["plan"], "Migration report"))

    def test_the_plan_still_refuses_migrations_above_additive(self):
        self.assertIn("NONE|ADDITIVE) ;;", self.c["plan"])

    def test_the_candidate_record_carries_what_the_operations_center_checks(self):
        record = step_named(self.c["build"], "Candidate record (read by the Operations Center through the GitHub API)")
        for field in ('"schema": 1', '"repository"', '"workflow": "Release candidate"', '"run_id"', '"run_attempt"', '"sha"', '"from_sha"',
                      '"artifact_name"', '"artifact_sha256"', '"migration_report"'):
            self.assertIn(field, record)
        self.assertIn("name: candidate-${{ needs.plan.outputs.sha }}", self.c["build"])
        self.assertIn("name: release-${{ needs.plan.outputs.sha }}", self.c["build"])

    def test_names_match_what_the_operations_center_reads(self):
        text = (Path(__file__).resolve().parents[3] / "apps/ops_center/services/ci_integration.py").read_text(encoding="utf-8")
        self.assertIn('RELEASE_CANDIDATE_WORKFLOW_FILE = "release-candidate.yml"', text)
        self.assertIn('RELEASE_CANDIDATE_WORKFLOW_NAME = "Release candidate"', text)
        self.assertIn('CI_JOB_PREFIX = "Tests for exactly this commit / "', text)
        self.assertIn("name: Tests for exactly this commit", self.c["ci"])
        self.assertIn("name: Tests for exactly this commit", self.r["ci"])

    def test_portable_baseline_required_jobs_match_real_github_api_job_names(self):
        """P0-18: Every BASELINE_REQUIRED_CI_JOBS entry must match an actual job name in release-candidate.yml or ci.yml."""
        import sys
        release_dir = str(Path(__file__).resolve().parents[2] / "release")
        if release_dir not in sys.path:
            sys.path.insert(0, release_dir)
        import portable_bundle as PB

        cand_yaml = yaml.safe_load(CANDIDATE)
        ci_yaml = yaml.safe_load(CI_WORKFLOW)
        ci_prefix = cand_yaml["jobs"]["ci"]["name"] + " / "
        real_names = {
            cand_yaml["jobs"]["plan"]["name"],
            cand_yaml["jobs"]["build"]["name"],
        }
        for _jid, jdef in ci_yaml["jobs"].items():
            if jdef.get("name"):
                real_names.add(ci_prefix + jdef["name"])
        for req_job in PB.BASELINE_REQUIRED_CI_JOBS:
            self.assertIn(req_job, real_names, f"Baseline required job not found in workflow definitions: {req_job!r}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
