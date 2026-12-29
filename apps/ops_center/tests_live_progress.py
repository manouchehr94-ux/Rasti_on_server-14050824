"""Synthetic, isolated observations; an event must be visible before child exit."""
import os
import sys
import tempfile
from pathlib import Path

from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from django.urls import reverse
from django.contrib.auth import get_user_model

from apps.ops_center.models import OpsAlert, OpsOperationJob
from apps.ops_center.progress import JobProgress
from apps.ops_center.runner import _run_allowlisted_command, execute_claimed_job


@override_settings(ROOT_URLCONF="shop_core.urls_platform_admin", ALLOWED_HOSTS=["platformadmins.rastisi.localhost"], RASTISI_OPS_MODE="local_preview")
class LiveProgressTests(TestCase):
    def setUp(self):
        self.job = OpsOperationJob.objects.create(
            job_type=OpsOperationJob.JOB_BACKUP_RUN,
            status=OpsOperationJob.STATUS_RUNNING,
            execution_mode=OpsOperationJob.MODE_LOCAL_PREVIEW,
            claim_token="fixture-claim", claimed_at=timezone.now(), started_at=timezone.now(),
        )
        self.progress = JobProgress(self.job, [])

    def test_claim_bound_observation_no_terminal_or_duplicate_update(self):
        self.progress.report("backup.dump")
        self.progress.report("backup.dump")
        self.progress.report("activate.verify")
        self.progress.report("backup.forged_success")
        self.job.refresh_from_db()
        self.assertEqual(len(self.job.steps_json), 1)
        self.assertEqual(self.job.status, OpsOperationJob.STATUS_RUNNING)
        self.assertEqual(self.job.progress_percent, 0)
        OpsOperationJob.objects.filter(pk=self.job.pk).update(claim_token="new-claim")
        # Refreshing a model must not give an old reporter the new claim.
        self.job.refresh_from_db()
        self.progress.report("backup.restore")
        OpsOperationJob.objects.filter(pk=self.job.pk).update(status=OpsOperationJob.STATUS_FAILED, claim_token="fixture-claim")
        self.progress.report("backup.evidence")
        self.job.refresh_from_db()
        self.assertEqual(len(self.job.steps_json), 1)
        self.assertEqual(self.job.status, OpsOperationJob.STATUS_FAILED)

    def test_real_child_streams_before_exit_and_bounded_concurrent_output(self):
        if os.name == "nt":
            self.skipTest("selectable POSIX pipes required")
        with tempfile.TemporaryDirectory() as td:
            ack = Path(td) / "ack"
            child = '''import os, sys, time, threading
from pathlib import Path
ack = Path(sys.argv[1])
for part in (b'RASTISI_PROGRESS_', b'V1 backup.dump\\n'):
    os.write(1, part)
while not ack.exists():
    time.sleep(.02)
def loud(fd):
    for _ in range(250):
        os.write(fd, b'x' * 1024 + b'\\n')
t = threading.Thread(target=loud, args=(2,)); t.start(); loud(1); t.join()
os.write(1, b'password=')
os.write(1, b'SYNTHETIC-CANARY\\n')
os.write(2, b'RASTISI_PROGRESS_V1 backup.restore\\n')
'''
            observed = []
            def report(code):
                self.progress.report(code)
                self.job.refresh_from_db()
                observed.append(code)
                self.assertEqual(self.job.status, OpsOperationJob.STATUS_RUNNING)
                if code == "backup.dump":
                    # Child cannot terminate until this callback has persisted.
                    self.assertEqual(self.job.steps_json[-1]["phase_code"], code)
                    ack.touch()
            rc, out, err = _run_allowlisted_command([sys.executable, "-c", child, str(ack)], timeout=15, on_phase=report)
            self.assertEqual(rc, 0)
            self.assertEqual(observed, ["backup.dump", "backup.restore"])
            self.assertNotIn("SYNTHETIC-CANARY", out + err)
            self.assertLessEqual(len(out), 131072)
            self.assertLessEqual(len(err), 131072)

    def test_timeout_and_partial_line_does_not_emit_phase(self):
        if os.name == "nt":
            self.skipTest("selectable POSIX pipes required")
        observed = []
        rc, out, err = _run_allowlisted_command([sys.executable, "-c", "import os,time; os.write(1,b'RASTISI_PROGRESS_V1 backup.dump'); time.sleep(10)"], timeout=1, on_phase=observed.append)
        self.assertEqual(rc, 124)
        self.assertEqual(observed, [])
        self.assertIn("توقف اجباری", err)

    def test_owner_get_snapshot_and_failure_never_100(self):
        owner = get_user_model().objects.create_superuser(username="progress-owner", password=None)
        self.client.force_login(owner)
        url = reverse("portal_platform_admin:ops-job-status-json", args=[self.job.pk])
        self.progress.report("backup.restore")
        response = self.client.get(url, HTTP_HOST="platformadmins.rastisi.localhost")
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()
        self.assertIsNone(data["progress_percent"])
        self.assertIn("بازیابی", data["ui_phase"])
        self.assertIn("بازیابی", data["log_tail"])
        self.assertIn("no-store", response.headers["Cache-Control"])
        OpsOperationJob.objects.filter(pk=self.job.pk).update(status=OpsOperationJob.STATUS_FAILED, progress_percent=100, finished_at=timezone.now())
        self.assertIsNone(self.client.get(url, HTTP_HOST="platformadmins.rastisi.localhost").json()["progress_percent"])
        self.assertEqual(self.client.post(url, HTTP_HOST="platformadmins.rastisi.localhost").status_code, 405)
        self.client.force_login(get_user_model().objects.create_user(username="progress-observer", is_staff=True))
        self.assertEqual(self.client.get(url, HTTP_HOST="platformadmins.rastisi.localhost").status_code, 403)

    def test_slow_observer_does_not_stop_pipe_drain_or_deadline(self):
        if os.name == "nt":
            self.skipTest("selectable POSIX pipes required")
        import threading
        import time
        from unittest.mock import patch

        entered, release = threading.Event(), threading.Event()
        observer = JobProgress(self.job, [], nonblocking=True)

        def stalled(_snapshot):
            entered.set()
            release.wait(10)
            return False

        with patch.object(observer, "_persist", side_effect=stalled):
            try:
                child = ("import os,time; os.write(1,b'RASTISI_PROGRESS_V1 backup.dump\\n'); "
                         "os.write(2,b'x'*262144+b'\\n'); time.sleep(20)")
                start = time.monotonic()
                rc, _, err = _run_allowlisted_command([sys.executable, "-c", child], timeout=1, on_phase=observer.report)
                self.assertEqual(rc, 124)
                self.assertTrue(entered.is_set())
                self.assertLess(time.monotonic() - start, 4)
                self.assertIn("توقف اجباری", err)
                self.assertFalse(release.is_set())
            finally:
                observer.close()
                release.set()
                if observer._thread:
                    observer._thread.join(timeout=3)

    def test_observation_never_overwrites_newer_detached_run_step(self):
        event = {"phase_code": "backup.dump", "title": "dump", "status": "observed"}
        newer = {"title": "detached engine run", "status": "running", "detail": "run-fixture"}
        OpsOperationJob.objects.filter(pk=self.job.pk).update(steps_json=[newer])
        self.assertFalse(self.progress._persist([event]))
        self.job.refresh_from_db()
        self.assertEqual(self.job.steps_json, [newer])

