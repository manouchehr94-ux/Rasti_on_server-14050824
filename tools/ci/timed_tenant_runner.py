"""Record Django worker timings as they occur, including interrupted runs."""

import json
import os
import time
from pathlib import Path

from django.test.runner import DiscoverRunner, ParallelTestSuite, RemoteTestResult, RemoteTestRunner


def record(event, label="", seconds=None):
    row = json.dumps({
        "event": event, "label": label, "pid": os.getpid(),
        "monotonic": time.monotonic(), "seconds": seconds,
    }) + "\n"
    path = Path(os.environ["RASTISI_TENANT_TIMINGS"])
    fd = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
    try:
        # A single append per event keeps concurrent workers' records separate.
        os.write(fd, row.encode("utf-8"))
    finally:
        os.close(fd)


class TimedRemoteResult(RemoteTestResult):
    def startTest(self, test):
        super().startTest(test)
        self.test_started = time.monotonic()
        record("test_start", test.id())

    def stopTest(self, test):
        record("test_end", test.id(), time.monotonic() - self.test_started)
        super().stopTest(test)


class TimedRemoteRunner(RemoteTestRunner):
    resultclass = TimedRemoteResult


class TimedParallelSuite(ParallelTestSuite):
    runner_class = TimedRemoteRunner


class TimedTenantRunner(DiscoverRunner):
    parallel_test_suite = TimedParallelSuite

    def setup_databases(self, **kwargs):
        record("database_setup_start")
        started = time.monotonic()
        result = super().setup_databases(**kwargs)
        record("database_setup_end", seconds=time.monotonic() - started)
        return result

    def teardown_databases(self, old_config, **kwargs):
        record("database_teardown_start")
        started = time.monotonic()
        super().teardown_databases(old_config, **kwargs)
        record("database_teardown_end", seconds=time.monotonic() - started)
