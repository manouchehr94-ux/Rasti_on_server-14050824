#!/usr/bin/env python3
"""Authoritative aggregate verification for parallel CI job groups.

Ensures that aggregate jobs preserving the exact 10 mandatory Operations Center CI job
names ('Tests (tenant and storefront tier, SQLite)', 'Tests (security + finance tiers,
PostgreSQL 16 and Redis)', 'Static checks, tooling tests, secret scan, dependency audit')
NEVER act as dummy green jobs:
  * Every required child job in CI_RESULTS must have result == 'success'.
  * A skipped, failed, cancelled, or missing mandatory child job fails closed.
  * When shard JSON receipts are required (tenant / postgres), trusted per-shard min_tests,
    backend database type, and aggregate_min_tests are loaded from trusted tools/ci/tiers.json.
  * Every required shard receipt must exist, have no unexpected/duplicate sibling receipts,
    report passed == True, match expected target_sha / run_id / run_attempt, and carry
    complete, non-duplicated executed test identities matching independently discovered
    expected test identities and discovered_labels_sha256.
  * All-skipped receipts (executed == 0) and unauthorized skips (including any PostgreSQL
    or Redis skip on postgresql+redis tiers) are strictly rejected.
  * Cross-shard duplicate test identities are strictly rejected.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from test_gate import (  # noqa: E402
    discover_expected_test_ids,
    is_authorized_skip,
    resolve_labels,
    sha256_lines,
)

SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def verify_child_outcomes(
    results: dict[str, Any],
    required_jobs: list[str],
    optional_skipped_jobs: list[str] | None = None,
) -> tuple[bool, list[str]]:
    """Verify exact GitHub Actions `needs` outcomes for an aggregate job."""
    errors: list[str] = []
    if not isinstance(results, dict):
        return False, ["CI_RESULTS is not a valid JSON object"]

    optional = set(optional_skipped_jobs or [])
    for job in required_jobs:
        entry = results.get(job)
        actual = entry.get("result") if isinstance(entry, dict) else None
        if actual != "success":
            errors.append(f"mandatory child job '{job}' has outcome {actual!r} (expected 'success')")

    for job in sorted(optional):
        entry = results.get(job)
        actual = entry.get("result") if isinstance(entry, dict) else None
        if actual not in {"success", "skipped"}:
            errors.append(f"optional child job '{job}' has outcome {actual!r} (expected 'success' or 'skipped')")

    return not errors, errors


def load_trusted_thresholds(
    tiers_path: Path,
    required_shards: list[str],
    shard_group: str = "",
    cli_aggregate_min: int = 0,
) -> tuple[dict[str, int], dict[str, str], int, list[str]]:
    """Load trusted per-shard min_tests, database backend, and aggregate_min_tests from tiers.json."""
    errors: list[str] = []
    try:
        tiers = json.loads(tiers_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {}, {}, max(cli_aggregate_min, 1), [f"unreadable trusted tiers file {tiers_path}: {exc}"]

    if not isinstance(tiers, dict):
        return {}, {}, max(cli_aggregate_min, 1), [f"trusted tiers file {tiers_path} is not a JSON object"]

    group_min = 0
    if shard_group:
        groups = tiers.get("_shard_groups", {})
        if shard_group not in groups:
            errors.append(f"shard group '{shard_group}' not found in trusted tiers.json")
        else:
            group = groups[shard_group]
            expected_shards = list(group.get("shards", []))
            if set(expected_shards) != set(required_shards) or len(expected_shards) != len(required_shards):
                errors.append(
                    f"required shards {required_shards} do not match trusted group '{shard_group}' shards {expected_shards}"
                )
            group_min = int(group.get("aggregate_min_tests") or 0)

    per_shard_min: dict[str, int] = {}
    per_shard_db: dict[str, str] = {}
    for shard in required_shards:
        cfg = tiers.get(shard)
        if not isinstance(cfg, dict):
            errors.append(f"shard '{shard}' is missing from trusted tiers.json")
            continue
        trusted_min = int(cfg.get("min_tests") or 0)
        if trusted_min <= 0:
            errors.append(f"shard '{shard}' has invalid trusted min_tests={trusted_min}")
            continue
        per_shard_min[shard] = trusted_min
        per_shard_db[shard] = str(cfg.get("database") or "sqlite")

    aggregate_min = max(group_min, cli_aggregate_min, sum(per_shard_min.values()) if not group_min else 0)
    if aggregate_min <= 0:
        errors.append("resolved aggregate_min_tests must be > 0")
    return per_shard_min, per_shard_db, aggregate_min, errors


def load_expected_manifest(
    manifest_path: Path,
    required_shards: list[str],
    *,
    expected_sha: str = "",
    expected_run_id: str = "",
    expected_run_attempt: str = "",
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Load and validate an independently discovered expected-tests manifest."""
    errors: list[str] = []
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {}, [f"unreadable expected manifest {manifest_path}: {exc}"]
    if not isinstance(payload, dict) or not isinstance(payload.get("shards"), dict):
        return {}, [f"expected manifest {manifest_path} is malformed (missing 'shards' object)"]
    if expected_sha and payload.get("target_sha") != expected_sha:
        errors.append(
            f"expected manifest target_sha {payload.get('target_sha')!r} != expected {expected_sha!r}"
        )
    if expected_run_id and str(payload.get("run_id") or "") != str(expected_run_id):
        errors.append(
            f"expected manifest run_id {payload.get('run_id')!r} != expected {expected_run_id!r}"
        )
    if expected_run_attempt and str(payload.get("run_attempt") or "") != str(expected_run_attempt):
        errors.append(
            f"expected manifest run_attempt {payload.get('run_attempt')!r} != expected {expected_run_attempt!r}"
        )
    shards = payload["shards"]
    for shard in required_shards:
        if shard not in shards:
            errors.append(f"expected manifest is missing shard '{shard}'")
    return shards, errors


