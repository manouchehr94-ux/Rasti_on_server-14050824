"""Stage 2 acceptance tests for stable repository identity, full candidate identity, SSRF hardening,
diff-based risk classification, cumulative main sync status, and repo-switch approval invalidation."""

from __future__ import annotations

from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.ops_center.models import OpsAutomationConfig, ReleaseApprovalRecord, ReleaseCandidate
from apps.ops_center.services import ci_integration, engine_adapter as engine

User = get_user_model()

SHA_A = "a" * 40
SHA_B = "b" * 40
SHA_D = "d" * 40
SHA_E = "e" * 40
ART_1 = "1" * 64
ART_2 = "2" * 64


def _make_verified_payload(
    *,
    repo="manouchehr94-ux/Rasti_on_server-14050824",
    repo_id=1458492043,
    source_sha=SHA_A,
    target_sha=SHA_D,
    artifact_sha256=ART_1,
    run_id="9001",
    run_attempt=1,
    mig_level="NONE",
    changed_paths=None,
    risk_profile="",
    risk_level="",
):
    return {
        "repository": repo,
        "repository_id": repo_id,
        "workflow": ci_integration.RELEASE_CANDIDATE_WORKFLOW_NAME,
        "run_id": run_id,
        "run_attempt": run_attempt,
        "run_url": f"https://github.com/{repo}/actions/runs/{run_id}",
        "source_sha": source_sha,
        "target_sha": target_sha,
        "artifact_name": f"rastisi-{target_sha[:12]}.tar.gz",
        "artifact_sha256": artifact_sha256,
        "generated_at": timezone.now().isoformat(),
        "migration_report": {
            "from_sha": source_sha,
            "to_sha": target_sha,
            "level": mig_level,
            "rollback_safe": mig_level in ("NONE", "ADDITIVE"),
            "new_migrations": [],
        },
        "changed_paths": changed_paths if changed_paths is not None else [],
        "risk_profile": risk_profile,
        "risk_level": risk_level,
        "jobs": [
            {"name": name, "status": "completed", "conclusion": "success", "run_id": run_id, "run_attempt": run_attempt}
            for name in ci_integration.REQUIRED_CI_JOBS
        ],
    }


