#!/usr/bin/env python3
"""Run a tier (or deterministic shard / scoped label set) of the Django test suite and apply the quality policy (standard library only).

    test_gate.py --tier fast [--parallel 4] [--registry tools/ci/known_failures.json] [--today 2026-11-12] [-- extra manage.py test args]
    test_gate.py --tier scoped --labels apps.blog --summary-json scoped.json

Policy (see known_failures.json):
  * every test of the tier RUNS, always; nothing is skipped or filtered out to get a green build;
  * actual executed test identities (from -v 2 runner output) are compared against independently
    discovered expected test identities: missing, unexpected, or duplicate test executions fail closed;
  * an all-skipped run (zero non-skipped executed tests) ALWAYS fails the gate;
  * only explicitly authorized backend/environment skips are permitted (e.g. PostgreSQL/Redis skips
    are allowed on SQLite tiers and FORBIDDEN on postgresql+redis tiers); unauthorized skips fail closed;
  * for scoped suites (--tier scoped), every selected label must independently discover >= 1 test
    and 100% of discovered tests must execute (verified suite-specific coverage instead of arbitrary
    universal minimums);
  * a failure or error that is not in the registry fails the gate;
  * a registered test that now PASSES fails the gate (the entry is stale: remove it, so the fix is locked in);
  * a registry entry past its 'expires' date fails the gate (a tolerated defect needs a fresh, explicit decision);
  * parent-tier (e.g. 'tenant') registry entries are enforced across shards: expiry fails on every shard,
    and stale-entry detection maps each parent-tier entry to the exact shard owning its module/package;
  * a tier that ran zero tests, or crashed before finishing (no 'Ran N tests' line), fails the gate;
  * a failing test that is on the FLAKY allow-list (flaky_tests.json: wall-clock timing tests, with owner, reason and expiry) is re-run once,
    alone and serially; if it passes it is reported as FLAKY and does not block, if it fails again it blocks. A test that is not on the
    list or without an exact reviewed diagnostic signature is never retried: an intermittent failure of a concurrency or data test is a hard failure;
  * tolerated and flaky tests are printed on every run, with their cause.

Tiers are defined in tiers.json: Django test labels, deterministic package shards, the database they need, and what they protect.
"""

import argparse
import ast
import datetime
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from functools import lru_cache
from pathlib import Path

HERE = Path(__file__).resolve().parent
FAIL_LINE = re.compile(r"^(FAIL|ERROR): (\S+) \(([\w.]+)\)")
RAN_LINE = re.compile(r"^Ran (\d+) tests? in ")
SUMMARY = re.compile(r"^(OK|FAILED)(?: \((.*)\))?$")
SKIPPED_RE = re.compile(r"\bskipped=(\d+)\b")

# Verbosity=2 test identity parsing
EXEC_SINGLE_RE = re.compile(
    r"^(?P<method>\S+) \((?P<dotted>[\w.]+)\)"
    r"(?P<subtest> (?:\([^)]*\)|\[[^\]]*\]))?"
    r" \.\.\. (?P<status>ok|FAIL|ERROR|expected failure|unexpected success|skipped(?:\s+.*)?)$"
)
EXEC_HEADER_RE = re.compile(r"^(?P<method>\S+) \((?P<dotted>[\w.]+)\)$")
EXEC_DOC_STATUS_RE = re.compile(
    r"^.+ \.\.\. (?P<status>ok|FAIL|ERROR|expected failure|unexpected success|skipped(?:\s+.*)?)$"
)

# Authorized backend/environment skip categories (strictly fail-closed).
# Note: postgresql_required and redis_required are ONLY permitted on sqlite tiers,
# NEVER on postgresql+redis tiers.
_PG_SKIP_RE = re.compile(
    r"(needs?\s+postgresql|requires?\s+postgresql|نیازمندِ?\s*postgresql|"
    r"only meaningful on postgresql|postgresql[- ]only|postgresql\s+row|"
    r"postgresql\s+advisory|select_for_update|has_select_for_update|"
    r"real\s+(?:row[- ]lock|thread|concurrent).*postgresql|DATABASE_URL)",
    re.IGNORECASE,
)
_REDIS_SKIP_RE = re.compile(r"(RASTISI_TEST_REDIS_URL|real[- ]Redis)", re.IGNORECASE)
_BROWSER_SKIP_RE = re.compile(
    r"(SFB_BROWSER_TESTS|CW_BROWSER_TESTS|RASTISI_V33_BROWSER|"
    r"RASTISI_PRODUCT_MEDIA_BROWSER|RASTISI_PRODUCT_LIST_BROWSER|"
    r"SFB_REFERENCE_CAPTURE|Playwright|opt-in Chromium|browser test is opt-in)",
    re.IGNORECASE,
)
_EXT_TOOL_SKIP_RE = re.compile(
    r"(node (?:is )?not (?:installed|available)|restic not installed|"
    r"Real PostgreSQL binaries|boto3 not installed|Unix file mode semantics)",
    re.IGNORECASE,
)
_SFB_FIXTURE_SKIP_RE = re.compile(
    r"(no real screenshots committed yet|no current-version real screenshots|"
    r"not all current versions of the original 8|template A |no newly-introduced B section|"
    r"no second store fixture available|no single-instance section in the registry|"
    r"no multi-version Ready Template|no non-Ready structural preset|"
    r"A and B share no resolvable home semantic role|need >=2 sections to form a merchant row|"
    r"selected Cell has no existing block|canonical header selection mutation unavailable|"
    r"cannot grow first container to half|target layout .* not applicable here)",
    re.IGNORECASE,
)

