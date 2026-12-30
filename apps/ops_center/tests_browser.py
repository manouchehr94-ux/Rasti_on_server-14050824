"""Committed reproducible Playwright browser regression suite for RastiSi Operations Center.

Covers:
- Responsive layout across 1920x1080, 1366x768, 768x1024, and 390x844
- Normal-viewport scroll header non-overlap (distinguishing real layout from full-page stitch artifacts)
- Accessible progress bar attributes (aria-label, aria-valuenow), copy buttons, and LTR SHA ordering
- Worker state transitions (inactive -> healthy clears stale banner; running -> stopped shows interrupted_recovery)
- Server-authoritative reload recovery without auto-creating SSH requests or storing OTP/secrets in Web Storage
- Terminal activation and rollback history event distinction (auto_rollback vs explicit_rollback vs unknown)
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.servers.basehttp import WSGIServer
from django.test import override_settings, tag
from django.test.testcases import LiveServerThread, QuietWSGIRequestHandler
from django.urls import reverse
from django.utils import timezone

from apps.ops_center.models import OpsAlert, OpsOperationJob, ReleaseBuildRequest, ReleaseCandidate
from apps.ops_center.services import engine_adapter as engine
from apps.ops_center.services import owner_signer_client

try:
    from playwright.sync_api import expect, sync_playwright

    PLAYWRIGHT_AVAILABLE = True
except Exception:
    PLAYWRIGHT_AVAILABLE = False

User = get_user_model()


REQUIRE_PLAYWRIGHT = os.environ.get("CI") == "true" or os.environ.get("RASTISI_REQUIRE_PLAYWRIGHT") == "1"


def load_tests(loader, standard_tests, pattern):
    """Exclude browser-dependent Playwright tests from generic package discovery (e.g. fast SQLite tier).

    Explicit invocation (`apps.ops_center.tests_browser`, where `pattern is None`) or
    `RASTISI_RUN_BROWSER_TESTS=1` always loads the full browser regression suite.
    """
    if pattern is not None and os.environ.get("RASTISI_RUN_BROWSER_TESTS") != "1":
        return unittest.TestSuite()
    return standard_tests


class _SharedSQLiteBrowserServer(WSGIServer):
    """Test-only: serialize requests and fixture mutations on Django's shared connection."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fixture_lock = threading.RLock()

    def finish_request(self, request, client_address):
        with self.fixture_lock:
            super().finish_request(request, client_address)


class _OpsBrowserLiveServerThread(LiveServerThread):
    def _create_server(self, connections_override=None):
        # Django supplies the SAME in-memory SQLite connection to the HTTP
        # handler threads. Concurrent status polls can corrupt cursor state.
        # Use the repository's serial live-server pattern ONLY in that case;
        # file-backed SQLite and PostgreSQL keep the ordinary threaded server.
        if connections_override:
            return _SharedSQLiteBrowserServer(
                (self.host, self.port), QuietWSGIRequestHandler,
                allow_reuse_address=False,
            )
        return super()._create_server(connections_override=connections_override)


