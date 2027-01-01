"""Comprehensive Stage 2 acceptance test suite for RastiSi Integrated Web Release (B01-B11, T01-T24).

Enforces real service contracts (zero contract-breaking mocks of fetch_main_sync_status),
worker-isolated dispatch credentials, strictly read-only GET endpoints, live GitHub repo ID checks,
deterministic run correlation, post-release backup button flow, historical vs live health separation,
persistent live workflow banner wiring, and token privacy.
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.ops_center import runner
from apps.ops_center.models import (
    OpsAlert,
    OpsAutomationConfig,
    OpsOperatorPermission,
    OpsOperationJob,
    ReleaseApprovalRecord,
    ReleaseBuildRequest,
    ReleaseCandidate,
)
from apps.ops_center.services import ci_integration
from apps.ops_center.services import engine_adapter as engine
from apps.ops_center.views import _build_release_workflow_steps

User = get_user_model()

SRC_SHA = "a" * 40
TGT_SHA = "b" * 40
ALT_SRC_SHA = "c" * 40
ART_SHA256 = "d" * 64
REPO_SLUG = "manouchehr94-ux/Rasti_on_server-14050824"
RENAMED_SLUG = "manouchehr94-ux/Rasti_renamed_repo"
REPO_ID = 1458492043
WRONG_REPO_ID = 9999999999


def _make_valid_evidence(
    *,
    source_sha: str = SRC_SHA,
    target_sha: str = TGT_SHA,
    repo_slug: str = REPO_SLUG,
    repo_id: int = REPO_ID,
    run_id: str = "900123456",
    run_attempt: int = 1,
) -> dict:
    return {
        "schema_version": 2,
        "repository": repo_slug,
        "repository_id": repo_id,
        "workflow": ci_integration.RELEASE_CANDIDATE_WORKFLOW_NAME,
        "workflow_path": ci_integration.RELEASE_CANDIDATE_WORKFLOW_PATH,
        "event": "workflow_dispatch",
        "head_branch": "main",
        "branch_name": "main",
        "source_sha": source_sha,
        "target_sha": target_sha,
        "artifact_name": f"release-{target_sha}",
        "artifact_sha256": ART_SHA256,
        "run_id": run_id,
        "run_attempt": run_attempt,
        "run_url": f"https://github.com/{repo_slug}/actions/runs/{run_id}",
        "generated_at": timezone.now().isoformat(),
        "migration_report": {
            "level": "NONE",
            "from_sha": source_sha,
            "to_sha": target_sha,
            "new_migrations": [],
            "rollback_safe": True,
        },
        "jobs": [
            {"name": name, "status": "completed", "conclusion": "success"}
            for name in ci_integration.REQUIRED_CI_JOBS
        ],
    }


def _fake_repo_meta(repo_id: int = REPO_ID, full_name: str = REPO_SLUG) -> dict:
    return {"id": repo_id, "full_name": full_name, "default_branch": "main"}


@override_settings(
    RASTISI_GITHUB_TOKEN="ghp_readonly_test_token_123456",
    RASTISI_GITHUB_DISPATCH_TOKEN="",
    RASTISI_GITHUB_DISPATCH_TOKEN_FILE="",
    RASTISI_GITHUB_DISPATCH_ENABLED="",
    RASTISI_TRUSTED_GITHUB_REPO_ID=str(REPO_ID),
    RASTISI_PRODUCTION_MODE=False,
    ROOT_URLCONF="shop_core.urls_platform_admin",
)
class IntegratedWebReleaseTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_superuser("ops_owner_int", "owner_int@rastisi.test", "StrongPass!123")
        self.viewer = User.objects.create_user("ops_viewer_int", "viewer_int@rastisi.test", "StrongPass!123", is_staff=True)
        OpsOperatorPermission.objects.create(user=self.viewer, can_view_ops=True)
        self.config = OpsAutomationConfig.get_solo()
        self.config.ci_repo_slug = REPO_SLUG
        self.config.ci_repo_id = REPO_ID
        self.config.ci_default_branch = "main"
        self.config.save()

    # --- B03 & B07: Token Isolation & Live Repo Identity ---

    def test_t01_enqueue_fails_closed_when_dispatch_not_enabled(self):
        """T01/B03: Without worker dispatch flag or dispatch token, web enqueue fails closed."""
        res = ci_integration.enqueue_release_candidate_build(
            self.owner,
            source_sha=SRC_SHA,
            target_sha=TGT_SHA,
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "missing_dispatch_token")
        self.assertEqual(ReleaseBuildRequest.objects.count(), 0)

    def test_t02_enqueue_rejects_same_sha_and_invalid_sha(self):
        """T02: Invalid SHA or source_sha == target_sha is rejected before any GitHub call."""
        with override_settings(RASTISI_GITHUB_DISPATCH_ENABLED="1"):
            r1 = ci_integration.enqueue_release_candidate_build(self.owner, source_sha="bad", target_sha=TGT_SHA)
            self.assertFalse(r1["ok"])
            self.assertEqual(r1["error_code"], "invalid_sha")

            r2 = ci_integration.enqueue_release_candidate_build(self.owner, source_sha=SRC_SHA, target_sha=SRC_SHA)
            self.assertFalse(r2["ok"])
            self.assertEqual(r2["error_code"], "already_up_to_date")
            self.assertEqual(ReleaseBuildRequest.objects.count(), 0)

    def test_t03_b07_live_github_repo_id_mismatch_and_prod_missing_anchor(self):
        """T03/B07: Independently verifies live numeric repo ID from GitHub API and fails closed in Production if anchor missing."""
        with override_settings(RASTISI_GITHUB_DISPATCH_ENABLED="1"):
            # Even when local config.ci_repo_id matches anchor, a spoofed/swapped live GitHub repo ID is rejected!
            with mock.patch.object(
                ci_integration,
                "_gh_get_json",
                return_value=_fake_repo_meta(repo_id=WRONG_REPO_ID, full_name=REPO_SLUG),
            ):
                res = ci_integration.enqueue_release_candidate_build(self.owner, source_sha=SRC_SHA, target_sha=TGT_SHA)
            self.assertFalse(res["ok"])
            self.assertEqual(res["error_code"], "live_repo_id_mismatch")
            self.assertEqual(ReleaseBuildRequest.objects.count(), 0)

        # In Production mode, missing RASTISI_TRUSTED_GITHUB_REPO_ID MUST fail closed!
        with override_settings(
            RASTISI_GITHUB_DISPATCH_ENABLED="1",
            RASTISI_TRUSTED_GITHUB_REPO_ID="",
            RASTISI_PRODUCTION_MODE=True,
        ):
            with mock.patch.object(engine, "get_ops_mode", return_value="production"):
                res_prod = ci_integration.enqueue_release_candidate_build(
                    self.owner, source_sha=SRC_SHA, target_sha=TGT_SHA
                )
            self.assertFalse(res_prod["ok"])
            self.assertEqual(res_prod["error_code"], "missing_trusted_repo_anchor")

    def test_t04_b03_web_enqueue_has_zero_write_token_and_worker_reads_isolated_file(self):
        """T04/B03: Web enqueues without write token; isolated worker reads 0600 dispatch file and dispatches."""
        with tempfile.TemporaryDirectory() as td:
            dispatch_file = Path(td) / "ops-dispatch.env"
            dispatch_secret = "test-only"
            dispatch_file.write_text(f"RASTISI_GITHUB_DISPATCH_TOKEN={dispatch_secret}\n", encoding="utf-8")
            os.chmod(dispatch_file, 0o600)

            # 1. Web process has ONLY non-secret flag (NO write token in env or file setting)
            with override_settings(RASTISI_GITHUB_DISPATCH_ENABLED="1", RASTISI_GITHUB_DISPATCH_TOKEN="", RASTISI_GITHUB_DISPATCH_TOKEN_FILE=""):
                with mock.patch.object(ci_integration, "_gh_get_json", return_value=_fake_repo_meta()), \
                     mock.patch.object(ci_integration, "_gh_post_json") as m_post:
                    enq = ci_integration.enqueue_release_candidate_build(
                        self.owner, source_sha=SRC_SHA, target_sha=TGT_SHA, ahead_commits_count=3
                    )
                self.assertTrue(enq["ok"])
                self.assertFalse(enq["reused"])
                m_post.assert_not_called()
                br = enq["build_request"]
                self.assertEqual(br.status, ReleaseBuildRequest.STATUS_REQUESTED)

                # Idempotent second enqueue reuses existing active request
                with mock.patch.object(ci_integration, "_gh_get_json", return_value=_fake_repo_meta()):
                    enq2 = ci_integration.enqueue_release_candidate_build(
                        self.owner, source_sha=SRC_SHA, target_sha=TGT_SHA
                    )
                self.assertTrue(enq2["ok"])
                self.assertTrue(enq2["reused"])
                self.assertEqual(enq2["build_request"].pk, br.pk)
                self.assertEqual(ReleaseBuildRequest.objects.count(), 1)

            # 2. Isolated worker reads RASTISI_GITHUB_DISPATCH_TOKEN_FILE and dispatches
            with override_settings(RASTISI_GITHUB_DISPATCH_ENABLED="1", RASTISI_GITHUB_DISPATCH_TOKEN_FILE=str(dispatch_file), RASTISI_GITHUB_DISPATCH_TOKEN=""):
                with mock.patch.object(ci_integration, "_gh_get_json", return_value=_fake_repo_meta()), \
                     mock.patch.object(
                         ci_integration,
                         "_gh_post_json",
                         return_value=(200, {"workflow_run_id": 900123456, "html_url": f"https://github.com/{REPO_SLUG}/actions/runs/900123456"}),
                     ) as m_post:
                    processed = runner.process_pending_build_requests(worker_id="worker-isolated-1")

                self.assertEqual(len(processed), 1)
                br.refresh_from_db()
                self.assertEqual(br.status, ReleaseBuildRequest.STATUS_QUEUED)
                self.assertEqual(br.github_run_id, "900123456")
                self.assertEqual(m_post.call_args.kwargs["token"], dispatch_secret)
                # Verify secret never leaks into DB fields or status JSON
                self.assertNotIn(dispatch_secret, br.status_message)
                self.client.force_login(self.owner)
                st_resp = self.client.get(reverse("portal_platform_admin:ops-build-request-status-json", args=[br.pk]))
                self.assertNotIn(dispatch_secret, st_resp.content.decode("utf-8"))

        # 3. Verify env examples enforce strict separation (B03)
        web_env_ex = Path("deploy/bootstrap/examples/ops-center.env.example").read_text(encoding="utf-8")
        self.assertNotIn("RASTISI_GITHUB_DISPATCH_TOKEN=", web_env_ex)
        self.assertIn("RASTISI_GITHUB_DISPATCH_ENABLED=", web_env_ex)
        worker_env_ex = Path("deploy/bootstrap/examples/ops-dispatch.env.example").read_text(encoding="utf-8")
        self.assertIn("RASTISI_GITHUB_DISPATCH_TOKEN=", worker_env_ex)

    # --- B05 & B06: Deterministic Correlation, 204, Network Cut, Crash Safety, Rename ---

    @override_settings(RASTISI_GITHUB_DISPATCH_ENABLED="1", RASTISI_GITHUB_DISPATCH_TOKEN="ghp_worker_dispatch_tok")
    def test_t06_dispatch_network_ambiguity_blocks_blind_retry_and_never_stuck_requested(self):
        """T06/B05/B06: Network cut marks ambiguous (never stuck in 'requested') and blocks blind duplicate dispatch."""
        with mock.patch.object(ci_integration, "_gh_get_json", return_value=_fake_repo_meta()), \
             mock.patch.object(
                 ci_integration,
                 "_gh_post_json",
                 side_effect=ci_integration.GitHubDispatchError("timeout", error_code="github_network_ambiguous", ambiguous=True),
             ):
            res1 = ci_integration.dispatch_release_candidate_build(self.owner, source_sha=SRC_SHA, target_sha=TGT_SHA)

        self.assertFalse(res1["ok"])
        self.assertEqual(res1["error_code"], "github_network_ambiguous")
        br = res1["build_request"]
        self.assertEqual(br.status, ReleaseBuildRequest.STATUS_AMBIGUOUS)
        self.assertIsNotNone(br.dispatched_at)

        with mock.patch.object(ci_integration, "_gh_get_json", return_value=_fake_repo_meta()), \
             mock.patch.object(ci_integration, "_gh_post_json") as m_post2:
            res2 = ci_integration.dispatch_release_candidate_build(self.owner, source_sha=SRC_SHA, target_sha=TGT_SHA)
        self.assertFalse(res2["ok"])
        self.assertEqual(res2["error_code"], "ambiguous_existing_request")
        m_post2.assert_not_called()

    def test_t07_b05_204_in_progress_not_heuristically_bound_and_multiple_runs_ambiguous(self):
        """T07/B05: On HTTP 204, NEVER attach an in_progress run by title alone; >1 competing runs -> ambiguous."""
        br = ReleaseBuildRequest.objects.create(
            idempotency_key="k-204-strict",
            repo_id=REPO_ID,
            repo_slug=REPO_SLUG,
            source_sha=SRC_SHA,
            target_sha=TGT_SHA,
            status=ReleaseBuildRequest.STATUS_DISPATCHED,
            dispatched_at=timezone.now(),
        )
        now_iso = timezone.now().isoformat()
        in_prog_run = {
            "id": 7001,
            "path": ci_integration.RELEASE_CANDIDATE_WORKFLOW_PATH,
            "event": "workflow_dispatch",
            "head_branch": "main",
            "display_title": f"Release candidate {TGT_SHA}",
            "created_at": now_iso,
            "status": "in_progress",
            "conclusion": None,
            "run_attempt": 1,
            "repository": {"id": REPO_ID, "full_name": REPO_SLUG},
            "head_repository": {"id": REPO_ID, "full_name": REPO_SLUG},
        }
        # 1. Single in_progress run on 204 MUST NOT be heuristically bound!
        with mock.patch.object(ci_integration, "_gh_paginate", return_value=[in_prog_run]):
            res_prog = ci_integration.reconcile_build_request(br, actor=self.owner)
        br.refresh_from_db()
        self.assertTrue(res_prog["ok"])
        self.assertFalse(res_prog["verified"])
        self.assertEqual(br.status, ReleaseBuildRequest.STATUS_DISPATCHED)
        self.assertEqual(br.github_run_id, "")

        # 2. Two competing runs with same target_sha MUST fail closed as ambiguous!
        in_prog_run["display_title"] += f" request {br.request_uuid}"
        run2 = dict(in_prog_run, id=7002)
        with mock.patch.object(ci_integration, "_gh_paginate", return_value=[in_prog_run, run2]):
            res_amb = ci_integration.reconcile_build_request(br, actor=self.owner)
        br.refresh_from_db()
        self.assertFalse(res_amb["ok"])
        self.assertEqual(br.status, ReleaseBuildRequest.STATUS_AMBIGUOUS)
        self.assertEqual(br.last_error_code, "ambiguous_run_correlation")

    def test_t07b_b05_204_different_source_sha_rejected_and_exact_evidence_matched(self):
        """B05: Completed 204 run with different source_sha is rejected; exact (repo_id, source_sha, target_sha, attempt) matches."""
        br = ReleaseBuildRequest.objects.create(
            idempotency_key="k-204-src-mismatch",
            repo_id=REPO_ID,
            repo_slug=REPO_SLUG,
            source_sha=SRC_SHA,
            target_sha=TGT_SHA,
            status=ReleaseBuildRequest.STATUS_DISPATCHED,
            dispatched_at=timezone.now(),
        )
        completed_run = {
            "id": 88001,
            "path": ci_integration.RELEASE_CANDIDATE_WORKFLOW_PATH,
            "event": "workflow_dispatch",
            "head_branch": "main",
            "display_title": f"Release candidate {TGT_SHA}",
            "created_at": timezone.now().isoformat(),
            "status": "completed",
            "conclusion": "success",
            "run_attempt": 1,
            "html_url": f"https://github.com/{REPO_SLUG}/actions/runs/88001",
            "repository": {"id": REPO_ID, "full_name": REPO_SLUG},
            "head_repository": {"id": REPO_ID, "full_name": REPO_SLUG},
        }
        completed_run["display_title"] += f" request {br.request_uuid}"
        # Wrong source_sha -> rejected fail-closed!
        wrong_ev = dict(_make_valid_evidence(source_sha=ALT_SRC_SHA, run_id="88001"), request_id=br.request_uuid)
        with mock.patch.object(ci_integration, "_gh_paginate", return_value=[completed_run]), \
             mock.patch.object(ci_integration, "_evidence_from_run", return_value=wrong_ev):
            res_bad = ci_integration.reconcile_build_request(br, actor=self.owner)
        br.refresh_from_db()
        self.assertFalse(res_bad["ok"])
        self.assertEqual(br.status, ReleaseBuildRequest.STATUS_INVALID_EVIDENCE)
        self.assertEqual(br.last_error_code, "source_sha_mismatch")
        # Start an independent fresh request; do not revive a rejected one.
        br = ReleaseBuildRequest.objects.create(idempotency_key="k-new-204", repo_id=REPO_ID, repo_slug=REPO_SLUG, source_sha=SRC_SHA, target_sha=TGT_SHA, status=ReleaseBuildRequest.STATUS_DISPATCHED, dispatched_at=timezone.now())
        completed_run = dict(completed_run, id=88002, display_title=f"Release candidate {TGT_SHA} request {br.request_uuid}")

        # Now exact matching evidence -> deterministically correlates & verifies!
        good_ev = dict(_make_valid_evidence(source_sha=SRC_SHA, run_id="88002"), request_id=br.request_uuid)
        with mock.patch.object(ci_integration, "_gh_paginate", return_value=[completed_run]), \
             mock.patch.object(ci_integration, "_evidence_from_run", return_value=good_ev):
            res_ok = ci_integration.reconcile_build_request(br, actor=self.owner)
        br.refresh_from_db()
        self.assertTrue(res_ok["ok"])
        self.assertTrue(res_ok["verified"])
        self.assertEqual(br.status, ReleaseBuildRequest.STATUS_VERIFIED)
        self.assertEqual(br.github_run_id, "88002")
        self.assertIsNotNone(br.release_candidate)

    def test_t07c_b05_run_attempt_mismatch_and_repo_rename(self):
        """B05: Rejects run_attempt mismatch; handles repo rename seamlessly via immutable repo_id."""
        # 1. run_attempt mismatch fails closed
        br1 = ReleaseBuildRequest.objects.create(
            idempotency_key="k-attempt-mismatch",
            repo_id=REPO_ID,
            repo_slug=REPO_SLUG,
            source_sha=SRC_SHA,
            target_sha=TGT_SHA,
            github_run_id="91001",
            github_run_attempt=1,
            status=ReleaseBuildRequest.STATUS_IN_PROGRESS,
        )
        run_att2 = {
            "display_title": f"Release candidate {TGT_SHA} request {br1.request_uuid}",
            "id": 91001,
            "path": ci_integration.RELEASE_CANDIDATE_WORKFLOW_PATH,
            "event": "workflow_dispatch",
            "head_branch": "main",
            "status": "completed",
            "conclusion": "success",
            "run_attempt": 2,
            "html_url": f"https://github.com/{REPO_SLUG}/actions/runs/91001",
            "repository": {"id": REPO_ID, "full_name": REPO_SLUG},
            "head_repository": {"id": REPO_ID, "full_name": REPO_SLUG},
        }
        ev_att1 = dict(_make_valid_evidence(run_id="91001", run_attempt=1), request_id=br1.request_uuid)
        with mock.patch.object(ci_integration, "_gh_get_json", return_value=run_att2), \
             mock.patch.object(ci_integration, "_evidence_from_run", return_value=ev_att1):
            res_att = ci_integration.reconcile_build_request(br1, actor=self.owner)
        br1.refresh_from_db()
        self.assertFalse(res_att["verified"])
        self.assertEqual(br1.status, ReleaseBuildRequest.STATUS_INVALID_EVIDENCE)
        self.assertEqual(br1.last_error_code, "run_attempt_mismatch")

        # 2. Repository rename (same repo_id, updated config.ci_repo_slug) reconciles cleanly
        self.config.ci_repo_slug = RENAMED_SLUG
        self.config.save(update_fields=["ci_repo_slug"])
        br2 = ReleaseBuildRequest.objects.create(
            idempotency_key="k-repo-rename",
            repo_id=REPO_ID,
            repo_slug=REPO_SLUG,
            source_sha=SRC_SHA,
            target_sha=TGT_SHA,
            github_run_id="91002",
            github_run_attempt=1,
            status=ReleaseBuildRequest.STATUS_IN_PROGRESS,
        )
        renamed_run = {
            "display_title": f"Release candidate {TGT_SHA} request {br2.request_uuid}",
            "id": 91002,
            "path": ci_integration.RELEASE_CANDIDATE_WORKFLOW_PATH,
            "event": "workflow_dispatch",
            "head_branch": "main",
            "status": "completed",
            "conclusion": "success",
            "run_attempt": 1,
            "html_url": f"https://github.com/{RENAMED_SLUG}/actions/runs/91002",
            "repository": {"id": REPO_ID, "full_name": RENAMED_SLUG},
            "head_repository": {"id": REPO_ID, "full_name": RENAMED_SLUG},
        }
        ev_renamed = dict(_make_valid_evidence(repo_slug=RENAMED_SLUG, repo_id=REPO_ID, run_id="91002"), request_id=br2.request_uuid)
        with mock.patch.object(ci_integration, "_gh_get_json", return_value=renamed_run) as m_get, \
             mock.patch.object(ci_integration, "_evidence_from_run", return_value=ev_renamed):
            res_ren = ci_integration.reconcile_build_request(br2, actor=self.owner)
        br2.refresh_from_db()
        self.assertTrue(res_ren["verified"])
        self.assertEqual(br2.status, ReleaseBuildRequest.STATUS_VERIFIED)
        self.assertEqual(br2.repo_slug, RENAMED_SLUG)
        self.assertIn(RENAMED_SLUG, m_get.call_args[0][0])

    def test_t08_verify_while_in_progress_does_not_trust_click(self):
        """T08: Clicking verify while run is in_progress never trusts the click."""
        br = ReleaseBuildRequest.objects.create(
            idempotency_key="k-inprog",
            repo_id=REPO_ID,
            repo_slug=REPO_SLUG,
            source_sha=SRC_SHA,
            target_sha=TGT_SHA,
            github_run_id="900999",
            status=ReleaseBuildRequest.STATUS_QUEUED,
        )
        run_inprog = {
            "display_title": f"Release candidate {TGT_SHA} request {br.request_uuid}",
            "id": 900999,
            "path": ci_integration.RELEASE_CANDIDATE_WORKFLOW_PATH,
            "event": "workflow_dispatch",
            "head_branch": "main",
            "status": "in_progress",
            "conclusion": None,
            "run_attempt": 1,
            "html_url": f"https://github.com/{REPO_SLUG}/actions/runs/900999",
            "repository": {"id": REPO_ID, "full_name": REPO_SLUG},
            "head_repository": {"id": REPO_ID, "full_name": REPO_SLUG},
        }
        with mock.patch.object(ci_integration, "_gh_get_json", return_value=run_inprog):
            res = ci_integration.reconcile_build_request(br, actor=self.owner)
        br.refresh_from_db()
        self.assertTrue(res["ok"])
        self.assertFalse(res["verified"])
        self.assertEqual(br.status, ReleaseBuildRequest.STATUS_IN_PROGRESS)
        self.assertIsNone(br.release_candidate)

    def test_t09_verify_green_run_with_missing_artifact_fails_closed(self):
        """T09: Even if GitHub conclusion == success, missing/corrupt artifact fails closed."""
        br = ReleaseBuildRequest.objects.create(
            idempotency_key="k-missing-art",
            repo_id=REPO_ID,
            repo_slug=REPO_SLUG,
            source_sha=SRC_SHA,
            target_sha=TGT_SHA,
            github_run_id="901000",
            status=ReleaseBuildRequest.STATUS_IN_PROGRESS,
        )
        run_ok = {
            "display_title": f"Release candidate {TGT_SHA} request {br.request_uuid}",
            "id": 901000,
            "path": ci_integration.RELEASE_CANDIDATE_WORKFLOW_PATH,
            "event": "workflow_dispatch",
            "head_branch": "main",
            "status": "completed",
            "conclusion": "success",
            "run_attempt": 1,
            "html_url": f"https://github.com/{REPO_SLUG}/actions/runs/901000",
            "repository": {"id": REPO_ID, "full_name": REPO_SLUG},
            "head_repository": {"id": REPO_ID, "full_name": REPO_SLUG},
        }
        with mock.patch.object(ci_integration, "_gh_get_json", return_value=run_ok), \
             mock.patch.object(ci_integration, "_evidence_from_run", side_effect=ci_integration.GitHubAPIError("artifact missing")):
            res = ci_integration.reconcile_build_request(br, actor=self.owner)
        br.refresh_from_db()
        self.assertFalse(res["ok"])
        self.assertFalse(res["verified"])
        self.assertEqual(br.status, ReleaseBuildRequest.STATUS_INVALID_EVIDENCE)
        self.assertIsNone(br.release_candidate)

    def test_t10_verify_rejects_non_main_branch_and_terminal_non_regression(self):
        """T10/B06: Rejects non-main branch provenance AND terminal state can never regress to running."""
        br = ReleaseBuildRequest.objects.create(
            idempotency_key="k-non-main",
            repo_id=REPO_ID,
            repo_slug=REPO_SLUG,
            source_sha=SRC_SHA,
            target_sha=TGT_SHA,
            github_run_id="901001",
            status=ReleaseBuildRequest.STATUS_QUEUED,
        )
        bad_run = {
            "display_title": f"Release candidate {TGT_SHA} request {br.request_uuid}",
            "id": 901001,
            "path": ci_integration.RELEASE_CANDIDATE_WORKFLOW_PATH,
            "event": "workflow_dispatch",
            "head_branch": "feature/evil",
            "status": "completed",
            "conclusion": "success",
            "run_attempt": 1,
            "repository": {"id": REPO_ID, "full_name": REPO_SLUG},
            "head_repository": {"id": REPO_ID, "full_name": REPO_SLUG},
        }
        with mock.patch.object(ci_integration, "_gh_get_json", return_value=bad_run):
            res = ci_integration.reconcile_build_request(br, actor=self.owner)
        br.refresh_from_db()
        self.assertFalse(res["verified"])
        self.assertEqual(br.status, ReleaseBuildRequest.STATUS_INVALID_EVIDENCE)

        # Terminal non-regression (B06): subsequent reconcile seeing 'in_progress' MUST NOT overwrite terminal state!
        running_run = dict(bad_run, head_branch="main", status="in_progress", conclusion=None)
        with mock.patch.object(ci_integration, "_gh_get_json", return_value=running_run) as m_get:
            res2 = ci_integration.reconcile_build_request(br, actor=self.owner)
        br.refresh_from_db()
        self.assertEqual(br.status, ReleaseBuildRequest.STATUS_INVALID_EVIDENCE)
        m_get.assert_not_called()

    # --- B04: Strictly Read-Only GET & RBAC Isolation ---

    def test_t13_b04_rbac_and_strictly_readonly_get(self):
        """T13/B04: GET status.json?sync=1 NEVER mutates DB or creates candidates; can_view_ops-only cannot mutate."""
        br = ReleaseBuildRequest.objects.create(
            idempotency_key="k-readonly-get",
            repo_id=REPO_ID,
            repo_slug=REPO_SLUG,
            source_sha=SRC_SHA,
            target_sha=TGT_SHA,
            github_run_id="902000",
            status=ReleaseBuildRequest.STATUS_IN_PROGRESS,
            poll_attempts=0,
        )
        create_url = reverse("portal_platform_admin:ops-build-request-create")
        verify_url = reverse("portal_platform_admin:ops-build-request-verify", args=[br.pk])
        status_url = reverse("portal_platform_admin:ops-build-request-status-json", args=[br.pk])

        # Viewer (can_view_ops ONLY) cannot POST create or verify
        self.client.force_login(self.viewer)
        self.assertEqual(self.client.post(create_url).status_code, 403)
        self.assertEqual(self.client.post(verify_url).status_code, 403)

        # Viewer calling GET status.json?sync=1 MUST NOT trigger reconcile or mutate DB!
        with mock.patch.object(ci_integration, "reconcile_build_request") as m_rec:
            r_get = self.client.get(status_url + "?sync=1")
        self.assertEqual(r_get.status_code, 200)
        m_rec.assert_not_called()
        br.refresh_from_db()
        self.assertEqual(br.poll_attempts, 0)
        self.assertEqual(br.status, ReleaseBuildRequest.STATUS_IN_PROGRESS)
        self.assertEqual(ReleaseCandidate.objects.count(), 0)

        # Owner calling GET status.json?sync=1 ALSO MUST NOT mutate DB!
        self.client.force_login(self.owner)
        with mock.patch.object(ci_integration, "reconcile_build_request") as m_rec2:
            r_owner = self.client.get(status_url + "?sync=1")
        self.assertEqual(r_owner.status_code, 200)
        m_rec2.assert_not_called()
        self.assertEqual(self.client.get(create_url).status_code, 405)
        self.assertEqual(self.client.get(verify_url).status_code, 405)
        self.assertEqual(r_owner["Content-Type"], "application/json")
        self.assertEqual(self.client.post(status_url).status_code, 405)

    # --- B01 & B07: Real End-to-End Contract (Page -> Service -> Fake GitHub Transport) ---

    def test_t14_b01_b07_real_end_to_end_contract_without_mocking_fetch_main_sync(self):
        """T14/B01/B07: Real end-to-end test from /ops/releases/ -> fetch_main_sync_status -> fake GitHub HTTP transport."""
        self.client.force_login(self.owner)

        # Create a non-matching candidate with SAME target_sha but DIFFERENT source_sha (B07: must NOT block build button!)
        ReleaseCandidate.objects.create(
            title="Old candidate wrong source",
            source_sha=ALT_SRC_SHA,
            target_sha=TGT_SHA,
            artifact_sha256=ART_SHA256,
            ci_repo_id=REPO_ID,
            ci_repo_slug=REPO_SLUG,
            ci_status=ReleaseCandidate.CI_VERIFIED,
            ci_source="github_api",
            status=ReleaseCandidate.STATUS_READY,
        )

        def fake_gh_get(path_or_url: str, timeout: int = 20):
            if path_or_url == f"/repos/{REPO_SLUG}":
                return _fake_repo_meta()
            if path_or_url == f"/repos/{REPO_SLUG}/branches/main":
                return {"commit": {"sha": TGT_SHA}}
            if path_or_url == f"/repos/{REPO_SLUG}/compare/{SRC_SHA}...{TGT_SHA}":
                return {
                    "status": "ahead",
                    "ahead_by": 2,
                    "behind_by": 0,
                    "commits": [
                        {"sha": TGT_SHA, "commit": {"message": "feat: integrated release #80", "author": {"name": "dev", "date": "2026-12-30T00:00:00Z"}}}
                    ],
                }
            raise AssertionError(f"Unexpected GitHub GET path: {path_or_url}")

        with override_settings(RASTISI_GITHUB_DISPATCH_ENABLED="1"), \
             mock.patch.object(engine, "read_system_health", return_value={"active_release": {"available": True, "sha": SRC_SHA, "short_sha": SRC_SHA[:12]}, "overall_status": "verified", "needs_post_release_backup": False}), \
             mock.patch.object(ci_integration, "_gh_get_json", side_effect=fake_gh_get):
            # 1. GET /ops/releases/ MUST render the real build button!
            page = self.client.get(reverse("portal_platform_admin:ops-releases"))
            self.assertEqual(page.status_code, 200)
            html = page.content.decode("utf-8")
            self.assertIn("درخواست ساخت بسته نسخه جدید", html)
            self.assertIn(reverse("portal_platform_admin:ops-build-request-create"), html)

            # 2. POST /ops/releases/build-request/ with spoofed target_sha MUST ignore spoofed SHA and enqueue TGT_SHA!
            resp = self.client.post(
                reverse("portal_platform_admin:ops-build-request-create"),
                data={"target_sha": "f" * 40, "source_sha": "e" * 40},
                HTTP_ACCEPT="application/json",
            )
            self.assertEqual(resp.status_code, 200)
            payload = resp.json()
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["status"], ReleaseBuildRequest.STATUS_REQUESTED)
            br = ReleaseBuildRequest.objects.get(pk=payload["build_request_id"])
            self.assertEqual(br.source_sha, SRC_SHA)
            self.assertEqual(br.target_sha, TGT_SHA)
            self.assertEqual(br.ahead_commits_count, 2)

    # --- B02: Post-Release Backup Button Real Flow ---

    def test_t15_b02_post_release_backup_button_real_flow_and_dedup(self):
        """B02: Overview, Releases, and Release Detail send action=backup_run (never backup_now) and create/dedup real backup job."""
        self.client.force_login(self.owner)
        cand = ReleaseCandidate.objects.create(
            title="Activated Release B02",
            source_sha=ALT_SRC_SHA,
            target_sha=SRC_SHA,
            artifact_sha256=ART_SHA256,
            status=ReleaseCandidate.STATUS_ACTIVATED,
            activated_at=timezone.now(),
            post_release_health_status="verified",
            post_release_health_checked_at=timezone.now(),
        )
        fake_health = {
            "overall_status": "warning",
            "checked_at": timezone.now().isoformat(),
            "active_release": {"available": True, "sha": SRC_SHA, "short_sha": SRC_SHA[:12], "release_label": "v1", "incident_active": False},
            "evidence_ok": False,
            "evidence_status": "warning",
            "backup_evidence_status": "warning",
            "evidence_msg": "پشتیبان برای نسخه قبلی است",
            "needs_post_release_backup": True,
            "services": [],
            "retention_plan": None,
        }
        with mock.patch.object(engine, "read_system_health", return_value=fake_health), \
             mock.patch.object(ci_integration, "fetch_main_sync_status", return_value={"available": False, "sync_state": "unavailable"}):
            for url_name, args in [
                ("portal_platform_admin:ops-overview", []),
                ("portal_platform_admin:ops-releases", []),
                ("portal_platform_admin:ops-release-detail", [cand.pk]),
            ]:
                resp = self.client.get(reverse(url_name, args=args))
                self.assertEqual(resp.status_code, 200)
                body = resp.content.decode("utf-8")
                self.assertNotIn('value="backup_now"', body)
                self.assertIn('value="backup_run"', body)

        # POST action=backup_run in production mode enqueues a real job bound to active_sha and deduplicates!
        with tempfile.TemporaryDirectory() as td:
            rdir = Path(td) / "rel"
            bdir = Path(td) / "bk"
            rdir.mkdir()
            bdir.mkdir()
            (rdir / "active.json").write_text(json.dumps({"current": "rel-1", "sha": SRC_SHA}), encoding="utf-8")
            with override_settings(
                RASTISI_OPS_MODE="production",
                RASTISI_RELEASE_STATE_DIR=str(rdir),
                RASTISI_BACKUP_STATE_DIR=str(bdir),
                RASTISI_OPS_RUNTIME_DIR=str(Path(td) / "rt"),
            ):
                p1 = self.client.post(reverse("portal_platform_admin:ops-backup-action"), data={"action": "backup_run"})
                self.assertEqual(p1.status_code, 302)
                jobs1 = list(OpsOperationJob.objects.filter(job_type=OpsOperationJob.JOB_BACKUP_RUN))
                self.assertEqual(len(jobs1), 1)
                self.assertEqual(jobs1[0].source_sha, SRC_SHA)
                self.assertEqual(jobs1[0].status, OpsOperationJob.STATUS_QUEUED)

                # Second click deduplicates (no duplicate queued backup job!)
                p2 = self.client.post(reverse("portal_platform_admin:ops-backup-action"), data={"action": "backup_run"})
                self.assertEqual(p2.status_code, 302)
                self.assertEqual(OpsOperationJob.objects.filter(job_type=OpsOperationJob.JOB_BACKUP_RUN).count(), 1)

                # Redirect destination (ops-backups) renders live workflow banner with data-ops-live-job!
                bk_page = self.client.get(reverse("portal_platform_admin:ops-backups"))
                self.assertEqual(bk_page.status_code, 200)
                bk_html = bk_page.content.decode("utf-8")
                self.assertIn("data-ops-live-job=", bk_html)
                self.assertIn(f"#{jobs1[0].pk}", bk_html)

    # --- B09: Historical vs Live Health & Strict Backup Evidence Binding ---

    def test_t16_b09_backup_in_progress_classification_and_sha_binding(self):
        """T16/B09: Distinguishes active matching backup, crashed, corrupt marker, and mismatched-SHA backup."""
        with tempfile.TemporaryDirectory() as td:
            bdir = Path(td)
            self.assertEqual(engine.classify_backup_in_progress_state(bdir)["state"], "none")

            # Corrupt IN_PROGRESS.json -> unknown (fail-closed)
            (bdir / "IN_PROGRESS.json").write_text("{corrupt", encoding="utf-8")
            self.assertEqual(engine.classify_backup_in_progress_state(bdir)["state"], "unknown")

            # Valid IN_PROGRESS.json without running job -> unknown
            (bdir / "IN_PROGRESS.json").write_text(json.dumps({"started_at": timezone.now().isoformat(), "operation": "run", "pid": 1234, "backup_set_id": "test-set"}), encoding="utf-8")
            self.assertEqual(engine.classify_backup_in_progress_state(bdir)["state"], "unknown")

            # Running backup job with matching source_sha -> active_running
            job = OpsOperationJob.objects.create(
                job_type=OpsOperationJob.JOB_BACKUP_RUN,
                status=OpsOperationJob.STATUS_RUNNING,
                execution_mode=OpsOperationJob.MODE_PRODUCTION,
                claimed_by="test-worker",
                source_sha=SRC_SHA,
                summary="backup running",
                started_at=timezone.now(),
            )
            heartbeat = {"state": "healthy_busy", "available": True, "worker_id": "test-worker", "current_job_id": job.pk}
            active = engine.classify_backup_in_progress_state(bdir, runner_health=heartbeat, active_sha=SRC_SHA)
            self.assertEqual(active["state"], "active_running")
            self.assertEqual(active["job_id"], job.pk)

            # Running backup job for DIFFERENT active_sha -> unknown (strictly bound to active SHA!)
            mismatched = engine.classify_backup_in_progress_state(bdir, runner_health=heartbeat, active_sha=TGT_SHA)
            self.assertEqual(mismatched["state"], "unknown")

            # Failure marker -> crashed
            (bdir / "BACKUP_FAILED").write_text("failed", encoding="utf-8")
            self.assertEqual(engine.classify_backup_in_progress_state(bdir)["state"], "crashed")

    def test_t18_b09_step8_historical_health_never_inferred_from_live_alerts_or_live_backup(self):
        """T18/B09: Historical Step 8 must NOT infer its cause from current live OpsAlert count or live backup mismatch."""
        cand = ReleaseCandidate.objects.create(
            title="Historical Release B09",
            source_sha=SRC_SHA,
            target_sha=TGT_SHA,
            artifact_sha256=ART_SHA256,
            status=ReleaseCandidate.STATUS_ACTIVATED,
            activated_at=timezone.now(),
            post_release_health_status="warning",
            post_release_health_checked_at=timezone.now(),
        )
        OpsAlert.objects.create(
            severity=OpsAlert.SEVERITY_WARNING,
            source=OpsAlert.SOURCE_BACKUP,
            title="Later unrelated alert",
            detail="Unrelated alert created days later",
            status=OpsAlert.STATUS_ACTIVE,
        )
        steps = _build_release_workflow_steps(
            cand,
            {"gates": [], "pre_approval_ok": False, "all_passed": False},
            None,
            health={"needs_post_release_backup": True, "health_warnings": ["Live warning"]},
        )
        step8 = steps[7]
        self.assertEqual(step8["status"], "warning")
        self.assertIn("تاریخی", step8["detail"])
        self.assertNotIn("هشدار عملیاتی باز", step8["detail"])
        self.assertNotIn("Live warning", step8["detail"])

    # --- B08 & B11: Persistent Live Workflow Banner & Consumed Approval Card Date ---

    def test_t20_b08_b11_workflow_banner_live_wiring_and_consumed_approval_date(self):
        """T20/B08/B11: _workflow_banner wires data-ops-live-job for active jobs, hides spinner on stale heartbeat, and consumed approval shows date."""
        self.client.force_login(self.owner)
        now = timezone.now()
        cand = ReleaseCandidate.objects.create(
            title="Activated With Approval Date",
            source_sha=SRC_SHA,
            target_sha=TGT_SHA,
            artifact_sha256=ART_SHA256,
            status=ReleaseCandidate.STATUS_ACTIVATED,
            activated_at=now,
            post_release_health_status="verified",
            post_release_health_checked_at=now,
        )
        appr = ReleaseApprovalRecord.objects.create(
            candidate=cand,
            approved_by=self.owner,
            source_sha=SRC_SHA,
            target_sha=TGT_SHA,
            artifact_sha256=ART_SHA256,
            migration_level=ReleaseCandidate.MIGRATION_NONE,
            approved_at=now - timedelta(minutes=5),
            consumed_at=now - timedelta(minutes=1),
        )
        # Verify consumed approval card renders cleanly with date on release_detail
        det = self.client.get(reverse("portal_platform_admin:ops-release-detail", args=[cand.pk]))
        self.assertEqual(det.status_code, 200)
        det_html = det.content.decode("utf-8")
        self.assertIn(f"#{appr.pk}", det_html)
        self.assertIn("مصرف‌شده", det_html)

        # Active production job with STALE worker heartbeat -> banner wires data-ops-live-job AND hides spinner!
        job = OpsOperationJob.objects.create(
            job_type=OpsOperationJob.JOB_RELEASE_STAGE,
            status=OpsOperationJob.STATUS_QUEUED,
            execution_mode=OpsOperationJob.MODE_PRODUCTION,
            release_candidate=cand,
            summary="در صف مرحله‌بندی",
        )
        with mock.patch.object(engine, "read_runner_health", return_value={"available": False, "status": "unavailable", "last_seen_at": None, "detail": "worker stopped"}):
            ov = self.client.get(reverse("portal_platform_admin:ops-overview"))
            self.assertEqual(ov.status_code, 200)
            ov_html = ov.content.decode("utf-8")
            self.assertIn("data-ops-live-job=", ov_html)
            self.assertIn("is-warn", ov_html)
            self.assertIn("data-live-spinner hidden", ov_html)

            st = self.client.get(reverse("portal_platform_admin:ops-job-status-json", args=[job.pk]))
            self.assertEqual(st.status_code, 200)
            data = st.json()
            self.assertTrue(data["heartbeat_stale"])
            self.assertEqual(data["queue_state"], "queued_worker_unavailable")
            self.assertTrue(bool(data["next_action"]))

    def test_t22_installed_tooling_version_reads_repo_version(self):
        """T22: Installed host TOOLING_VERSION is surfaced accurately."""
        ver = engine.read_installed_tooling_version()
        self.assertTrue(len(ver) > 0)
        self.assertEqual(ver, "22-unified-combined-review-carry-forward")

    @override_settings(RASTISI_GITHUB_DISPATCH_ENABLED="0", RASTISI_GITHUB_DISPATCH_TOKEN="synthetic")
    def test_disabled_flag_never_reads_token_or_posts_queued_request(self):
        with mock.patch.object(ci_integration, "_github_dispatch_token") as token, mock.patch.object(ci_integration, "_gh_post_json") as post:
            self.assertFalse(ci_integration.is_github_dispatch_configured())
            br = ReleaseBuildRequest.objects.create(idempotency_key="disabled", repo_id=REPO_ID, repo_slug=REPO_SLUG, source_sha=SRC_SHA, target_sha=TGT_SHA)
            result = ci_integration.execute_pending_build_dispatch(br)
            self.assertEqual(result["error_code"], "dispatch_disabled")
            token.assert_not_called()
            post.assert_not_called()

    def test_dispatch_file_insecure_mode_and_symlink_are_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "credential"
            p.write_text("synthetic-token", encoding="utf-8")
            p.chmod(0o644)
            self.assertEqual(ci_integration._read_dispatch_token_from_file(str(p)), "")
            p.chmod(0o600)
            self.assertEqual(ci_integration._read_dispatch_token_from_file(str(p)), "synthetic-token")
            alias = Path(td) / "alias"
            alias.symlink_to(p)
            self.assertEqual(ci_integration._read_dispatch_token_from_file(str(alias)), "")

    def test_ambiguous_request_recovers_live_link_after_long_wait(self):
        br = ReleaseBuildRequest.objects.create(idempotency_key="late-live", repo_id=REPO_ID, repo_slug=REPO_SLUG, source_sha=SRC_SHA, target_sha=TGT_SHA, status=ReleaseBuildRequest.STATUS_AMBIGUOUS, dispatched_at=timezone.now()-timedelta(minutes=30))
        run = {"id": 321, "path": ci_integration.RELEASE_CANDIDATE_WORKFLOW_PATH, "event": "workflow_dispatch", "head_branch": "main", "display_title": f"Release candidate {TGT_SHA} request {br.request_uuid}", "created_at": timezone.now().isoformat(), "status": "in_progress", "run_attempt": 1, "repository": {"id": REPO_ID}, "head_repository": {"id": REPO_ID}}
        with mock.patch.object(ci_integration, "_gh_paginate", return_value=[run, dict(run, id=322, display_title=f"Release candidate {TGT_SHA}")]):
            runner.process_pending_build_requests(worker_id="test-worker")
        br.refresh_from_db()
        self.assertEqual(br.status, ReleaseBuildRequest.STATUS_IN_PROGRESS)
        self.assertEqual(br.github_run_id, "321")
        self.assertTrue(br.github_run_url.endswith("/321"))
        self.assertIsNone(br.release_candidate)

    def test_backup_marker_non_object_fails_closed(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            for raw in ("[]", "123", "true", '{"operation": []}'):
                (p / "IN_PROGRESS.json").write_text(raw, encoding="utf-8")
                self.assertEqual(engine.classify_backup_in_progress_state(p)["state"], "unknown")

    def test_candidate_banner_is_scoped_to_its_own_operations(self):
        from apps.ops_center.views import _get_active_workflow_banner_context
        a = ReleaseCandidate.objects.create(title="a", source_sha=SRC_SHA, target_sha=TGT_SHA, artifact_sha256=ART_SHA256)
        b = ReleaseCandidate.objects.create(title="b", source_sha=SRC_SHA, target_sha=ALT_SRC_SHA, artifact_sha256=ART_SHA256)
        OpsOperationJob.objects.create(release_candidate=a, job_type=OpsOperationJob.JOB_RELEASE_STAGE, status=OpsOperationJob.STATUS_RUNNING, execution_mode=OpsOperationJob.MODE_LOCAL_PREVIEW)
        self.assertIsNone(_get_active_workflow_banner_context(candidate_id=b.pk))
        self.assertEqual(_get_active_workflow_banner_context(candidate_id=a.pk)["target_sha"], TGT_SHA)

    def test_status_get_does_not_claim_healthy_when_github_poll_is_stale(self):
        br = ReleaseBuildRequest.objects.create(idempotency_key="stale-poll", repo_id=REPO_ID, repo_slug=REPO_SLUG, source_sha=SRC_SHA, target_sha=TGT_SHA, status=ReleaseBuildRequest.STATUS_IN_PROGRESS, last_polled_at=timezone.now()-timedelta(minutes=4))
        self.client.force_login(self.owner)
        response = self.client.get(reverse("portal_platform_admin:ops-build-request-status-json", args=[br.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["poll_stale"])
        self.assertEqual(response.json()["status"], ReleaseBuildRequest.STATUS_IN_PROGRESS)

    def test_green_run_transient_evidence_failure_keeps_retryable_state(self):
        br = ReleaseBuildRequest.objects.create(idempotency_key="transient-evidence", repo_id=REPO_ID, repo_slug=REPO_SLUG, source_sha=SRC_SHA, target_sha=TGT_SHA, status=ReleaseBuildRequest.STATUS_IN_PROGRESS, github_run_id="9234")
        run = {"id": 9234, "path": ci_integration.RELEASE_CANDIDATE_WORKFLOW_PATH, "event": "workflow_dispatch", "head_branch": "main", "display_title": f"Release candidate {TGT_SHA} request {br.request_uuid}", "status": "completed", "conclusion": "success", "run_attempt": 1, "repository": {"id": REPO_ID}, "head_repository": {"id": REPO_ID}}
        with mock.patch.object(ci_integration, "_gh_get_json", return_value=run), mock.patch.object(ci_integration, "_evidence_from_run", side_effect=ci_integration.GitHubTransientAPIError("temporary")):
            result = ci_integration.reconcile_build_request(br)
        self.assertFalse(result["verified"])
        br.refresh_from_db()
        self.assertEqual(br.status, ReleaseBuildRequest.STATUS_SUCCEEDED_UNVERIFIED)
        self.assertIsNone(br.release_candidate_id)
