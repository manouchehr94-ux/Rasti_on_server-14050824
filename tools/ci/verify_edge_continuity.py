#!/usr/bin/env python3
"""Fail-closed verifier for PostgreSQL continuous-traffic evidence emitted by
``apps.stores.tests_edge.domain_e2e_pebble.DomainEndToEndTests``.

Validates:
- The test actually executed and succeeded (never skipped or failed).
- At least one structured ``CONTINUITY_JSON`` record was emitted.
- Every expected ``host=slug`` pair is present exactly once (no missing,
  empty, fabricated, unexpected, or duplicated host reports).
- Every host has ``requests > 0``, ``identity_verified == requests``,
  ``failures == 0``, and matching ``expected_slug``.
- Every report has ``total_failures == 0`` and ``sample_failures == []``.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

PREFIX = "CONTINUITY_JSON "
_RAN_RE = re.compile(r"^Ran\s+(\d+)\s+tests?\s+in\b", re.MULTILINE)
_OK_LINE_RE = re.compile(r"^OK$", re.MULTILINE)
_SKIPPED_RE = re.compile(r"(?:^OK\s*\([^)]*skipped=|\bskipped=[1-9]\d*|\.\.\.\s+skipped\b)", re.MULTILINE)
_FAILED_RE = re.compile(r"^FAILED\b", re.MULTILINE)


class ContinuityVerificationError(ValueError):
    """Raised when continuity evidence is missing, malformed, or incomplete."""


def parse_expected(raw_items: list[str]) -> dict[str, str]:
    if not raw_items:
        raise ContinuityVerificationError("At least one --expect host=slug argument is required.")
    expected: dict[str, str] = {}
    for item in raw_items:
        if "=" not in item:
            raise ContinuityVerificationError(f"Invalid --expect entry {item!r}: expected host=slug.")
        host, slug = item.split("=", 1)
        host = host.strip().lower()
        slug = slug.strip()
        if not host or not slug:
            raise ContinuityVerificationError(f"Invalid --expect entry {item!r}: host and slug must be non-empty.")
        if host in expected:
            raise ContinuityVerificationError(f"Duplicate --expect host {host!r}.")
        expected[host] = slug
    return expected


def verify_log_text(log_text: str, expected: dict[str, str]) -> dict[str, dict]:
    if not log_text or not log_text.strip():
        raise ContinuityVerificationError("Continuity log is empty.")
    if _FAILED_RE.search(log_text):
        raise ContinuityVerificationError("Test log reports FAILED.")
    if _SKIPPED_RE.search(log_text):
        raise ContinuityVerificationError("Test log indicates skipped tests; skipped runs cannot pass continuity.")
    ran_matches = _RAN_RE.findall(log_text)
    if not ran_matches or all(int(n) <= 0 for n in ran_matches):
        raise ContinuityVerificationError("Test log does not record any executed tests.")
    if not _OK_LINE_RE.search(log_text):
        raise ContinuityVerificationError("Test log does not end with an unskipped OK result.")

    json_lines = [line[len(PREFIX):].strip() for line in log_text.splitlines() if line.startswith(PREFIX)]
    if not json_lines:
        raise ContinuityVerificationError("No CONTINUITY_JSON records found in log.")

    seen_hosts: dict[str, dict] = {}
    for idx, raw_json in enumerate(json_lines, start=1):
        try:
            payload = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            raise ContinuityVerificationError(f"CONTINUITY_JSON record #{idx} is not valid JSON: {exc}") from exc
        if not isinstance(payload, dict):
            raise ContinuityVerificationError(f"CONTINUITY_JSON record #{idx} must be a JSON object.")
        if payload.get("total_failures") != 0:
            raise ContinuityVerificationError(
                f"CONTINUITY_JSON record #{idx} reported total_failures={payload.get('total_failures')!r}."
            )
        if payload.get("sample_failures") != []:
            raise ContinuityVerificationError(
                f"CONTINUITY_JSON record #{idx} reported non-empty sample_failures={payload.get('sample_failures')!r}."
            )
        hosts = payload.get("hosts")
        if not isinstance(hosts, dict) or not hosts:
            raise ContinuityVerificationError(f"CONTINUITY_JSON record #{idx} has missing or empty hosts map.")
        for host, stats in hosts.items():
            if not isinstance(host, str) or not host:
                raise ContinuityVerificationError(f"CONTINUITY_JSON record #{idx} has invalid host key {host!r}.")
            if host in seen_hosts:
                raise ContinuityVerificationError(f"Duplicate continuity report for host {host!r}.")
            if not isinstance(stats, dict):
                raise ContinuityVerificationError(f"Host {host!r} stats must be a JSON object.")
            seen_hosts[host] = stats

    expected_set = set(expected)
    actual_set = set(seen_hosts)
    missing = sorted(expected_set - actual_set)
    unexpected = sorted(actual_set - expected_set)
    if missing:
        raise ContinuityVerificationError(f"Missing expected continuity hosts: {', '.join(missing)}.")
    if unexpected:
        raise ContinuityVerificationError(f"Unexpected continuity hosts reported: {', '.join(unexpected)}.")

    for host, expected_slug in expected.items():
        stats = seen_hosts[host]
        actual_slug = stats.get("expected_slug")
        if actual_slug != expected_slug:
            raise ContinuityVerificationError(
                f"Host {host!r} reported slug {actual_slug!r}, expected {expected_slug!r}."
            )
        requests = stats.get("requests")
        identity_verified = stats.get("identity_verified")
        failures = stats.get("failures")
        if type(requests) is not int or requests <= 0:
            raise ContinuityVerificationError(f"Host {host!r} must have positive integer requests, got {requests!r}.")
        if type(identity_verified) is not int or identity_verified != requests:
            raise ContinuityVerificationError(
                f"Host {host!r} identity_verified={identity_verified!r} does not match requests={requests!r}."
            )
        if type(failures) is not int or failures != 0:
            raise ContinuityVerificationError(f"Host {host!r} reported failures={failures!r}, expected 0.")

    return seen_hosts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify structured edge continuity evidence from a test log.")
    parser.add_argument("--log", required=True, help="Path to the raw test log file.")
    parser.add_argument(
        "--expect",
        action="append",
        default=[],
        help="Expected host=slug mapping (repeat for each required host).",
    )
    args = parser.parse_args(argv)
    try:
        expected = parse_expected(args.expect)
        log_path = Path(args.log)
        if not log_path.is_file():
            raise ContinuityVerificationError(f"Log file does not exist: {log_path}")
        verified = verify_log_text(log_path.read_text(encoding="utf-8", errors="replace"), expected)
    except ContinuityVerificationError as exc:
        print(f"CONTINUITY VERIFICATION FAILED: {exc}", file=sys.stderr)
        return 1
    summary = ", ".join(f"{h}({s['expected_slug']}): {s['requests']} ok" for h, s in sorted(verified.items()))
    print(f"CONTINUITY VERIFIED: {summary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
