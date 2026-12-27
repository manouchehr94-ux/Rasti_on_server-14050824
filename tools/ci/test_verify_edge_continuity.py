"""Unit tests for tools/ci/verify_edge_continuity.py (positive and fail-closed negative cases)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from tools.ci.verify_edge_continuity import (
    ContinuityVerificationError,
    main,
    parse_expected,
    verify_log_text,
)

EXPECTED = {
    "old-shop.rastisi-e2e.com": "e2e-shop",
    "guard-a.example.com": "guard-a",
    "guard-b.example.com": "guard-b",
}


def _line(hosts: dict, *, total_failures: int = 0, sample_failures: list | None = None) -> str:
    payload = {
        "hosts": hosts,
        "total_failures": total_failures,
        "sample_failures": [] if sample_failures is None else sample_failures,
    }
    return "CONTINUITY_JSON " + json.dumps(payload, sort_keys=True)


def _valid_log() -> str:
    return "\n".join([
        "test_the_whole_journey ... ok",
        _line({"old-shop.rastisi-e2e.com": {"expected_slug": "e2e-shop", "requests": 42, "identity_verified": 42, "failures": 0}}),
        _line({
            "guard-a.example.com": {"expected_slug": "guard-a", "requests": 55, "identity_verified": 55, "failures": 0},
            "guard-b.example.com": {"expected_slug": "guard-b", "requests": 55, "identity_verified": 55, "failures": 0},
        }),
        "----------------------------------------------------------------------",
        "Ran 1 test in 18.234s",
        "",
        "OK",
    ])


class VerifyEdgeContinuityTests(unittest.TestCase):
    def test_valid_log_passes_and_cli_returns_zero(self):
        verified = verify_log_text(_valid_log(), EXPECTED)
        self.assertEqual(set(verified), set(EXPECTED))
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "pg.log"
            log_path.write_text(_valid_log(), encoding="utf-8")
            rc = main([
                "--log", str(log_path),
                "--expect", "old-shop.rastisi-e2e.com=e2e-shop",
                "--expect", "guard-a.example.com=guard-a",
                "--expect", "guard-b.example.com=guard-b",
            ])
            self.assertEqual(rc, 0)

    def test_missing_report_fails(self):
        log = "Ran 1 test in 1.0s\n\nOK\n"
        with self.assertRaisesRegex(ContinuityVerificationError, "No CONTINUITY_JSON"):
            verify_log_text(log, EXPECTED)

    def test_empty_log_fails(self):
        with self.assertRaisesRegex(ContinuityVerificationError, "empty"):
            verify_log_text("   \n", EXPECTED)

    def test_skipped_test_cannot_pass(self):
        log = _valid_log().replace("\nOK", "\nOK (skipped=1)")
        with self.assertRaisesRegex(ContinuityVerificationError, "skipped"):
            verify_log_text(log, EXPECTED)

    def test_missing_expected_host_fails(self):
        log = "\n".join([
            _line({"old-shop.rastisi-e2e.com": {"expected_slug": "e2e-shop", "requests": 10, "identity_verified": 10, "failures": 0}}),
            _line({"guard-a.example.com": {"expected_slug": "guard-a", "requests": 10, "identity_verified": 10, "failures": 0}}),
            "Ran 1 test in 1.0s",
            "OK",
        ])
        with self.assertRaisesRegex(ContinuityVerificationError, "Missing expected continuity hosts: guard-b.example.com"):
            verify_log_text(log, EXPECTED)

    def test_unexpected_arbitrary_host_fails(self):
        log = "\n".join([
            _valid_log().replace("\nRan 1 test", "\n" + _line({"extra.example.com": {"expected_slug": "extra", "requests": 5, "identity_verified": 5, "failures": 0}}) + "\nRan 1 test"),
        ])
        with self.assertRaisesRegex(ContinuityVerificationError, "Unexpected continuity hosts"):
            verify_log_text(log, EXPECTED)

    def test_duplicate_host_report_fails(self):
        dup = _line({"old-shop.rastisi-e2e.com": {"expected_slug": "e2e-shop", "requests": 10, "identity_verified": 10, "failures": 0}})
        log = _valid_log().replace("\nRan 1 test", f"\n{dup}\nRan 1 test")
        with self.assertRaisesRegex(ContinuityVerificationError, "Duplicate continuity report"):
            verify_log_text(log, EXPECTED)

    def test_zero_requests_fails(self):
        log = _valid_log().replace('"requests": 42, "identity_verified": 42', '"requests": 0, "identity_verified": 0')
        log = log.replace('"identity_verified": 42, "requests": 42', '"identity_verified": 0, "requests": 0')
        with self.assertRaisesRegex(ContinuityVerificationError, "positive integer requests"):
            verify_log_text(log, EXPECTED)

    def test_nonzero_failures_fails(self):
        log = _valid_log().replace('"failures": 0', '"failures": 1', 1)
        with self.assertRaisesRegex(ContinuityVerificationError, "reported failures=1"):
            verify_log_text(log, EXPECTED)

    def test_wrong_store_identity_slug_fails(self):
        log = _valid_log().replace('"expected_slug": "e2e-shop"', '"expected_slug": "wrong-shop"')
        with self.assertRaisesRegex(ContinuityVerificationError, "reported slug 'wrong-shop'"):
            verify_log_text(log, EXPECTED)

    def test_unverified_identity_count_fails(self):
        log = _valid_log().replace('"identity_verified": 42', '"identity_verified": 41')
        with self.assertRaisesRegex(ContinuityVerificationError, "identity_verified=41"):
            verify_log_text(log, EXPECTED)

    def test_parse_expected_rejects_bad_entries(self):
        with self.assertRaises(ContinuityVerificationError):
            parse_expected([])
        with self.assertRaises(ContinuityVerificationError):
            parse_expected(["missing-equals"])
        with self.assertRaises(ContinuityVerificationError):
            parse_expected(["a.com=x", "a.com=y"])


if __name__ == "__main__":
    unittest.main()