@override_settings(RASTISI_GITHUB_TOKEN="ghp_test_readonly_token_only")
class Stage2ReleaseSystemTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_superuser(username="stage2_owner", email="owner@example.com", password="pass")
        self.cfg = OpsAutomationConfig.get_solo()
        self.cfg.ci_repo_slug = "manouchehr94-ux/Rasti_on_server-14050824"
        self.cfg.ci_repo_id = 1458492043
        self.cfg.save()

    # T01 + SSRF hardening
    def test_t01_parse_github_repo_input_and_ssrf_blocking(self):
        self.assertEqual(
            ci_integration.parse_github_repo_input("https://github.com/manouchehr94-ux/Rasti_on_server-14050824.git"),
            "manouchehr94-ux/Rasti_on_server-14050824",
        )
        self.assertEqual(
            ci_integration.parse_github_repo_input("manouchehr94-ux/Rasti_on_server-14050824"),
            "manouchehr94-ux/Rasti_on_server-14050824",
        )
        for bad in (
            "http://github.com/a/b",
            "https://evil.example.com/a/b",
            "https://127.0.0.1/a/b",
            "https://user:pass@github.com/a/b",
            "https://github.com/a/b?foo=1",
            "../etc/passwd",
        ):
            with self.assertRaises(ValueError):
                ci_integration.parse_github_repo_input(bad)

        # Artifact storage allowlist
        self.assertTrue(
            ci_integration._validate_artifact_storage_url("https://pipelinesghubeus1.actions.githubusercontent.com/pkg.zip").startswith("https://")
        )
        with self.assertRaises(ci_integration.GitHubAPIError):
            ci_integration._validate_artifact_storage_url("https://169.254.169.254/latest/meta-data/")

    # T02: Rename same repository keeps stable ID and historical evidence
    def test_t02_repo_rename_preserves_stable_id_and_candidates(self):
        cand = ReleaseCandidate.objects.create(
            title="Old name candidate",
            ci_repo_id=1458492043,
            ci_repo_slug="manouchehr94-ux/Rasti_on_server-14050824",
            source_sha=SHA_A,
            target_sha=SHA_D,
            artifact_sha256=ART_1,
            ci_run_id="9001",
            status=ReleaseCandidate.STATUS_READY,
        )

        def fake_gh(path, **kw):
            if path == "/repos/manouchehr94-ux/rastisi-platform":
                return {"id": 1458492043, "full_name": "manouchehr94-ux/rastisi-platform", "default_branch": "main"}
            if "/compare/" in path:
                return {"status": "ahead", "merge_base_commit": {"sha": SHA_A}}
            raise AssertionError(path)

        with mock.patch.object(ci_integration, "_gh_get_json", side_effect=fake_gh):
            res = ci_integration.verify_and_bind_repository(
                "https://github.com/manouchehr94-ux/rastisi-platform",
                active_sha=SHA_A,
                actor=self.owner,
            )
        self.assertTrue(res["ok"])
        self.assertTrue(res["is_rename"])
        self.assertFalse(res["is_repo_switch"])
        cand.refresh_from_db()
        self.assertFalse(cand.is_superseded_by_repo_change)
        # Historical evidence referencing old slug still verifies because repository_id matches
        ev = _make_verified_payload(repo="manouchehr94-ux/Rasti_on_server-14050824", repo_id=1458492043)
        ver = ci_integration.verify_ci_evidence_payload(
            ev,
            expected_source_sha=SHA_A,
            expected_target_sha=SHA_D,
            expected_artifact_sha256=ART_1,
            expected_repo_slug="manouchehr94-ux/rastisi-platform",
            expected_repo_id=1458492043,
        )
        self.assertTrue(ver["ok"])

    # T03 + Race/Invalidation: Unrelated history rejected; confirmed repo switch supersedes old candidates & revokes approvals
    def test_t03_unrelated_history_rejected_and_repo_switch_invalidates_approvals(self):
        cand = ReleaseCandidate.objects.create(
            title="Old repo candidate",
            ci_repo_id=1458492043,
            ci_repo_slug="manouchehr94-ux/Rasti_on_server-14050824",
            source_sha=SHA_A,
            target_sha=SHA_D,
            artifact_sha256=ART_1,
            ci_run_id="9001",
            status=ReleaseCandidate.STATUS_APPROVED,
        )
        appr = ReleaseApprovalRecord.objects.create(
            candidate=cand,
            source_sha=SHA_A,
            target_sha=SHA_D,
            artifact_sha256=ART_1,
            backup_set_id="set-1",
            backup_manifest_sha256="3" * 64,
            backup_evidence_sha256="4" * 64,
            ci_run_id="9001",
            migration_level="NONE",
            approval_nonce="n" * 32,
            approval_digest="5" * 64,
            approved_by=self.owner,
        )

        # 1. Unrelated history rejected
        def fake_unrelated(path, **kw):
            if path == "/repos/other-org/unrelated":
                return {"id": 999999, "full_name": "other-org/unrelated", "default_branch": "main"}
            raise ci_integration.GitHubAPIError("GitHub API answered HTTP 404")

        with mock.patch.object(ci_integration, "_gh_get_json", side_effect=fake_unrelated):
            res_bad = ci_integration.verify_and_bind_repository("other-org/unrelated", active_sha=SHA_A)
        self.assertFalse(res_bad["ok"])
        self.assertEqual(res_bad["error_category"], "unrelated_history")

        # 2. Compatible different repo requires explicit confirmation
        def fake_switch(path, **kw):
            if path == "/repos/manouchehr94-ux/rastisi-new":
                return {"id": 2222222, "full_name": "manouchehr94-ux/rastisi-new", "default_branch": "main"}
            return {"status": "ahead", "merge_base_commit": {"sha": SHA_A}}

        with mock.patch.object(ci_integration, "_gh_get_json", side_effect=fake_switch):
            res_unconfirmed = ci_integration.verify_and_bind_repository("manouchehr94-ux/rastisi-new", active_sha=SHA_A, confirm_repo_switch=False)
            self.assertFalse(res_unconfirmed["ok"])
            self.assertTrue(res_unconfirmed.get("requires_confirmation"))

            res_ok = ci_integration.verify_and_bind_repository("manouchehr94-ux/rastisi-new", active_sha=SHA_A, confirm_repo_switch=True, actor=self.owner)
        self.assertTrue(res_ok["ok"])
        self.assertTrue(res_ok["is_repo_switch"])

        # Candidate preserved for audit (not deleted!), marked superseded, approval revoked, gate blocked
        cand.refresh_from_db()
        appr.refresh_from_db()
        self.assertTrue(cand.is_superseded_by_repo_change)
        self.assertIsNotNone(appr.revoked_at)
        gate_eval = engine.evaluate_release_gates(cand, OpsAutomationConfig.get_solo())
        self.assertFalse(gate_eval["can_activate"])
        self.assertFalse(gate_eval["can_approve"])
        repo_gate = next(g for g in gate_eval["gates"] if g["key"] == "repo_identity")
        self.assertFalse(repo_gate["ok"])

    # T04 & T05: Cumulative main sync status & main advancing to E
    def test_t04_t05_cumulative_main_sync_status(self):
        def fake_gh(path, **kw):
            if "/branches/main" in path:
                return {"commit": {"sha": SHA_E}}
            if f"/compare/{SHA_A}...{SHA_E}" in path:
                return {
                    "status": "ahead",
                    "ahead_by": 4,
                    "behind_by": 0,
                    "commits": [
                        {"sha": SHA_B, "commit": {"message": "feat: B (#70)", "author": {"name": "owner", "date": "2026-12-21T10:00:00Z"}}},
                        {"sha": SHA_D, "commit": {"message": "feat: D (#71)", "author": {"name": "owner", "date": "2026-12-21T10:05:00Z"}}},
                        {"sha": SHA_E, "commit": {"message": "feat: E (#72)", "author": {"name": "owner", "date": "2026-12-21T10:10:00Z"}}},
                    ],
                }
            raise AssertionError(path)

        with mock.patch.object(ci_integration, "_gh_get_json", side_effect=fake_gh):
            st = ci_integration.fetch_main_sync_status(self.cfg, SHA_A)
        self.assertTrue(st["available"])
        self.assertEqual(st["sync_state"], "main_ahead")
        self.assertEqual(st["ahead_by"], 4)
        self.assertEqual(st["pr_numbers"], [70, 71, 72])

    # T07: Same target_sha with different source_sha / artifact_sha256 / run_id creates distinct candidates cleanly
    def test_t07_same_target_sha_different_source_sha_does_not_collide_or_block(self):
        p1 = _make_verified_payload(source_sha=SHA_A, target_sha=SHA_D, artifact_sha256=ART_1, run_id="9001")
        p2 = _make_verified_payload(source_sha=SHA_B, target_sha=SHA_D, artifact_sha256=ART_2, run_id="9002")

        r1 = ci_integration._upsert_candidate_from_payload(p1, actor=self.owner, source_override="github_api")
        r2 = ci_integration._upsert_candidate_from_payload(p2, actor=self.owner, source_override="github_api")

        self.assertIsNotNone(r1)
        self.assertIsNotNone(r2)
        self.assertEqual(r1[0], "created")
        self.assertEqual(r2[0], "created")
        self.assertNotEqual(r1[1], r2[1])

        c1 = ReleaseCandidate.objects.get(pk=r1[1])
        c2 = ReleaseCandidate.objects.get(pk=r2[1])
        self.assertEqual(c1.ci_status, ReleaseCandidate.CI_VERIFIED)
        self.assertEqual(c2.ci_status, ReleaseCandidate.CI_VERIFIED)
        self.assertEqual(c1.source_sha, SHA_A)
        self.assertEqual(c2.source_sha, SHA_B)

    # T12 & T13: Risk classification (sensitive paths without migration != LOW; REVIEW/DESTRUCTIVE -> offline)
    def test_t12_t13_diff_based_risk_and_release_track_classification(self):
        # Sensitive payment/security/infra without migration -> HIGH / standard
        for path in ("apps/billing/views.py", ".github/workflows/ci.yml", "deploy/release/rastisi_release.py", "apps/ops_center/permissions.py"):
            risk, track, _ = ci_integration.classify_release_risk("NONE", changed_paths=[path])
            self.assertEqual(risk, ReleaseCandidate.RISK_HIGH, path)
            self.assertEqual(track, ReleaseCandidate.TRACK_STANDARD, path)

        # NONE migration without diff paths -> fail-closed MEDIUM / standard (never LOW)
        risk_no_diff, track_no_diff, _ = ci_integration.classify_release_risk("NONE")
        self.assertNotEqual(risk_no_diff, ReleaseCandidate.RISK_LOW)
        self.assertEqual(track_no_diff, ReleaseCandidate.TRACK_STANDARD)

        # Genuine low-risk UI/text change with NONE migration -> LOW / fast
        risk_fast, track_fast, _ = ci_integration.classify_release_risk(
            "NONE", changed_paths=["apps/catalog/templates/catalog/card.html"], risk_profile="TEXT_ONLY"
        )
        self.assertEqual(risk_fast, ReleaseCandidate.RISK_LOW)
        self.assertEqual(track_fast, ReleaseCandidate.TRACK_FAST)

        # REVIEW / DESTRUCTIVE -> HIGH / offline
        for lvl in ("REVIEW", "DESTRUCTIVE"):
            risk_off, track_off, _ = ci_integration.classify_release_risk(lvl)
            self.assertEqual(risk_off, ReleaseCandidate.RISK_HIGH)
            self.assertEqual(track_off, ReleaseCandidate.TRACK_OFFLINE)



