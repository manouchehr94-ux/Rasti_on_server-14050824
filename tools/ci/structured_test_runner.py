"""Structured Django/unittest test runner for reliable execution-identity collection.

Records every test outcome (ok, skipped + reason, fail, error, expected_failure,
unexpected_success) directly from unittest's TestResult callbacks (including Django's
ParallelTestSuite replay on the main process) to the JSONL file specified by
RASTISI_TEST_EVENTS_JSONL.

This avoids any dependence on parsing human-readable stderr lines, which can be
interrupted by test logging, warnings, or multi-line docstrings.
"""
from __future__ import annotations

import json
import os
import unittest
from django.test.runner import DiscoverRunner


class StructuredTestResult(unittest.TextTestResult):
    """TextTestResult subclass that streams structured per-test outcomes to JSONL."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._events_path = os.environ.get("RASTISI_TEST_EVENTS_JSONL", "")
        self._events_fh = (
            open(self._events_path, "a", encoding="utf-8")
            if self._events_path
            else None
        )
        self._subtest_failed_parents: set[str] = set()

    def _emit(self, record: dict) -> None:
        if self._events_fh is None:
            return
        self._events_fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        self._events_fh.flush()

    @staticmethod
    def _is_error_holder(test) -> bool:
        return isinstance(test, unittest.suite._ErrorHolder)

    def addSuccess(self, test):
        super().addSuccess(test)
        if not self._is_error_holder(test):
            self._emit({"id": test.id(), "outcome": "ok", "reason": ""})

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        if not self._is_error_holder(test):
            self._emit({"id": test.id(), "outcome": "skipped", "reason": str(reason or "")})

    def addFailure(self, test, err):
        super().addFailure(test, err)
        if not self._is_error_holder(test):
            self._emit({"id": test.id(), "outcome": "fail", "reason": ""})

    def addError(self, test, err):
        super().addError(test, err)
        if self._is_error_holder(test):
            self._emit({"id": test.id(), "outcome": "lifecycle_error", "reason": ""})
        else:
            self._emit({"id": test.id(), "outcome": "error", "reason": ""})

    def addExpectedFailure(self, test, err):
        super().addExpectedFailure(test, err)
        if not self._is_error_holder(test):
            self._emit({"id": test.id(), "outcome": "expected_failure", "reason": ""})

    def addUnexpectedSuccess(self, test):
        super().addUnexpectedSuccess(test)
        if not self._is_error_holder(test):
            self._emit({"id": test.id(), "outcome": "unexpected_success", "reason": ""})

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)
        if err is not None and not self._is_error_holder(test):
            tid = test.id()
            if tid not in self._subtest_failed_parents:
                self._subtest_failed_parents.add(tid)
                exc_type = err[0] if isinstance(err, tuple) and err else None
                outcome = "fail" if exc_type is not None and issubclass(exc_type, AssertionError) else "error"
                self._emit({"id": tid, "outcome": outcome, "reason": "", "subtest": True})

    def stopTestRun(self):
        super().stopTestRun()
        if self._events_fh is not None:
            self._events_fh.close()
            self._events_fh = None


class StructuredTextTestRunner(unittest.TextTestRunner):
    resultclass = StructuredTestResult


class StructuredDiscoverRunner(DiscoverRunner):
    test_runner = StructuredTextTestRunner
