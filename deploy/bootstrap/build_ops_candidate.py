#!/usr/bin/env python3
"""Build (and verify) the bootstrap release candidate: the production baseline plus ONLY the Operations Center.

    build_ops_candidate.py --repo . --baseline 96b599604e87c60f8e43aa48a63b73d4f4662b8d \\
                           --main-base 97080999e5924f80e7bc0f1d8a15a7b959c9202b --pr-head <PR #50 HEAD> [--create-commit]

Why this exists
  ``main`` is 59 commits ahead of production and its migrations (a constraint, an edited published migration) are classified
  REVIEW/DESTRUCTIVE, which neither release.yml nor the Operations Center will deploy online. Merging PR #50 into main does NOT
  make main deployable. The first production installation therefore uses the same shape as the accepted hotfix (PR #46): the
  production baseline commit plus a minimal, reviewed delta. Everything not listed here stays byte-identical to production.

What the candidate tree is
  application paths (apps/ shop_core/ templates/ static/ manage.py requirements.txt)  = baseline + PR #50's Operations Center delta
  deploy/ except deploy/cron/                                                          = PR #50 (tests and tooling; release artifacts never contain it)
  deploy/cron/                                                                         = baseline (it IS shipped in artifacts and main's copy schedules a command production lacks)
  tools/ci/tiers.json                                                                  = baseline + the one label that makes CI run the Operations Center tests
  everything else                                                                      = baseline

Without --create-commit nothing is written to the repository at all (no ref, no object). With it, ONE commit object is created
with the baseline as its only parent and its sha is printed; moving or pushing a branch is deliberately left to a human.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

APP_TOP = ("apps", "shop_core", "templates", "static", "manage.py", "requirements.txt")
OVERLAY_DIRS = ("deploy",)
# deploy/cron IS packaged into production artifacts (build_release.production_path) and main's copy schedules a job whose
# management command does not exist on the production baseline. It must stay byte-identical to production.
KEEP_BASELINE_PREFIXES = ("deploy/cron/",)
TIERS = "tools/ci/tiers.json"
OPS_LABEL = "apps.ops_center"
AUTHOR = ("RastiSi Release Tooling", "release-tooling@rastisi.invalid")
SHA40 = __import__("re").compile(r"^[0-9a-f]{40}$")


class BuildError(Exception):
    pass


def git(repo, *args, env=None, stdin=None, check=True):
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, env=env, input=stdin)
    if check and proc.returncode != 0:
        raise BuildError("git %s failed: %s" % (" ".join(args[:3]), proc.stderr.decode("utf-8", "replace").strip()[:300]))
    return proc.stdout


def rev(repo, name):
    out = git(repo, "rev-parse", "--verify", name + "^{commit}", check=False).decode().strip()
    if not SHA40.fullmatch(out):
        raise BuildError("%s is not a commit in this repository" % name)
    return out


def list_blobs(repo, commit, *paths):
    out = git(repo, "ls-tree", "-r", "-z", "--full-tree", commit, "--", *paths).split(b"\0")
    entries = {}
    for item in out:
        if not item:
            continue
        meta, _, name = item.partition(b"\t")
        mode, kind, sha = meta.decode().split()
        entries[name.decode("utf-8")] = (mode, sha)
    return entries


def build(repo: Path, baseline: str, main_base: str, pr_head: str, *, create_commit: bool, message: str | None = None) -> dict:
    baseline, main_base, pr_head = (rev(repo, x) for x in (baseline, main_base, pr_head))
    if subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", main_base, pr_head]).returncode != 0:
        raise BuildError("main-base is not an ancestor of the PR head")

    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(tmp) / "index"))
        git(repo, "read-tree", baseline, env=env)

        # 1. deploy/ comes from the PR, as a whole (remove the baseline's entries, add the PR's)
        old = {p: v for p, v in list_blobs(repo, baseline, *OVERLAY_DIRS).items() if not p.startswith(KEEP_BASELINE_PREFIXES)}
        new = {p: v for p, v in list_blobs(repo, pr_head, *OVERLAY_DIRS).items() if not p.startswith(KEEP_BASELINE_PREFIXES)}
        lines = [b"0 0000000000000000000000000000000000000000\t" + p.encode() + b"\0" for p in sorted(set(old) - set(new))]
        lines += [("%s %s\t%s\0" % (mode, sha, p)).encode() for p, (mode, sha) in sorted(new.items())]
        git(repo, "update-index", "-z", "--index-info", env=env, stdin=b"".join(lines))

        # 2. the Operations Center application delta: exactly what PR #50 changed under the application paths
        delta = git(repo, "diff", "--binary", "--full-index", main_base, pr_head, "--", *APP_TOP)
        applied = subprocess.run(["git", "-C", str(repo), "apply", "--cached", "--whitespace=nowarn", "-"], input=delta, capture_output=True, env=env)
        if applied.returncode != 0:
            raise BuildError("the Operations Center delta does not apply cleanly onto the production baseline: %s" % applied.stderr.decode()[:300])

        # 3. CI must run the Operations Center tests: add the one label to the baseline's tiers.json
        tiers_blob = git(repo, "show", "%s:%s" % (baseline, TIERS))
        data = json.loads(tiers_blob.decode("utf-8"))
        if OPS_LABEL not in data["fast"]["labels"]:
            text = tiers_blob.decode("utf-8")
            marker = '"shop_core"\n    ]'
            if marker not in text:
                raise BuildError("tiers.json has an unexpected layout; add %s to the fast tier by hand" % OPS_LABEL)
            text = text.replace(marker, '"shop_core",\n      "%s"\n    ]' % OPS_LABEL, 1)
            json.loads(text)
            blob = git(repo, "hash-object", "-w", "--stdin", stdin=text.encode("utf-8")).decode().strip()
            mode = list_blobs(repo, baseline, TIERS)[TIERS][0]
            git(repo, "update-index", "--add", "--cacheinfo", "%s,%s,%s" % (mode, blob, TIERS), env=env)

        tree = git(repo, "write-tree", env=env).decode().strip()

    # ------------------------------------------------------------------ verification of what was built
    problems = []
    base_blobs = list_blobs(repo, baseline)
    cand_blobs = {}
    for line in git(repo, "ls-tree", "-r", "-z", "--full-tree", tree).split(b"\0"):
        if line:
            meta, _, name = line.partition(b"\t")
            mode, _kind, sha = meta.decode().split()
            cand_blobs[name.decode("utf-8")] = (mode, sha)
    pr_ops = {p: v for p, v in list_blobs(repo, pr_head, "apps/ops_center").items()}
    for path, value in pr_ops.items():
        if cand_blobs.get(path) != value:
            problems.append("ops_center file differs from PR #50: %s" % path)
    for path in cand_blobs:
        if path.startswith("apps/ops_center/") and path not in pr_ops:
            problems.append("unexpected ops_center file: %s" % path)
    changed = sorted(p for p in set(base_blobs) | set(cand_blobs) if base_blobs.get(p) != cand_blobs.get(p))
    outside = [p for p in changed if not (p.startswith("deploy/") or p.startswith("apps/") or p.startswith("shop_core/") or p == TIERS)]
    if outside:
        problems.append("paths outside the expected set changed: %s" % outside[:5])
    app_changes = [p for p in changed if p.split("/")[0] in APP_TOP]
    unexpected_app = [p for p in app_changes if not (p.startswith("apps/ops_center/") or p in set(
        l for l in git(repo, "diff", "--name-only", main_base, pr_head, "--", *APP_TOP).decode().splitlines()))]
    if unexpected_app:
        problems.append("application paths changed that PR #50 does not touch: %s" % unexpected_app[:5])
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "release"))
    import build_release  # noqa: E402  (the same predicate that decides what an artifact contains)

    shipped = [p for p in changed if build_release.production_path(p) and not p.startswith("apps/ops_center/")]
    allowed_shared = set(git(repo, "diff", "--name-only", main_base, pr_head, "--", *APP_TOP).decode().splitlines())
    surprise = [p for p in shipped if p not in allowed_shared]
    if surprise:
        problems.append("production-shipped files changed that are not part of the PR #50 application delta: %s" % surprise[:5])
    for migration in (p for p in changed if "/migrations/" in p and p.endswith(".py")):
        if not migration.startswith("apps/ops_center/migrations/"):
            problems.append("a migration outside the Operations Center changed: %s" % migration)

    result = {"baseline": baseline, "main_base": main_base, "pr_head": pr_head, "tree": tree, "changed_paths": len(changed),
              "application_paths_changed": len(app_changes), "problems": problems, "commit": None}
    if problems:
        return result

    if create_commit:
        env = dict(os.environ, GIT_AUTHOR_NAME=AUTHOR[0], GIT_AUTHOR_EMAIL=AUTHOR[1], GIT_COMMITTER_NAME=AUTHOR[0], GIT_COMMITTER_EMAIL=AUTHOR[1],
                   GIT_AUTHOR_DATE="2026-12-11T00:00:00Z", GIT_COMMITTER_DATE="2026-12-11T00:00:00Z")
        text = message or ("RastiSi Operations Center bootstrap candidate\n\nProduction baseline %s plus the Operations Center delta of PR #50 (%s).\n"
                           "Only application paths of apps/ops_center and its five shared integration files differ from production.\n" % (baseline, pr_head))
        result["commit"] = git(repo, "commit-tree", tree, "-p", baseline, env=env, stdin=text.encode()).decode().strip()
    return result


def classify(repo: Path, baseline: str, commit: str) -> dict:
    """Run the repository's own migration guard from the PR checkout, against the built commit."""
    sys.path.insert(0, str(Path(repo) / "deploy" / "release"))
    import importlib

    guard = importlib.import_module("migration_guard")
    return guard.analyze_range(str(repo), baseline, commit)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", default=".")
    ap.add_argument("--baseline", required=True, help="the commit production runs NOW (read it from /srv/rastisi/state/active.json)")
    ap.add_argument("--main-base", required=True, help="the main commit PR #50 was branched from")
    ap.add_argument("--pr-head", required=True)
    ap.add_argument("--create-commit", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        result = build(Path(args.repo), args.baseline, args.main_base, args.pr_head, create_commit=args.create_commit)
        if result["problems"]:
            print(json.dumps(result, indent=2) if args.json else "REFUSED:\n  " + "\n  ".join(result["problems"]), file=sys.stderr)
            return 2
        if result["commit"]:
            report = classify(Path(args.repo), result["baseline"], result["commit"])
            result["migration_level"] = report["level"]
            result["new_migrations"] = report["new_migrations"]
            result["rollback_safe"] = report["rollback_safe"]
            if report["level"] not in ("NONE", "ADDITIVE"):
                print("REFUSED: the candidate migration level is %s; the online release path accepts only NONE or ADDITIVE" % report["level"], file=sys.stderr)
                return 2
    except BuildError as exc:
        print("REFUSED: %s" % exc, file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True) if args.json else
          "tree %s\ncandidate commit %s\nmigrations: %s (%s)" % (result["tree"], result["commit"] or "(not created: pass --create-commit)",
                                                                  result.get("migration_level", "not classified without a commit"), ", ".join(result.get("new_migrations", []))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
