"""Real PostgreSQL multi-threaded concurrency tests for Integrated Web Release (B06).

Proves under real PostgreSQL transactions + pg_advisory_xact_lock + select_for_update():
1. Concurrent enqueue_release_candidate_build() -> exactly 1 ReleaseBuildRequest, 0 duplicates, 0 IntegrityErrors.
2. Concurrent execute_pending_build_dispatch() -> exactly 1 outbound GitHub POST, 0 duplicate dispatches.
3. Concurrent reconcile_build_request() -> exactly 1 ReleaseCandidate, 0 duplicates, 0 IntegrityErrors.
4. Terminal non-regression race + crash mid-POST never leaves a row stuck in 'requested'.
"""

from __future__ import annotations

import threading
import unittest
from unittest import mock

from django.contrib.auth import get_user_model
from django.db import connection, connections
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from apps.ops_center.models import OpsAutomationConfig, ReleaseBuildRequest, ReleaseCandidate
from apps.ops_center.services import ci_integration

User = get_user_model()

SRC_SHA = "1" * 40
TGT_SHA = "2" * 40
ART_SHA256 = "3" * 64
REPO_SLUG = "manouchehr94-ux/Rasti_on_server-14050824"
REPO_ID = 1458492043


def _fake_repo_meta():
    return {"id": REPO_ID, "full_name": REPO_SLUG, "default_branch": "main"}


def _valid_evidence(run_id: str = "950001"):
    return {
        "schema_version": 2,
        "repository": REPO_SLUG,
        "repository_id": REPO_ID,
        "workflow": ci_integration.RELEASE_CANDIDATE_WORKFLOW_NAME,
        "workflow_path": ci_integration.RELEASE_CANDIDATE_WORKFLOW_PATH,
        "event": "workflow_dispatch",
        "head_branch": "main",
        "branch_name": "main",
        "source_sha": SRC_SHA,
        "target_sha": TGT_SHA,
        "artifact_name": f"release-{TGT_SHA}",
        "artifact_sha256": ART_SHA256,
        "run_id": run_id,
        "run_attempt": 1,
        "run_url": f"https://github.com/{REPO_SLUG}/actions/runs/{run_id}",
        "generated_at": timezone.now().isoformat(),
        "migration_report": {
            "level": "NONE",
            "from_sha": SRC_SHA,
            "to_sha": TGT_SHA,
            "new_migrations": [],
            "rollback_safe": True,
        },
        "jobs": [
            {"name": name, "status": "completed", "conclusion": "success"}
            for name in ci_integration.REQUIRED_CI_JOBS
        ],
    }