_DISCOVER_SNIPPET = r"""
import json, os, sys, unittest
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "shop_core.settings")
import django
django.setup()
from django.test.runner import DiscoverRunner

def collect_ids(suite):
    out = []
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            out.extend(collect_ids(item))
        else:
            if isinstance(item, unittest.loader._FailedTest) or "_FailedTest" in item.id():
                exc = getattr(item, "_exception", None)
                raise RuntimeError(f"test discovery failed to load {item.id()}: {exc}")
            out.append(item.id())
    return out

labels = json.loads(sys.argv[1])
runner = DiscoverRunner(verbosity=0)
per_label = {}
all_ids = []
for lbl in labels:
    ids = collect_ids(runner.build_suite([lbl]))
    per_label[lbl] = ids
    all_ids.extend(ids)
print(json.dumps({"per_label": per_label, "all_ids": all_ids}))
"""


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def sha256_lines(items):
    return hashlib.sha256("\n".join(items).encode("utf-8")).hexdigest()


def discover_package_test_modules(package, root="."):
    """Deterministically discover all test modules under a Django app package."""
    pkg_dir = Path(root, *package.split("."))
    modules = []
    tests_py = pkg_dir / "tests.py"
    if tests_py.is_file():
        modules.append(f"{package}.tests")
    tests_dir = pkg_dir / "tests"
    if tests_dir.is_dir():
        for path in sorted(tests_dir.rglob("test*.py")):
            if "__pycache__" in path.parts or not path.is_file():
                continue
            rel = path.relative_to(Path(root)).with_suffix("")
            modules.append(".".join(rel.parts))
    return sorted(dict.fromkeys(modules))


def balance_test_modules(counts, shard_total):
    """Assign whole modules exactly once; largest suites first, stable ties."""
    if shard_total <= 0 or any(not isinstance(n, int) or n < 0 for n in counts.values()):
        raise ValueError("Invalid weighted test shard configuration")
    shards = [[] for _ in range(shard_total)]
    loads = [0] * shard_total
    for module, count in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
        index = min(range(shard_total), key=lambda i: (loads[i], len(shards[i]), i))
        shards[index].append(module)
        loads[index] += count
    return tuple(tuple(sorted(modules)) for modules in shards)


@lru_cache(maxsize=16)
def _weighted_test_shards(root, modules, shard_total):
    ids, counts, error = discover_expected_test_ids(modules, root)
    if error or set(counts) != set(modules) or sum(counts.values()) != len(ids):
        raise ValueError(error or "Weighted shard discovery has missing or duplicate test identities")
    return balance_test_modules(counts, shard_total)


def resolve_labels(tier, root="."):
    """Required labels, optional labels present in this checkout, and deterministic package shard modules."""
    labels = list(tier.get("labels", []))
    for label in tier.get("optional_labels", []):
        path = Path(root, *label.split("."))
        if path.with_suffix(".py").exists() or path.is_dir():
            labels.append(label)
    shard_pkg = tier.get("shard_package")
    if shard_pkg:
        shard_total = int(tier["shard_total"])
        shard_index = int(tier["shard_index"])
        if shard_total <= 0 or not (0 <= shard_index < shard_total):
            raise ValueError(f"Invalid shard configuration: {shard_index}/{shard_total}")
        all_modules = discover_package_test_modules(shard_pkg, root=root)
        strategy = tier.get("shard_strategy", "round_robin")
        if strategy == "test_count":
            labels.extend(_weighted_test_shards(str(Path(root).resolve()), tuple(all_modules), shard_total)[shard_index])
        elif strategy == "round_robin":
            labels.extend(mod for idx, mod in enumerate(all_modules) if idx % shard_total == shard_index)
        else:
            raise ValueError(f"Unknown shard strategy: {strategy}")
    return labels


