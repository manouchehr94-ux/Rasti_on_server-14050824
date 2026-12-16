#!/usr/bin/env python3
"""Prove mathematically that parallel test shards equal the full baseline test suite.

Checks:
  1. The union of all test IDs discovered across the configured tenant shards equals
     the exact set of test IDs in the monolithic 'tenant' tier (zero missing, zero extra).
  2. No test ID is duplicated across sibling shards.
  3. Every shard's discovered test count meets or exceeds its configured min_tests.
  4. The aggregate test count across shards meets or exceeds aggregate_min_tests.
  5. All mandatory fast, security_pg (including PostgreSQL owner SSH/WebAuthn), and
     finance_pg labels are preserved.
  6. Every parent-tier ('tenant') entry in known_failures.json maps to at least one shard.
  7. Optionally writes an independently discovered expected-tests manifest (--write-manifest)
     bound to target_sha, run_id, and run_attempt so verify_aggregate.py can verify actual
     executed test identities and discovered_labels_sha256 against independent discovery.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from test_gate import entry_belongs_to_labels, load, resolve_labels, sha256_lines  # noqa: E402


REQUIRED_FAST_LABELS = ("apps.portal", "apps.core", "shop_core", "apps.ops_center")
REQUIRED_SECURITY_PG_LABELS = (
    "apps.portal.tests.test_auth_infra_integration",
    "apps.portal.tests.test_owner_login_audit",
    "apps.portal.tests.test_dev_otp",
    "apps.portal.tests.test_owner_otp",
    "apps.portal.tests.test_owner_otp_resend_cooldown",
    "apps.portal.tests.test_owner_registration_hardening",
    "apps.portal.tests.test_owner_signup_credentials",
    "apps.portal.tests.test_owner_terms_acceptance",
    "apps.portal.tests.test_password_reset_sms",
    "apps.portal.tests.test_phase_sms1_real_otp_delivery",
    "apps.core.tests.test_rate_limit_redis",
    "shop_core",
    "apps.ops_center.tests.OwnerWebAuthnIntegrationTests",
    "apps.ops_center.tests.OwnerSshApprovalIntegrationTests",
)
REQUIRED_FINANCE_PG_LABELS = (
    "apps.billing",
    "apps.subscriptions",
    "apps.sms",
    "apps.orders",
    "apps.core.tests.test_background_jobs",
)


def _collect_ids(suite) -> list[str]:
    ids: list[str] = []
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            ids.extend(_collect_ids(item))
        else:
            ids.append(item.id())
    return ids


def verify_all(
    tiers_path: Path | None = None,
    repo_root: Path | None = None,
    registry_path: Path | None = None,
    *,
    write_manifest: Path | None = None,
    target_sha: str = "",
    run_id: str = "",
    run_attempt: str = "",
) -> dict:
    root = (repo_root or Path.cwd()).resolve()
    if not (root / "manage.py").is_file():
        root = HERE.parents[1]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "shop_core.settings")
    import django

    django.setup()
    from django.test.runner import DiscoverRunner

    tiers = load(tiers_path or (HERE / "tiers.json"))
    runner = DiscoverRunner(verbosity=0)
    errors: list[str] = []
    manifest_shards: dict[str, dict] = {}

    # 1. Verify required core tier labels are preserved
    for label in REQUIRED_FAST_LABELS:
        if label not in tiers["fast"]["labels"]:
            errors.append(f"fast tier missing mandatory label: {label}")
    for label in REQUIRED_SECURITY_PG_LABELS:
        if label not in tiers["security_pg"]["labels"]:
            errors.append(f"security_pg tier missing mandatory label: {label}")
    for label in REQUIRED_FINANCE_PG_LABELS:
        if label not in tiers["finance_pg"]["labels"]:
            errors.append(f"finance_pg tier missing mandatory label: {label}")

    # 2. Prove tenant shard union == monolithic tenant tier
    tenant_group = tiers["_shard_groups"]["tenant"]
    ref_labels = resolve_labels(tiers[tenant_group["reference_tier"]], str(root))
    ref_ids = _collect_ids(runner.build_suite(ref_labels))
    ref_set = set(ref_ids)

    shard_counts: dict[str, int] = {}
    shard_resolved_labels: dict[str, list[str]] = {}
    seen_across_shards: dict[str, str] = {}
    duplicates: list[str] = []
    union_set: set[str] = set()

    for shard_name in tenant_group["shards"]:
        cfg = tiers[shard_name]
        s_labels = resolve_labels(cfg, str(root))
        shard_resolved_labels[shard_name] = s_labels
        s_ids = _collect_ids(runner.build_suite(s_labels))
        s_sorted = sorted(set(s_ids))
        shard_counts[shard_name] = len(s_ids)
        manifest_shards[shard_name] = {
            "database": cfg.get("database", "sqlite"),
            "labels": s_labels,
            "labels_count": len(s_labels),
            "discovered_labels_sha256": sha256_lines(s_labels),
            "expected_count": len(s_sorted),
            "expected_tests_sha256": sha256_lines(s_sorted),
            "expected_test_ids": s_sorted,
        }
        if len(s_ids) < cfg.get("min_tests", 1):
            errors.append(
                f"shard {shard_name} discovered {len(s_ids)} tests < min_tests {cfg.get('min_tests', 1)}"
            )
        for tid in s_ids:
            if tid in seen_across_shards:
                duplicates.append(f"{tid} (in {seen_across_shards[tid]} and {shard_name})")
            else:
                seen_across_shards[tid] = shard_name
        union_set.update(s_ids)

    missing = sorted(ref_set - union_set)
    extra = sorted(union_set - ref_set)
    if missing:
        errors.append(f"missing {len(missing)} tests from tenant shards (sample: {missing[:5]})")
    if extra:
        errors.append(f"extra {len(extra)} unexpected tests in tenant shards (sample: {extra[:5]})")
    if duplicates:
        errors.append(f"duplicate {len(duplicates)} tests across tenant shards (sample: {duplicates[:5]})")
    if sum(shard_counts.values()) < tenant_group["aggregate_min_tests"]:
        errors.append(
            f"aggregate tenant shard count {sum(shard_counts.values())} < {tenant_group['aggregate_min_tests']}"
        )

    # 3. Verify fast / security_pg / finance_pg min_tests and record in manifest
    tier_counts: dict[str, int] = {}
    for tname in ("fast", "security_pg", "finance_pg"):
        cfg = tiers[tname]
        t_labels = resolve_labels(cfg, str(root))
        t_ids = _collect_ids(runner.build_suite(t_labels))
        t_sorted = sorted(set(t_ids))
        tier_counts[tname] = len(t_ids)
        manifest_shards[tname] = {
            "database": cfg.get("database", "sqlite"),
            "labels": t_labels,
            "labels_count": len(t_labels),
            "discovered_labels_sha256": sha256_lines(t_labels),
            "expected_count": len(t_sorted),
            "expected_tests_sha256": sha256_lines(t_sorted),
            "expected_test_ids": t_sorted,
        }
        if len(t_ids) < cfg["min_tests"]:
            errors.append(f"tier {tname} discovered {len(t_ids)} tests < min_tests {cfg['min_tests']}")

    # 4. Verify every parent-tier ('tenant') known failure maps to at least one shard
    reg_file = registry_path or (root / "tools" / "ci" / "known_failures.json")
    if reg_file.is_file():
        reg = load(reg_file)
        for entry in reg.get("entries", []):
            if "tenant" in entry.get("tiers", []):
                tid = entry["id"]
                owners = [
                    s for s, lbls in shard_resolved_labels.items() if entry_belongs_to_labels(tid, lbls)
                ]
                if not owners:
                    errors.append(f"parent-tier 'tenant' known_failure {tid} does not map to any shard")

    if write_manifest is not None and not errors:
        manifest_payload = {
            "target_sha": target_sha,
            "run_id": str(run_id),
            "run_attempt": str(run_attempt),
            "shards": manifest_shards,
        }
        write_manifest.parent.mkdir(parents=True, exist_ok=True)
        write_manifest.write_text(json.dumps(manifest_payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    return {
        "ok": not errors,
        "errors": errors,
        "tenant_reference_count": len(ref_set),
        "tenant_shards_sum": sum(shard_counts.values()),
        "tenant_shards": shard_counts,
        "tier_counts": tier_counts,
        "missing_count": len(missing),
        "extra_count": len(extra),
        "duplicate_count": len(duplicates),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=None, help="Repository root containing manage.py")
    parser.add_argument("--tiers", type=Path, default=None, help="Path to trusted tiers.json")
    parser.add_argument("--registry", type=Path, default=None, help="Path to known_failures.json")
    parser.add_argument("--write-manifest", type=Path, default=None, help="Write independently discovered expected-tests manifest JSON")
    parser.add_argument("--target-sha", default=os.environ.get("TEST_REF", ""), help="target commit SHA bound into manifest")
    parser.add_argument("--run-id", default=os.environ.get("GITHUB_RUN_ID", ""), help="CI workflow run ID bound into manifest")
    parser.add_argument("--run-attempt", default=os.environ.get("GITHUB_RUN_ATTEMPT", ""), help="CI workflow run attempt bound into manifest")
    args = parser.parse_args(argv)
    report = verify_all(
        tiers_path=args.tiers,
        repo_root=args.root,
        registry_path=args.registry,
        write_manifest=args.write_manifest,
        target_sha=args.target_sha,
        run_id=args.run_id,
        run_attempt=args.run_attempt,
    )
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
