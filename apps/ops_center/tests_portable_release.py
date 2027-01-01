"""Comprehensive security, offline E2E, RBAC, resumable upload, and Schema v2 tests
for the RastiSi Portable Verified Release Bundle architecture.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from datetime import datetime, timedelta, timezone as dt_timezone
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.conf import settings
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from apps.ops_center import runner
from apps.ops_center.models import (
    OpsAutomationConfig,
    OpsOperationJob,
    OpsOperatorPermission,
    PortableBundleUpload,
    ReleaseCandidate,
)
from apps.ops_center.services import ci_integration, engine_adapter, owner_signer_client, portable_intake

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "deploy" / "release"))
sys.path.insert(0, str(REPO_ROOT / "tools" / "portable_release"))

import owner_authorization  # noqa: E402
import portable_bundle  # noqa: E402
import rastisi_portable_sync  # noqa: E402

User = get_user_model()

SRC_SHA = "1" * 40
TGT_SHA = "2" * 40
TRUSTED_REPO_ID = 1458492043
REPO_SLUG = "manouchehr94-ux/Rasti_on_server-14050824"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _generate_ed25519_keypair(tmp: Path, name: str = "ci_signer") -> tuple[Path, Path]:
    priv = tmp / f"{name}_ed25519"
    pub = tmp / f"{name}_ed25519.pub"
    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(priv), "-C", f"{name}@rastisi"],
        check=True,
    )
    os.chmod(priv, 0o600)
    return priv, pub


REQUIRED_JOBS = list(portable_bundle.BASELINE_REQUIRED_CI_JOBS)


def _build_signed_portable_bundle(
    tmp: Path,
    *,
    priv_key: Path,
    source_sha: str = SRC_SHA,
    target_sha: str = TGT_SHA,
    repo_id: int = TRUSTED_REPO_ID,
    repo_slug: str = REPO_SLUG,
    ci_run_id: int = 987654321,
    ci_run_attempt: int = 1,
    policy_epoch: int = 1,
    expires_delta_hours: int = 72,
    migration_level: str = "ADDITIVE",
    tamper_sig: bool = False,
) -> tuple[Path, dict]:
    """Create a real, cryptographically signed portable release bundle ZIP using portable_bundle."""
    import time
    now_ts = int(time.time())
    work = tmp / f"bld_{ci_run_id}_{target_sha[:8]}_{'bad' if tamper_sig else 'ok'}"
    work.mkdir(parents=True, exist_ok=True)

    mig_report = {
        "from_sha": source_sha,
        "to_sha": target_sha,
        "level": migration_level,
        "rollback_safe": migration_level in ("NONE", "ADDITIVE"),
        "new_migrations": [],
    }
    mig_path = work / "migration-report.json"
    mig_bytes = json.dumps(mig_report, sort_keys=True).encode("utf-8")
    mig_path.write_bytes(mig_bytes)

    manage_bytes = b"print('ok')\n"
    lock = b"Django==5.1.1 --hash=sha256:0000\n"
    lock_sha = _sha256_bytes(lock)
    manifest = json.dumps(
        {
            "schema": 1,
            "sha": target_sha,
            "from_sha": source_sha,
            "tree_sha": "c" * 40,
            "lock_sha256": lock_sha,
            "python": f"{sys.version_info[0]}.{sys.version_info[1]}",
            "platform": "linux_x86_64",
            "migration_report": mig_report,
            "files": {"app/manage.py": _sha256_bytes(manage_bytes)},
        },
        sort_keys=True,
    ).encode("utf-8")
    tar_path = work / f"release-{target_sha}.tar.gz"
    with tarfile.open(tar_path, "w:gz") as tf:
        for name, data in (
            ("release-manifest.json", manifest),
            ("requirements.lock", lock),
            ("migration-report.json", mig_bytes),
            ("app/manage.py", manage_bytes),
        ):
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))

    jobs = [
        {
            "id": 100 + idx,
            "run_id": ci_run_id,
            "name": name,
            "status": "completed",
            "conclusion": "success",
            "attempt": ci_run_attempt,
        }
        for idx, name in enumerate(REQUIRED_JOBS, start=1)
    ]

    bundle_path = work / f"portable-bundle-{target_sha[:12]}.rastirelease.zip"
    effective_now = now_ts if expires_delta_hours > 0 else now_ts - (96 * 3600)
    res = portable_bundle.build_and_package_portable_bundle(
        tar_path=tar_path,
        migration_report_path=mig_path,
        jobs=jobs,
        required_jobs=REQUIRED_JOBS,
        allowed_workflow_paths=[".github/workflows/release-candidate.yml"],
        private_key_path=priv_key,
        output_path=bundle_path,
        repository_id=repo_id,
        repository_slug=repo_slug,
        source_sha=source_sha,
        target_sha=target_sha,
        tree_sha="c" * 40,
        main_head_sha=target_sha,
        main_observed_at=datetime.fromtimestamp(effective_now, dt_timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        source_is_ancestor=True,
        workflow_path=".github/workflows/release-candidate.yml",
        workflow_ref=f"{repo_slug}/.github/workflows/release-candidate.yml@refs/heads/main",
        workflow_sha=target_sha,
        run_id=ci_run_id,
        run_attempt=ci_run_attempt,
        artifact_id=778899,
        policy_epoch=policy_epoch,
        tooling_version_required="19-portable-verified-release-bundle",
        key_id="ci-ed25519-2026-01",
        now=effective_now,
        skip_pre_sign_validation=(repo_id != TRUSTED_REPO_ID or expires_delta_hours <= 0),
    )

    if tamper_sig:
        tampered = work / f"tampered-{target_sha[:12]}.rastirelease.zip"
        with zipfile.ZipFile(bundle_path, "r") as zin, zipfile.ZipFile(tampered, "w", compression=zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename.endswith(".sig"):
                    data = data.replace(b"A", b"B", 1) if b"A" in data else data + b"tamper"
                zout.writestr(item.filename, data)
        bundle_path = tampered

    return bundle_path, {
        "bundle_sha256": _sha256_bytes(bundle_path.read_bytes()),
        "artifact_sha256": _sha256_bytes(tar_path.read_bytes()),
        "receipt_sha256": res["receipt_sha256"],
        "ci_run_id": ci_run_id,
        "ci_run_attempt": ci_run_attempt,
        "policy_epoch": policy_epoch,
        "repo_id": repo_id,
        "repo_slug": repo_slug,
    }


def _setup_trust_dir(tmp: Path, pub_key: Path, *, repo_id: int = TRUSTED_REPO_ID, min_policy_epoch: int = 1) -> Path:
    import time
    now_ts = int(time.time())
    os.chmod(tmp, 0o700)
    trust_dir = tmp / "trust"
    trust_dir.mkdir(mode=0o700, exist_ok=True)
    pub_parts = pub_key.read_text(encoding="utf-8").strip().split()
    allowed_signers = trust_dir / portable_bundle.ALLOWED_SIGNERS_FILENAME
    allowed_signers.write_text(f"{portable_bundle.signer_principal_for_key('ci-ed25519-2026-01')} {pub_parts[0]} {pub_parts[1]}\n", encoding="utf-8")
    os.chmod(allowed_signers, 0o600)

    policy = {
        "schema_version": 1,
        "policy_id": "rastisi-online-release-policy",
        "policy_version": 1,
        "policy_epoch": min_policy_epoch,
        "trusted_repository_id": repo_id,
        "allowed_workflow_paths": [".github/workflows/release-candidate.yml"],
        "allowed_issuer_providers": ["github_actions_env_ed25519"],
        "allowed_key_ids": ["ci-ed25519-2026-01"],
        "revoked_key_ids": [],
        "required_jobs": list(REQUIRED_JOBS),
        "max_receipt_age_seconds": 72 * 3600,
        "max_clock_skew_seconds": 300,
        "trust_snapshot_issued_at": now_ts - 3600,
        "trust_snapshot_expires_at": now_ts + 86400 * 30,
    }
    policy_path = trust_dir / portable_bundle.TRUST_POLICY_FILENAME
    policy_path.write_text(json.dumps(policy, sort_keys=True), encoding="utf-8")
    os.chmod(policy_path, 0o600)
    return trust_dir


@override_settings(ROOT_URLCONF="shop_core.urls_platform_admin")
class PortableReleaseBundleE2ETests(TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        self.priv_key, self.pub_key = _generate_ed25519_keypair(self.tmp)
        self.trust_dir = _setup_trust_dir(self.tmp, self.pub_key)
        self.quarantine_dir = self.tmp / "quarantine"
        self.verified_dir = self.tmp / "verified"
        self.state_dir = self.tmp / "release_state"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        # Seed active release matching SRC_SHA
        (self.state_dir / "active.json").write_text(
            json.dumps(
                {
                    "current": "20261229T100000Z-111111111111",
                    "sha": SRC_SHA,
                    "label": "Active Production",
                    "activated_at": "2026-12-29T10:00:00Z",
                }
            ),
            encoding="utf-8",
        )

        self.owner = User.objects.create_superuser(
            username="owner_portable",
            email="owner@rastisi.test",
            password=None,  # These fixtures authenticate only via force_login.
        )
        OpsOperatorPermission.objects.create(
            user=self.owner,
            role_label="مالک پلتفرم",
            can_view_ops=True,
            can_run_backup_ops=True,
            can_approve_release=True,
            can_execute_rollback=True,
            can_manage_permissions=True,
        )

        self.viewer = User.objects.create_user(
            username="viewer_only",
            email="viewer@rastisi.test",
            password=None,  # These fixtures authenticate only via force_login.
            is_staff=True,
        )
        OpsOperatorPermission.objects.create(
            user=self.viewer,
            role_label="ناظر فقط‌خواندنی",
            can_view_ops=True,
            can_run_backup_ops=False,
            can_approve_release=False,
            can_execute_rollback=False,
            can_manage_permissions=False,
        )

        cfg = OpsAutomationConfig.get_solo()
        cfg.ci_repo_id = TRUSTED_REPO_ID
        cfg.ci_repo_slug = REPO_SLUG
        cfg.save()

        self.upload_token = "rastisi-scoped-upload-token-2026-abcdef123456"
        self.runner_token = "rastisi-test-runner-token-2026-abcdef123456"
        self.env_patcher = mock.patch.dict(
            os.environ,
            {
                "RASTISI_RELEASE_SOURCE": "portable_bundle",
                "RASTISI_PORTABLE_TRUST_DIR": str(self.trust_dir),
                "RASTISI_PORTABLE_QUARANTINE_DIR": str(self.quarantine_dir),
                "RASTISI_PORTABLE_TRUSTED_DIR": str(self.verified_dir),
                "RASTISI_PORTABLE_TRUST_TEST": "1",
                "RASTISI_ALLOW_ROOT_FOR_TESTS": "1",
                "RASTISI_PORTABLE_UPLOAD_TOKEN": self.upload_token,
                "RASTISI_OPS_RUNNER_TOKEN": self.runner_token,
                "RASTISI_RELEASE_STATE_DIR": str(self.state_dir),
            },
            clear=False,
        )
        self.env_patcher.start()

    def tearDown(self):
        self.env_patcher.stop()
        self.tmpdir.cleanup()

    def _run_next_job(self, expected_job_id: int | None = None):
        claimed = runner.claim_next_queued_job(worker_id="test-worker", runner_token=self.runner_token)
        self.assertIsNotNone(claimed, "Expected a queued job to be claimed")
        if expected_job_id is not None:
            self.assertEqual(claimed.pk, expected_job_id)
        return runner.execute_claimed_job(claimed, runner_token=self.runner_token)

    def test_01_resumable_chunked_upload_and_offline_worker_import_e2e(self):
        """Full resumable chunked upload -> finalize -> worker offline verification -> ReleaseCandidate created."""
        bundle_path, meta = _build_signed_portable_bundle(self.tmp, priv_key=self.priv_key)
        raw = bundle_path.read_bytes()
        mid = len(raw) // 2
        part1, part2 = raw[:mid], raw[mid:]

        client = Client()
        auth_headers = {"HTTP_AUTHORIZATION": f"Bearer {self.upload_token}"}

        # 1. Status endpoint works with scoped upload token (and zero GitHub calls)
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("GitHub network forbidden!")):
            st_resp = client.get(reverse("portal_platform_admin:ops-portable-status"), **auth_headers)
            self.assertEqual(st_resp.status_code, 200)
            st_data = st_resp.json()
            self.assertTrue(st_data["ok"])
            self.assertEqual(st_data["release_source_profile"], "portable_bundle")

            # 2. Init upload
            init_resp = client.post(
                reverse("portal_platform_admin:ops-portable-upload-init"),
                data=json.dumps(
                    {
                        "filename": bundle_path.name,
                        "bundle_sha256": meta["bundle_sha256"],
                        "total_size": len(raw),
                    }
                ),
                content_type="application/json",
                **auth_headers,
            )
            self.assertEqual(init_resp.status_code, 201, init_resp.content)
            session_id = init_resp.json()["session_id"]

            # 3. Upload chunk 1
            c1 = client.post(
                reverse("portal_platform_admin:ops-portable-upload-chunk", kwargs={"session_id": session_id}),
                data=part1,
                content_type="application/octet-stream",
                HTTP_X_UPLOAD_OFFSET="0",
                HTTP_X_CHUNK_SHA256=_sha256_bytes(part1),
                **auth_headers,
            )
            self.assertEqual(c1.status_code, 200, c1.content)
            self.assertEqual(c1.json()["received_bytes"], len(part1))

            # 4. Resume init returns exact received_bytes offset
            resume_resp = client.post(
                reverse("portal_platform_admin:ops-portable-upload-init"),
                data=json.dumps(
                    {
                        "filename": bundle_path.name,
                        "bundle_sha256": meta["bundle_sha256"],
                        "total_size": len(raw),
                    }
                ),
                content_type="application/json",
                **auth_headers,
            )
            self.assertIn(resume_resp.status_code, (200, 201))
            self.assertEqual(resume_resp.json()["session_id"], session_id)
            self.assertEqual(resume_resp.json()["received_bytes"], len(part1))

            # 5. Negative: wrong offset rejected
            bad_off = client.post(
                reverse("portal_platform_admin:ops-portable-upload-chunk", kwargs={"session_id": session_id}),
                data=part2,
                content_type="application/octet-stream",
                HTTP_X_UPLOAD_OFFSET="0",
                HTTP_X_CHUNK_SHA256=_sha256_bytes(part2),
                **auth_headers,
            )
            self.assertEqual(bad_off.status_code, 400)

            # 6. Negative: bad chunk SHA-256 rejected
            bad_sha = client.post(
                reverse("portal_platform_admin:ops-portable-upload-chunk", kwargs={"session_id": session_id}),
                data=part2,
                content_type="application/octet-stream",
                HTTP_X_UPLOAD_OFFSET=str(len(part1)),
                HTTP_X_CHUNK_SHA256="0" * 64,
                **auth_headers,
            )
            self.assertEqual(bad_sha.status_code, 400)

            # 7. Upload chunk 2 cleanly
            c2 = client.post(
                reverse("portal_platform_admin:ops-portable-upload-chunk", kwargs={"session_id": session_id}),
                data=part2,
                content_type="application/octet-stream",
                HTTP_X_UPLOAD_OFFSET=str(len(part1)),
                HTTP_X_CHUNK_SHA256=_sha256_bytes(part2),
                **auth_headers,
            )
            self.assertEqual(c2.status_code, 200, c2.content)
            self.assertEqual(c2.json()["received_bytes"], len(raw))

            # 8. Finalize queues JOB_PORTABLE_IMPORT
            fin = client.post(
                reverse("portal_platform_admin:ops-portable-upload-finalize", kwargs={"session_id": session_id}),
                **auth_headers,
            )
            self.assertEqual(fin.status_code, 200, fin.content)
            job_id = fin.json()["job_id"]

            # 9. Worker executes JOB_PORTABLE_IMPORT completely offline
            job = OpsOperationJob.objects.get(pk=job_id)
            self.assertEqual(job.job_type, OpsOperationJob.JOB_PORTABLE_IMPORT)
            self._run_next_job(job.pk)

            job.refresh_from_db()
            self.assertEqual(job.status, OpsOperationJob.STATUS_VERIFIED, job.summary)
            upload = PortableBundleUpload.objects.get(session_id=session_id)
            self.assertEqual(upload.status, PortableBundleUpload.STATUS_VERIFIED)
            self.assertIsNotNone(upload.release_candidate)

            cand = upload.release_candidate
            self.assertEqual(cand.ci_source, portable_intake.SOURCE_PORTABLE_BUNDLE)
            self.assertEqual(cand.ci_status, ReleaseCandidate.CI_VERIFIED)
            self.assertEqual(cand.ci_repo_id, TRUSTED_REPO_ID)
            self.assertEqual(cand.receipt_sha256, meta["receipt_sha256"])
            self.assertEqual(cand.portable_bundle_sha256, meta["bundle_sha256"])
            self.assertEqual(cand.artifact_sha256, meta["artifact_sha256"])

            # 10. Authoritative offline re-verification passes
            auth_res = portable_intake.verify_candidate_portable_bundle_authoritative(cand)
            self.assertTrue(auth_res["ok"], auth_res.get("message"))

            # 11. Gate 5 passes offline for portable candidate
            eval_res = engine_adapter.evaluate_release_gates(cand)
            gate5 = eval_res["gates"][4]
            self.assertTrue(gate5["ok"], gate5["detail"])

    def test_02_direct_upload_and_rbac_and_token_scope_isolation(self):
        """RBAC: viewer_only gets 403; owner can upload via form; scoped token cannot approve/activate."""
        bundle_path, _meta = _build_signed_portable_bundle(self.tmp, priv_key=self.priv_key)
        raw = bundle_path.read_bytes()

        # Viewer-only cannot upload via direct form or init API
        viewer_client = Client()
        viewer_client.force_login(self.viewer)
        resp_v_direct = viewer_client.post(
            reverse("portal_platform_admin:ops-portable-upload-direct"),
            {"portable_bundle": SimpleUploadedFile(bundle_path.name, raw, content_type="application/zip")},
        )
        self.assertEqual(resp_v_direct.status_code, 403)

        resp_v_init = viewer_client.post(
            reverse("portal_platform_admin:ops-portable-upload-init"),
            data=json.dumps({"filename": bundle_path.name, "bundle_sha256": _sha256_bytes(raw), "total_size": len(raw)}),
            content_type="application/json",
        )
        self.assertEqual(resp_v_init.status_code, 403)

        # Scoped Bearer token MUST NOT be accepted on release discovery/approval endpoints
        anon = Client()
        resp_token_priv = anon.post(
            reverse("portal_platform_admin:ops-releases-discover"),
            HTTP_AUTHORIZATION=f"Bearer {self.upload_token}",
        )
        self.assertIn(resp_token_priv.status_code, (302, 401, 403))

        # Owner can upload directly via browser form
        owner_client = Client()
        owner_client.force_login(self.owner)
        resp_direct = owner_client.post(
            reverse("portal_platform_admin:ops-portable-upload-direct"),
            {"portable_bundle": SimpleUploadedFile(bundle_path.name, raw, content_type="application/zip")},
        )
        self.assertEqual(resp_direct.status_code, 302)
        job = OpsOperationJob.objects.filter(job_type=OpsOperationJob.JOB_PORTABLE_IMPORT).order_by("-id").first()
        self.assertIsNotNone(job)
        self._run_next_job(job.pk)
        job.refresh_from_db()
        self.assertEqual(job.status, OpsOperationJob.STATUS_VERIFIED, job.summary)

    def test_03_tampered_bundle_and_db_tampering_are_blocked_fail_closed(self):
        """Tampered signature rejected with zero candidate; DB tampering caught by authoritative verifier."""
        bad_bundle, _meta = _build_signed_portable_bundle(self.tmp, priv_key=self.priv_key, tamper_sig=True)
        owner_client = Client()
        owner_client.force_login(self.owner)
        owner_client.post(
            reverse("portal_platform_admin:ops-portable-upload-direct"),
            {"portable_bundle": SimpleUploadedFile(bad_bundle.name, bad_bundle.read_bytes(), content_type="application/zip")},
        )
        job = OpsOperationJob.objects.filter(job_type=OpsOperationJob.JOB_PORTABLE_IMPORT).order_by("-id").first()
        self._run_next_job(job.pk)
        job.refresh_from_db()
        self.assertEqual(job.status, OpsOperationJob.STATUS_BLOCKED)
        self.assertEqual(ReleaseCandidate.objects.count(), 0)

        # Now import a valid bundle, then tamper with ReleaseCandidate in DB!
        good_bundle, _meta2 = _build_signed_portable_bundle(self.tmp, priv_key=self.priv_key)
        owner_client.post(
            reverse("portal_platform_admin:ops-portable-upload-direct"),
            {"portable_bundle": SimpleUploadedFile(good_bundle.name, good_bundle.read_bytes(), content_type="application/zip")},
        )
        job2 = OpsOperationJob.objects.filter(job_type=OpsOperationJob.JOB_PORTABLE_IMPORT).order_by("-id").first()
        self._run_next_job(job2.pk)
        cand = ReleaseCandidate.objects.order_by("-id").first()
        self.assertIsNotNone(cand)

        # Forge artifact_sha256 in DB directly (simulating DB tampering)
        cand.artifact_sha256 = "f" * 64
        cand.save(update_fields=["artifact_sha256"])
        with self.assertRaises(PermissionError):
            portable_intake.verify_candidate_portable_bundle_authoritative(cand)

        # Also test forged DB-only candidate with no verified bundle on disk
        forged = ReleaseCandidate.objects.create(
            title="Forged Portable",
            source_sha=SRC_SHA,
            target_sha="3" * 40,
            artifact_sha256="a" * 64,
            ci_status=ReleaseCandidate.CI_VERIFIED,
            ci_source=portable_intake.SOURCE_PORTABLE_BUNDLE,
            ci_repo_id=TRUSTED_REPO_ID,
            receipt_sha256="b" * 64,
            portable_bundle_sha256="c" * 64,
        )
        with self.assertRaises(PermissionError):
            portable_intake.verify_candidate_portable_bundle_authoritative(forged)

    def test_04_repo_rename_accepted_wrong_repo_id_and_expired_receipt_blocked(self):
        """Same numeric repo ID with renamed slug succeeds; wrong repo ID and expired receipt fail closed."""
        owner_client = Client()
        owner_client.force_login(self.owner)

        # 1. Renamed slug, SAME numeric repo ID -> ACCEPTED
        renamed_bundle, _ = _build_signed_portable_bundle(
            self.tmp,
            priv_key=self.priv_key,
            repo_id=TRUSTED_REPO_ID,
            repo_slug="new-private-org/rastisi-private-core",
            ci_run_id=555001,
        )
        owner_client.post(
            reverse("portal_platform_admin:ops-portable-upload-direct"),
            {"portable_bundle": SimpleUploadedFile(renamed_bundle.name, renamed_bundle.read_bytes())},
        )
        j1 = OpsOperationJob.objects.filter(job_type=OpsOperationJob.JOB_PORTABLE_IMPORT).order_by("-id").first()
        self._run_next_job(j1.pk)
        j1.refresh_from_db()
        self.assertEqual(j1.status, OpsOperationJob.STATUS_VERIFIED, j1.summary)

        # 2. Wrong numeric repo ID -> REJECTED
        wrong_repo_bundle, _ = _build_signed_portable_bundle(
            self.tmp,
            priv_key=self.priv_key,
            repo_id=9999999999,
            repo_slug=REPO_SLUG,
            ci_run_id=555002,
            target_sha="4" * 40,
        )
        owner_client.post(
            reverse("portal_platform_admin:ops-portable-upload-direct"),
            {"portable_bundle": SimpleUploadedFile(wrong_repo_bundle.name, wrong_repo_bundle.read_bytes())},
        )
        j2 = OpsOperationJob.objects.filter(job_type=OpsOperationJob.JOB_PORTABLE_IMPORT).order_by("-id").first()
        self._run_next_job(j2.pk)
        j2.refresh_from_db()
        self.assertEqual(j2.status, OpsOperationJob.STATUS_BLOCKED)

        # 3. Expired receipt -> REJECTED
        expired_bundle, _ = _build_signed_portable_bundle(
            self.tmp,
            priv_key=self.priv_key,
            expires_delta_hours=-2,
            ci_run_id=555003,
            target_sha="5" * 40,
        )
        owner_client.post(
            reverse("portal_platform_admin:ops-portable-upload-direct"),
            {"portable_bundle": SimpleUploadedFile(expired_bundle.name, expired_bundle.read_bytes())},
        )
        j3 = OpsOperationJob.objects.filter(job_type=OpsOperationJob.JOB_PORTABLE_IMPORT).order_by("-id").first()
        self._run_next_job(j3.pk)
        j3.refresh_from_db()
        self.assertEqual(j3.status, OpsOperationJob.STATUS_BLOCKED)

    def test_05_releases_page_renders_offline_in_portable_mode_zero_github_calls(self):
        """GET /platform-admin/ops/releases/ works with GitHub network blocked, shows portable card, hides GitHub dispatch."""
        owner_client = Client()
        owner_client.force_login(self.owner)
        with mock.patch.object(
            ci_integration,
            "fetch_main_sync_status",
            side_effect=AssertionError("fetch_main_sync_status must NOT be called in portable_bundle mode"),
        ):
            resp = owner_client.get(reverse("portal_platform_admin:ops-releases"))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertIn("data-ops-portable-section", html)
        self.assertIn('name="portable_bundle"', html)
        self.assertNotIn("data-ops-build-section", html)

    def test_hybrid_both_controls_browser_import_and_proof_routing(self):
        with mock.patch.dict(os.environ, {"RASTISI_RELEASE_SOURCE": "hybrid"}):
            owner_client = Client()
            owner_client.force_login(self.owner)
            with mock.patch.object(ci_integration, "fetch_main_sync_status",
                                   return_value={"available": False, "sync_state": "unavailable"}):
                page = owner_client.get(reverse("portal_platform_admin:ops-releases"))
            self.assertEqual(page.status_code, 200)
            self.assertContains(page, "data-ops-portable-section")
            self.assertContains(page, "data-ops-build-section")
            self.assertContains(page, reverse("portal_platform_admin:ops-releases-discover"))
            status = owner_client.get(reverse("portal_platform_admin:ops-portable-status")).json()
            self.assertEqual(status["release_source_profile"], "hybrid")
            self.assertEqual(status["trusted_repo_id"], TRUSTED_REPO_ID)
            path, _ = _build_signed_portable_bundle(self.tmp, priv_key=self.priv_key)
            result = owner_client.post(reverse("portal_platform_admin:ops-portable-upload-direct"),
                {"portable_bundle": SimpleUploadedFile(path.name, path.read_bytes(), content_type="application/zip")})
            self.assertEqual(result.status_code, 302)
            job = OpsOperationJob.objects.get(job_type=OpsOperationJob.JOB_PORTABLE_IMPORT)
            self._run_next_job(job.pk)
            job.refresh_from_db()
            self.assertEqual(job.status, OpsOperationJob.STATUS_VERIFIED, job.summary)
            cand = job.release_candidate
            with mock.patch.object(runner, "_verify_live_github_release", side_effect=AssertionError("offline proof cannot call GitHub")):
                runner._verify_release_source(cand)
                cand.ci_source = "github_api"
                with self.assertRaises(PermissionError):
                    runner._verify_release_source(cand)
            self.assertFalse(ci_integration.sync_candidate_ci(cand)["ok"])
            direct = ReleaseCandidate(ci_source="github_api")
            with mock.patch.object(runner, "_verify_live_github_release") as live:
                runner._verify_release_source(direct)
                live.assert_called_once_with(direct)

    def test_06_schema_v2_owner_intent_and_offline_authorization_verification(self):
        """Schema v2 owner intent validation + owner_authorization.verify_and_consume with portable receipt binding."""
        v2_intent = {
            "operation": "activate",
            "run_id": "20261230T100000Z-abcdef01",
            "release_id": "20261230T100000Z-222222222222",
            "source_sha": SRC_SHA,
            "target_sha": TGT_SHA,
            "artifact_sha256": "a" * 64,
            "ci_run_id": "987654321",
            "migration_level": "ADDITIVE",
            "backup_set_id": "bkp-20261230-01",
            "manifest_sha256": "b" * 64,
            "evidence_sha256": "c" * 64,
            "repository_id": str(TRUSTED_REPO_ID),
            "ci_run_attempt": "1",
            "receipt_sha256": "d" * 64,
            "policy_epoch": "1",
            "release_source": "portable_bundle",
        }
        cleaned = owner_signer_client.validate_intent(v2_intent)
        self.assertEqual(cleaned["repository_id"], str(TRUSTED_REPO_ID))
        self.assertEqual(cleaned["release_source"], "portable_bundle")

        # Invalid receipt_sha256 rejected
        bad_v2 = dict(v2_intent, receipt_sha256="not-a-sha")
        with self.assertRaises(owner_signer_client.OwnerSignerRefused):
            owner_signer_client.validate_intent(bad_v2)

        # Sign a real Schema v2 grant with an owner Ed25519 key and verify_and_consume offline
        owner_priv, owner_pub = _generate_ed25519_keypair(self.tmp, name="owner_ssh")
        os.chmod(self.tmp, 0o755)
        owner_signers = self.tmp / "owner-allowed-signers"
        owner_signers.write_text(f"{owner_authorization.PRINCIPAL} {owner_pub.read_text(encoding='utf-8').strip()}\n", encoding="utf-8")
        os.chmod(owner_signers, 0o644)
        base_dir = self.tmp / "base"
        base_dir.mkdir(mode=0o755)
        grants_dir = self.tmp / "owner-grants"
        grants_dir.mkdir(mode=0o755)

        bundle_path, meta = _build_signed_portable_bundle(
            self.tmp,
            priv_key=self.priv_key,
            repo_id=TRUSTED_REPO_ID,
            repo_slug="renamed-org/renamed-private-repo",
        )

        now = datetime.now(dt_timezone.utc).replace(microsecond=0)
        grant_payload = {
            "schema": 2,
            "repository": "renamed-org/renamed-private-repo",
            "repository_id": TRUSTED_REPO_ID,
            "host_id": "rastisi-prod-01",
            "operation": "activate",
            "run_id": v2_intent["run_id"],
            "release_id": v2_intent["release_id"],
            "source_sha": SRC_SHA,
            "target_sha": TGT_SHA,
            "artifact_sha256": meta["artifact_sha256"],
            "ci_run_id": str(meta["ci_run_id"]),
            "ci_run_attempt": meta["ci_run_attempt"],
            "receipt_sha256": meta["receipt_sha256"],
            "policy_epoch": meta["policy_epoch"],
            "release_source": "portable_bundle",
            "migration_level": "ADDITIVE",
            "backup_set_id": v2_intent["backup_set_id"],
            "manifest_sha256": v2_intent["manifest_sha256"],
            "evidence_sha256": v2_intent["evidence_sha256"],
            "issued_at": int(now.timestamp()) - 5,
            "expires_at": int(now.timestamp()) + 600,
        }
        import base64
        from django.conf import settings
        payload_bytes = json.dumps(grant_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        payload_tmp = self.tmp / "grant_payload.raw"
        payload_tmp.write_bytes(payload_bytes)
        subprocess.run(
            ["ssh-keygen", "-Y", "sign", "-f", str(owner_priv), "-n", owner_authorization.NAMESPACE, str(payload_tmp)],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        sig_text = (self.tmp / "grant_payload.raw.sig").read_text(encoding="ascii")
        grant_json = grants_dir / f"{v2_intent['run_id']}.json"
        grant_json.write_text(
            json.dumps({"payload": base64.b64encode(payload_bytes).decode("ascii"), "signature": sig_text}),
            encoding="utf-8",
        )

        from types import SimpleNamespace
        class _CfgStub:
            base = base_dir
            host_id = "rastisi-prod-01"
            def get(self, key, default=None):
                return {
                    "repository": REPO_SLUG,
                    "trusted_repository_id": str(TRUSTED_REPO_ID),
                    "release_source": "portable_bundle",
                }.get(key, default)
        cfg_stub = _CfgStub()
        # Positive: verified_payload validates Schema v2 Ed25519 signature + numeric repository_id even after slug rename!
        with mock.patch.dict(
            os.environ,
            {
                "RASTISI_OWNER_GRANT_TEST": "1",
                "RASTISI_ALLOW_ROOT_FOR_TESTS": "1",
                "RASTISI_TRUSTED_REPO_ID": str(TRUSTED_REPO_ID),
            },
        ):
            with mock.patch.object(owner_authorization, "host_id", return_value="rastisi-prod-01"):
                res = owner_authorization.verified_payload(cfg_stub, v2_intent["run_id"])
                self.assertEqual(res["schema"], 2)
                self.assertEqual(res["repository_id"], TRUSTED_REPO_ID)
                self.assertEqual(res["receipt_sha256"], meta["receipt_sha256"])

        # Negative: wrong trusted repository_id MUST be rejected!
        class _WrongRepoCfgStub:
            base = base_dir
            host_id = "rastisi-prod-01"
            def get(self, key, default=None):
                return {
                    "repository": REPO_SLUG,
                    "trusted_repository_id": "9999999999",
                    "release_source": "portable_bundle",
                }.get(key, default)
        with mock.patch.dict(
            os.environ,
            {
                "RASTISI_OWNER_GRANT_TEST": "1",
                "RASTISI_ALLOW_ROOT_FOR_TESTS": "1",
            },
        ):
            with mock.patch.object(owner_authorization, "host_id", return_value="rastisi-prod-01"):
                with self.assertRaises(owner_authorization.GrantRefused):
                    owner_authorization.verified_payload(_WrongRepoCfgStub(), v2_intent["run_id"])

    def test_07_windows_laptop_sync_tool_profile_and_secret_redaction(self):
        """Windows portable sync tool: rejects secrets in profile, redacts tokens in logs."""
        root = self.tmp / "RastiSiWin"
        profile_path = rastisi_portable_sync.save_profile(
            root=root,
            server_url="https://ops.rastisi.ir",
            trusted_repo_id=TRUSTED_REPO_ID,
            repo_slug=REPO_SLUG,
        )
        self.assertTrue(profile_path.is_file())
        loaded = rastisi_portable_sync.load_profile(root)
        self.assertEqual(loaded["trusted_repo_id"], TRUSTED_REPO_ID)

        # Inject forbidden secret key into profile -> must fail closed!
        bad_profile = dict(loaded, github_token="ghp_secret1234567890")
        profile_path.write_text(json.dumps(bad_profile), encoding="utf-8")
        with self.assertRaises(rastisi_portable_sync.SyncError):
            rastisi_portable_sync.load_profile(root)

        # Secret redaction check
        leaked = "Authorization: Bearer super_secret_token_999 ghp_abcdefghijklmnopqrstuvwxyz012345"
        sanitized = rastisi_portable_sync.redact_secrets(leaked)
        self.assertNotIn("super_secret_token_999", sanitized)
        self.assertNotIn("ghp_abcdefghijklmnopqrstuvwxyz012345", sanitized)


    def test_08_upload_session_principal_isolation_expiry_invalid_profile_and_legacy_mode(self):
        """P0-06 & P0-07: Cross-principal 403, expired session blocked, invalid profile fails closed, legacy mode works."""
        bundle_path, meta = _build_signed_portable_bundle(self.tmp, priv_key=self.priv_key)
        bundle_bytes = bundle_path.read_bytes()

        # 1. Web user creates a session
        self.client.force_login(self.owner)
        r_init = self.client.post(
            reverse("portal_platform_admin:ops-portable-upload-init"),
            data=json.dumps({
                "filename": bundle_path.name,
                "bundle_sha256": meta["bundle_sha256"],
                "total_size": len(bundle_bytes),
            }),
            content_type="application/json",
            HTTP_HOST="platformadmins.rastisi.localhost",
        )
        self.assertEqual(r_init.status_code, 201)
        session_id = r_init.json()["session_id"]

        # 2. Bearer token MUST NOT read, chunk, or finalize the web user's session (403)
        bearer = {"HTTP_AUTHORIZATION": f"Bearer {self.upload_token}", "HTTP_HOST": "platformadmins.rastisi.localhost"}
        self.assertEqual(
            self.client.get(reverse("portal_platform_admin:ops-portable-upload-status", args=[session_id]), **bearer).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                reverse("portal_platform_admin:ops-portable-upload-chunk", args=[session_id]),
                data=bundle_bytes,
                content_type="application/octet-stream",
                HTTP_X_UPLOAD_OFFSET="0",
                HTTP_X_CHUNK_SHA256=_sha256_bytes(bundle_bytes),
                **bearer,
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(reverse("portal_platform_admin:ops-portable-upload-finalize", args=[session_id]), **bearer).status_code,
            403,
        )

        # 3. Expired session is rejected
        up = PortableBundleUpload.objects.get(session_id=session_id)
        up.expires_at = datetime.now(dt_timezone.utc) - timedelta(minutes=5)
        up.save(update_fields=["expires_at"])
        r_exp = self.client.get(
            reverse("portal_platform_admin:ops-portable-upload-status", args=[session_id]),
            HTTP_HOST="platformadmins.rastisi.localhost",
        )
        self.assertEqual(r_exp.status_code, 400)

        # 4. Invalid RASTISI_RELEASE_SOURCE fails closed (NEVER silently falls back to github_live)
        with override_settings(RASTISI_RELEASE_SOURCE="invalid_profile_typo"):
            with self.assertRaises(portable_intake.PortableIntakeError):
                portable_intake.get_release_source_profile()

        # 5. GitHub-only views & runner jobs are blocked in portable_bundle mode with zero GitHub calls
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("GitHub must never be called")):
            r_disc = self.client.post(
                reverse("portal_platform_admin:ops-releases-discover"),
                HTTP_HOST="platformadmins.rastisi.localhost",
            )
            self.assertEqual(r_disc.status_code, 302)
            j_disc = OpsOperationJob.objects.create(
                job_type=OpsOperationJob.JOB_CI_DISCOVER,
                status=OpsOperationJob.STATUS_QUEUED,
                execution_mode=OpsOperationJob.MODE_PRODUCTION,
                triggered_by=self.owner,
            )
            self._run_next_job(j_disc.pk)
            j_disc.refresh_from_db()
            self.assertEqual(j_disc.status, OpsOperationJob.STATUS_BLOCKED)
            self.assertEqual(j_disc.error_category, "github_disabled_in_portable_mode")

        # 6. Legacy github_live mode still works explicitly
        with mock.patch.dict(os.environ, {"RASTISI_RELEASE_SOURCE": "github_live"}), override_settings(RASTISI_RELEASE_SOURCE="github_live"):
            self.assertEqual(portable_intake.get_release_source_profile(), "github_live")
            self.assertFalse(portable_intake.is_portable_mode())

    def test_distinct_principals_do_not_share_import_jobs(self):
        bundle, meta = _build_signed_portable_bundle(self.tmp, priv_key=self.priv_key)
        raw = bundle.read_bytes()
        jobs = []
        for principal in ("user:1", "token:independent"):
            up = portable_intake.init_or_resume_upload(user=self.owner, principal=principal,
                filename=bundle.name, bundle_sha256=meta["bundle_sha256"], total_size=len(raw))
            path = portable_intake._quarantine_file_path(up)
            self.assertEqual(path.stat().st_mode & 0o777, 0o640)
            up = portable_intake.append_upload_chunk(upload=up, user=self.owner, principal=principal,
                offset=0, chunk_bytes=raw, chunk_sha256=_sha256_bytes(raw))
            _, job = portable_intake.finalize_upload(upload=up, user=self.owner, principal=principal)
            jobs.append(job.pk)
        self.assertNotEqual(*jobs)

    def test_09_real_engine_e2e_upload_worker_stage_backup_restore_owner_auth_activate_health_rollback(self):
        """P0-10 / P0-12 / P0-14 / P0-16: Real end-to-end 15-step lifecycle using official release engine CLI
        (zero manual symlink or st.set_active simulation):
        Upload -> Quarantine -> Worker offline verify -> Candidate -> Ops Worker (gate transport) ->
        remote_client --portable-bundle -> local_gate_ssh -> fake_sudo -> rastisi_gate_local ->
        rastisi_gate -> rastisi_release stage -> Package B + Restore Drill -> SSH Owner Auth v2 ->
        official activate -> active.json & symlink & health status -> replay rejection ->
        build_rollback_owner_intent v2 -> official rollback to legacy -> verified active state."""
        import base64
        import stat
        import sys
        import time

        tests_dir = str(Path(settings.BASE_DIR) / "deploy" / "release" / "tests")
        tools_dir = str(Path(settings.BASE_DIR) / "deploy" / "release")
        for d in (tests_dir, tools_dir):
            if d not in sys.path:
                sys.path.insert(0, d)
        import harness as H
        import owner_authorization as OA
        import portable_bundle as PB
        import rastisi_common as RC
        import rastisi_release as RR

        if 'path' in H._VENV_TEMPLATE and not Path(H._VENV_TEMPLATE['path']).exists():
            H._VENV_TEMPLATE.clear()
        sbx = H.Sandbox()
        self.addCleanup(sbx.close)
        legacy_sha = sbx.cutover(sha=SRC_SHA)
        legacy_id = json.loads((sbx.base / "state" / "active.json").read_text(encoding="utf-8"))["current"]
        sbx._seed_venv()

        # Provision owner SSH key + fake-sudo bridge identical to production sudoers shape
        owner_priv, owner_pub = _generate_ed25519_keypair(sbx.root, "owner-key")
        (sbx.root / "owner-allowed-signers").write_text(
            f"{OA.PRINCIPAL} " + owner_pub.read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        (sbx.root / "owner-grants").mkdir(mode=0o700)
        wrapper = sbx.root / "fake-sudo"
        wrapper.write_text('#!/bin/sh\nexec "%s" "%s" "$@"\n' % (H.PY, H.STUBS / "fake_sudo.py"), encoding="utf-8")
        wrapper.chmod(wrapper.stat().st_mode | stat.S_IXUSR)

        with sbx.conf.open("a", encoding="utf-8") as fh:
            fh.write(
                "\n".join([
                    "release_source = portable_bundle",
                    f"portable_trust_dir = {self.trust_dir}",
                    f"trusted_repository_id = {TRUSTED_REPO_ID}",
                    f"repository = {REPO_SLUG}",
                ]) + "\n"
            )

        gate_env = dict(
            sbx.env,
            GATE=str(H.TOOLS / "rastisi_gate.py"),
            RASTISI_RETRY_DELAY="0.1",
            RASTISI_SSH="%s %s" % (H.PY, H.TOOLS / "local_gate_ssh.py"),
            RASTISI_GATE_SUDO=str(wrapper),
            RASTISI_GATE_PYTHON=H.PY,
            RASTISI_GATE_BRIDGE=str(H.TOOLS / "rastisi_gate_local.py"),
            FAKE_SUDO_BRIDGE=str(H.TOOLS / "rastisi_gate_local.py"),
            FAKE_SUDO_CALLER="tester",
            FAKE_SUDO_LOG=str(sbx.root / "sudo.log"),
            RASTISI_PORTABLE_TRUST_TEST="1",
        )

        # 1. Build a real harness release tarball (with runnable stub manage.py) and package signed portable bundle
        tar_path, tgt_sha, tar_sha256 = H.make_artifact(sbx.root, sha=TGT_SHA, level="NONE")
        mig_path = sbx.root / "mig.json"
        mig_path.write_text(
            json.dumps({"level": "NONE", "from_sha": legacy_sha, "to_sha": tgt_sha, "new_migrations": [], "rollback_safe": True}),
            encoding="utf-8",
        )
        bundle_zip = sbx.root / f"rastisi-{tgt_sha[:12]}-run987654-a1.rastirelease.zip"
        tooling_ver = (Path(settings.BASE_DIR) / "deploy" / "release" / "TOOLING_VERSION").read_text(encoding="utf-8").strip()
        pkg = PB.build_and_package_portable_bundle(
            tar_path=tar_path,
            migration_report_path=mig_path,
            jobs=[
                {"id": 100 + i, "run_id": 987654, "name": n, "status": "completed", "conclusion": "success", "attempt": 1}
                for i, n in enumerate(PB.BASELINE_REQUIRED_CI_JOBS, start=1)
            ],
            required_jobs=list(PB.BASELINE_REQUIRED_CI_JOBS),
            allowed_workflow_paths=[".github/workflows/release-candidate.yml"],
            private_key_path=self.priv_key,
            output_path=bundle_zip,
            repository_id=TRUSTED_REPO_ID,
            repository_slug=REPO_SLUG,
            source_sha=legacy_sha,
            target_sha=tgt_sha,
            tree_sha="0" * 40,
            main_head_sha=tgt_sha,
            main_observed_at="2026-12-30T12:00:00Z",
            source_is_ancestor=True,
            workflow_path=".github/workflows/release-candidate.yml",
            workflow_ref=f"{REPO_SLUG}/.github/workflows/release-candidate.yml@refs/heads/main",
            workflow_sha=tgt_sha,
            run_id=987654,
            run_attempt=1,
            tooling_version_required=tooling_ver,
            key_id="ci-ed25519-2026-01",
            artifact_id=55555,
            policy_epoch=1,
        )
        bundle_bytes = bundle_zip.read_bytes()
        bundle_sha = pkg["bundle_sha256"]

        # 2. Upload -> Quarantine -> Offline Worker Verification -> Candidate Registration (zero GitHub calls)
        client = Client()
        auth_headers = {"HTTP_AUTHORIZATION": f"Bearer {self.upload_token}"}
        r_init = client.post(
            reverse("portal_platform_admin:ops-portable-upload-init"),
            data=json.dumps({
                "filename": bundle_zip.name,
                "total_size": len(bundle_bytes),
                "bundle_sha256": bundle_sha,
            }),
            content_type="application/json",
            **auth_headers,
        )
        self.assertIn(r_init.status_code, (200, 201), r_init.content)
        sid = r_init.json()["session_id"]

        r_chunk = client.post(
            reverse("portal_platform_admin:ops-portable-upload-chunk", kwargs={"session_id": sid}),
            data=bundle_bytes,
            content_type="application/octet-stream",
            HTTP_X_UPLOAD_OFFSET="0",
            HTTP_X_CHUNK_SHA256=_sha256_bytes(bundle_bytes),
            **auth_headers,
        )
        self.assertEqual(r_chunk.status_code, 200, r_chunk.content)

        r_fin = client.post(
            reverse("portal_platform_admin:ops-portable-upload-finalize", kwargs={"session_id": sid}),
            **auth_headers,
        )
        self.assertEqual(r_fin.status_code, 200, r_fin.content)
        import_job_id = r_fin.json()["job_id"]

        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("Zero GitHub calls allowed")):
            self._run_next_job(import_job_id)

        up = PortableBundleUpload.objects.get(session_id=sid)
        self.assertEqual(up.status, PortableBundleUpload.STATUS_VERIFIED)
        cand = up.release_candidate
        self.assertIsNotNone(cand)

        # 3. Queue JOB_RELEASE_STAGE via trigger_release_stage and execute Ops Worker through REAL Gate chain
        state_paths = {
            "mode": "production",
            "is_preview": False,
            "root": sbx.base,
            "release_state_dir": sbx.base / "state",
            "releases_dir": sbx.base / "releases",
            "backup_dir": sbx.base / "backups",
        }
        with mock.patch.object(engine_adapter, "get_state_paths", return_value=state_paths), mock.patch.object(
            engine_adapter,
            "read_system_health",
            return_value={"active_release": {"sha": legacy_sha, "current_release_id": legacy_id}},
        ), mock.patch("urllib.request.urlopen", side_effect=AssertionError("Zero GitHub calls allowed")):
            stage_job = engine_adapter.trigger_release_stage(self.owner, cand)
            self.assertEqual(stage_job.status, OpsOperationJob.STATUS_QUEUED, stage_job.summary)

            with override_settings(
                RASTISI_RELEASE_TRANSPORT="gate",
                RASTISI_GATE_CLIENT=str(H.TOOLS / "remote_client.py"),
                RASTISI_GATE_SHIM=str(H.TOOLS / "local_gate_ssh.py"),
            ), mock.patch.dict(os.environ, gate_env):
                self._run_next_job(stage_job.pk)

        stage_job.refresh_from_db()
        cand.refresh_from_db()
        self.assertEqual(stage_job.status, OpsOperationJob.STATUS_VERIFIED, stage_job.log_text)
        staged_release_id = cand.release_id
        self.assertTrue(RC.RELEASE_ID_RE.fullmatch(staged_release_id), staged_release_id)
        staged_dir = sbx.base / "releases" / staged_release_id
        staged_meta = json.loads((staged_dir / "release.json").read_text(encoding="utf-8"))
        self.assertEqual(staged_meta["release_source"], "portable_bundle")
        self.assertEqual(staged_meta["repository_id"], TRUSTED_REPO_ID)
        self.assertEqual(staged_meta["receipt_sha256"], cand.receipt_sha256)
        self.assertTrue((staged_dir / "portable-bundle.zip").is_file())
        self.assertTrue((staged_dir / "portable-receipt" / "final-receipt.json").is_file())
        self.assertTrue((staged_dir / "portable-receipt" / "final-receipt.sig").is_file())

        # 4. Real Package B Backup + Isolated Restore Drill Evidence
        from test_backup_evidence import BackupEvidenceTests

        bk_fixture = BackupEvidenceTests()
        bk_fixture.setUp()
        self.addCleanup(bk_fixture.doCleanups)
        bk_fixture.write_valid_set(source_sha=legacy_sha)
        with sbx.conf.open("a", encoding="utf-8") as fh:
            fh.write(
                f"backup_mode = restic\n"
                f"backup_record = {bk_fixture.state / 'last_backup.json'}\n"
                f"backup_require_manifest = true\n"
                f"backup_require_restore = true\n"
            )
        evidence = json.loads((bk_fixture.state / "release_evidence.json").read_text(encoding="utf-8"))

        def _sign_v2_grant(run_id, operation, target_rid, *, ev=None, rec_sha=""):
            act_state = json.loads((sbx.base / "state" / "active.json").read_text(encoding="utf-8"))
            t_meta = json.loads((sbx.base / "releases" / target_rid / "release.json").read_text(encoding="utf-8"))
            now_i = int(time.time())
            grant = {
                "schema": 2,
                "repository": REPO_SLUG,
                "repository_id": TRUSTED_REPO_ID,
                "host_id": OA.host_id(),
                "operation": operation,
                "run_id": run_id,
                "release_id": target_rid,
                "source_sha": act_state["sha"],
                "target_sha": t_meta["sha"],
                "artifact_sha256": t_meta.get("artifact_sha256", ""),
                "ci_run_id": "987654" if operation == "activate" else "",
                "ci_run_attempt": 1 if operation == "activate" else 0,
                "receipt_sha256": rec_sha if operation == "activate" else "",
                "policy_epoch": 1 if operation == "activate" else 0,
                "release_source": "portable_bundle",
                "migration_level": "NONE" if operation == "activate" else "",
                "backup_set_id": (ev or {}).get("backup_set_id", ""),
                "manifest_sha256": (ev or {}).get("manifest_sha256", ""),
                "evidence_sha256": (ev or {}).get("evidence_sha256", ""),
                "issued_at": now_i - 5,
                "expires_at": now_i + 600,
            }
            payload_b = json.dumps(grant, sort_keys=True, separators=(",", ":")).encode("utf-8")
            raw_f = sbx.root / f"grant-{run_id}.raw"
            raw_f.write_bytes(payload_b)
            subprocess.run(
                ["/usr/bin/ssh-keygen", "-Y", "sign", "-f", str(owner_priv), "-n", OA.NAMESPACE, str(raw_f)],
                check=True,
                capture_output=True,
            )
            sig_t = Path(str(raw_f) + ".sig").read_text(encoding="ascii")
            (sbx.root / "owner-grants" / f"{run_id}.json").write_text(
                json.dumps({"payload": base64.b64encode(payload_b).decode("ascii"), "signature": sig_t}),
                encoding="utf-8",
            )

        # 5. Official Activate through remote_client -> Gate -> rastisi_release (consuming SSH v2 grant)
        act_run = "20261230T120500Z-" + "ab" * 16
        _sign_v2_grant(act_run, "activate", staged_release_id, ev=evidence, rec_sha=cand.receipt_sha256)
        act_proc = subprocess.run(
            [
                H.PY, str(H.TOOLS / "remote_client.py"), "activate",
                "--release", staged_release_id, "--sha", tgt_sha, "--from-sha", legacy_sha,
                "--owner-ci-run", "987654", "--run", act_run,
            ],
            capture_output=True, text=True, env=gate_env, timeout=240,
        )
        self.assertEqual(act_proc.returncode, 0, act_proc.stdout + act_proc.stderr)
        self.assertIn("RESULT: OK", act_proc.stdout)

        # 6. Verify real active.json, real current symlink, and official status health check
        active_now = json.loads((sbx.base / "state" / "active.json").read_text(encoding="utf-8"))
        self.assertEqual(active_now["current"], staged_release_id)
        self.assertEqual(active_now["sha"], tgt_sha)
        self.assertEqual(active_now["previous"], legacy_id)
        self.assertEqual((sbx.base / "current").resolve(), staged_dir.resolve())
        st_proc = subprocess.run(
            [H.PY, str(H.TOOLS / "remote_client.py"), "status"],
            capture_output=True, text=True, env=gate_env, timeout=60,
        )
        self.assertEqual(st_proc.returncode, 0)
        self.assertEqual(json.loads(st_proc.stdout)["active"]["current"], staged_release_id)

        # Replay of consumed activation grant MUST be rejected
        with mock.patch.dict(os.environ, {"RASTISI_OWNER_GRANT_TEST": "1", "RASTISI_ALLOW_ROOT_FOR_TESTS": "1"}):
            with self.assertRaises(OA.GrantRefused):
                OA.verify_and_consume(
                    RC.Config(sbx.conf), RR.State(RC.Config(sbx.conf)), act_run, "activate", staged_release_id,
                    source_sha=legacy_sha, target_sha=tgt_sha, ci_run_id="987654",
                )

        # 7. P0-16: Derive Schema v2 rollback intent via official build_rollback_owner_intent & execute official Rollback
        rb_run = "20261230T121500Z-" + "cd" * 16
        with mock.patch.object(engine_adapter, "get_state_paths", return_value=state_paths):
            ok_rb, why_rb, rb_intent, _rb_meta = engine_adapter.build_rollback_owner_intent(legacy_id, run_id=rb_run)
        self.assertTrue(ok_rb, why_rb)
        self.assertEqual(rb_intent["operation"], "rollback")
        self.assertEqual(rb_intent["release_source"], "portable_bundle")
        self.assertEqual(rb_intent["repository_id"], str(TRUSTED_REPO_ID))
        self.assertEqual(rb_intent["ci_run_attempt"], "0")
        self.assertEqual(rb_intent["receipt_sha256"], "")
        self.assertEqual(rb_intent["policy_epoch"], "0")

        _sign_v2_grant(rb_run, "rollback", legacy_id)
        rb_proc = subprocess.run(
            [H.PY, str(H.TOOLS / "remote_client.py"), "rollback", "--to", legacy_id, "--run", rb_run],
            capture_output=True, text=True, env=gate_env, timeout=240,
        )
        self.assertEqual(rb_proc.returncode, 0, rb_proc.stdout + rb_proc.stderr)
        self.assertIn("RESULT: OK", rb_proc.stdout)

        # 8. Verify active.json and current symlink are officially restored to the previous legacy release
        rolled_back = json.loads((sbx.base / "state" / "active.json").read_text(encoding="utf-8"))
        self.assertEqual(rolled_back["current"], legacy_id)
        self.assertEqual(rolled_back["sha"], legacy_sha)
        self.assertEqual((sbx.base / "current").resolve(), (sbx.base / "releases" / legacy_id).resolve())

    def test_10_windows_sync_unified_10_step_flow(self):
        """P0-05: Verify Windows launcher local git snapshot into source/main and local bundle verification."""
        # Create a real local git repository on branch main
        remote_repo = self.tmp / "fake_remote_repo"
        remote_repo.mkdir()
        git_env = dict(os.environ, GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="Test", GIT_COMMITTER_EMAIL="t@t")
        subprocess.run(["git", "init", "-b", "main", str(remote_repo)], check=True, capture_output=True, env=git_env)
        (remote_repo / "app.txt").write_text("rastisi-portable-v2\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(remote_repo), "add", "app.txt"], check=True, capture_output=True, env=git_env)
        subprocess.run(["git", "-C", str(remote_repo), "commit", "-m", "init"], check=True, capture_output=True, env=git_env)
        head_sha = subprocess.check_output(["git", "-C", str(remote_repo), "rev-parse", "HEAD"], text=True).strip()

        ws_root = self.tmp / "win_ws"
        layout = rastisi_portable_sync.ensure_layout(ws_root)
        snap = rastisi_portable_sync.sync_local_git_and_snapshot(
            layout=layout,
            clone_url=str(remote_repo),
            target_sha=head_sha,
            github_token="ghp_dummy_token_for_test_1234567890",
        )
        self.assertEqual(snap, layout["source_main"])
        self.assertEqual((snap / "app.txt").read_text(encoding="utf-8"), "rastisi-portable-v2\n")
        self.assertFalse((snap / ".git").exists())

        # Local bundle verification step 8
        bundle_path, meta = _build_signed_portable_bundle(self.tmp, priv_key=self.priv_key)
        ver = rastisi_portable_sync.verify_downloaded_bundle_locally(
            bundle_path=bundle_path,
            expected_repo_id=TRUSTED_REPO_ID,
            expected_target_sha=TGT_SHA,
            expected_run_id=meta["ci_run_id"],
            expected_run_attempt=meta["ci_run_attempt"],
            trust_dir=self.trust_dir,
        )
        self.assertEqual(ver["bundle_sha256"], meta["bundle_sha256"])

    def test_11_p015_config_conflict_and_p016_rollback_v2_validation(self):
        """P0-15/P0-16: Conflicting release source keys fail closed; owner_signer_client validates Schema v2 rollback and rejects legacy-only values."""
        from apps.ops_center.services import owner_signer_client

        # P0-15: Conflicting RASTISI_RELEASE_SOURCE vs RASTISI_RELEASE_SOURCE_PROFILE fails closed
        with override_settings(RASTISI_RELEASE_SOURCE="portable_bundle", RASTISI_RELEASE_SOURCE_PROFILE="github_live"):
            with self.assertRaises(portable_intake.PortableIntakeError):
                portable_intake.get_release_source_profile()

        # P0-16: Schema v2 rollback intent validation & wire conversion
        v2_rb = {
            "operation": "rollback",
            "run_id": "20261230T122000Z-" + "ee" * 16,
            "release_id": "legacy-" + SRC_SHA[:12],
            "source_sha": TGT_SHA,
            "target_sha": SRC_SHA,
            "artifact_sha256": "",
            "ci_run_id": "",
            "migration_level": "",
            "backup_set_id": "",
            "manifest_sha256": "",
            "evidence_sha256": "",
            "repository_id": str(TRUSTED_REPO_ID),
            "ci_run_attempt": "0",
            "receipt_sha256": "",
            "policy_epoch": "0",
            "release_source": "portable_bundle",
        }
        cleaned = owner_signer_client.validate_intent(v2_rb)
        wire = owner_signer_client._wire_intent(cleaned)
        self.assertEqual(wire["repository_id"], TRUSTED_REPO_ID)
        self.assertEqual(wire["ci_run_attempt"], 0)
        self.assertEqual(wire["policy_epoch"], 0)

        # Reject invalid release_source ('github_api' / 'hybrid')
        for bad_src in ("github_api", "hybrid", "invalid"):
            bad = dict(v2_rb, release_source=bad_src)
            with self.assertRaises(owner_signer_client.OwnerSignerRefused):
                owner_signer_client.validate_intent(bad)

        # Reject activation-only fields on Schema v2 rollback
        for bad_patch in ({"ci_run_attempt": "1"}, {"receipt_sha256": "a" * 64}, {"policy_epoch": "1"}):
            bad = dict(v2_rb, **bad_patch)
            with self.assertRaises(owner_signer_client.OwnerSignerRefused):
                owner_signer_client.validate_intent(bad)
