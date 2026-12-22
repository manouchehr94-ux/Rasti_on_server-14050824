# Change-aware CI

| Trigger or change | Route |
| --- | --- |
| Pull request to main or fast-forward push to main with only approved documentation | Documentation validation and CI Policy Gate |
| Code, UI assets, test input, unknown file, policy, mixed changes, or unresolved Git provenance | Full CI |
| Nightly, manual, or release branch push | Full CI |
| Release workflow calling CI with an exact SHA and wheelhouse | Full reusable Release CI |

The exact allowlist is in [the classifier](../../tools/ci/change_policy.py).
Additions and edits must be ordinary non-executable Markdown blobs. Renames
are treated as a deletion and an addition. Local links and anchors are checked
against the tested Git tree. When a file or one of its existing anchors is
removed, unchanged Markdown is checked for inbound links to that target.
Unrelated broken links in unchanged files do not fail a new change. Keep
literal spaces or parentheses in URLs percent-encoded, and use standard
inline Markdown or reference definitions for new links. The validator checks
external URL schemes without connecting to external sites. The secret scanner
checks the tested tree with its existing exceptions and applies additional
checks to changed Markdown. It never prints matched values.

## Release rehearsal coverage

The original workflow ran the rehearsal steps on scheduled and manual CI, or
when an ordinary push or PR changed `deploy/`, `tools/ci/`, `.github/` or
`requirements.txt`. The same test steps and path scope apply here. An
unverifiable Git comparison runs the rehearsal. An ordinary full CI run with
unchanged rehearsal inputs records `SKIPPED` and avoids provisioning its
runner and PostgreSQL service. Nightly and manual CI run the rehearsal. The
reusable Release call retains its existing skip for this standalone job and
runs the other full CI jobs against the exact SHA and release artifact.

## Trust boundary and review

The ordinary workflow tests the GitHub-created PR merge commit and compares
its real diff with the branch's changes. The classifier, Markdown checker,
secret scanner and exceptions for the fast route come from the exact base
commit. Git data and event SHA errors select full CI. The first PR adding
these files uses full CI because its base has no trusted classifier.

**CI Policy Source Review** runs from `main` after the workflow is present
there. It checks out the event's exact base with full history, fetches the PR
merge ref as Git data and verifies both parents and their common ancestor.
It uses read-only permissions and executes only base code. CI and release
tooling changes and changes to `AGENTS.md` require independent content review.
The check accepts an exact-HEAD approval by the repository owner when a
different account authored the PR. An owner-authored policy PR needs to be
submitted by another maintainer to satisfy this rule.

To refresh the check after approval or solo-owner confirmation:

1. Approve the current commit from **Files changed → Review changes → Approve**, or post the exact-HEAD owner confirmation directive (`RASTISI-OWNER-CONFIRM-POLICY: <repo>#<pr>@<head_sha>`).
2. Because `issue_comment` triggers are blocked by GitHub policy in this repository (and `ci-policy-source.yml` keeps only `pull_request_target` on `main` without adding a new trust path), editing or deleting an owner comment does **not** automatically revoke a prior `success` status on the same `head_sha`. Re-evaluate `CI Policy Source Review` immediately before merge by opening the latest `pull_request_target` run for the PR and selecting **Re-run jobs → Re-run failed jobs**, or running `gh run rerun RUN_ID --failed` (use `gh run rerun RUN_ID --job JOB_ID` to revalidate a previously successful job after a review is dismissed or a confirmation comment is edited/deleted/revoked; get `JOB_ID` from `gh run view RUN_ID --json jobs`). Each attempt fetches live reviews and comments.
3. Compare the new attempt's result with the same PR HEAD. If the base or HEAD
   moved and the merge parents no longer match the run event, use the run
   for the current PR event. If GitHub has not created one, save a small edit
   to the PR description to trigger a fresh `edited` event. Review the new
   HEAD again if it changed.

**Independent check vs. enforced rule.** CI Policy Source Review and
CI Policy Gate are advisory until GitHub branch protection or a ruleset
requires a trusted check. They can show a failure while GitHub still allows
a merge. A PR can edit the ordinary CI workflow and its job names. Inspect
the independent run's source separately from the workflow under review.
Before a future protection change, verify the required check identity and
its trusted execution source. Verify failure and cancellation block merge
and that changes to the policy itself cannot satisfy the check with a
replacement job. A required name alone does not establish those guarantees.

CI Policy Gate reports success, intentional skip, failure, cancellation and
missing results. Absence and unexpected outcomes fail the gate. If cancellation
stops the gate itself, the workflow has no successful gate result.

## Rollout and hosted verification

1. Keep PR #31 in draft during independent review and check its full CI.
   After separate merge approval, merge #31 by itself and check that the
   push to `main` uses full CI. Leave branch protection and PR #30 as-is.
2. Start an unmerged Draft PR from the updated `main` for the following
   four probes. Apply one row at a time to the same validation branch,
   clearing the previous fixture before the next push. For each row save
   the exact HEAD, GitHub run link, route/rehearsal reason and Gate result.
   Do not use production data, change runtime configuration, or dispatch
   a deployment for these probes.

   | Probe | Minimal change | Expected GitHub result |
   | --- | --- | --- |
   | Healthy Markdown | Append a heading and a working relative link in `README.md` | Documentation route, Gate succeeds, full jobs skipped |
   | Broken local link | Replace that link with `[missing](ci-policy-validation-missing.md)` | Documentation route, validator and Gate fail |
   | Synthetic secret | Replace the link with a fenced example containing a `CI_PROBE_PASSWORD` assignment. Use the literal string formed by repeating `Qa8` eight times, enclosed in quotes | Documentation route, validator and Gate fail. The value is absent from output |
   | Mixed change | Restore the working link and add a comment to an existing Python test fixture | Full CI, standalone rehearsal skipped when its original inputs are unchanged |

3. For the healthy case, a branch authored by a maintainer other than the
   owner can also add a harmless heading to `AGENTS.md`. Verify the
   independent job first fails without approval. Approve that exact HEAD
   and rerun just the independent job. Verify separate successful results
   for the documentation Gate and the independent job. Close the validation
   PR without merging once the evidence is recorded.
4. Review the hosted evidence before any branch-protection change. For a
   rollout issue, leave the checks advisory and use a separate reviewed Gate
   or policy fix. A revert of the policy changes restores the previous full
   CI workflow.

## Local policy validation

Run `python3 -m unittest discover -s tools/ci -p test_change_policy.py -v`.
The suite creates temporary Git repositories, changes files and modes, and
verifies classification, link diagnostics and gate outcomes. It exercises a
divergent PR review before and after a fresh exact-HEAD owner approval.