class AsyncLiveProgressTests(TransactionTestCase):
    def test_runner_observation_preserves_unauthorized_activation_block(self):
        from django.db import connection
        from unittest.mock import patch

        job = OpsOperationJob.objects.create(
            job_type=OpsOperationJob.JOB_RELEASE_ACTIVATE,
            status=OpsOperationJob.STATUS_RUNNING,
            execution_mode=OpsOperationJob.MODE_PRODUCTION,
            claim_token="blocked-claim", claimed_at=timezone.now(), started_at=timezone.now(),
        )
        observers = []
        factory = JobProgress.for_runner
        def record(job, steps):
            observer = factory(job, steps)
            observers.append(observer)
            return observer

        with tempfile.TemporaryDirectory() as td, override_settings(
            RASTISI_OPS_RUNNER_TOKEN="fixture-token", RASTISI_OPS_RUNTIME_DIR=td,
        ), patch.object(JobProgress, "for_runner", side_effect=record), patch(
            "apps.ops_center.runner._run_allowlisted_command",
        ) as child:
            try:
                result = execute_claimed_job(job, runner_token="fixture-token")
                child.assert_not_called()
                self.assertEqual(len(observers), 1)
                observer = observers[0]
                # Shared-memory SQLite must never compete with the same runner's
                # security writes. Disk SQLite and PostgreSQL stay asynchronous.
                self.assertEqual(observer.nonblocking, not (
                    connection.vendor == "sqlite" and connection.is_in_memory_db()
                ))
                self.assertEqual(result.status, OpsOperationJob.STATUS_BLOCKED)
                self.assertEqual(result.error_category, "missing_approval_record")
                job.refresh_from_db()
                self.assertEqual(job.status, OpsOperationJob.STATUS_BLOCKED)
                self.assertEqual(job.progress_percent, 0)
                self.assertTrue(OpsAlert.objects.filter(related_job=job).exists())
                self.assertTrue(any(step.get("phase_code") == "worker.prepare" for step in job.steps_json))
                if not observer.nonblocking:
                    self.assertIsNone(observer._thread)
            finally:
                for observer in observers:
                    observer.close()
                    if observer._thread:
                        observer._thread.join(timeout=3)

    def test_actual_async_report_persists_while_child_is_running(self):
        import time

        if os.name == "nt":
            self.skipTest("selectable POSIX pipes required")
        job = OpsOperationJob.objects.create(
            job_type=OpsOperationJob.JOB_BACKUP_RUN,
            status=OpsOperationJob.STATUS_RUNNING,
            execution_mode=OpsOperationJob.MODE_LOCAL_PREVIEW,
            claim_token="async-claim", claimed_at=timezone.now(), started_at=timezone.now(),
        )
        observer = JobProgress(job, [], nonblocking=True)
        with tempfile.TemporaryDirectory() as td:
            ack = Path(td) / "ack"
            child = (
                "import os,sys,time; from pathlib import Path; "
                "os.write(2,b'RASTISI_PROGRESS_V1 backup.dump\\n'); "
                "ack=Path(sys.argv[1]); "
                "exec('while not ack.exists(): time.sleep(.02)')"
            )
            import threading
            from unittest.mock import patch
            seen = []
            committed = threading.Event()
            persist = observer._persist
            def announce(snapshot):
                result = persist(snapshot)
                if result:
                    committed.set()
                return result

            def poll():
                from django.db import connection
                try:
                    if not committed.wait(8):
                        return
                    deadline = time.monotonic() + 2
                    while time.monotonic() < deadline:
                        from django.db import DatabaseError
                        try:
                            row = OpsOperationJob.objects.get(pk=job.pk)
                        except DatabaseError:
                            time.sleep(.02)
                            continue
                        if row.steps_json and row.status == OpsOperationJob.STATUS_RUNNING:
                            seen.append(row.steps_json[-1]["phase_code"])
                            ack.touch()
                            return
                        time.sleep(.02)
                finally:
                    connection.close()
            reader = threading.Thread(target=poll, daemon=True)
            with patch.object(observer, "_persist", side_effect=announce):
                reader.start()
                try:
                    rc, _, err = _run_allowlisted_command(
                        [sys.executable, "-c", child, str(ack)], timeout=12, on_phase=observer.report,
                    )
                    self.assertEqual(rc, 0, err)
                    self.assertEqual(seen, ["backup.dump"])
                finally:
                    observer.close()
                    if observer._thread:
                        observer._thread.join(timeout=3)
                    reader.join(timeout=9)