class RunnerPreActivationLockTests(TestCase):
    def test_verify_live_github_release_blocks_superseded_or_mismatched_repo(self):
        from apps.ops_center import runner

        cfg = OpsAutomationConfig.get_solo()
        cfg.ci_repo_slug = "owner/new-repo"
        cfg.ci_repo_id = 999999
        cfg.save()

        cand = ReleaseCandidate.objects.create(
            source_sha="a" * 40,
            target_sha="b" * 40,
            ci_repo_id=1458492043,
            ci_run_id="50759467664",
            ci_run_attempt=1,
            artifact_sha256="c" * 64,
            is_superseded_by_repo_change=True,
        )
        with self.assertRaises(PermissionError):
            runner._verify_live_github_release(cand)

        cand.is_superseded_by_repo_change = False
        cand.save(update_fields=["is_superseded_by_repo_change"])
        with self.assertRaises(PermissionError):
            runner._verify_live_github_release(cand)

    def test_repo_switch_blocks_activation_gates_and_preserves_audit_record(self):
        from apps.ops_center.services import engine_adapter

        cfg = OpsAutomationConfig.get_solo()
        cfg.ci_repo_slug = "owner/repo-a"
        cfg.ci_repo_id = 1458492043
        cfg.save()

        cand = ReleaseCandidate.objects.create(
            source_sha="a" * 40,
            target_sha="b" * 40,
            ci_repo_id=1458492043,
            ci_repo_slug="owner/repo-a",
            ci_run_id="50759467664",
            ci_run_attempt=1,
            artifact_name="rastisi-release",
            artifact_sha256="c" * 64,
            ci_status=ReleaseCandidate.CI_VERIFIED,
            status=ReleaseCandidate.STATUS_APPROVED,
        )

        def fake_switch(path, **kw):
            if path == "/repos/owner/repo-b":
                return {"id": 777888999, "full_name": "owner/repo-b", "default_branch": "main", "private": True}
            return {"status": "ahead", "merge_base_commit": {"sha": "a" * 40}}

        with mock.patch.object(ci_integration, "_gh_get_json", side_effect=fake_switch):
            res = ci_integration.verify_and_bind_repository(
                "owner/repo-b", active_sha="a" * 40, confirm_repo_switch=True
            )
            if not res["ok"]:
                # Check private repo / token error or pass token
                with mock.patch.dict("os.environ", {"RASTISI_GITHUB_TOKEN": "ghp_readonly_test"}):
                    res = ci_integration.verify_and_bind_repository(
                        "owner/repo-b", active_sha="a" * 40, confirm_repo_switch=True
                    )

        self.assertTrue(res["ok"])
        self.assertTrue(res["is_repo_switch"])
        # Old candidate MUST still exist for audit, marked superseded
        cand.refresh_from_db()
        self.assertTrue(cand.is_superseded_by_repo_change)
        gate_eval = engine_adapter.evaluate_release_gates(cand, enforce_production_strict=False)
        self.assertFalse(gate_eval["all_passed"])
        repo_gate = next(g for g in gate_eval["gates"] if g["key"] == "repo_identity")
        self.assertEqual(repo_gate["status"], "failed")


