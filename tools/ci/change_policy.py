"""Trusted CI change classification and policy gate (docs + risk-based profiles + full).

Loads sibling ``risk_classifier.py`` from the same immutable base snapshot with proper
sys.modules registration (required for Python 3.12+ dataclasses) and fail-closed error
handling so a missing, empty, unreadable, or incompatible classifier always selects FULL.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import re
import subprocess
import sys

DOC_PATHS = frozenset({
    "AGENTS.md", "README.md", "docs/DEVELOPMENT_WORKFLOW.md",
    "docs/PROJECT_STATUS.md", "docs/RELEASE_WORKFLOW.md",
})
POLICY_PREFIXES = (".github/", "tools/ci/", "tools/qa/", "deploy/")
POLICY_NAMES = frozenset({"AGENTS.md", "requirements.txt", "requirements.lock", "pyproject.toml"})
FULL_JOBS = ("source-inputs", "dependencies", "static", "tests-fast", "tests-tenant", "tests-postgres", "migrations")
# Scoped PR routes execute targeted tests inside tests-fast so FULL release CI has ZERO skipped jobs.
SCOPED_JOBS = ("source-inputs", "dependencies", "static", "tests-fast")
STANDARD_JOBS = ("source-inputs", "dependencies", "static", "tests-fast", "tests-tenant", "migrations")
REHEARSAL = "deploy-rehearsal"
SCOPED_ROUTES = frozenset({"text_only", "ui_only", "scoped_fast"})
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
    profile: str = "FULL"
    selected_labels: tuple[str, ...] = ()
    affected_apps: tuple[str, ...] = ()
    min_tests: int = 1
    run_browser_checks: bool = False


def _load_sibling(module_name: str, filename: str):
    """Load a sibling Python module from the same immutable directory, registering sys.modules first."""
    path = Path(__file__).with_name(filename)
    if not path.is_file() or path.stat().st_size == 0:
        return None
    spec = spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        return None
    mod = module_from_spec(spec)
    previous = sys.modules.get(module_name)
    sys.modules[module_name] = mod
    try:
        spec.loader.exec_module(mod)
    except Exception:
        if previous is None:
            sys.modules.pop(module_name, None)
        else:
            sys.modules[module_name] = previous
        raise
    return mod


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


def _read_git_blob(rev: str, path: str) -> str:
    return git("show", f"{rev}:{path}").decode("utf-8", errors="strict")


def classify(*, event, base, head, tested, base_ref, release=False, require_rehearsal=False, force_full=False):
    if force_full:
        return Decision("full", "explicit force_full requested", profile="FULL")
    if release or require_rehearsal or event not in {"pull_request", "push"}:
        return Decision("full", "release, scheduled, manual, or unsupported event", profile="FULL")
    if base_ref != "main":
        return Decision("full", "only main-targeted changes are eligible for scoped CI", profile="FULL")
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
        return Decision("full", "Git objects, diff, or event SHAs could not be verified", profile="FULL")

    changes = (*effective, *intent)
    if not effective or not intent:
        return Decision("full", "empty or ambiguous change set", profile="FULL")
    if any((c.status, c.old_mode, c.new_mode) not in DOCUMENTARY_CHANGES for c in changes):
        return Decision("full", "file type or Git status outside policy", profile="FULL")
    if set(effective) != set(intent):
        return Decision("full", "integrated and branch-intent changes differ", profile="FULL")

    if all(c.path in DOC_PATHS for c in effective):
        return Decision("docs", "verified Git diff contains allowlisted Markdown only", effective, profile="DOCS_ONLY", min_tests=0)

    try:
        rc = _load_sibling("risk_classifier", "risk_classifier.py")
        if rc is None or not hasattr(rc, "classify_changes"):
            return Decision("full", "trusted risk_classifier missing or incomplete; defaulting to FULL", effective, profile="FULL")
        result = rc.classify_changes(
            effective,
            read_blob=_read_git_blob,
            base_sha=base,
            head_sha=tested,
            repo_root=Path.cwd(),
            event=event,
            base_ref=base_ref,
            release=release,
            require_rehearsal=require_rehearsal,
            force_full=force_full,
        )
    except Exception as exc:
        return Decision("full", f"trusted risk_classifier error ({type(exc).__name__}); failing closed to FULL", effective, profile="FULL")

    return Decision(
        route=result.route,
        reason=result.reason,
        changes=effective,
        profile=result.profile,
        selected_labels=result.selected_labels,
        affected_apps=result.affected_apps,
        min_tests=result.min_tests,
        run_browser_checks=result.run_browser_checks,
    )


def assess_gate(route, results, *, rehearsal, release=False, require_rehearsal=False):
    full_jobs = (*FULL_JOBS, REHEARSAL)
    if require_rehearsal:
        expected = (
            {**dict.fromkeys(full_jobs, "success"), "policy": "success"}
            if route == "full" and rehearsal == "run"
            else dict.fromkeys((*full_jobs, "policy"))
        )
    elif route == "docs" and not release and rehearsal == "skip":
        expected = {**dict.fromkeys(full_jobs, "skipped"), "policy": "success"}
    elif route in SCOPED_ROUTES and not release and rehearsal == "skip":
        expected = {**dict.fromkeys(full_jobs, "skipped"), "policy": "success"}
        for job in SCOPED_JOBS:
            expected[job] = "success"
    elif route == "standard" and not release and rehearsal == "skip":
        expected = {**dict.fromkeys(full_jobs, "skipped"), "policy": "success"}
        for job in STANDARD_JOBS:
            expected[job] = "success"
    elif route == "full" and (rehearsal == "skip" or (rehearsal == "run" and not release)):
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
    if not owner or owner == author or not SHA.fullmatch(head or ""):
        return False
    relevant = [r for r in reviews if (r.get("user") or {}).get("login") == owner
                and r.get("state") in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}]
    relevant.sort(key=lambda r: (r.get("submitted_at") or "", r.get("id") or 0))
    return bool(relevant and relevant[-1]["state"] == "APPROVED" and relevant[-1].get("commit_id") == head)


def confirmed_by_owner_comment(comments, *, owner, repo, pr_number, head):
    """Verify an exact-HEAD solo-owner confirmation directive in PR issue comments.

    Requires:
    - Author login == repository owner AND author_association == 'OWNER' AND user.type != 'Bot'
    - Standalone trimmed line matching:
        RASTISI-OWNER-CONFIRM-POLICY: <repo>#<pr_number>@<head_sha40>
    - Not revoked by a later standalone line from owner:
        RASTISI-OWNER-REVOKE-POLICY: <repo>#<pr_number>@<head_sha40>
    - Automatically invalidated whenever PR HEAD changes.
    """
    if not owner or not repo or not pr_number or not SHA.fullmatch(head or ""):
        return False
    confirm_line = f"RASTISI-OWNER-CONFIRM-POLICY: {repo}#{int(pr_number)}@{head}"
    revoke_line = f"RASTISI-OWNER-REVOKE-POLICY: {repo}#{int(pr_number)}@{head}"
    owner_comments = [
        c for c in (comments or [])
        if isinstance(c, dict)
        and (c.get("user") or {}).get("login") == owner
        and (c.get("user") or {}).get("type", "User") != "Bot"
        and c.get("author_association") == "OWNER"
    ]
    owner_comments.sort(key=lambda c: (c.get("created_at") or "", c.get("id") or 0))
    confirmed = False
    for c in owner_comments:
        body = str(c.get("body") or "")
        for raw_line in body.splitlines():
            line = raw_line.strip()
            if line == confirm_line:
                confirmed = True
            elif line == revoke_line:
                confirmed = False
    return confirmed


def owner_policy_confirmed(reviews, comments=None, *, author, owner, repo="", pr_number=0, head):
    """Return (ok, mode) for policy-boundary PR confirmation.

    Modes:
    - 'owner_review': exact-HEAD GitHub APPROVED review by owner on another author's PR.
    - 'solo_owner_head_confirmation': exact-HEAD owner comment directive (explicitly labeled
      as solo-owner confirmation, never as an independent second-human review).
    """
    if reviewed_by_owner(reviews, author=author, owner=owner, head=head):
        return True, "owner_review"
    if confirmed_by_owner_comment(comments, owner=owner, repo=repo, pr_number=pr_number, head=head):
        return True, "solo_owner_head_confirmation"
    return False, "missing" 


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
    parser.add_argument("--comments", type=Path)
    args = parser.parse_args()
    event = os.environ.get("GITHUB_EVENT_NAME", "")
    release = bool(os.environ.get("RELEASE_REF"))
    require_rehearsal = os.environ.get("CI_REQUIRE_REHEARSAL") == "true"
    force_full = os.environ.get("CI_FORCE_FULL") == "true"
    tested = os.environ.get("TEST_REF", "")
    if args.command == "gate":
        passed, rows = assess_gate(
            os.environ.get("CI_ROUTE"),
            json.loads(os.environ["CI_RESULTS"]),
            rehearsal=os.environ.get("CI_REHEARSAL"),
            release=release,
            require_rehearsal=require_rehearsal,
        )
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
        comments = json.loads(args.comments.read_text()) if args.comments and args.comments.exists() else []
        repo_full = data.get("repository", {}).get("full_name", "")
        pr_num = pr.get("number") or 0
        head_sha = pr.get("head", {}).get("sha") or ""
        ok, mode = owner_policy_confirmed(
            reviews,
            comments,
            author=pr.get("user", {}).get("login"),
            owner=data.get("repository", {}).get("owner", {}).get("login"),
            repo=repo_full,
            pr_number=pr_num,
            head=head_sha,
        )
        if mode == "owner_review":
            report("CI Policy Source: exact-HEAD owner review verified.")
        elif mode == "solo_owner_head_confirmation":
            report("CI Policy Source: exact-HEAD solo-owner policy confirmation verified (single-owner control, not an independent second-human review).")
        else:
            report(
                "CI Policy Source: exact-HEAD owner approval or solo-owner confirmation directive required "
                f"(RASTISI-OWNER-CONFIRM-POLICY: {repo_full}#{pr_num}@{head_sha})."
            )
        return 0 if ok else 1

    base = branch.get("sha") if pr else data.get("before")
    head = pr.get("head", {}).get("sha") if pr else tested
    base_ref = branch.get("ref") if pr else data.get("ref", "").removeprefix("refs/heads/")
    decision = classify(
        event=event,
        base=base,
        head=head,
        tested=tested,
        base_ref=base_ref,
        release=release,
        require_rehearsal=require_rehearsal,
        force_full=force_full,
    )
    report(f"CI route: {decision.route.upper()} ({decision.profile}) — {decision.reason}")
    if decision.selected_labels:
        report(f"Selected scoped labels: {', '.join(decision.selected_labels)}")
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        output.write(f"route={decision.route}\n")
        output.write(f"profile={decision.profile}\n")
        output.write(f"selected_labels={','.join(decision.selected_labels)}\n")
        output.write(f"min_tests={decision.min_tests}\n")
        output.write(f"run_browser={'true' if decision.run_browser_checks else 'false'}\n")
    if decision.route != "docs":
        return 0

    docs = _load_sibling("documentation_checks", "documentation_checks.py")
    if docs is None:
        report("Documentation checks: FAILED (missing documentation_checks.py)")
        return 1
    problems = docs.check(base, tested, decision.changes, git)
    for problem in problems:
        print(problem)
    report("Documentation checks: " + ("FAILED" if problems else "SUCCESS"))
    return bool(problems)


if __name__ == "__main__":
    raise SystemExit(main())