def discover_expected_from_repo(
    repo_root: Path,
    tiers_path: Path,
    required_shards: list[str],
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Independently discover expected labels and test IDs directly from repo_root + tiers.json."""
    errors: list[str] = []
    try:
        tiers = json.loads(tiers_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {}, [f"unreadable tiers file {tiers_path}: {exc}"]
    expected: dict[str, dict[str, Any]] = {}
    for shard in required_shards:
        cfg = tiers.get(shard)
        if not isinstance(cfg, dict):
            errors.append(f"shard '{shard}' missing from {tiers_path}")
            continue
        labels = resolve_labels(cfg, str(repo_root))
        ids, _, disc_err = discover_expected_test_ids(labels, str(repo_root))
        if disc_err:
            errors.append(f"independent discovery failed for shard '{shard}': {disc_err}")
            continue
        expected[shard] = {
            "database": cfg.get("database", "sqlite"),
            "labels": labels,
            "labels_count": len(labels),
            "discovered_labels_sha256": sha256_lines(labels),
            "expected_count": len(ids),
            "expected_tests_sha256": sha256_lines(ids),
            "expected_test_ids": ids,
        }
    return expected, errors


def verify_shard_receipts(
    receipt_dir: Path,
    required_shards: list[str],
    *,
    aggregate_min_tests: int,
    trusted_per_shard_min: dict[str, int] | None = None,
    trusted_per_shard_db: dict[str, str] | None = None,
    trusted_empty_legacy_modules: set[str] | None = None,
    expected_shards: dict[str, dict[str, Any]] | None = None,
    expected_sha: str = "",
    expected_run_id: str = "",
    expected_run_attempt: str = "",
) -> tuple[bool, list[str], dict[str, Any]]:
    """Verify every required shard JSON receipt, execution identities, skip integrity, and run binding."""
    errors: list[str] = []
    total_ran = 0
    total_executed = 0
    total_skipped = 0
    shard_details: dict[str, Any] = {}
    seen_test_ids_across_shards: dict[str, str] = {}

    if len(set(required_shards)) != len(required_shards):
        errors.append(f"duplicate shard names in required_shards: {required_shards}")

    if receipt_dir.is_dir():
        found_files = sorted(p.name for p in receipt_dir.glob("*.json"))
        expected_files = sorted(f"{s}.json" for s in set(required_shards))
        extra_files = sorted(set(found_files) - set(expected_files))
        if extra_files:
            errors.append(f"unexpected extra shard receipts present: {extra_files}")

    for shard in required_shards:
        path = receipt_dir / f"{shard}.json"
        if not path.is_file():
            errors.append(f"missing shard receipt for '{shard}' at {path.name}")
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            errors.append(f"unreadable shard receipt '{shard}': {exc}")
            continue
        if not isinstance(data, dict):
            errors.append(f"shard receipt '{shard}' is not a JSON object")
            continue
        if data.get("tier") != shard:
            errors.append(f"shard receipt '{shard}' has mismatched tier {data.get('tier')!r}")
        if data.get("passed") is not True:
            errors.append(f"shard '{shard}' did not pass gate: {data.get('problems')}")
        if expected_sha and data.get("target_sha") != expected_sha:
            errors.append(
                f"shard '{shard}' target_sha {data.get('target_sha')!r} != expected {expected_sha!r}"
            )
        if expected_run_id and str(data.get("run_id") or "") != str(expected_run_id):
            errors.append(
                f"shard '{shard}' run_id {data.get('run_id')!r} != expected {expected_run_id!r}"
            )
        if expected_run_attempt and str(data.get("run_attempt") or "") != str(expected_run_attempt):
            errors.append(
                f"shard '{shard}' run_attempt {data.get('run_attempt')!r} != expected {expected_run_attempt!r}"
            )

        shard_db = (trusted_per_shard_db or {}).get(shard) or str(data.get("database") or "sqlite")

        labels_count = int(data.get("labels_count") or 0)
        if labels_count <= 0:
            errors.append(f"shard '{shard}' reported labels_count={labels_count} (must be > 0)")
        labels_sha = str(data.get("discovered_labels_sha256") or "")
        if not SHA256_RE.match(labels_sha):
            errors.append(f"shard '{shard}' has missing or invalid discovered_labels_sha256")

        receipt_empty_legacy = data.get("verified_empty_legacy_labels")
        if receipt_empty_legacy is None:
            receipt_empty_legacy = []
        elif not isinstance(receipt_empty_legacy, list):
            errors.append(f"shard '{shard}' has malformed verified_empty_legacy_labels")
            receipt_empty_legacy = []
        if trusted_empty_legacy_modules is not None and receipt_empty_legacy:
            unauthorized_empty = sorted(set(receipt_empty_legacy) - trusted_empty_legacy_modules)
            if unauthorized_empty:
                errors.append(
                    f"shard '{shard}' claims unauthorized verified_empty_legacy_labels: {unauthorized_empty}"
                )

        ran = int(data.get("ran") or 0)
        skipped = int(data.get("skipped") or 0)
        if skipped < 0 or skipped > ran:
            errors.append(f"shard '{shard}' has invalid skipped={skipped} for ran={ran}")
        executed_raw = data.get("executed")
        executed = (ran - skipped) if executed_raw is None else int(executed_raw)
        if executed != (ran - skipped):
            errors.append(
                f"shard '{shard}' executed={executed} does not match ran-skipped ({ran - skipped})"
            )
        if ran <= 0 or executed <= 0:
            errors.append(
                f"shard '{shard}' has zero non-skipped executed tests (ran={ran}, skipped={skipped}, executed={executed})"
            )

        # Validate skip counts and collect skip records (membership & uniqueness verified below against executed + expected sets)
        unauth_reported = int(data.get("unauthorized_skipped") or 0)
        if unauth_reported > 0:
            errors.append(f"shard '{shard}' reported {unauth_reported} unauthorized skipped tests")
        skipped_tests = data.get("skipped_tests")
        if skipped == 0:
            if skipped_tests not in (None, []):
                errors.append(
                    f"shard '{shard}' reported skipped=0 but skipped_tests is non-empty ({len(skipped_tests) if isinstance(skipped_tests, list) else type(skipped_tests).__name__})"
                )
        elif not isinstance(skipped_tests, list) or len(skipped_tests) != skipped:
            errors.append(
                f"shard '{shard}' skipped_tests list length ({len(skipped_tests) if isinstance(skipped_tests, list) else 'missing'}) != skipped ({skipped})"
            )

        # Validate executed test identities (presence, uniqueness, digest, completeness)
        missing_ids = data.get("missing_test_ids")
        unexpected_ids = data.get("unexpected_test_ids")
        duplicate_ids = data.get("duplicate_test_ids")
        if missing_ids:
            errors.append(f"shard '{shard}' reported missing_test_ids ({len(missing_ids)})")
        if unexpected_ids:
            errors.append(f"shard '{shard}' reported unexpected_test_ids ({len(unexpected_ids)})")
        if duplicate_ids:
            errors.append(f"shard '{shard}' reported duplicate_test_ids ({len(duplicate_ids)})")

        executed_test_ids = data.get("executed_test_ids")
        executed_tests_sha = str(data.get("executed_tests_sha256") or "")
        expected_tests_sha = str(data.get("expected_tests_sha256") or "")
        if not isinstance(executed_test_ids, list) or not executed_test_ids:
            errors.append(f"shard '{shard}' is missing executed_test_ids list")
            executed_test_ids = []
        else:
            if len(executed_test_ids) != ran:
                errors.append(
                    f"shard '{shard}' executed_test_ids length {len(executed_test_ids)} != ran {ran}"
                )
            if len(set(executed_test_ids)) != len(executed_test_ids):
                errors.append(f"shard '{shard}' executed_test_ids contains duplicate test IDs")
            computed_exec_sha = sha256_lines(sorted(executed_test_ids))
            if not SHA256_RE.match(executed_tests_sha) or executed_tests_sha != computed_exec_sha:
                errors.append(
                    f"shard '{shard}' executed_tests_sha256 {executed_tests_sha!r} != computed {computed_exec_sha!r}"
                )
            if not SHA256_RE.match(expected_tests_sha) or expected_tests_sha != executed_tests_sha:
                errors.append(
                    f"shard '{shard}' expected_tests_sha256 {expected_tests_sha!r} != executed_tests_sha256 {executed_tests_sha!r}"
                )
            # Cross-shard uniqueness check
            cross_dups = []
            for tid in executed_test_ids:
                owner = seen_test_ids_across_shards.get(tid)
                if owner is not None and owner != shard:
                    cross_dups.append(f"{tid} (in {owner} and {shard})")
                else:
                    seen_test_ids_across_shards[tid] = shard
            if cross_dups:
                errors.append(
                    f"duplicate test identities across sibling shards ({len(cross_dups)}, sample: {cross_dups[:5]})"
                )

        # Independent comparison against independently discovered expected manifest / repo discovery
        if expected_shards is not None:
            exp = expected_shards.get(shard)
            if not isinstance(exp, dict):
                errors.append(f"independent expected discovery missing entry for shard '{shard}'")
            else:
                exp_labels_sha = str(exp.get("discovered_labels_sha256") or "")
                exp_labels_count = int(exp.get("labels_count") or 0)
                exp_ids = list(exp.get("expected_test_ids") or [])
                exp_ids_sha = str(exp.get("expected_tests_sha256") or "")
                if labels_sha != exp_labels_sha:
                    errors.append(
                        f"shard '{shard}' discovered_labels_sha256 {labels_sha!r} != independently discovered {exp_labels_sha!r}"
                    )
                if labels_count != exp_labels_count:
                    errors.append(
                        f"shard '{shard}' labels_count {labels_count} != independently discovered {exp_labels_count}"
                    )
                if "verified_empty_legacy_labels" in exp:
                    exp_empty_legacy = sorted(exp.get("verified_empty_legacy_labels") or [])
                    if sorted(receipt_empty_legacy) != exp_empty_legacy:
                        errors.append(
                            f"shard '{shard}' verified_empty_legacy_labels {sorted(receipt_empty_legacy)!r} != independently discovered {exp_empty_legacy!r}"
                        )
                if executed_tests_sha != exp_ids_sha:
                    errors.append(
                        f"shard '{shard}' executed_tests_sha256 {executed_tests_sha!r} != independently discovered {exp_ids_sha!r}"
                    )
                if executed_test_ids and exp_ids:
                    exp_set = set(exp_ids)
                    exec_set = set(executed_test_ids)
                    miss = sorted(exp_set - exec_set)
                    extra = sorted(exec_set - exp_set)
                    if miss:
                        errors.append(
                            f"shard '{shard}' missing {len(miss)} independently discovered tests (sample: {miss[:5]})"
                        )
                    if extra:
                        errors.append(
                            f"shard '{shard}' executed {len(extra)} unexpected tests not in independent discovery (sample: {extra[:5]})"
                        )

        # Re-validate every skipped_tests entry for uniqueness, membership in reported + independently discovered sets, and backend authorization
        exp_set_for_skips: set[str] | None = None
        if expected_shards is not None and isinstance(expected_shards.get(shard), dict):
            exp_set_for_skips = set(expected_shards[shard].get("expected_test_ids") or [])
        exec_set_for_skips = set(executed_test_ids)
        if skipped > 0 and isinstance(skipped_tests, list) and len(skipped_tests) == skipped:
            seen_skipped_ids: set[str] = set()
            for rec in skipped_tests:
                if not isinstance(rec, dict) or not str(rec.get("id") or "").strip():
                    errors.append(f"shard '{shard}' has malformed skipped_tests entry: {rec!r}")
                    continue
                tid = str(rec["id"]).strip()
                if tid in seen_skipped_ids:
                    errors.append(f"shard '{shard}' contains duplicate skipped_tests ID: {tid!r}")
                else:
                    seen_skipped_ids.add(tid)
                if exec_set_for_skips and tid not in exec_set_for_skips:
                    errors.append(
                        f"shard '{shard}' skipped_tests ID {tid!r} is absent from reported executed_test_ids"
                    )
                if exp_set_for_skips is not None and tid not in exp_set_for_skips:
                    errors.append(
                        f"shard '{shard}' skipped_tests ID {tid!r} is absent from independently discovered expected_test_ids"
                    )
                auth, cat = is_authorized_skip(tid, str(rec.get("reason") or ""), database=shard_db)
                if not auth:
                    errors.append(
                        f"shard '{shard}' contains UNAUTHORIZED skip ({cat}, db={shard_db}): {tid} — {rec.get('reason')!r}"
                    )
            if len(seen_skipped_ids) != skipped:
                errors.append(
                    f"shard '{shard}' unique skipped_tests count ({len(seen_skipped_ids)}) != skipped ({skipped})"
                )

        receipt_min = int(data.get("min_tests") or 0)
        if trusted_per_shard_min is not None:
            trusted_min = int(trusted_per_shard_min.get(shard, 1))
            if receipt_min < trusted_min:
                errors.append(
                    f"shard '{shard}' receipt min_tests {receipt_min} < trusted min_tests {trusted_min}"
                )
            effective_min = trusted_min
        else:
            effective_min = max(receipt_min, 1)

        if ran < effective_min:
            errors.append(f"shard '{shard}' ran {ran} tests < trusted min_tests {effective_min}")
        elif executed < effective_min:
            errors.append(
                f"shard '{shard}' executed {executed} non-skipped tests (ran={ran}, skipped={skipped}) < trusted min_tests {effective_min}"
            )

        total_ran += ran
        total_executed += executed
        total_skipped += skipped
        shard_details[shard] = {
            "database": shard_db,
            "ran": ran,
            "executed": executed,
            "skipped": skipped,
            "min_tests": effective_min,
            "labels_count": labels_count,
            "discovered_labels_sha256": labels_sha,
            "executed_tests_sha256": executed_tests_sha,
            "target_sha": data.get("target_sha"),
            "run_id": data.get("run_id"),
            "run_attempt": data.get("run_attempt"),
            "duration_seconds": data.get("duration_seconds"),
            "passed": data.get("passed"),
        }

    if total_ran < aggregate_min_tests:
        errors.append(
            f"aggregate test count {total_ran} across {len(required_shards)} shards is below required {aggregate_min_tests}"
        )
    elif total_executed < aggregate_min_tests:
        errors.append(
            f"aggregate non-skipped executed test count {total_executed} (ran={total_ran}, skipped={total_skipped}) across {len(required_shards)} shards is below required {aggregate_min_tests}"
        )

    return not errors, errors, {
        "total_ran": total_ran,
        "total_executed": total_executed,
        "total_skipped": total_skipped,
        "aggregate_min_tests": aggregate_min_tests,
        "shards": shard_details,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--name", required=True, help="Human-readable aggregate job name")
    parser.add_argument("--require-jobs", required=True, help="Comma-separated required child job IDs")
    parser.add_argument("--optional-jobs", default="", help="Comma-separated optional child job IDs")
    parser.add_argument("--receipts-dir", type=Path, default=None, help="Directory with <shard>.json receipts")
    parser.add_argument("--require-shards", default="", help="Comma-separated required shard names")
    parser.add_argument("--tiers", type=Path, default=None, help="Path to trusted tools/ci/tiers.json")
    parser.add_argument("--shard-group", default="", help="Trusted shard group name in tiers.json (_shard_groups)")
    parser.add_argument("--aggregate-min-tests", type=int, default=0, help="Aggregate minimum test count floor")
    parser.add_argument("--expected-manifest", type=Path, default=None, help="Independently discovered expected-tests manifest JSON")
    parser.add_argument("--repo-root", type=Path, default=None, help="Repository root for live independent discovery (alternative to --expected-manifest)")
    parser.add_argument("--expected-sha", default="", help="Expected target_sha bound into shard receipts")
    parser.add_argument("--expected-run-id", default="", help="Expected GitHub run_id bound into shard receipts")
    parser.add_argument("--expected-run-attempt", default="", help="Expected GitHub run_attempt bound into shard receipts")
    args = parser.parse_args(argv)

    results = json.loads(os.environ.get("CI_RESULTS", "{}"))
    req_jobs = [j.strip() for j in args.require_jobs.split(",") if j.strip()]
    opt_jobs = [j.strip() for j in args.optional_jobs.split(",") if j.strip()]

    ok_jobs, job_errors = verify_child_outcomes(results, req_jobs, opt_jobs)
    errors = list(job_errors)
    receipt_summary: dict[str, Any] | None = None

    req_shards = [s.strip() for s in args.require_shards.split(",") if s.strip()]
    if req_shards:
        if args.receipts_dir is None:
            errors.append("--receipts-dir is required when --require-shards is set")
        else:
            trusted_per_shard: dict[str, int] | None = None
            trusted_per_db: dict[str, str] | None = None
            trusted_empty_legacy: set[str] | None = None
            agg_min = args.aggregate_min_tests
            if args.tiers is not None:
                trusted_per_shard, trusted_per_db, agg_min, thr_errors = load_trusted_thresholds(
                    args.tiers,
                    req_shards,
                    shard_group=args.shard_group,
                    cli_aggregate_min=args.aggregate_min_tests,
                )
                errors.extend(thr_errors)
                try:
                    raw_tiers = json.loads(args.tiers.read_text(encoding="utf-8"))
                    trusted_empty_legacy = set(raw_tiers.get("_verified_empty_legacy_modules") or [])
                except (OSError, ValueError, TypeError):
                    trusted_empty_legacy = set()

            expected_shards: dict[str, dict[str, Any]] | None = None
            if args.expected_manifest is not None:
                expected_shards, man_errors = load_expected_manifest(
                    args.expected_manifest,
                    req_shards,
                    expected_sha=args.expected_sha,
                    expected_run_id=args.expected_run_id,
                    expected_run_attempt=args.expected_run_attempt,
                )
                errors.extend(man_errors)
            elif args.repo_root is not None and args.tiers is not None:
                expected_shards, disc_errors = discover_expected_from_repo(
                    args.repo_root,
                    args.tiers,
                    req_shards,
                )
                errors.extend(disc_errors)

            ok_rec, rec_errors, receipt_summary = verify_shard_receipts(
                args.receipts_dir,
                req_shards,
                aggregate_min_tests=agg_min,
                trusted_per_shard_min=trusted_per_shard,
                trusted_per_shard_db=trusted_per_db,
                trusted_empty_legacy_modules=trusted_empty_legacy,
                expected_shards=expected_shards,
                expected_sha=args.expected_sha,
                expected_run_id=args.expected_run_id,
                expected_run_attempt=args.expected_run_attempt,
            )
            errors.extend(rec_errors)

    report = {
        "aggregate": args.name,
        "ok": not errors and ok_jobs,
        "required_jobs": req_jobs,
        "errors": errors,
        "receipts": receipt_summary,
    }
    print(json.dumps(report, indent=2, sort_keys=True))
    if summary_path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary_path, "a", encoding="utf-8") as fh:
            fh.write(f"### Aggregate Verification: {args.name}\n\n")
            fh.write(f"Status: **{'PASSED' if report['ok'] else 'FAILED'}**\n\n")
            if receipt_summary:
                fh.write(
                    f"Total verified tests: **{receipt_summary['total_executed']} executed** "
                    f"({receipt_summary['total_ran']} ran, {receipt_summary['total_skipped']} authorized skips; "
                    f"trusted minimum: {receipt_summary['aggregate_min_tests']})\n\n"
                )
            for err in errors:
                fh.write(f"- ERROR: {err}\n")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
