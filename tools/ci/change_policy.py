"""Allow only explicitly identified documentation to take the fast CI route."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess

DOC_PATHS = frozenset({
    "AGENTS.md", "README.md", "docs/DEVELOPMENT_WORKFLOW.md",
    "docs/PROJECT_STATUS.md", "docs/RELEASE_WORKFLOW.md",
})
# Changes here need independent review. The fast allowlist above also makes
# every other non-documentation path full, including arbitrary test paths.
POLICY_PREFIXES = (".github/", "tools/ci/", "tools/qa/", "deploy/")
POLICY_NAMES = frozenset({"AGENTS.md", "requirements.txt", "requirements.lock", "pyproject.toml"})
FULL_JOBS = ("source-inputs", "dependencies", "static", "tests-fast", "tests-tenant", "tests-postgres", "migrations")
REHEARSAL = "deploy-rehearsal"
SHA = re.compile(r"[0-9a-f]{40}")
RAW_RECORD = re.compile(rb":([0-7]{6}) ([0-7]{6}) [0-9a-f]{40} [0-9a-f]{40} ([A-Z][0-9]*)")
DOCUMENTARY_CHANGES = {
    ("A", "000000", "100644"),
    ("M", "100644", "100644"),
    ("D", "100644", "000000"),
}


@dataclass(frozen=True)
class Change:
    status: str
    path: str
    old_mode: str
    new_mode: str


@dataclass(frozen=True)
class Decision:
    route: str
    reason: str
    changes: tuple[Change, ...] = ()


def git(*args):
    return subprocess.run(["git", *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          check=True, timeout=30).stdout


def commit(value):
    if not SHA.fullmatch(value or "") or value == "0" * 40:
        raise ValueError("invalid object id")
    if git("cat-file", "-t", value) != b"commit\n":
        raise ValueError("not a commit")
    return value


def diff(old, new):
    # With renames disabled, a rename is explicitly classified by both
    # the deleted and added names. No lossy line- or quote-based parsing.
    raw = git("diff", "--raw", "--no-renames", "--no-abbrev", "-z", "--no-ext-diff",
              "--no-textconv", "--ignore-submodules=none", old, new, "--")
    if not raw:
        return ()
    parts = raw.split(b"\0")
    if parts.pop() or len(parts) % 2:
        raise ValueError("incomplete Git diff")
    changes = []
    for header, name in zip(parts[::2], parts[1::2], strict=True):
        record = RAW_RECORD.fullmatch(header)
        if record is None:
            raise ValueError("unrecognized raw Git record")
        old_mode, new_mode, status = (field.decode("ascii") for field in record.groups())
        path = name.decode("utf-8", errors="strict")
        if not path or any(ord(char) < 32 or ord(char) == 127 for char in path):
            raise ValueError("unsafe filename in Git diff")
        changes.append(Change(status, path, old_mode, new_mode))
    return tuple(changes)


def pr_diff(base, head, tested):
    base, head, tested = map(commit, (base, head, tested))
    parents = git("rev-list", "--parents", "-n", "1", tested).decode("ascii").split()
    if parents != [tested, base, head]:
        raise ValueError("PR merge parents differ from event")
    merge_bases = git("merge-base", "--all", base, head).decode("ascii").split()
    if len(merge_bases) != 1:
        raise ValueError("ambiguous merge base")
    integrated = diff(base, tested)
    intent = diff(merge_bases[0], head)
    return integrated, intent


def is_policy_boundary(path):
    return path in POLICY_NAMES or path.startswith(POLICY_PREFIXES)


def classify(*, event, base, head, tested, base_ref, release=False):
    if release or event not in {"pull_request", "push"}:
        return Decision("full", "release, scheduled, manual, or unsupported event")
    if base_ref != "main":
        return Decision("full", "only main-targeted documentation is eligible")
    try:
        if tested != git("rev-parse", "HEAD").decode("ascii").strip():
            raise ValueError("checkout differs from event")
        if event == "pull_request":
            effective, intent = pr_diff(base, head, tested)
        else:
            base, tested = map(commit, (base, tested))
            if head != tested or git("merge-base", base, tested).decode("ascii").strip() != base:
                raise ValueError("not a verified fast-forward")
            effective = intent = diff(base, tested)
    except (OSError, ValueError, subprocess.SubprocessError):
        return Decision("full", "Git objects, diff, or event SHAs could not be verified")

    changes = (*effective, *intent)
    if not effective or not intent:
        return Decision("full", "empty or ambiguous change set")
    if any((c.status, c.old_mode, c.new_mode) not in DOCUMENTARY_CHANGES for c in changes):
        return Decision("full", "file type or Git status outside documentation policy")
    if set(effective) != set(intent):
        return Decision("full", "integrated and branch-intent changes differ")
    if any(c.path not in DOC_PATHS for c in changes):
        return Decision("full", "at least one path is outside the documentation allowlist")
    return Decision("docs", "verified Git diff contains allowlisted Markdown only", effective)


def assess_gate(route, results, *, rehearsal, release=False, require_rehearsal=False):
    full_jobs = (*FULL_JOBS, REHEARSAL)
    if require_rehearsal:
        expected = ({**dict.fromkeys(full_jobs, "success"), "policy": "success"}
                    if route == "full" and rehearsal == "run" else dict.fromkeys((*full_jobs, "policy")))
    elif route == "docs" and not release and rehearsal == "skip":
        expected = {**dict.fromkeys(full_jobs, "skipped"), "policy": "success"}
    elif route == "full" and (rehearsal == "skip" or rehearsal == "run" and not release):
        expected = {**dict.fromkeys(FULL_JOBS, "success"), "policy": "success"}
        expected[REHEARSAL] = "success" if rehearsal == "run" else "skipped"
    else:
        expected = dict.fromkeys((*full_jobs, "policy"))
    labels = {
        "success": "SUCCESS", "skipped": "SKIPPED", "failure": "FAILED",
        "cancelled": "CANCELLED", None: "NOT RUN",
    }
    passed = None not in expected.values() and isinstance(results, dict)
    rows = []
    for job, want in expected.items():
        job_result = results.get(job) if isinstance(results, dict) else None
        actual = job_result.get("result") if isinstance(job_result, dict) else None
        label = labels.get(actual, "INVALID") if isinstance(actual, (str, type(None))) else "INVALID"
        passed &= actual == want
        rows.append(f"{job} | {label} | expected {labels[want] if want else 'VALID ROUTE'}")
    return passed, rows


def independent_review_required(changes):
    return any(is_policy_boundary(change.path) for change in changes)


def reviewed_by_owner(reviews, *, author, owner, head):
    """Accept a current, non-dismissed exact-commit approval by an independent owner."""
    if not owner or owner == author or not SHA.fullmatch(head or ""):
        return False
    relevant = [r for r in reviews if (r.get("user") or {}).get("login") == owner
                and r.get("state") in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}]
    relevant.sort(key=lambda r: (r.get("submitted_at") or "", r.get("id") or 0))
    return bool(relevant and relevant[-1]["state"] == "APPROVED" and relevant[-1].get("commit_id") == head)


def report(text):
    print(text)
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(path, "a", encoding="utf-8") as summary:
            summary.write(text + "\n")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("classify", "gate", "reviews"))
    parser.add_argument("--merge", default="")
    parser.add_argument("--reviews", type=Path)
    args = parser.parse_args()
    event = os.environ.get("GITHUB_EVENT_NAME", "")
    release = bool(os.environ.get("RELEASE_REF"))
    tested = os.environ.get("TEST_REF", "")
    if args.command == "gate":
        passed, rows = assess_gate(os.environ.get("CI_ROUTE"), json.loads(os.environ["CI_RESULTS"]),
                                   rehearsal=os.environ.get("CI_REHEARSAL"), release=release,
                                    require_rehearsal=os.environ.get("CI_REQUIRE_REHEARSAL") == "true")
        report("### CI Policy Gate\n\nJob | Actual | Expected\n--- | --- | ---\n" + "\n".join(rows))
        return 0 if passed else 1

    data = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    pr = data.get("pull_request", {})
    branch = pr.get("base", {})
    if args.command == "reviews":
        try:
            if git("rev-parse", "HEAD").decode("ascii").strip() != branch.get("sha"):
                raise ValueError("trusted checkout differs from the event base")
            effective, intent = pr_diff(branch.get("sha"), pr.get("head", {}).get("sha"), args.merge)
        except (OSError, ValueError, subprocess.SubprocessError):
            report("CI Policy Source: unable to verify the PR merge parents and diff.")
            return 1
        if not independent_review_required((*effective, *intent)):
            report("CI Policy Source: no changes to the policy boundary.")
            return 0
        reviews = json.loads(args.reviews.read_text())
        ok = reviewed_by_owner(reviews, author=pr.get("user", {}).get("login"),
                               owner=data.get("repository", {}).get("owner", {}).get("login"),
                               head=pr.get("head", {}).get("sha"))
        report("CI Policy Source: exact-HEAD independent owner approval " + ("verified." if ok else "required."))
        return 0 if ok else 1

    base = branch.get("sha") if pr else data.get("before")
    head = pr.get("head", {}).get("sha") if pr else tested
    base_ref = branch.get("ref") if pr else data.get("ref", "").removeprefix("refs/heads/")
    decision = classify(event=event, base=base, head=head, tested=tested, base_ref=base_ref, release=release)
    report(f"CI route: {decision.route.upper()} — {decision.reason}")
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        output.write(f"route={decision.route}\n")
    if decision.route != "docs":
        return 0

    # Import only the sibling from the immutable base snapshot.
    from importlib.util import module_from_spec, spec_from_file_location

    spec = spec_from_file_location("documentation_checks", Path(__file__).with_name("documentation_checks.py"))
    docs = module_from_spec(spec)
    spec.loader.exec_module(docs)
    problems = docs.check(base, tested, decision.changes, git)
    for problem in problems:
        print(problem)
    report("Documentation checks: " + ("FAILED" if problems else "SUCCESS"))
    return bool(problems)


if __name__ == "__main__":
    raise SystemExit(main())