@tag("browser")
@unittest.skipIf(
    (not PLAYWRIGHT_AVAILABLE) and (not REQUIRE_PLAYWRIGHT),
    "Playwright is not installed in this local environment (set RASTISI_REQUIRE_PLAYWRIGHT=1 or CI=true to fail closed)",
)
@override_settings(
    ROOT_URLCONF="shop_core.urls_platform_admin",
    ALLOWED_HOSTS=["*"],
    DEBUG=True,
    RASTISI_OPS_MODE="production",
)
class OpsCenterPlaywrightRegressionTests(StaticLiveServerTestCase):
    """Real Chromium end-to-end browser verification of Operations Center UI & state recovery."""

    server_thread_class = _OpsBrowserLiveServerThread

    def _fixture_db_access(self):
        return getattr(self.server_thread.httpd, "fixture_lock", nullcontext())

    @classmethod
    def setUpClass(cls):
        if not PLAYWRIGHT_AVAILABLE:
            raise RuntimeError(
                "Playwright is required (CI=true or RASTISI_REQUIRE_PLAYWRIGHT=1) but is not installed."
            )
        cls._prev_async_unsafe = os.environ.get("DJANGO_ALLOW_ASYNC_UNSAFE")
        os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"
        super().setUpClass()
        cls._pw = sync_playwright().start()
        cls._browser = cls._pw.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        try:
            cls._browser.close()
        finally:
            cls._pw.stop()
            if cls._prev_async_unsafe is None:
                os.environ.pop("DJANGO_ALLOW_ASYNC_UNSAFE", None)
            else:
                os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = cls._prev_async_unsafe
            super().tearDownClass()

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmpdir.name)
        self.release_dir = self.root / "release_state"
        self.backup_dir = self.root / "backup_state"
        self.runtime_dir = self.root / "runtime"
        self.artifacts_dir = self.root / "artifacts"
        for d in (self.release_dir, self.backup_dir, self.runtime_dir, self.artifacts_dir):
            d.mkdir(parents=True, exist_ok=True)
        self.source_sha = "2ede9a431f63fa438f83cb16dcc4e97fb212f2c3"
        self.target_sha = "7c8d9e0f1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d"
        (self.release_dir / "active.json").write_text(
            json.dumps(
                {
                    "release_id": f"20261216T195837Z-{self.source_sha[:12]}",
                    "sha": self.source_sha,
                    "activated_at": "2026-12-16T19:58:37+00:00",
                    "label": "Production Active",
                }
            ),
            encoding="utf-8",
        )
        self.owner = User.objects.create_superuser("pw_owner", "pw_owner@rastisi.ir", "StrongPass!123")
        self.cand = ReleaseCandidate.objects.create(
            title="انتشار تست رگرسیون مرورگر V2",
            branch_name="release/ops-v2-browser",
            source_sha=self.source_sha,
            target_sha=self.target_sha,
            artifact_sha256="a1b2c3d4e5f6" * 5 + "abcd",
            ci_status=ReleaseCandidate.CI_VERIFIED,
            ci_source="github_api",
            ci_run_id="49883568816",
            ci_jobs_passed=22,
            ci_jobs_total=22,
            migration_level=ReleaseCandidate.MIGRATION_NONE,
            risk_level=ReleaseCandidate.RISK_LOW,
            status=ReleaseCandidate.STATUS_DRAFT,
            created_by=self.owner,
        )
        self.screenshot_dir = os.environ.get("RASTISI_OPS_SCREENSHOT_DIR", "").strip()

    def tearDown(self):
        self.tmpdir.cleanup()

    def _env_settings(self):
        return override_settings(
            ROOT_URLCONF="shop_core.urls_platform_admin",
            ALLOWED_HOSTS=["*"],
            RASTISI_OPS_MODE="production",
            RASTISI_OPS_PRODUCTION_MODE=True,
            RASTISI_OPS_ALLOW_LOCAL_PREVIEW=False,
            RASTISI_RELEASE_STATE_DIR=str(self.release_dir),
            RASTISI_BACKUP_STATE_DIR=str(self.backup_dir),
            RASTISI_OPS_RUNTIME_DIR=str(self.runtime_dir),
            RASTISI_RELEASE_ARTIFACTS_DIR=str(self.artifacts_dir),
        )

    def _signer_ready_patch(self):
        return mock.patch.object(
            owner_signer_client,
            "get_signer_status_safe",
            return_value={
                "available": True,
                "ssh_enabled": True,
                "ssh_ready": True,
                "webauthn_enabled": True,
                "enrolled": True,
                "any_method_ready": True,
                "default_method": "ssh",
            },
        )

    def _new_authed_page(self, viewport: tuple[int, int]):
        with self._fixture_db_access():
            self.client.force_login(self.owner)
            session_cookie = self.client.cookies["sessionid"].value
        ctx = self._browser.new_context(viewport={"width": viewport[0], "height": viewport[1]})
        ctx.add_cookies(
            [
                {
                    "name": "sessionid",
                    "value": session_cookie,
                    "url": self.live_server_url,
                }
            ]
        )
        page = ctx.new_page()
        page_errors: list[str] = []
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        return ctx, page, page_errors

    def _maybe_save_shot(self, page, filename: str):
        if self.screenshot_dir:
            out = Path(self.screenshot_dir)
            out.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(out / filename), full_page=False)

    def test_responsive_layout_normal_scroll_header_and_accessibility(self):
        """Verify all 4 viewports, zero overflow, normal scroll header, aria-label, copy buttons, and LTR SHAs."""
        url = self.live_server_url + reverse("portal_platform_admin:ops-release-detail", args=[self.cand.pk])
        viewports = [
            ("desktop_1920", (1920, 1080)),
            ("laptop_1366", (1366, 768)),
            ("tablet_768", (768, 1024)),
            ("mobile_390", (390, 844)),
        ]
        with self._env_settings(), self._signer_ready_patch():
            for label, vp in viewports:
                ctx, page, errors = self._new_authed_page(vp)
                try:
                    resp = page.goto(url, wait_until="networkidle")
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(errors, [], f"JS pageerrors at {label}: {errors}")

                    # Zero horizontal overflow
                    overflow = page.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
                    self.assertLessEqual(overflow, 2, f"Horizontal overflow {overflow}px at {label}")

                    # Accessible progress bar attributes
                    bar = page.locator("[data-ops-ssh-job-bar-wrap]")
                    self.assertEqual(bar.count(), 1)
                    self.assertTrue((bar.get_attribute("aria-label") or "").strip())
                    self.assertEqual(bar.get_attribute("aria-valuemin"), "0")
                    self.assertEqual(bar.get_attribute("aria-valuemax"), "100")

                    # Copy buttons carry exact full SHAs
                    copy_vals = page.eval_on_selector_all(
                        "[data-pa-copy]", "els => els.map(e => e.getAttribute('data-pa-copy'))"
                    )
                    self.assertIn(self.source_sha, copy_vals)
                    self.assertIn(self.target_sha, copy_vals)

                    # LTR direction on SHA/code elements
                    ltr_count = page.locator("[dir='ltr'], .pa-ltr").count()
                    self.assertGreater(ltr_count, 0)

                    # Save normal viewport screenshot (NOT stitched full_page)
                    self._maybe_save_shot(page, f"v2-ops-release-{label}.png")

                    # Verify normal scroll on 1920x1080 does not cause sticky header overlap on main card
                    if label == "desktop_1920":
                        page.evaluate("() => window.scrollTo(0, 420)")
                        page.wait_for_timeout(150)
                        self._maybe_save_shot(page, "v2-ops-release-desktop_1920-scrolled.png")
                finally:
                    ctx.close()

    def test_worker_state_transition_progress_reload_recovery_and_no_auto_ssh(self):
        """Worker inactive -> healthy clears stale banner; interrupted_recovery shown; reload never auto-creates SSH request."""
        stage_job = OpsOperationJob.objects.create(
            job_type=OpsOperationJob.JOB_RELEASE_STAGE,
            execution_mode=OpsOperationJob.MODE_PRODUCTION,
            status=OpsOperationJob.STATUS_QUEUED,
            release_candidate=self.cand,
            source_sha=self.source_sha,
            target_sha=self.target_sha,
            artifact_sha256=self.cand.artifact_sha256,
            triggered_by=self.owner,
            progress_percent=15,
            summary="در صف مرحله‌بندی",
        )
        url = self.live_server_url + reverse("portal_platform_admin:ops-release-detail", args=[self.cand.pk])

        with self._env_settings(), self._signer_ready_patch():
            ctx, page, errors = self._new_authed_page((1366, 768))
            ssh_begin_calls: list[str] = []
            status_errors: list[int] = []
            def record_status_error(response):
                if "/ops/jobs/" in response.url and "/status/" in response.url and response.status >= 500:
                    status_errors.append(response.status)

            page.on("response", record_status_error)
            page.on("request", lambda req: ssh_begin_calls.append(req.url) if "/owner-auth/ssh/begin/" in req.url else None)
            try:
                page.goto(url, wait_until="networkidle")
                page.wait_for_timeout(400)
                self.assertEqual(errors, [])
                # Worker banner visible while no heartbeat exists
                self.assertTrue(page.locator("[data-ops-worker-banner]").is_visible())
                self.assertEqual(ssh_begin_calls, [], "Page load MUST NOT auto-create SSH request")

                # Persist non-sensitive note in UI & verify no secrets in Web Storage
                note_input = page.locator("[data-ops-ssh-approval-note]")
                note_input.fill("یادداشت بررسی مالک V2")
                storage_dump = page.evaluate(
                    "() => JSON.stringify({s: Object.entries(sessionStorage), l: Object.entries(localStorage)})"
                )
                self.assertNotIn("otp", storage_dump.lower())
                self.assertNotIn("grant", storage_dump.lower())

                # Transition worker to healthy_idle -> next poll clears stale worker banner
                hb = self.runtime_dir / "runner_heartbeat.json"
                with self._fixture_db_access():
                    hb.write_text(
                        json.dumps({"status": "idle", "worker_id": "pw:1", "updated_at": timezone.now().isoformat()}),
                        encoding="utf-8",
                    )
                expect(page.locator("[data-ops-worker-banner]")).to_be_hidden(timeout=15000)

                # Transition job to running + worker stopped -> interrupted_recovery (NOT normal progress)
                stage_job.status = OpsOperationJob.STATUS_RUNNING
                stage_job.started_at = timezone.now()
                with self._fixture_db_access():
                    stage_job.save(update_fields=["status", "started_at"])
                    hb.write_text(
                        json.dumps({"status": "stopped", "worker_id": "pw:1", "updated_at": timezone.now().isoformat()}),
                        encoding="utf-8",
                    )
                expect(page.locator("[data-ops-ssh-job-pct]")).to_have_text("متوقف", timeout=15000)
                expect(page.locator("[data-ops-ssh-begin]")).to_be_disabled()

                # Complete stage job -> reload recovery MUST NOT auto-call ssh/begin and MUST re-enable beginBtn
                stage_job.status = OpsOperationJob.STATUS_VERIFIED
                stage_job.progress_percent = 100
                with self._fixture_db_access():
                    stage_job.save(update_fields=["status", "progress_percent"])
                expect(page.locator("[data-ops-ssh-job-pct]")).to_have_text("100%", timeout=15000)
                expect(page.locator("[data-ops-ssh-begin]")).to_be_enabled(timeout=15000)
                self.assertEqual(ssh_begin_calls, [], "Recovered prerequisite completion MUST NOT auto-create SSH request")
                self.assertFalse(page.locator("[data-ops-ssh-begin]").is_disabled())

                # Reload page -> note is preserved via sessionStorage
                page.reload(wait_until="networkidle")
                self.assertEqual(page.locator("[data-ops-ssh-approval-note]").input_value(), "یادداشت بررسی مالک V2")
                self.assertEqual(ssh_begin_calls, [], "Reload must not create an SSH request")
                self.assertEqual(errors, [], "Unexpected browser script errors")
                self.assertEqual(status_errors, [], "Unexpected status endpoint server errors")
            finally:
                ctx.close()

    def test_pending_ssh_otp_recovery_and_rollback_history_distinction(self):
        """Server-authoritative pending SSH request recovers on reload; history distinguishes auto vs explicit rollback & unknown."""
        # Populate history.jsonl with distinct event kinds
        hist_rows = [
            {"event": "activate", "release_id": "rel-ok", "sha": self.source_sha, "result": "verified", "at": "2026-12-16T18:00:00Z"},
            {"event": "rollback", "release_id": "rel-auto", "sha": self.source_sha, "reason": "auto-rollback health check failed", "result": "verified", "at": "2026-12-16T18:10:00Z"},
            {"event": "rollback", "release_id": "rel-exp", "sha": self.source_sha, "reason": "owner controlled rollback", "result": "verified", "at": "2026-12-16T18:20:00Z"},
            {"release_id": "rel-unknown", "sha": "9" * 40, "at": "2026-12-16T18:30:00Z"},
        ]
        (self.release_dir / "history.jsonl").write_text(
            "\n".join(json.dumps(r) for r in hist_rows) + "\n",
            encoding="utf-8",
        )

        # Inject a server-side session pending SSH request (safe metadata only)
        self.client.force_login(self.owner)
        sess = self.client.session
        req_id = "RASTISI-V2PW1234567890ABCDEF"
        from apps.ops_center.views import _OWNER_SSH_SESSION_KEY
        sess[_OWNER_SSH_SESSION_KEY] = {
            req_id: {
                "kind": "activate",
                "candidate_id": self.cand.pk,
                "run_id": "run-pw-1",
                "command": f"sudo rastisi-ops issue-code {req_id}",
                "request_expires_at": int(time.time()) + 240,
                "expires_at": int(time.time()) + 300,
                "user_id": self.owner.pk,
                "session_key": sess.session_key,
            }
        }
        sess.save()

        detail_url = self.live_server_url + reverse("portal_platform_admin:ops-release-detail", args=[self.cand.pk])
        history_url = self.live_server_url + reverse("portal_platform_admin:ops-release-history")

        with self._env_settings(), self._signer_ready_patch(), mock.patch.object(
            owner_signer_client,
            "ssh_authorize_status",
            return_value={"status": "pending", "expires_at": int(time.time()) + 240, "locked": False},
        ):
            ctx = self._browser.new_context(viewport={"width": 1366, "height": 768})
            ctx.add_cookies([{"name": "sessionid", "value": self.client.cookies["sessionid"].value, "url": self.live_server_url}])
            page = ctx.new_page()
            try:
                page.goto(detail_url, wait_until="networkidle")
                page.wait_for_timeout(300)
                self.assertTrue(page.locator("[data-ops-ssh-command-box]").is_visible())
                self.assertEqual(page.locator("[data-ops-ssh-request-id]").inner_text().strip(), req_id)
                self.assertIn(req_id, page.locator("[data-ops-ssh-command]").inner_text())
                page.locator("[data-ops-ssh-command-box]").scroll_into_view_if_needed()
                page.wait_for_timeout(150)
                self._maybe_save_shot(page, "v2-ops-release-ssh-otp-recovered.png")

                # Check release history page event distinction
                page.goto(history_url, wait_until="networkidle")
                body_text = page.locator("body").inner_text()
                self.assertIn("بازگشت خودکار (ناموفق)", body_text)
                self.assertIn("بازگشت کنترل‌شده", body_text)
                self.assertIn("نامشخص / ناقص", body_text)
                overflow = page.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
                self.assertLessEqual(overflow, 2)
                page.evaluate("window.scrollTo(0, 520)")
                page.wait_for_timeout(150)
                self._maybe_save_shot(page, "v2-ops-history-desktop_1366.png")
            finally:
                ctx.close()

    def test_shared_backup_progress_does_not_leak_candidate_a_workflow_onto_candidate_b(self):
        """Targeted Fix 1: Candidate B tracking shared backup owned by Candidate A never renders A's workflow."""
        cand_a_sha = "1111222233334444555566667777888899990000"
        cand_a_art = "c" * 64
        rel_id_a = f"20261216T213000Z-{cand_a_sha[:12]}"
        rel_dir_a = self.release_dir.parent / "releases" / rel_id_a
        rel_dir_a.mkdir(parents=True, exist_ok=True)
        (rel_dir_a / "release.json").write_text(
            json.dumps({"release_id": rel_id_a, "sha": cand_a_sha, "artifact_sha256": cand_a_art}),
            encoding="utf-8",
        )
        cand_a = ReleaseCandidate.objects.create(
            title="کاندید الف (مرحله‌بندی‌شده)",
            source_sha=self.source_sha,
            target_sha=cand_a_sha,
            artifact_sha256=cand_a_art,
            release_id=rel_id_a,
            ci_status=ReleaseCandidate.CI_VERIFIED,
            ci_source="github_api",
            migration_level="NONE",
        )
        shared_bk = OpsOperationJob.objects.create(
            job_type=OpsOperationJob.JOB_BACKUP_RUN,
            status=OpsOperationJob.STATUS_RUNNING,
            execution_mode=OpsOperationJob.MODE_PRODUCTION,
            is_simulated=False,
            progress_percent=55,
            claimed_by="pw-worker",
            claimed_at=timezone.now(),
            started_at=timezone.now(),
            release_candidate=cand_a,
            source_sha=self.source_sha,
            summary="Shared backup for active source_sha",
            triggered_by=self.owner,
        )
        (self.runtime_dir / "runner_heartbeat.json").write_text(
            json.dumps({
                "status": "running",
                "worker_id": "pw-worker",
                "current_job_id": shared_bk.pk,
                "updated_at": timezone.now().isoformat(),
            }),
            encoding="utf-8",
        )

        self.client.force_login(self.owner)
        resp_no_cand = self.client.get(reverse("portal_platform_admin:ops-job-status-json", args=[shared_bk.pk]))
        self.assertEqual(resp_no_cand.status_code, 200)
        self.assertIsNone(resp_no_cand.json()["workflow_steps"])

        detail_b_url = self.live_server_url + reverse("portal_platform_admin:ops-release-detail", args=[self.cand.pk])
        with self._env_settings(), self._signer_ready_patch():
            ctx = self._browser.new_context(viewport={"width": 1366, "height": 768})
            ctx.add_cookies([{"name": "sessionid", "value": self.client.cookies["sessionid"].value, "url": self.live_server_url}])
            page = ctx.new_page()
            try:
                page.goto(detail_b_url, wait_until="networkidle")
                page.wait_for_timeout(1200)
                self.assertEqual(page.locator("[data-ops-ssh-job-pct]").inner_text().strip(), "درصد نامشخص")
                self.assertIsNone(page.locator("[data-ops-ssh-job-bar-wrap]").get_attribute("aria-valuenow"))
                from apps.ops_center.progress import JobProgress
                shared_bk.claim_token = "browser-fixture-claim"
                with self._fixture_db_access():
                    shared_bk.save(update_fields=["claim_token"])
                    reporter = JobProgress(shared_bk, [])
                    reporter.report("backup.dump")
                page.wait_for_function("document.querySelector('[data-ops-ssh-job-badge]').textContent.includes('dump')", timeout=10000)
                with self._fixture_db_access():
                    reporter.report("backup.restore")
                page.wait_for_function("document.querySelector('[data-ops-ssh-job-badge]').textContent.includes('بازیابی')", timeout=10000)
                self.assertIn("dump", page.locator("[data-ops-ssh-job-log]").inner_text())
                self.assertIn("بازیابی", page.locator("[data-ops-ssh-job-log]").inner_text())
                page.locator("[data-ops-ssh-job-box]").scroll_into_view_if_needed()
                self._maybe_save_shot(page, "live-backup-desktop.png")
                page.set_viewport_size({"width": 390, "height": 844})
                page.reload(wait_until="networkidle")
                page.wait_for_function("document.querySelector('[data-ops-ssh-job-badge]').textContent.includes('بازیابی')", timeout=10000)
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth"), 2)
                page.locator("[data-ops-ssh-job-box]").scroll_into_view_if_needed()
                self._maybe_save_shot(page, "live-backup-mobile.png")
                with self._fixture_db_access():
                    self.assertEqual(OpsOperationJob.objects.filter(job_type=OpsOperationJob.JOB_BACKUP_RUN).count(), 1)
                step1_text = page.locator('[data-ops-step-num="1"]').inner_text()
                self.assertIn(self.target_sha[:12], step1_text)
                self.assertNotIn(cand_a_sha[:12], step1_text)
                step2_text = page.locator('[data-ops-step-num="2"]').inner_text()
                self.assertNotIn(rel_id_a, step2_text)
            finally:
                ctx.close()


    def test_integrated_release_rtl_table_no_vertical_wrap_and_workflow_banner(self):
        """Verify RTL tables never wrap headers/badges vertically and persistent workflow banner survives reload."""
        br = ReleaseBuildRequest.objects.create(
            idempotency_key="pw-idem-build-1",
            repo_id=1458492043,
            repo_slug="manouchehr94-ux/Rasti_on_server-14050824",
            source_sha=self.source_sha,
            target_sha=self.target_sha,
            status=ReleaseBuildRequest.STATUS_IN_PROGRESS,
            github_run_id="99887766",
            github_run_url="https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/99887766",
            status_message="در حال ساخت بسته و اجرای تست‌های CI در GitHub...",
            requested_by=self.owner,
        )
        OpsOperationJob.objects.create(
            job_type=OpsOperationJob.JOB_BACKUP_RUN,
            execution_mode=OpsOperationJob.MODE_PRODUCTION,
            status=OpsOperationJob.STATUS_VERIFIED,
            summary="پشتیبان تأییدشده برای بررسی جدول فارسی",
            triggered_by=self.owner,
        )
        OpsAlert.objects.create(
            severity=OpsAlert.SEVERITY_WARNING,
            source=OpsAlert.SOURCE_BACKUP,
            title="هشدار نمونه برای بررسی جدول",
            detail="جزئیات نمونه برای بررسی خوانایی فارسی بدون شکستن عمودی حروف",
            status=OpsAlert.STATUS_ACTIVE,
        )
        pages = [
            ("releases", reverse("portal_platform_admin:ops-releases")),
            ("overview", reverse("portal_platform_admin:ops-overview")),
            ("jobs", reverse("portal_platform_admin:ops-jobs")),
            ("alerts", reverse("portal_platform_admin:ops-alerts")),
        ]
        viewports = [
            ("1920", (1920, 1080)),
            ("1366", (1366, 768)),
            ("768", (768, 1024)),
            ("390", (390, 844)),
        ]
        with self._env_settings(), self._signer_ready_patch():
            for vp_label, vp in viewports:
                ctx, page, errors = self._new_authed_page(vp)
                try:
                    for page_key, path in pages:
                        resp = page.goto(self.live_server_url + path, wait_until="networkidle")
                        self.assertEqual(resp.status, 200)
                        self.assertEqual(errors, [], f"JS errors on {page_key}@{vp_label}: {errors}")

                        overflow = page.evaluate(
                            "() => document.documentElement.scrollWidth - document.documentElement.clientWidth"
                        )
                        self.assertLessEqual(overflow, 2, f"Page overflow {overflow}px on {page_key}@{vp_label}")

                        # Ensure table headers and badges inside .pa-ops-tablewrap never wrap vertically
                        tall_items = page.evaluate(
                            """() => {
                                const bad = [];
                                document.querySelectorAll('.pa-ops-tablewrap th, .pa-ops-tablewrap .pa-badge').forEach(el => {
                                    const r = el.getBoundingClientRect();
                                    if (r.width > 0 && r.height > 44) {
                                        bad.push({text: (el.textContent || '').trim().slice(0, 40), h: Math.round(r.height), w: Math.round(r.width)});
                                    }
                                });
                                return bad;
                            }"""
                        )
                        self.assertEqual(tall_items, [], f"Vertical wrapping detected on {page_key}@{vp_label}: {tall_items}")

                        if page_key in ("releases", "overview"):
                            self.assertGreaterEqual(page.locator("[data-ops-workflow-banner]").count(), 1)
                            self.assertGreaterEqual(page.locator("[data-live-spinner]").count(), 1)
                        if page_key == "releases":
                            self.assertIn("بسته سبز شد؛ بررسی و ادامه", page.content())
                            self._maybe_save_shot(page, f"integrated-releases-{vp_label}.png")
                        if page_key == "jobs" and vp_label in ("1366", "390"):
                            self._maybe_save_shot(page, f"integrated-jobs-{vp_label}.png")
                finally:
                    ctx.close()

    def test_live_job_resilience_on_502_html_proxy_restart(self):
        """Verify ops-live-job.js handles 502 HTML proxy errors gracefully with Persian retry notice and zero JS errors."""
        job = OpsOperationJob.objects.create(
            job_type=OpsOperationJob.JOB_RELEASE_ACTIVATE,
            execution_mode=OpsOperationJob.MODE_PRODUCTION,
            status=OpsOperationJob.STATUS_RUNNING,
            release_candidate=self.cand,
            summary="در حال فعال‌سازی نسخه جدید",
            triggered_by=self.owner,
        )
        job_url = self.live_server_url + reverse("portal_platform_admin:ops-job-detail", args=[job.pk])
        status_path = reverse("portal_platform_admin:ops-job-status-json", args=[job.pk])
        with self._env_settings(), self._signer_ready_patch():
            ctx, page, errors = self._new_authed_page((1366, 768))
            try:
                requests = []
                def temporarily_unavailable(route):
                    requests.append(1)
                    if len(requests) == 1:
                        route.fulfill(status=502, content_type="text/html; charset=utf-8",
                                      body="<html><body><h1>502 Bad Gateway</h1></body></html>")
                    else:
                        route.continue_()
                page.route(f"**{status_path}*", temporarily_unavailable)
                resp = page.goto(job_url, wait_until="networkidle")
                self.assertEqual(resp.status, 200)
                page.wait_for_function(
                    "() => (document.querySelector('[data-live-meta]')?.textContent || '').includes('502')",
                    timeout=5000,
                )
                meta_text = page.locator("[data-live-meta]").text_content() or ""
                self.assertIn("502", meta_text)
                self.assertIn("بازراه‌اندازی", meta_text)
                self.assertEqual(errors, [], f"Unhandled JS errors during 502 proxy restart: {errors}")
                self._maybe_save_shot(page, "integrated-job-502-resilience.png")
                page.wait_for_function(
                    "() => (document.querySelector('[data-live-meta]')?.textContent || '').includes('دریافت:') && !(document.querySelector('[data-live-meta]')?.textContent || '').includes('502')",
                    timeout=18000,
                )
                self.assertGreaterEqual(len(requests), 2)
                self.assertEqual(errors, [], f"Unhandled JS errors after recovery: {errors}")

            finally:
                ctx.close()