@unittest.skipUnless(connection.vendor == "postgresql", "Requires real PostgreSQL for pg_advisory_xact_lock concurrency tests")
@override_settings(
    RASTISI_GITHUB_TOKEN="ghp_pg_readonly_tok",
    RASTISI_GITHUB_DISPATCH_TOKEN="ghp_pg_dispatch_tok",
    RASTISI_GITHUB_DISPATCH_ENABLED="1",
    RASTISI_TRUSTED_GITHUB_REPO_ID=str(REPO_ID),
    RASTISI_PRODUCTION_MODE=False,
)
class ReleaseBuildPostgresConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.owner = User.objects.create_superuser("pg_owner", "pg_owner@rastisi.test", "StrongPass!123")
        cfg = OpsAutomationConfig.get_solo()
        cfg.ci_repo_slug = REPO_SLUG
        cfg.ci_repo_id = REPO_ID
        cfg.ci_default_branch = "main"
        cfg.save()

    def test_pg_concurrent_enqueue_creates_exactly_one_build_request(self):
        """6 concurrent threads calling enqueue_release_candidate_build -> 1 row, 0 duplicates, 0 IntegrityErrors."""
        n_threads = 6
        barrier = threading.Barrier(n_threads)
        results = []
        errors = []
        lock = threading.Lock()

        def worker():
            try:
                barrier.wait(timeout=10)
                res = ci_integration.enqueue_release_candidate_build(
                    self.owner,
                    source_sha=SRC_SHA,
                    target_sha=TGT_SHA,
                    ahead_commits_count=2,
                )
                with lock:
                    results.append(res)
            except Exception as exc:  # noqa: BLE001
                with lock:
                    errors.append(exc)
            finally:
                connections.close_all()

        with mock.patch.object(ci_integration, "_gh_get_json", return_value=_fake_repo_meta()):
            threads = [threading.Thread(target=worker) for _ in range(n_threads)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=20)

        self.assertEqual(errors, [], f"Unexpected thread errors: {errors}")
        self.assertEqual(len(results), n_threads)
        self.assertTrue(all(r["ok"] for r in results))
        self.assertEqual(sum(1 for r in results if not r["reused"]), 1)
        self.assertEqual(sum(1 for r in results if r["reused"]), n_threads - 1)
        self.assertEqual(ReleaseBuildRequest.objects.count(), 1)

    def test_pg_concurrent_worker_dispatch_posts_once_only(self):
        """5 concurrent worker threads claiming the same STATUS_REQUESTED row -> exactly 1 GitHub POST."""
        br = ReleaseBuildRequest.objects.create(
            idempotency_key="pg-dispatch-claim-test",
            repo_id=REPO_ID,
            repo_slug=REPO_SLUG,
            source_sha=SRC_SHA,
            target_sha=TGT_SHA,
            status=ReleaseBuildRequest.STATUS_REQUESTED,
        )
        n_threads = 5
        barrier = threading.Barrier(n_threads)
        post_calls = []
        errors = []
        lock = threading.Lock()

        def fake_post(path, payload, *, token, timeout=20):
            with lock:
                post_calls.append(path)
            return 200, {"workflow_run_id": 950001, "html_url": f"https://github.com/{REPO_SLUG}/actions/runs/950001"}

        def worker():
            try:
                barrier.wait(timeout=10)
                ci_integration.execute_pending_build_dispatch(br.pk)
            except Exception as exc:  # noqa: BLE001
                with lock:
                    errors.append(exc)
            finally:
                connections.close_all()

        with mock.patch.object(ci_integration, "_gh_get_json", return_value=_fake_repo_meta()), \
             mock.patch.object(ci_integration, "_gh_post_json", side_effect=fake_post):
            threads = [threading.Thread(target=worker) for _ in range(n_threads)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=20)

        self.assertEqual(errors, [], f"Unexpected thread errors: {errors}")
        self.assertEqual(len(post_calls), 1)
        br.refresh_from_db()
        self.assertEqual(br.status, ReleaseBuildRequest.STATUS_QUEUED)
        self.assertEqual(br.github_run_id, "950001")

    def test_pg_concurrent_reconcile_creates_exactly_one_candidate_and_never_regresses_terminal(self):
        """5 concurrent reconcile threads -> exactly 1 ReleaseCandidate, 0 duplicates, and no terminal regression."""
        br = ReleaseBuildRequest.objects.create(
            idempotency_key="pg-reconcile-dedup-test",
            repo_id=REPO_ID,
            repo_slug=REPO_SLUG,
            source_sha=SRC_SHA,
            target_sha=TGT_SHA,
            github_run_id="950001",
            github_run_attempt=1,
            status=ReleaseBuildRequest.STATUS_IN_PROGRESS,
        )
        run_ok = {
            "display_title": f"Release candidate {TGT_SHA} request {br.request_uuid}",
            "id": 950001,
            "path": ci_integration.RELEASE_CANDIDATE_WORKFLOW_PATH,
            "event": "workflow_dispatch",
            "head_branch": "main",
            "status": "completed",
            "conclusion": "success",
            "run_attempt": 1,
            "html_url": f"https://github.com/{REPO_SLUG}/actions/runs/950001",
            "repository": {"id": REPO_ID, "full_name": REPO_SLUG},
            "head_repository": {"id": REPO_ID, "full_name": REPO_SLUG},
        }
        ev = dict(_valid_evidence("950001"), request_id=br.request_uuid)
        n_threads = 5
        barrier = threading.Barrier(n_threads)
        errors = []
        lock = threading.Lock()

        def worker():
            try:
                barrier.wait(timeout=10)
                ci_integration.reconcile_build_request(br, actor=self.owner)
            except Exception as exc:  # noqa: BLE001
                with lock:
                    errors.append(exc)
            finally:
                connections.close_all()

        with mock.patch.object(ci_integration, "_gh_get_json", return_value=run_ok), \
             mock.patch.object(ci_integration, "_evidence_from_run", return_value=ev):
            threads = [threading.Thread(target=worker) for _ in range(n_threads)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=20)

        self.assertEqual(errors, [], f"Unexpected thread errors: {errors}")
        self.assertEqual(ReleaseCandidate.objects.count(), 1)
        br.refresh_from_db()
        self.assertEqual(br.status, ReleaseBuildRequest.STATUS_VERIFIED)
        self.assertIsNotNone(br.release_candidate)

        # Simulate crash mid-POST on a new request: row transitions to 'dispatched' BEFORE POST, never stuck in 'requested'
        br_crash = ReleaseBuildRequest.objects.create(
            idempotency_key="pg-crash-mid-post",
            repo_id=REPO_ID,
            repo_slug=REPO_SLUG,
            source_sha=SRC_SHA,
            target_sha=TGT_SHA,
            status=ReleaseBuildRequest.STATUS_REQUESTED,
        )
        with mock.patch.object(ci_integration, "_gh_get_json", return_value=_fake_repo_meta()), \
             mock.patch.object(ci_integration, "_gh_post_json", side_effect=RuntimeError("simulated worker crash")):
            with self.assertRaises(RuntimeError):
                ci_integration.execute_pending_build_dispatch(br_crash.pk)
        br_crash.refresh_from_db()
        self.assertEqual(br_crash.status, ReleaseBuildRequest.STATUS_DISPATCHED)
        self.assertIsNotNone(br_crash.dispatched_at)