def discover_expected_test_ids(labels, repo_root="."):
    """Independently discover expected test IDs via Django DiscoverRunner.

    Returns (expected_ids_sorted, per_label_counts, error_message_or_None).
    """
    if not labels:
        return [], {}, "no test labels provided for discovery"
    env = dict(os.environ)
    env.setdefault("DJANGO_SETTINGS_MODULE", "shop_core.settings")
    proc = subprocess.run(
        [sys.executable, "-c", _DISCOVER_SNIPPET, json.dumps(list(labels))],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip().splitlines()[-5:]
        return [], {}, f"independent test discovery failed (rc={proc.returncode}): {' | '.join(err)}"
    try:
        # Take the last JSON line in case Django startup emitted warnings to stdout
        lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
        payload = json.loads(lines[-1])
        per_label = payload["per_label"]
        all_ids = payload["all_ids"]
    except (IndexError, ValueError, KeyError, TypeError) as exc:
        return [], {}, f"could not parse independent test discovery output: {exc}"
    per_label_counts = {lbl: len(ids) for lbl, ids in per_label.items()}
    return sorted(set(all_ids)), per_label_counts, None


def verify_empty_legacy_module(module_label, repo_root="."):
    """Independently verify that a listed legacy test module exists on disk, parses cleanly,
    and contains zero test methods or TestCase subclasses.

    Returns (ok, reason). Fails closed on missing files, syntax errors, or real tests.
    """
    if not module_label or not isinstance(module_label, str):
        return False, f"invalid legacy module label {module_label!r}"
    parts = [p for p in module_label.split(".") if p]
    if not parts:
        return False, f"empty legacy module label {module_label!r}"
    py_path = Path(repo_root, *parts[:-1], parts[-1] + ".py")
    if not py_path.is_file():
        return False, f"verified empty legacy module file does not exist: {module_label} ({py_path})"
    try:
        tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    except (OSError, UnicodeDecodeError, SyntaxError) as exc:
        return False, f"verified empty legacy module could not be parsed ({module_label}): {exc}"
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
            return False, (
                f"stale _verified_empty_legacy_modules entry {module_label!r}: "
                f"contains test function/method {node.name!r} — remove it from tiers.json"
            )
        if isinstance(node, ast.ClassDef):
            for base in node.bases:
                base_name = base.id if isinstance(base, ast.Name) else (
                    base.attr if isinstance(base, ast.Attribute) else ""
                )
                if "TestCase" in base_name or "TestMixin" in base_name:
                    return False, (
                        f"stale _verified_empty_legacy_modules entry {module_label!r}: "
                        f"defines test class {node.name!r} — remove it from tiers.json"
                    )
    return True, "verified empty legacy module (exists, valid Python, zero test methods/classes)"


def resolve_verified_empty_legacy_labels(
    tiers_config,
    resolved_labels,
    per_label_counts,
    repo_root=".",
    *,
    is_scoped=False,
):
    """Return (allowed_empty_labels_frozenset, validation_errors) for non-scoped full-suite runs.

    Scoped suites (--tier scoped) NEVER accept zero-test labels.
    For non-scoped tiers/shards, only labels explicitly listed in trusted tiers.json
    '_verified_empty_legacy_modules' AND independently verified to exist on disk with zero
    discoverable tests and zero AST test definitions are exempted from the zero-label error.
    """
    if is_scoped or not tiers_config:
        return frozenset(), []
    raw_legacy = tiers_config.get("_verified_empty_legacy_modules") or []
    if not isinstance(raw_legacy, list):
        return frozenset(), ["_verified_empty_legacy_modules in tiers.json must be a list"]
    legacy_set = set(raw_legacy)
    allowed = set()
    errors = []
    counts = per_label_counts or {}
    for lbl in resolved_labels:
        if lbl not in legacy_set:
            continue
        disc_count = counts.get(lbl, 0)
        if disc_count > 0:
            errors.append(
                f"stale _verified_empty_legacy_modules entry {lbl!r}: discovered {disc_count} tests — remove from tiers.json"
            )
            continue
        ok, reason = verify_empty_legacy_module(lbl, repo_root=repo_root)
        if not ok:
            errors.append(reason)
        else:
            allowed.add(lbl)
    return frozenset(allowed), errors


def entry_belongs_to_labels(entry_id, labels):
    """Return True if a dotted test identifier falls under any of the resolved tier/shard labels."""
    if not labels:
        return False
    for lbl in labels:
        if entry_id == lbl or entry_id.startswith(lbl + "."):
            return True
    return False


def _normalize_test_id(method, dotted):
    return dotted if dotted.endswith("." + method) else f"{dotted}.{method}"


def _parse_status_token(raw_status):
    """Return (outcome, skip_reason) from a unittest -v 2 status token."""
    raw = raw_status.strip()
    if raw == "ok":
        return "ok", ""
    if raw == "FAIL":
        return "fail", ""
    if raw == "ERROR":
        return "error", ""
    if raw == "expected failure":
        return "expected_failure", ""
    if raw == "unexpected success":
        return "unexpected_success", ""
    if raw.startswith("skipped"):
        reason = raw[len("skipped"):].strip()
        if len(reason) >= 2 and reason[0] == reason[-1] and reason[0] in {"'", '"'}:
            reason = reason[1:-1]
        return "skipped", reason
    return "unknown", raw


def parse_execution_identities(text):
    """Parse unittest -v 2 test execution lines.

    Returns dict:
      - executed_ids: list of unique test IDs in order seen
      - duplicate_ids: list of test IDs executed more than once (non-subtest)
      - outcomes: dict[test_id -> outcome]
      - skipped_reasons: dict[test_id -> reason]
      - total_records: total non-subtest test execution records seen
    """
    executed_order = []
    seen = set()
    duplicates = []
    outcomes = {}
    skipped_reasons = {}
    total_records = 0
    pending_header = None

    for line in text.splitlines():
        stripped = line.rstrip()
        m = EXEC_SINGLE_RE.match(stripped)
        if m:
            pending_header = None
            tid = _normalize_test_id(m.group("method"), m.group("dotted"))
            is_subtest = bool(m.group("subtest"))
            outcome, reason = _parse_status_token(m.group("status"))
            if is_subtest:
                if tid not in seen:
                    seen.add(tid)
                    executed_order.append(tid)
                    outcomes[tid] = outcome
                    total_records += 1
                elif outcome in {"fail", "error"}:
                    outcomes[tid] = outcome
                continue
            total_records += 1
            if tid in seen:
                duplicates.append(tid)
            else:
                seen.add(tid)
                executed_order.append(tid)
                outcomes[tid] = outcome
                if outcome == "skipped":
                    skipped_reasons[tid] = reason
            continue

        if pending_header is not None:
            dm = EXEC_DOC_STATUS_RE.match(stripped)
            if dm:
                tid = pending_header
                pending_header = None
                outcome, reason = _parse_status_token(dm.group("status"))
                total_records += 1
                if tid in seen:
                    duplicates.append(tid)
                else:
                    seen.add(tid)
                    executed_order.append(tid)
                    outcomes[tid] = outcome
                    if outcome == "skipped":
                        skipped_reasons[tid] = reason
                continue
            pending_header = None

        hm = EXEC_HEADER_RE.match(stripped)
        if hm:
            pending_header = _normalize_test_id(hm.group("method"), hm.group("dotted"))

    return {
        "executed_ids": executed_order,
        "duplicate_ids": sorted(set(duplicates)),
        "outcomes": outcomes,
        "skipped_reasons": skipped_reasons,
        "total_records": total_records,
    }



def parse_structured_events(events_path):
    """Parse structured JSONL test events emitted by StructuredDiscoverRunner.

    Immune to stdout/stderr log interleaving, warnings, or multi-line docstrings.
    """
    executed_order = []
    seen = set()
    duplicates = []
    outcomes = {}
    skipped_reasons = {}
    total_records = 0

    raw = Path(events_path).read_text(encoding="utf-8")
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        rec = json.loads(line)
        if not isinstance(rec, dict):
            raise ValueError(f"malformed structured test event record: {rec!r}")
        outcome = str(rec.get("outcome") or "")
        if outcome == "lifecycle_error":
            continue
        tid = str(rec.get("id") or "").strip()
        if not tid:
            raise ValueError(f"structured test event missing id: {rec!r}")
        total_records += 1
        if tid in seen:
            duplicates.append(tid)
        else:
            seen.add(tid)
            executed_order.append(tid)
            outcomes[tid] = outcome
            if outcome == "skipped":
                skipped_reasons[tid] = str(rec.get("reason") or "")

    return {
        "executed_ids": executed_order,
        "duplicate_ids": sorted(set(duplicates)),
        "outcomes": outcomes,
        "skipped_reasons": skipped_reasons,
        "total_records": total_records,
    }

def is_authorized_skip(test_id, reason, database="sqlite"):
    """Return (authorized, category) for a skipped test under the tier's backend.

    Strictly fail-closed:
      - Empty or generic skip reasons are NEVER authorized.
      - PostgreSQL and Redis skips are authorized ONLY on sqlite tiers and FORBIDDEN
        on postgresql+redis tiers (where real PostgreSQL and Redis are provisioned).
    """
    reason_text = (reason or "").strip()
    if not reason_text:
        return False, "empty_reason"

    db = (database or "sqlite").lower()
    is_pg_redis = "postgresql" in db or "postgres" in db

    if _PG_SKIP_RE.search(reason_text):
        if is_pg_redis:
            return False, "forbidden_pg_skip_on_postgres_tier"
        return True, "postgresql_required"

    if _REDIS_SKIP_RE.search(reason_text):
        if is_pg_redis:
            return False, "forbidden_redis_skip_on_postgres_redis_tier"
        return True, "redis_required"

    if _BROWSER_SKIP_RE.search(reason_text):
        if is_pg_redis:
            return False, "forbidden_browser_skip_on_postgres_tier"
        return True, "opt_in_browser"

    if _EXT_TOOL_SKIP_RE.search(reason_text):
        if is_pg_redis:
            return False, "forbidden_external_tool_skip_on_postgres_tier"
        return True, "optional_external_tool"

    if not is_pg_redis and test_id.startswith("apps.storefront_builder.") and _SFB_FIXTURE_SKIP_RE.search(reason_text):
        return True, "storefront_fixture_applicability"

    return False, "unauthorized_skip"


def verify_execution_integrity(
    *,
    ran,
    skipped,
    min_tests,
    database,
    identities,
    expected_ids=None,
    per_label_counts=None,
    require_identities=True,
    require_exact_coverage=False,
    allowed_empty_labels=None,
):
    """Verify actual test execution integrity against expected test identities and skip policy.

    Returns (problems, skip_records, unauthorized_skips, missing_ids, unexpected_ids).
    """
    problems = []
    skip_records = []
    unauthorized_skips = []
    missing_ids = []
    unexpected_ids = []

    executed_ids = identities["executed_ids"]
    duplicate_ids = identities["duplicate_ids"]
    skipped_reasons = identities["skipped_reasons"]
    total_records = identities["total_records"]

    if ran is None:
        return problems, skip_records, unauthorized_skips, missing_ids, unexpected_ids

    executed_non_skipped = max(0, ran - skipped)

    # 1. All-skipped / zero-executed runs are ALWAYS rejected
    if ran <= 0 or executed_non_skipped <= 0:
        problems.append(
            f"all tests were skipped or zero tests executed (ran={ran}, skipped={skipped}, executed={executed_non_skipped})"
        )

    # 2. Enforce per-label non-empty discovery (exempting only independently verified legacy empty modules in full tiers)
    if per_label_counts is not None:
        allowed_empty = set(allowed_empty_labels or ())
        empty_labels = sorted(
            lbl for lbl, count in per_label_counts.items()
            if count <= 0 and lbl not in allowed_empty
        )
        if empty_labels:
            problems.append(f"selected test labels discovered zero tests: {empty_labels}")

    # 3. Validate captured test identities when required or present
    identities_present = total_records > 0
    if require_identities and not identities_present and ran > 0:
        problems.append(
            f"missing test execution identities (ran={ran} but 0 -v 2 test identity lines parsed)"
        )

    if identities_present:
        if duplicate_ids:
            problems.append(
                f"duplicate test execution detected ({len(duplicate_ids)} duplicate IDs, sample: {duplicate_ids[:5]})"
            )
        if total_records != ran:
            problems.append(
                f"incomplete or mismatched execution identities: parsed {total_records} records != runner reported Ran {ran}"
            )
        if len(skipped_reasons) != skipped:
            problems.append(
                f"skipped identity count mismatch: parsed {len(skipped_reasons)} skipped identities != summary skipped={skipped}"
            )
        for tid, reason in sorted(skipped_reasons.items()):
            authorized, category = is_authorized_skip(tid, reason, database=database)
            rec = {"id": tid, "reason": reason, "category": category, "authorized": authorized}
            skip_records.append(rec)
            if not authorized:
                unauthorized_skips.append(rec)
                problems.append(
                    f"UNAUTHORIZED SKIP ({category}, db={database}): {tid} — {reason!r}"
                )

        if expected_ids is not None:
            expected_set = set(expected_ids)
            executed_set = set(executed_ids)
            missing_ids = sorted(expected_set - executed_set)
            unexpected_ids = sorted(executed_set - expected_set)
            if missing_ids:
                problems.append(
                    f"missing {len(missing_ids)} expected test identities (sample: {missing_ids[:5]})"
                )
            if unexpected_ids:
                problems.append(
                    f"unexpected {len(unexpected_ids)} executed test identities (sample: {unexpected_ids[:5]})"
                )
    elif expected_ids is not None and require_identities:
        missing_ids = sorted(expected_ids)

    # 4. Coverage floor checks
    if require_exact_coverage:
        if expected_ids is None or len(expected_ids) <= 0:
            problems.append("exact scoped coverage required but expected test identities could not be established")
        elif ran < len(expected_ids):
            problems.append(f"incomplete scoped execution: ran {ran} < expected {len(expected_ids)}")
    if min_tests > 0 and ran < min_tests:
        problems.append(f"only {ran} tests ran; the tier must run at least {min_tests}")
    elif min_tests > 0 and executed_non_skipped < min_tests:
        # On postgresql+redis tiers, every test must actually execute; on sqlite tiers,
        # min_tests (~95% baseline) must still be met by non-skipped tests.
        problems.append(
            f"only {executed_non_skipped} non-skipped tests executed (ran={ran}, skipped={skipped}); minimum required is {min_tests}"
        )

    return problems, skip_records, unauthorized_skips, missing_ids, unexpected_ids


def parse_output(text):
    """Return (ran, failing_ids, summary_seen). Failing ids are 'module.Class.method' (subtests collapse to their parent test)."""
    ran, failing, summary = None, set(), False
    for line in text.splitlines():
        m = FAIL_LINE.match(line)
        if m:
            method, dotted = m.group(2), m.group(3)
            # Django prints "ERROR: setUpClass (module.Class)" and "FAIL: method (module.Class.method)"
            failing.add(dotted if dotted.endswith("." + method) else "%s.%s" % (dotted, method))
            continue
        m = RAN_LINE.match(line)
        if m:
            ran = int(m.group(1))
        if SUMMARY.match(line):
            summary = True
    return ran, failing, summary


def parse_skipped(text):
    """Return the number of skipped tests reported on Django's summary line (0 if none)."""
    skipped = 0
    for line in text.splitlines():
        m = SUMMARY.match(line)
        if m and m.group(2):
            sm = SKIPPED_RE.search(m.group(2))
            if sm:
                skipped = int(sm.group(1))
    return skipped


def failure_signatures(text):
    """Hash each failure's complete diagnostic, not just its test identifier.

    Keep assertion text, source location and exception type. Only checkout/venv
    prefixes and trailing whitespace are normalised for different runners.
    Multiple subtest diagnostics must ALL match the reviewed signatures.
    """
    blocks, current, body = {}, None, []

    def finish():
        if current is not None:
            diagnostic = "\n".join(line.rstrip() for line in body).strip()
            diagnostic = re.sub(r'File "[^"\n]*?/(apps|shop_core)/', r'File "\1/', diagnostic)
            diagnostic = re.sub(r'File "[^"\n]*/site-packages/', 'File "site-packages/', diagnostic)
            digest = hashlib.sha256(diagnostic.encode()).hexdigest()
            blocks.setdefault(current, []).append(digest)

    for line in text.splitlines():
        match = FAIL_LINE.match(line)
        if match:
            finish()
            method, dotted = match.group(2), match.group(3)
            current = dotted if dotted.endswith("." + method) else dotted + "." + method
            body = [line]
        elif re.match(r"^=+$", line) or RAN_LINE.match(line):
            finish()
            current, body = None, []
        elif current is not None and not re.match(r"^-+$", line):
            body.append(line)
    finish()
    return {key: sorted(set(value)) for key, value in blocks.items()}


def _registry_tier_names(tier_name, tiers_config=None):
    """Include parent_tier when matching known/flaky entries for a shard."""
    names = {tier_name}
    if tiers_config and tier_name in tiers_config:
        parent = tiers_config[tier_name].get("parent_tier")
        if parent:
            names.add(parent)
    return names


def judge(failing, registry, tier, today, signatures=None, *, parent_tier=None, resolved_labels=None):
    """Pure decision function (unit-tested). Returns (problems, tolerated)."""
    match_tiers = {tier}
    if parent_tier:
        match_tiers.add(parent_tier)
    entries = {
        e["id"]: e
        for e in registry.get("entries", [])
        if match_tiers.intersection(e.get("tiers", []))
    }
    problems, tolerated = [], []
    for test in sorted(failing):
        if test in entries:
            if entries[test].get("release_blocker"):
                problems.append("RELEASE BLOCKER: %s: %s" % (test, entries[test]["root_cause"]))
                continue
            expected = entries[test].get("expected_failure_sha256", [])
            actual = (signatures or {}).get(test, [])
            if not expected or not actual or set(actual) != set(expected):
                problems.append("CHANGED OR UNREVIEWED FAILURE: %s (diagnostic SHA256 %s)" % (test, actual))
            else:
                tolerated.append(entries[test])
        else:
            problems.append("UNEXPECTED FAILURE: %s" % test)

    # Enforce expiry on ALL matching entries (both exact tier and parent_tier),
    # and enforce stale-entry detection on exact tier entries AND parent_tier entries owned by this shard.
    for tid, entry in sorted(entries.items()):
        expires = datetime.date.fromisoformat(entry["expires"])
        if expires < today:
            problems.append("EXPIRED known failure (%s, expired %s, owner %s): %s" % (entry["kind"], entry["expires"], entry["owner"], tid))
        entry_tiers = set(entry.get("tiers", []))
        owned_by_this_run = (tier in entry_tiers) or (
            parent_tier is not None and parent_tier in entry_tiers and entry_belongs_to_labels(tid, resolved_labels)
        )
        if owned_by_this_run and tid not in failing:
            problems.append("STALE registry entry: %s now passes (or did not run). Remove it from known_failures.json." % tid)
    return problems, tolerated


def split_flaky(failing, flaky_registry, tier, today, signatures=None, *, parent_tier=None, resolved_labels=None):
    """Pure (unit-tested): returns (still_failing, flaky_candidates, problems). Expired flaky entries are not honoured and are reported."""
    match_tiers = {tier}
    if parent_tier:
        match_tiers.add(parent_tier)
    entries = {
        e["id"]: e
        for e in flaky_registry.get("entries", [])
        if match_tiers.intersection(e.get("tiers", []))
    }
    problems, candidates, rest = [], {}, set()
    reported_expired = set()
    for test in failing:
        entry = entries.get(test)
        if entry is None:
            rest.add(test)
        elif datetime.date.fromisoformat(entry["expires"]) < today:
            problems.append("EXPIRED flaky-test entry (owner %s): %s" % (entry["owner"], test))
            reported_expired.add(test)
            rest.add(test)
        elif not entry.get("expected_failure_sha256") or set((signatures or {}).get(test, [])) != set(entry["expected_failure_sha256"]):
            problems.append("CHANGED OR UNREVIEWED FLAKY FAILURE: %s" % test)
            rest.add(test)
        else:
            candidates[test] = entry
    # Also surface expired flaky entries for this tier/parent_tier even when they did not fail on this run.
    for tid, entry in sorted(entries.items()):
        if tid in reported_expired:
            continue
        if datetime.date.fromisoformat(entry["expires"]) < today:
            problems.append("EXPIRED flaky-test entry (owner %s): %s" % (entry["owner"], tid))
    return rest, candidates, problems


def rerun_alone(manage, test_id):
    """Run ONE test serially in a fresh process. True when it passes."""
    proc = subprocess.run([sys.executable, manage, "test", test_id, "--noinput"], capture_output=True, text=True, env=dict(os.environ))
    return proc.returncode == 0


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--tier", required=True)
    ap.add_argument("--tiers", default=str(HERE / "tiers.json"))
    ap.add_argument("--labels", default="", help="Comma-separated Django test labels when --tier scoped")
    ap.add_argument("--min-tests", type=int, default=0, help="Optional extra floor for --tier scoped (0 = exact suite-specific discovered coverage)")
    ap.add_argument("--registry", default=str(HERE / "known_failures.json"))
    ap.add_argument("--flaky", default=str(HERE / "flaky_tests.json"))
    ap.add_argument("--rerun-result", default="", help="unit tests: 'pass' or 'fail' instead of really re-running the flaky candidates")
    ap.add_argument("--parallel", type=int, default=0)
    ap.add_argument("--today", default="")
    ap.add_argument("--manage", default="manage.py")
    ap.add_argument("--output", default="", help="write the raw test output here (uploaded as a CI artifact)")
    ap.add_argument("--summary-json", default="", help="write structured machine-readable summary JSON here")
    ap.add_argument("--target-sha", default=os.environ.get("TEST_REF", ""), help="target commit SHA bound into receipt")
    ap.add_argument("--run-id", default=os.environ.get("GITHUB_RUN_ID", ""), help="CI workflow run ID bound into receipt")
    ap.add_argument("--run-attempt", default=os.environ.get("GITHUB_RUN_ATTEMPT", ""), help="CI workflow run attempt bound into receipt")
    ap.add_argument("--from-file", default="", help="judge an existing output file instead of running (used by the unit tests)")
    ap.add_argument("--expected-ids-file", default="", help="JSON file containing expected test ID list (for offline/unit verification)")
    ap.add_argument("--events-file", default="", help="JSONL file containing structured test execution events (for offline/unit verification)")
    ap.add_argument("--require-identities", action="store_true", help="enforce -v 2 test identity verification even with --from-file")
    ap.add_argument("--database", default="", help="Override tier database backend ('sqlite' or 'postgresql+redis')")
    ap.add_argument("extra", nargs="*")
    args = ap.parse_args(argv)
    tiers = load(args.tiers)
    is_scoped = args.tier == "scoped"
    if is_scoped:
        explicit_labels = [lbl.strip() for lbl in args.labels.split(",") if lbl.strip()]
        if not explicit_labels:
            print("scoped tier requires non-empty --labels")
            return 2
        tier = {"labels": explicit_labels, "min_tests": max(args.min_tests, 0), "database": args.database or "sqlite"}
    elif args.tier not in tiers or args.tier.startswith("_"):
        print("unknown tier %r (known: %s)" % (args.tier, ", ".join(sorted(k for k in tiers if not k.startswith("_")))))
        return 2
    else:
        tier = tiers[args.tier]
    today = datetime.date.fromisoformat(args.today) if args.today else datetime.date.today()
    parent_tier = tier.get("parent_tier")
    database = args.database or tier.get("database", "sqlite")
    repo_root = str(Path(args.manage).resolve().parent)
    process_code = None
    started = time.monotonic()
    resolved_labels = resolve_labels(tier, repo_root)
    labels_digest = sha256_lines(resolved_labels)

    expected_ids = None
    per_label_counts = None
    discovery_error = None

    if args.expected_ids_file:
        raw_exp = load(args.expected_ids_file)
        if isinstance(raw_exp, dict):
            expected_ids = sorted(set(raw_exp.get("expected_test_ids", [])))
            per_label_counts = raw_exp.get("per_label_counts")
        elif isinstance(raw_exp, list):
            expected_ids = sorted(set(raw_exp))
        else:
            discovery_error = f"invalid expected-ids-file format: {args.expected_ids_file}"

    events_file_path = args.events_file
    tmp_events_path = ""
    if args.from_file:
        text = Path(args.from_file).read_text(encoding="utf-8")
        identity_text = text
    else:
        if not resolved_labels:
            print("tier %s resolved zero test labels" % args.tier)
            return 1
        if expected_ids is None:
            expected_ids, per_label_counts, discovery_error = discover_expected_test_ids(resolved_labels, repo_root)
        with tempfile.NamedTemporaryFile(prefix="rastisi-test-events-", suffix=".jsonl", delete=False) as tf:
            tmp_events_path = tf.name
        events_file_path = tmp_events_path
        env = dict(os.environ)
        env["RASTISI_TEST_EVENTS_JSONL"] = tmp_events_path
        existing_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{HERE}{os.pathsep}{existing_pp}" if existing_pp else str(HERE)
        cmd = [
            sys.executable,
            args.manage,
            "test",
            *resolved_labels,
            "--noinput",
            "-v",
            "2",
            "--testrunner",
            "structured_test_runner.StructuredDiscoverRunner",
            *args.extra,
        ]
        if args.parallel:
            cmd += ["--parallel", str(args.parallel)]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, env=env)
            process_code = proc.returncode
            identity_text = proc.stderr
            text = proc.stdout + "\n" + proc.stderr
            if args.output:
                Path(args.output).write_text(text, encoding="utf-8")
            identities = parse_structured_events(events_file_path)
        except (OSError, ValueError) as exc:
            discovery_error = (discovery_error + "; " if discovery_error else "") + f"structured test event collection error: {exc}"
            identities = {"executed_ids": [], "duplicate_ids": [], "outcomes": {}, "skipped_reasons": {}, "total_records": 0}
        finally:
            if tmp_events_path and Path(tmp_events_path).exists():
                Path(tmp_events_path).unlink(missing_ok=True)
    duration_seconds = round(time.monotonic() - started, 2)
    ran, failing, summary_seen = parse_output(text)
    skipped = parse_skipped(text)
    if args.from_file:
        if events_file_path:
            try:
                identities = parse_structured_events(events_file_path)
            except (OSError, ValueError) as exc:
                discovery_error = (discovery_error + "; " if discovery_error else "") + f"structured test event file error: {exc}"
                identities = {"executed_ids": [], "duplicate_ids": [], "outcomes": {}, "skipped_reasons": {}, "total_records": 0}
        else:
            identities = parse_execution_identities(identity_text)

    still_failing, flaky_candidates, flaky_problems = split_flaky(
        failing,
        load(args.flaky) if Path(args.flaky).exists() else {},
        args.tier,
        today,
        failure_signatures(text),
        parent_tier=parent_tier,
        resolved_labels=resolved_labels,
    )
    flaky_passed = []
    for test_id, entry in sorted(flaky_candidates.items()):
        if args.rerun_result:
            passed = args.rerun_result == "pass"
        else:
            passed = rerun_alone(args.manage, test_id)
        if passed:
            flaky_passed.append((test_id, entry))
        else:
            still_failing.add(test_id)
    problems, tolerated = judge(
        still_failing,
        load(args.registry),
        args.tier,
        today,
        failure_signatures(text),
        parent_tier=parent_tier,
        resolved_labels=resolved_labels,
    )
    problems = flaky_problems + problems
    if discovery_error:
        problems.append(discovery_error)
    if process_code not in (None, 0, 1):
        problems.append("test process exited abnormally: %s" % process_code)
    if process_code == 1 and not failing:
        problems.append("test process failed without parsed failure diagnostics")

    min_tests = int(tier.get("min_tests", 0 if is_scoped else 1))
    require_identities = (not args.from_file) or args.require_identities or bool(args.expected_ids_file) or bool(args.summary_json)
    require_exact_coverage = is_scoped and (not args.from_file or bool(args.expected_ids_file))

    skip_records = []
    unauthorized_skips = []
    missing_ids = []
    unexpected_ids = []

    allowed_empty_labels, legacy_errors = resolve_verified_empty_legacy_labels(
        tiers,
        resolved_labels,
        per_label_counts,
        repo_root=repo_root,
        is_scoped=is_scoped,
    )
    problems.extend(legacy_errors)

    if ran is None or not summary_seen:
        problems.append("the test run did not finish (no summary line): treat as a failed build")
    else:
        exec_problems, skip_records, unauthorized_skips, missing_ids, unexpected_ids = verify_execution_integrity(
            ran=ran,
            skipped=skipped,
            min_tests=min_tests,
            database=database,
            identities=identities,
            expected_ids=expected_ids,
            per_label_counts=per_label_counts,
            require_identities=require_identities,
            require_exact_coverage=require_exact_coverage,
            allowed_empty_labels=allowed_empty_labels,
        )
        problems.extend(exec_problems)

    executed_ids_sorted = sorted(identities["executed_ids"])
    executed_non_skipped = max(0, (ran or 0) - skipped)
    expected_ids_sorted = sorted(expected_ids) if expected_ids is not None else []

    if args.summary_json:
        summary_payload = {
            "tier": args.tier,
            "parent_tier": parent_tier,
            "database": database,
            "ran": ran or 0,
            "executed": executed_non_skipped,
            "min_tests": min_tests,
            "failing": len(failing),
            "skipped": skipped,
            "unauthorized_skipped": len(unauthorized_skips),
            "skipped_tests": skip_records,
            "tolerated": len(tolerated),
            "flaky_passed": len(flaky_passed),
            "labels": resolved_labels,
            "labels_count": len(resolved_labels),
            "verified_empty_legacy_labels": sorted(allowed_empty_labels),
            "discovered_labels_sha256": labels_digest,
            "expected_count": len(expected_ids_sorted),
            "expected_tests_sha256": sha256_lines(expected_ids_sorted) if expected_ids_sorted else "",
            "executed_ids_count": len(executed_ids_sorted),
            "executed_tests_sha256": sha256_lines(executed_ids_sorted) if executed_ids_sorted else "",
            "executed_test_ids": executed_ids_sorted,
            "missing_test_ids": missing_ids,
            "unexpected_test_ids": unexpected_ids,
            "duplicate_test_ids": identities["duplicate_ids"],
            "target_sha": args.target_sha,
            "run_id": str(args.run_id),
            "run_attempt": str(args.run_attempt),
            "duration_seconds": duration_seconds,
            "passed": not problems,
            "problems": problems,
        }
        out_path = Path(args.summary_json)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(summary_payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    print(
        "tier %s: %s tests ran (%d executed, %d skipped), %d failing, %d tolerated, %d flaky (passed on isolated re-run)"
        % (args.tier, ran, executed_non_skipped, skipped, len(failing), len(tolerated), len(flaky_passed))
    )
    for test_id, entry in flaky_passed:
        print("  FLAKY until %s (%s): %s\n      cause: %s" % (entry["expires"], entry["owner"], test_id, entry["reason"][:200]))
    for entry in tolerated:
        print("  TOLERATED until %s (%s): %s\n      cause: %s" % (entry["expires"], entry["owner"], entry["id"], entry["root_cause"][:200]))
    for p in problems:
        print("  PROBLEM:", p)
    if problems:
        tail = [l for l in text.splitlines() if l.startswith(("FAIL:", "ERROR:"))][:20]
        print("\n".join(tail))
        return 1
    print("gate passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