class EndToEndSchema2AndBlockerFixTests(TestCase):
    REPO = "manouchehr94-ux/Rasti_on_server-14050824"
    REPO_ID = 1458492043
    SRC_SHA = "1" * 40
    TGT_SHA = "2" * 40
    ART_SHA = "3" * 64

    def _make_candidate_zip(self, record: dict) -> tuple[bytes, str]:
        import hashlib
        import io
        import json
        import zipfile

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("candidate.json", json.dumps(record, sort_keys=True))
        raw = buf.getvalue()
        return raw, hashlib.sha256(raw).hexdigest()

    def test_b01_b02_end_to_end_schema2_from_candidate_zip_to_worker_verify(self):
        """Real end-to-end happy path & mismatch rejection: candidate.json (schema 2) -> _evidence_from_run -> verify_ci_evidence_payload -> runner._verify_live_github_release."""
        from apps.ops_center import runner
        from apps.ops_center.services import ci_integration

        cfg = OpsAutomationConfig.get_solo()
        cfg.ci_repo_slug = self.REPO
        cfg.ci_repo_id = self.REPO_ID
        cfg.save()

        mig_report = {
            "from_sha": self.SRC_SHA,
            "to_sha": self.TGT_SHA,
            "level": "NONE",
            "new_migrations": [],
            "rollback_safe": True,
        }
        mig_sha = ci_integration.canonical_json_sha256(mig_report)
        record = {
            "schema": 2,
            "repository": self.REPO,
            "repository_id": self.REPO_ID,
            "workflow": "Release candidate",
            "run_id": "50759467664",
            "run_attempt": 2,
            "sha": self.TGT_SHA,
            "from_sha": self.SRC_SHA,
            "artifact_name": "rastisi-release-222222222222.tar.gz",
            "artifact_sha256": self.ART_SHA,
            "tooling_version": "13-stage2-release-hardening",
            "migration_report": mig_report,
            "changed_paths": ["apps/blog/views.py"],
            "changed_paths_truncated": False,
            "diff_ok": True,
        }
        zip_bytes, zip_sha = self._make_candidate_zip(record)

        cand = ReleaseCandidate.objects.create(
            title="Stage 2 E2E",
            source_sha=self.SRC_SHA,
            target_sha=self.TGT_SHA,
            ci_repo_id=self.REPO_ID,
            ci_repo_slug=self.REPO,
            ci_run_id="50759467664",
            ci_run_attempt=2,
            artifact_name="rastisi-release-222222222222.tar.gz",
            artifact_sha256=self.ART_SHA,
            migration_level="NONE",
            migration_report_sha256=mig_sha,
        )

        run_obj = {
            "id": 50759467664,
            "run_attempt": 2,
            "name": "Release candidate",
            "path": ".github/workflows/release-candidate.yml",
            "event": "workflow_dispatch",
            "display_title": f"Release candidate {self.TGT_SHA}",
            "status": "completed",
            "conclusion": "success",
            "head_branch": "main",
            "created_at": timezone.now().strftime("%Y-%m-%dT%H:%M:%SZ"),
            "html_url": f"https://github.com/{self.REPO}/actions/runs/50759467664",
            "updated_at": timezone.now().strftime("%Y-%m-%dT%H:%M:%SZ"),
            "repository": {"id": self.REPO_ID, "full_name": self.REPO},
            "head_repository": {"id": self.REPO_ID, "full_name": self.REPO},
        }
        jobs_list = [
            {"name": f"{ci_integration.CI_JOB_PREFIX}{job}", "status": "completed", "conclusion": "success"}
            for job in ci_integration.REQUIRED_CI_JOBS
        ]
        artifacts_list = [
            {
                "id": 987654,
                "name": f"candidate-{self.TGT_SHA}",
                "expired": False,
                "digest": f"sha256:{zip_sha}",
                "workflow_run": {"id": 50759467664},
            }
        ]

        def fake_paginate(path, key, **kw):
            if key == "workflow_runs":
                return [run_obj]
            if key == "jobs":
                return jobs_list
            if key == "artifacts":
                return artifacts_list
            return []

        def fake_download(path, sink, **kw):
            sink.write(zip_bytes)
            return zip_sha, len(zip_bytes)

        with mock.patch.dict("os.environ", {"RASTISI_GITHUB_TOKEN": "ghp_readonly", "RASTISI_TRUSTED_GITHUB_REPO_ID": str(self.REPO_ID)}),              mock.patch.object(ci_integration, "_gh_paginate", side_effect=fake_paginate),              mock.patch.object(ci_integration, "_gh_download", side_effect=fake_download):
            # Happy path: MUST succeed without raising
            runner._verify_live_github_release(cand)

            # Mismatched run_attempt MUST fail
            cand.ci_run_attempt = 1
            cand.save(update_fields=["ci_run_attempt"])
            with self.assertRaises(PermissionError):
                runner._verify_live_github_release(cand)
            cand.ci_run_attempt = 2
            cand.save(update_fields=["ci_run_attempt"])

            # Mismatched artifact_name MUST fail
            cand.artifact_name = "wrong-artifact.tar.gz"
            cand.save(update_fields=["artifact_name"])
            with self.assertRaises(PermissionError):
                runner._verify_live_github_release(cand)
            cand.artifact_name = "rastisi-release-222222222222.tar.gz"
            cand.save(update_fields=["artifact_name"])

        # Mismatched trusted server anchor MUST fail closed
        with mock.patch.dict("os.environ", {"RASTISI_GITHUB_TOKEN": "ghp_readonly", "RASTISI_TRUSTED_GITHUB_REPO_ID": "999999999"}):
            with self.assertRaises(PermissionError):
                runner._verify_live_github_release(cand)

    def test_b03_main_sync_always_uses_main_and_reports_missing_main(self):
        cfg = OpsAutomationConfig.get_solo()
        cfg.ci_repo_slug = self.REPO
        cfg.ci_default_branch = "develop"  # must be ignored in favor of 'main'
        cfg.save()

        def fake_missing(path, **kw):
            self.assertEqual(path, f"/repos/{self.REPO}/branches/main")
            raise ci_integration.GitHubAPIError("GitHub API HTTP 404")

        with mock.patch.dict("os.environ", {"RASTISI_GITHUB_TOKEN": "ghp_readonly"}),              mock.patch.object(ci_integration, "_gh_get_json", side_effect=fake_missing):
            res = ci_integration.fetch_main_sync_status(cfg, self.SRC_SHA)
        self.assertEqual(res["sync_state"], "main_missing")
        self.assertIn("main", res["message"])

    def test_b04_repo_bind_blocks_missing_active_sha_and_in_progress_release_job(self):
        from apps.ops_center.models import OpsOperationJob

        def fake_gh(path, **kw):
            return {"id": self.REPO_ID, "full_name": self.REPO, "default_branch": "main"}

        with mock.patch.dict("os.environ", {"RASTISI_GITHUB_TOKEN": "ghp_readonly"}),              mock.patch.object(ci_integration, "_gh_get_json", side_effect=fake_gh):
            # Missing active_sha must fail closed
            res_no_sha = ci_integration.verify_and_bind_repository(self.REPO, active_sha="")
            self.assertFalse(res_no_sha["ok"])
            self.assertEqual(res_no_sha["error_category"], "missing_active_sha")

            # Active release job in flight must block repo change
            OpsOperationJob.objects.create(
                job_type=OpsOperationJob.JOB_RELEASE_ACTIVATE,
                status=OpsOperationJob.STATUS_RUNNING,
                execution_mode="production",
            )
            res_busy = ci_integration.verify_and_bind_repository(self.REPO, active_sha=self.SRC_SHA)
            self.assertFalse(res_busy["ok"])
            self.assertEqual(res_busy["error_category"], "release_operation_in_progress")

    def test_b06_truncated_or_failed_diff_never_returns_low_fast(self):
        risk1, track1, _ = ci_integration.classify_release_risk(
            "NONE",
            changed_paths=["docs/README.md"],
            changed_paths_truncated=True,
            diff_ok=True,
            risk_profile="TEXT_ONLY",
        )
        self.assertNotEqual(risk1, ReleaseCandidate.RISK_LOW)
        self.assertNotEqual(track1, ReleaseCandidate.TRACK_FAST)

        risk2, track2, _ = ci_integration.classify_release_risk(
            "NONE",
            changed_paths=["docs/README.md"],
            changed_paths_truncated=False,
            diff_ok=False,
            risk_profile="TEXT_ONLY",
        )
        self.assertNotEqual(risk2, ReleaseCandidate.RISK_LOW)
        self.assertNotEqual(track2, ReleaseCandidate.TRACK_FAST)
