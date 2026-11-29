# Change-aware CI

| Trigger or change | Route |
| --- | --- |
| Pull request to main or fast-forward push to main with only approved documentation | Documentation validation and CI Policy Gate |
| Code, UI assets, test input, unknown file, policy, mixed changes, or unresolved Git provenance | Full CI |
| Nightly, manual, or release branch push | Full CI including release system rehearsal |
| Release workflow calling CI with an exact SHA and wheelhouse | Full reusable Release CI. As before, the direct release rehearsal job is skipped here. |

The exact allowlist is in [the classifier](../../tools/ci/change_policy.py).
Additions and edits must be ordinary non-executable Markdown blobs. Renames
are treated as a deletion and an addition. Deletions check for inbound links.
Local links and anchors are checked against the tested Git tree. Keep URLs with
literal spaces or parentheses percent-encoded, and use standard inline
Markdown or reference definitions for links. The validator checks external URLs
for supported schemes without connecting to external sites. The secret scanner
checks the tested tree with its existing exceptions and applies additional
checks to changed Markdown. It never prints matched values.

## Trust boundary

The ordinary workflow tests the GitHub-created PR merge commit and compares
its real diff with the branch's changes. The classifier, Markdown checker,
secret scanner and exceptions for the fast route come from the exact base
commit. Git data and event SHA errors select full CI. The first PR adding
these files uses full CI because its base has no trusted classifier.

PRs touching CI, release tooling, or AGENTS.md also receive the separate
**CI Policy Source Review** from main after this workflow is present there.
It fetches the PR merge ref as Git data using a read-only token and never
executes PR code. AGENTS.md can use documentation tests. Its instructions
require independent content review. The guard accepts an independent repository
owner approval on the exact head. Reviewers should rerun the source review
after approving, since submitting a review does not trigger this workflow.
For a policy PR authored by the owner, the guard stays red under this rule.
Arrange independent content review on a PR authored by another maintainer
before using the fast lane for it.

CI Policy Gate reports successes, intended skips, failures, cancellations
and missing results. Absence and unexpected outcomes fail the gate. A
cancelled workflow can stop the gate itself, which does not yield a successful
check. Repository protection and Required Status Checks are unchanged.
The ordinary workflow can be edited in a PR. The independent source review
makes this visible, and reviewers must check its identity and results before
relying on the permanent gate. Any future enforced rule should verify the
trusted check source and exercise both routes before changing required checks.

## Local policy validation

Run `python3 -m unittest discover -s tools/ci -p test_change_policy.py -v`.
The suite creates temporary Git repositories, changes tracked files and modes,
and verifies the decisions, diagnostics and gate outcomes.
