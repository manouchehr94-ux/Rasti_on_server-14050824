"""Synthetic, isolated observations; an event must be visible before child exit."""
import os
import sys
import tempfile
from pathlib import Path

from django.test import TestCase, override_settings
from django.utils import timezone
from django.urls import reverse
from django.contrib.auth import get_user_model

from apps.ops_center.models import OpsOperationJob
from apps.ops_center.progress import JobProgress
from apps.ops_center.runner import _run_allowlisted_command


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
        # Reporter retains the old claim object; do not refresh it in this test.
        self.job.claim_token = "fixture-claim"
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
