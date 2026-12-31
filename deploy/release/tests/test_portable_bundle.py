#!/usr/bin/env python3
"""Positive and negative security tests for deploy/release/portable_bundle.py."""
from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from unittest import mock
import zipfile
from pathlib import Path

RELEASE_DIR = Path(__file__).resolve().parents[1]
if str(RELEASE_DIR) not in sys.path:
    sys.path.insert(0, str(RELEASE_DIR))

import portable_bundle as PB  # noqa: E402


SHA_SRC = "a" * 40
SHA_TGT = "b" * 40
SHA_TREE = "c" * 40
REPO_ID = 1458492043
REPO_SLUG = "manouchehr94-ux/Rasti_on_server-14050824"
REQUIRED_JOBS = list(PB.BASELINE_REQUIRED_CI_JOBS)


def _make_sample_tar(
    path: Path,
    mig_bytes: bytes,
    *,
    extra_file: bytes = b"print('ok')\n",
    manifest_overrides: dict | None = None,
) -> None:
    lock = b"Django==5.1.1 --hash=sha256:0000\n"
    lock_sha = hashlib.sha256(lock).hexdigest()
    mig_obj = json.loads(mig_bytes.decode("utf-8"))
    manifest = {
        "schema": 1,
        "sha": SHA_TGT,
        "from_sha": SHA_SRC,
        "tree_sha": SHA_TREE,
        "lock_sha256": lock_sha,
        "migration_report": mig_obj,
        "files": {"app/manage.py": hashlib.sha256(extra_file).hexdigest()},
    }
    if manifest_overrides:
        manifest.update(manifest_overrides)
    manifest_bytes = json.dumps(manifest, sort_keys=True).encode("utf-8")
    with tarfile.open(path, "w:gz") as tf:
        for name, data in (
            ("release-manifest.json", manifest_bytes),
            ("requirements.lock", lock),
            ("migration-report.json", mig_bytes),
            ("app/manage.py", extra_file),
        ):
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))


def _make_ed25519_keypair(tmp: Path, name: str = "ci_key") -> tuple[Path, Path]:
    priv = tmp / name
    subprocess.run(
        ["ssh-keygen", "-t", "ed25519", "-N", "", "-f", str(priv), "-q"],
        capture_output=True,
        check=True,
    )
    return priv, Path(str(priv) + ".pub")


class PortableBundleSecurityTests(unittest.TestCase):
    def setUp(self):
        self._env_backup = {
            k: os.environ.get(k)
            for k in ("RASTISI_PORTABLE_TRUST_TEST", "RASTISI_ALLOW_ROOT_FOR_TESTS", "RASTISI_HOST_TOOLING_VERSION")
        }
        os.environ["RASTISI_PORTABLE_TRUST_TEST"] = "1"
        os.environ["RASTISI_ALLOW_ROOT_FOR_TESTS"] = "1"
        os.environ["RASTISI_HOST_TOOLING_VERSION"] = "19-portable-verified-release-bundle"

        self.tmp = Path(tempfile.mkdtemp(prefix="rastisi-pb-test-")).resolve()
        os.chmod(self.tmp, 0o700)
        self.trust_dir = self.tmp / "trust"
        self.trust_dir.mkdir(mode=0o700)

        self.key_id = "ci-ed25519-2026-01"
        self.priv_key, self.pub_key = _make_ed25519_keypair(self.tmp, "ci_signing")
        pub_line = self.pub_key.read_text(encoding="utf-8").strip().split()
        signers = self.trust_dir / PB.ALLOWED_SIGNERS_FILENAME
        signers.write_text(
            f"{PB.signer_principal_for_key(self.key_id)} {pub_line[0]} {pub_line[1]}\n",
            encoding="utf-8",
        )
        os.chmod(signers, 0o600)

        self.now = int(time.time())
        self.policy = {
            "schema_version": 1,
            "policy_id": "rastisi-online-release-policy",
            "policy_version": 1,
            "policy_epoch": 1,
            "trusted_repository_id": REPO_ID,
            "allowed_workflow_paths": [".github/workflows/release-candidate.yml"],
            "allowed_issuer_providers": ["github_actions_env_ed25519"],
            "allowed_key_ids": [self.key_id],
            "revoked_key_ids": [],
            "required_jobs": list(REQUIRED_JOBS),
            "max_receipt_age_seconds": 72 * 3600,
            "max_clock_skew_seconds": 300,
            "trust_snapshot_issued_at": self.now - 3600,
            "trust_snapshot_expires_at": self.now + 86400 * 30,
        }
        self._write_policy(self.policy)

        self.mig_report = {
            "from_sha": SHA_SRC,
            "to_sha": SHA_TGT,
            "level": "ADDITIVE",
            "rollback_safe": True,
            "new_migrations": ["ops_center.0007_portable_bundle_intake"],
        }
        self.mig_path = self.tmp / "migration-report.json"
        self.mig_path.write_text(json.dumps(self.mig_report, sort_keys=True), encoding="utf-8")

        self.tar_path = self.tmp / f"release-{SHA_TGT}.tar.gz"
        _make_sample_tar(self.tar_path, self.mig_path.read_bytes())

        self.jobs = [
            {
                "id": 100 + idx,
                "run_id": 990011,
                "name": name,
                "status": "completed",
                "conclusion": "success",
                "attempt": 1,
            }
            for idx, name in enumerate(REQUIRED_JOBS, start=1)
        ]

    def tearDown(self):
        for k, v in self._env_backup.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def _write_policy(self, policy: dict) -> None:
        p = self.trust_dir / PB.TRUST_POLICY_FILENAME
        p.write_text(json.dumps(policy, sort_keys=True), encoding="utf-8")
        os.chmod(p, 0o600)

    def _build_bundle(self, name: str = "valid.rastirelease.zip", **overrides) -> Path:
        out = self.tmp / name
        repo_slug = overrides.get("repository_slug", REPO_SLUG)
        wf_path = overrides.get("workflow_path", ".github/workflows/release-candidate.yml")
        kwargs = dict(
            tar_path=self.tar_path,
            migration_report_path=self.mig_path,
            jobs=self.jobs,
            required_jobs=REQUIRED_JOBS,
            allowed_workflow_paths=[".github/workflows/release-candidate.yml"],
            private_key_path=self.priv_key,
            output_path=out,
            repository_id=REPO_ID,
            repository_slug=repo_slug,
            source_sha=SHA_SRC,
            target_sha=SHA_TGT,
            tree_sha=SHA_TREE,
            main_head_sha=SHA_TGT,
            main_observed_at="2026-12-30T10:00:00Z",
            source_is_ancestor=True,
            workflow_path=wf_path,
            workflow_ref=f"{repo_slug}/{wf_path}@refs/heads/main",
            workflow_sha=SHA_TGT,
            run_id=990011,
            run_attempt=1,
            artifact_id=778899,
            policy_epoch=1,
            tooling_version_required="19-portable-verified-release-bundle",
            key_id=self.key_id,
            now=self.now,
        )
        kwargs.update(overrides)
        PB.build_and_package_portable_bundle(**kwargs)
        return out

    def test_snapshot_is_single_authoritative_input_even_if_path_replaced(self):
        bundle = self._build_bundle()
        original = bundle.read_bytes()
        validate = PB.validate_receipt_payload
        def replace_path(*args, **kwargs):
            result = validate(*args, **kwargs)
            bundle.unlink()
            bundle.write_bytes(b"not the verified archive")
            return result
        target = self.tmp / "extracted.tar.gz"
        with mock.patch.object(PB, "validate_receipt_payload", side_effect=replace_path):
            result = PB.verify_portable_bundle(bundle, trust_dir=self.trust_dir, extract_tar_to=target)
        self.assertEqual(result["bundle_sha256"], hashlib.sha256(original).hexdigest())
        self.assertEqual(target.read_bytes(), self.tar_path.read_bytes())

    def test_complete_laptop_sync_with_real_signed_bundle_and_protocol(self):
        from tools.portable_release import rastisi_portable_sync as L
        bundle = self._build_bundle()
        outer = self.tmp / "artifact.zip"
        with zipfile.ZipFile(outer, "w") as z:
            z.write(bundle, bundle.name)
        root = self.tmp / "laptop"
        L.save_profile(root, server_url="https://ops.example.test",
                       trusted_repo_id=REPO_ID, repo_slug="old/name", trust_dir=str(self.trust_dir))
        state = {"received": bytearray(), "title": ""}
        sid = "aabbccdd-0000-4000-8000-0123456789ab"
        def http(url, *, method="GET", headers=None, body=None, **kw):
            if url.endswith("/portable/status/"):
                return 200, {"ok": True, "active_sha": SHA_SRC, "release_source_profile": "portable_bundle",
                             "trusted_repo_id": REPO_ID}
            if url.endswith(f"/repositories/{REPO_ID}"):
                return 200, {"id": REPO_ID, "full_name": REPO_SLUG, "private": True}
            if url.endswith("/branches/main"):
                return 200, {"commit": {"sha": SHA_TGT}}
            if url.endswith("/dispatches"):
                inputs = json.loads(body)["inputs"]
                self.assertEqual(inputs["from_sha"], SHA_SRC)
                self.assertTrue(inputs["portable_mode"])
                state["title"] = f"Release candidate {SHA_TGT} request {inputs['request_id']}"
                return 204, {}
            run = {"id": 990011, "head_sha": SHA_TGT, "display_title": state["title"],
                   "head_branch": "main", "event": "workflow_dispatch", "status": "completed",
                   "conclusion": "success", "run_attempt": 1}
            if "/runs?branch=main" in url:
                return 200, {"workflow_runs": [dict(run, display_title="unrelated"), run]}
            if url.endswith("/actions/runs/990011"):
                return 200, run
            if "/actions/runs/990011/artifacts?" in url:
                return 200, {"artifacts": [{"id": 42, "name": f"portable-bundle-{SHA_TGT}", "expired": False}]}
            if url.endswith("/upload/init/"):
                self.assertEqual(json.loads(body)["bundle_sha256"], hashlib.sha256(bundle.read_bytes()).hexdigest())
                return 201, {"ok": True, "session_id": sid, "received_bytes": 0, "chunk_size": 1024}
            if url.endswith("/chunk/"):
                self.assertEqual(int(headers["X-Upload-Offset"]), len(state["received"]))
                self.assertEqual(headers["X-Chunk-Sha256"], hashlib.sha256(body).hexdigest())
                state["received"].extend(body)
                return 200, {"ok": True, "received_bytes": len(state["received"])}
            if url.endswith("/finalize/"):
                self.assertEqual(bytes(state["received"]), bundle.read_bytes())
                return 200, {"ok": True, "session_id": sid, "status": "uploaded"}
            if url.endswith(f"/{sid}/status/"):
                return 200, {"ok": True, "status": "verified", "candidate_id": 17,
                             "candidate_url": "/ops/releases/17/"}
            self.fail(f"unexpected call: {url}")
        with mock.patch.object(L, "_http_json", side_effect=http), \
                mock.patch.object(L, "sync_local_git_and_snapshot") as snapshot, \
                mock.patch.object(L, "download_github_artifact_zip", return_value=outer) as download:
            result = L.sync_latest_release(root=root, upload_token="scoped-test-token",
                                           github_token="test-github-token", trust_dir=self.trust_dir)
        self.assertEqual(result["candidate_url"], "https://ops.example.test/ops/releases/17/")
        self.assertEqual(snapshot.call_args.kwargs["target_sha"], SHA_TGT)
        self.assertEqual(download.call_args.kwargs["artifact_id"], 42)
        self.assertEqual(result["bundle_sha256"], hashlib.sha256(bundle.read_bytes()).hexdigest())

    def _reuse_fixture(self):
        """Real Ed25519 bundle; only GitHub HTTP and server transport are fixtures."""
        from tools.portable_release import rastisi_portable_sync as L
        prefix = "Tests for exactly this commit / "
        extra = ["Static core (compile, tooling tests, shard proof, secret scan, audit)",
                 "Browser regressions (Playwright Ops Center, management modal, and UI shadow)",
                 "Tests (security + owner approval tier, PostgreSQL 16 and Redis)",
                 "Tests (finance tier, PostgreSQL 16 and Redis)"]
        extra += [f"Tests (tenant shard {name}, SQLite)" for name in (
            "tenant_commerce", "tenant_content", "tenant_dashboard", "tenant_storefront_1",
            "tenant_storefront_2", "tenant_storefront_3")]
        self.jobs += [dict(self.jobs[0], id=200 + n, name=prefix + name) for n, name in enumerate(extra)]
        self.assertEqual(len(self.jobs), 22)
        bundle = self._build_bundle()
        outer = self.tmp / "reuse-artifact.zip"
        with zipfile.ZipFile(outer, "w") as z:
            z.write(bundle, bundle.name)
        workflow = {"id": 52, "path": L.RELEASE_WORKFLOW_PATH, "state": "active"}
        run = {"id": 990011, "workflow_id": 52, "path": L.RELEASE_WORKFLOW_PATH,
               "head_sha": SHA_TGT, "head_branch": "main", "event": "workflow_dispatch",
               "repository": {"id": REPO_ID}, "head_repository": {"id": REPO_ID},
               "status": "completed", "conclusion": "success", "run_attempt": 1,
               "display_title": f"Release candidate {SHA_TGT}"}
        jobs = [{**j, "run_attempt": j["attempt"], "head_branch": "main", "head_sha": SHA_TGT,
                 "labels": ["ubuntu-24.04"]} for j in self.jobs]
        jobs.append(dict(jobs[0], id=999, name=L.FINALIZER_JOB))
        identity = {"id": run["id"], "repository_id": REPO_ID, "head_repository_id": REPO_ID,
                    "head_branch": "main", "head_sha": SHA_TGT}
        artifact = {"id": 42, "name": f"portable-bundle-{SHA_TGT}", "expired": False,
                    "size_in_bytes": outer.stat().st_size, "digest": "sha256:" + L.sha256_file(outer),
                    "workflow_run": identity}
        release = dict(artifact, id=778899, name=f"release-{SHA_TGT}")
        payloads = {"workflow": workflow, "runs": {"total_count": 1, "workflow_runs": [run]},
                    "run": run, "jobs": {"total_count": len(jobs), "jobs": jobs},
                    "artifacts": {"total_count": 2, "artifacts": [artifact, release]}}
        def api(path, **kw):
            if path.endswith("/workflows/release-candidate.yml"):
                value = payloads["workflow"]
            elif "/workflows/52/runs?" in path:
                self.assertIn(f"head_sha={SHA_TGT}", path)
                value = payloads["runs"]
            elif path.endswith("/runs/990011"):
                value = payloads["run"]
            elif "/attempts/1/jobs?" in path:
                value = payloads["jobs"]
            elif "/runs/990011/artifacts?" in path:
                value = payloads["artifacts"]
            else:
                self.fail(f"Unexpected API call: {path}")
            return (503, {}) if value is None else (200, value)
        layout = L.ensure_layout(self.tmp / "reuse-laptop")
        kwargs = dict(full_name="renamed/repository", repo_id=REPO_ID, target_sha=SHA_TGT,
                      tree_sha=SHA_TREE, source_sha=SHA_SRC, tooling_version="19-portable-verified-release-bundle",
                      github_token="test-fixture", trust_dir=self.trust_dir, layout=layout)
        return L, bundle, outer, payloads, api, kwargs

    def test_exact_signed_original_release_selected_without_dispatch(self):
        L, bundle, outer, payloads, api, kwargs = self._reuse_fixture()
        with mock.patch.object(L, "github_api_json", side_effect=api) as requests, \
                mock.patch.object(L, "download_github_artifact_zip", return_value=outer):
            before = time.monotonic()
            result = L.find_verified_portable_evidence(**kwargs)
            elapsed = time.monotonic() - before
        self.assertEqual(result["evidence_type"], "reused")
        self.assertEqual(result["bundle_path"].read_bytes(), bundle.read_bytes())
        self.assertEqual(sorted(result["verified"]["receipt"]["jobs"], key=lambda j: j["id"]),
                         sorted(self.jobs, key=lambda j: j["id"]))
        self.assertEqual(result["run_id"], 990011)
        self.assertEqual(result["portable_artifact_id"], 42)
        self.assertEqual(requests.call_count, 7)
        self.assertTrue(all(c.kwargs.get("method", "GET") == "GET" for c in requests.call_args_list))
        print(f"fixture exact signed evidence selection: {elapsed:.3f}s (no real network or CI)")

    def test_reuse_rejects_mismatched_api_and_receipt(self):
        import copy
        L, bundle, outer, payloads, api, kwargs = self._reuse_fixture()
        baseline = copy.deepcopy(payloads)
        cases = [
            ("fork", lambda: payloads["run"]["head_repository"].update(id=9)),
            ("wrong SHA", lambda: payloads["run"].update(head_sha="d" * 40)),
            ("wrong workflow", lambda: payloads["run"].update(path="other.yml")),
            ("manual PR", lambda: payloads["run"].update(event="pull_request")),
            ("partial attempt", lambda: payloads["run"].update(run_attempt=2)),
            ("disabled workflow", lambda: payloads["workflow"].update(state="disabled_manually")),
            ("failed run", lambda: payloads["run"].update(conclusion="failure")),
            ("API unavailable", lambda: payloads.update(jobs=None)),
            ("incomplete page", lambda: payloads["jobs"].update(total_count=100)),
            ("missing job", lambda: (payloads["jobs"]["jobs"].pop(), payloads["jobs"].update(total_count=22))),
            ("skipped job", lambda: payloads["jobs"]["jobs"][0].update(conclusion="skipped")),
            ("cancelled job", lambda: payloads["jobs"]["jobs"][0].update(conclusion="cancelled")),
            ("failed job", lambda: payloads["jobs"]["jobs"][0].update(conclusion="failure")),
            ("wrong job run", lambda: payloads["jobs"]["jobs"][0].update(run_id=123)),
            ("wrong attempt", lambda: payloads["jobs"]["jobs"][0].update(run_attempt=2)),
            ("wrong job id", lambda: payloads["jobs"]["jobs"][0].update(id=777)),
            ("wrong runner", lambda: payloads["jobs"]["jobs"][0].update(labels=["ubuntu-22.04"])),
            ("expired artifact", lambda: payloads["artifacts"]["artifacts"][0].update(expired=True)),
            ("artifact digest mismatch", lambda: payloads["artifacts"]["artifacts"][0].update(digest="sha256:" + "0" * 64)),
            ("wrong original artifact ID", lambda: payloads["artifacts"]["artifacts"][1].update(id=987)),
            ("duplicate artifact", lambda: (payloads["artifacts"]["artifacts"].append(dict(payloads["artifacts"]["artifacts"][0], id=99)), payloads["artifacts"].update(total_count=3))),
            ("wrong title", lambda: payloads["run"].update(display_title="unrelated")),
        ]
        with mock.patch.object(L, "github_api_json", side_effect=api), \
                mock.patch.object(L, "download_github_artifact_zip", return_value=outer):
            for name, mutate in cases:
                with self.subTest(name=name):
                    payloads.clear(); payloads.update(copy.deepcopy(baseline)); mutate()
                    self.assertIsNone(L.find_verified_portable_evidence(**kwargs))
            payloads.clear(); payloads.update(copy.deepcopy(baseline))
            for key, value in [("source_sha", "d" * 40), ("tree_sha", "d" * 40),
                               ("tooling_version", "20-changed"), ("repo_id", REPO_ID+1)]:
                with self.subTest(key=key):
                    self.assertIsNone(L.find_verified_portable_evidence(**dict(kwargs, **{key: value})))
            self._write_policy(dict(self.policy, policy_epoch=2))
            self.assertIsNone(L.find_verified_portable_evidence(**kwargs))
            self._write_policy(dict(self.policy, revoked_key_ids=[self.key_id]))
            self.assertIsNone(L.find_verified_portable_evidence(**kwargs))

    def test_sync_reuse_end_to_end_and_stale_identity_guard(self):
        L, bundle, outer, payloads, api, kwargs = self._reuse_fixture()
        root = kwargs["layout"]["root"]
        L.save_profile(root, server_url="https://ops.example.test", trusted_repo_id=REPO_ID,
                       repo_slug="old/name", trust_dir=str(self.trust_dir))
        server = {"active_sha": SHA_SRC, "release_source_profile": "portable_bundle",
                  "trusted_repo_id": REPO_ID, "tooling_version": kwargs["tooling_version"]}
        github = {"repo_id": REPO_ID, "repo_slug": "renamed/repository", "head_sha": SHA_TGT, "tree_sha": SHA_TREE}
        with mock.patch.object(L, "github_api_json", side_effect=api), \
                mock.patch.object(L, "download_github_artifact_zip", return_value=outer), \
                mock.patch.object(L, "verify_github_repo_and_head", return_value=github), \
                mock.patch.object(L, "fetch_server_status", return_value=server) as status, \
                mock.patch.object(L, "find_or_dispatch_portable_run") as dispatch, \
                mock.patch.object(L, "resumable_upload_bundle", return_value={"session_id": "fixture"}) as upload, \
                mock.patch.object(L, "poll_server_upload_completion", return_value={
                    "candidate_url": "/ops/releases/17/", "candidate_id": 17}):
            result = L.sync_latest_release(root=root, trust_dir=self.trust_dir,
                github_token="fixture", upload_token="fixture", skip_git_snapshot=True)
            self.assertEqual(result["evidence_type"], "reused")
            self.assertEqual(upload.call_args.kwargs["bundle_path"].read_bytes(), bundle.read_bytes())
            dispatch.assert_not_called()
            upload.reset_mock()
            status.side_effect = [server, dict(server, active_sha="d" * 40)]
            with self.assertRaisesRegex(L.SyncError, "changed"):
                L.sync_latest_release(root=root, trust_dir=self.trust_dir,
                    github_token="fixture", upload_token="fixture", skip_git_snapshot=True)
            upload.assert_not_called()
            dispatch.assert_not_called()

    def test_reuse_rejects_artifact_deleted_during_verification(self):
        L, bundle, outer, payloads, api, kwargs = self._reuse_fixture()
        calls = 0
        def changed(path, **kw):
            nonlocal calls
            if "/artifacts?" in path:
                calls += 1
                if calls == 2:
                    payloads["artifacts"]["artifacts"][0]["expired"] = True
            return api(path, **kw)
        with mock.patch.object(L, "github_api_json", side_effect=changed), \
                mock.patch.object(L, "download_github_artifact_zip", return_value=outer):
            self.assertIsNone(L.find_verified_portable_evidence(**kwargs))
        self.assertEqual(list(kwargs["layout"]["bundles"].iterdir()), [])

    def test_force_fresh_ci_bypasses_reuse_discovery(self):
        from tools.portable_release import rastisi_portable_sync as L
        root = self.tmp / "fresh"
        L.save_profile(root, server_url="https://ops.example.test", trusted_repo_id=REPO_ID,
                       repo_slug=REPO_SLUG)
        with mock.patch.object(L, "fetch_server_status", return_value={
                "active_sha": SHA_SRC, "release_source_profile": "portable_bundle", "trusted_repo_id": REPO_ID}), \
                mock.patch.object(L, "verify_github_repo_and_head", return_value={
                    "repo_id": REPO_ID, "repo_slug": REPO_SLUG, "head_sha": SHA_TGT, "tree_sha": SHA_TREE}), \
                mock.patch.object(L, "find_verified_portable_evidence") as reuse, \
                mock.patch.object(L, "find_or_dispatch_portable_run", side_effect=L.SyncError("fresh FULL marker")) as dispatch:
            with self.assertRaisesRegex(L.SyncError, "fresh FULL marker"):
                L.sync_latest_release(root=root, trust_dir=self.trust_dir, github_token="fixture",
                                      upload_token="fixture", skip_git_snapshot=True, fresh_ci=True)
            reuse.assert_not_called()
            dispatch.assert_called_once()

    def test_duplicate_api_keys_fail_closed(self):
        from tools.portable_release import rastisi_portable_sync as L
        with self.assertRaisesRegex(L.SyncError, "Duplicate JSON key"):
            json.loads('{"total_count":2,"total_count":1}', object_pairs_hook=L._unique_json_object)

    def _run_package_cli(self, required_jobs):
        out = self.tmp / "cli.rastirelease.zip"
        jobs_file = self.tmp / "jobs.json"
        jobs_file.write_text(json.dumps(self.jobs), encoding="utf-8")
        # Exercise the process with the same options the live CI finalizer passes.
        args = [
            sys.executable, str(RELEASE_DIR / "portable_bundle.py"), "package",
            "--tar", str(self.tar_path),
            "--migration-report", str(self.mig_path),
            "--jobs-json", str(jobs_file),
            "--required-jobs", required_jobs,
            "--policy-epoch", "1", "--artifact-id", "778899",
            "--signing-key", str(self.priv_key), "--output", str(out),
            "--repo-id", str(REPO_ID), "--repo-slug", REPO_SLUG,
            "--source-sha", SHA_SRC, "--target-sha", SHA_TGT,
            "--tree-sha", SHA_TREE, "--main-head-sha", SHA_TGT,
            "--main-observed-at", "2026-12-30T10:00:00Z",
            "--source-is-ancestor", "true",
            "--workflow-ref", f"{REPO_SLUG}/.github/workflows/release-candidate.yml@refs/heads/main",
            "--workflow-sha", SHA_TGT, "--run-id", "990011",
            "--run-attempt", "1",
            "--tooling-version", "19-portable-verified-release-bundle",
            "--key-id", self.key_id, "--request-id", "",
        ]
        return subprocess.run(args, capture_output=True, text=True, timeout=30), out

    def test_ci_package_cli_accepts_real_finalizer_options_and_default_policy(self):
        proc, out = self._run_package_cli("")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = PB.verify_portable_bundle(out, trust_dir=self.trust_dir)
        self.assertEqual(result["receipt"]["artifact_id"], 778899)
        self.assertEqual(result["receipt"]["policy_epoch"], 1)

    def test_ci_package_cli_preserves_exact_job_names_with_commas(self):
        proc, out = self._run_package_cli(json.dumps(REQUIRED_JOBS))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(PB.verify_portable_bundle(out, trust_dir=self.trust_dir)["ok"])

    def test_ci_package_cli_refuses_malformed_or_incomplete_policy(self):
        for policy in ("not json", "[]", json.dumps(REQUIRED_JOBS[:2]),
                       json.dumps(REQUIRED_JOBS + [REQUIRED_JOBS[0]])):
            with self.subTest(policy=policy):
                proc, out = self._run_package_cli(policy)
                self.assertNotEqual(proc.returncode, 0)
                self.assertFalse(out.exists())

    def test_valid_signed_bundle_verifies_and_extracts_tar(self):
        bundle = self._build_bundle()
        extracted = self.tmp / "out.tar.gz"
        res = PB.verify_portable_bundle(
            bundle,
            trust_dir=self.trust_dir,
            expected_source_sha=SHA_SRC,
            expected_target_sha=SHA_TGT,
            now=self.now + 60,
            extract_tar_to=extracted,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["receipt"]["repository_id"], REPO_ID)
        self.assertTrue(extracted.is_file())
        self.assertEqual(PB.sha256_file(extracted), res["receipt"]["artifact_sha256"])

    def test_repo_rename_with_same_numeric_id_is_accepted(self):
        bundle = self._build_bundle(
            "renamed.rastirelease.zip",
            repository_slug="manouchehr94-ux/RastiSi-Private-Renamed",
        )
        res = PB.verify_portable_bundle(bundle, trust_dir=self.trust_dir, now=self.now + 30)
        self.assertTrue(res["ok"])
        self.assertEqual(res["receipt"]["repository_id"], REPO_ID)

    def test_wrong_repo_id_with_same_slug_is_rejected(self):
        bundle = self._build_bundle("wrong_repo.rastirelease.zip", repository_id=999999999, skip_pre_sign_validation=True)
        with self.assertRaisesRegex(PB.PortableBundleRefused, "repository_id"):
            PB.verify_portable_bundle(bundle, trust_dir=self.trust_dir, now=self.now + 30)

    def test_two_job_policy_is_rejected(self):
        weak_policy = dict(self.policy)
        weak_policy["required_jobs"] = REQUIRED_JOBS[:2]
        self._write_policy(weak_policy)
        bundle = self._build_bundle()
        with self.assertRaisesRegex(PB.PortableBundleRefused, "mandatory CI Policy Gate jobs"):
            PB.verify_portable_bundle(bundle, trust_dir=self.trust_dir, now=self.now + 30)

    def test_main_head_sha_mismatch_is_rejected(self):
        bundle = self._build_bundle(
            "bad_main_head.rastirelease.zip",
            main_head_sha="e" * 40,
            skip_pre_sign_validation=True,
        )
        with self.assertRaisesRegex(PB.PortableBundleRefused, "main_head_sha"):
            PB.verify_portable_bundle(bundle, trust_dir=self.trust_dir, now=self.now + 30)

    def test_workflow_ref_and_workflow_sha_mismatch_rejected(self):
        b1 = self._build_bundle(
            "bad_wf_ref.rastirelease.zip",
            workflow_ref="evil/repo/.github/workflows/other.yml@refs/heads/evil",
            skip_pre_sign_validation=True,
        )
        with self.assertRaisesRegex(PB.PortableBundleRefused, "workflow_ref"):
            PB.verify_portable_bundle(b1, trust_dir=self.trust_dir, now=self.now + 30)

        b2 = self._build_bundle(
            "bad_wf_sha.rastirelease.zip",
            workflow_sha="f" * 40,
            skip_pre_sign_validation=True,
        )
        with self.assertRaisesRegex(PB.PortableBundleRefused, "workflow_sha"):
            PB.verify_portable_bundle(b2, trust_dir=self.trust_dir, now=self.now + 30)

    def test_key_id_spoofing_with_different_allowed_key_rejected(self):
        priv_b, pub_b = _make_ed25519_keypair(self.tmp, "ci_key_b")
        pub_b_parts = pub_b.read_text(encoding="utf-8").strip().split()
        signers = self.trust_dir / PB.ALLOWED_SIGNERS_FILENAME
        existing = signers.read_text(encoding="utf-8")
        signers.write_text(
            existing + f"{PB.signer_principal_for_key('ci-ed25519-2026-02')} {pub_b_parts[0]} {pub_b_parts[1]}\n",
            encoding="utf-8",
        )
        os.chmod(signers, 0o600)
        pol = dict(self.policy)
        pol["allowed_key_ids"] = [self.key_id, "ci-ed25519-2026-02"]
        self._write_policy(pol)

        # Sign with key B while claiming key_id A -> MUST fail!
        spoofed = self._build_bundle(
            "spoofed_key_id.rastirelease.zip",
            private_key_path=priv_b,
            key_id=self.key_id,
        )
        with self.assertRaisesRegex(PB.PortableBundleRefused, "signature is invalid or untrusted"):
            PB.verify_portable_bundle(spoofed, trust_dir=self.trust_dir, now=self.now + 30)

    def test_policy_epoch_downgrade_rejected(self):
        pol = dict(self.policy)
        pol["policy_epoch"] = 3
        self._write_policy(pol)
        bundle = self._build_bundle("old_epoch.rastirelease.zip", policy_epoch=2)
        with self.assertRaisesRegex(PB.PortableBundleRefused, "policy_epoch"):
            PB.verify_portable_bundle(bundle, trust_dir=self.trust_dir, now=self.now + 30)

    def test_tooling_version_too_high_rejected(self):
        bundle = self._build_bundle(
            "future_tooling.rastirelease.zip",
            tooling_version_required="99-future-tooling",
        )
        with self.assertRaisesRegex(PB.PortableBundleRefused, "requires host tooling >= 99"):
            PB.verify_portable_bundle(bundle, trust_dir=self.trust_dir, now=self.now + 30)

    def test_job_run_id_mismatch_rejected(self):
        bad_jobs = [dict(j) for j in self.jobs]
        bad_jobs[0]["run_id"] = 123456
        bundle = self._build_bundle("bad_job_run_id.rastirelease.zip", jobs=bad_jobs, skip_pre_sign_validation=True)
        with self.assertRaisesRegex(PB.PortableBundleRefused, "run_id mismatch"):
            PB.verify_portable_bundle(bundle, trust_dir=self.trust_dir, now=self.now + 30)

    def test_inner_manifest_mismatch_rejected(self):
        bad_tar = self.tmp / "bad_manifest.tar.gz"
        _make_sample_tar(bad_tar, self.mig_path.read_bytes(), manifest_overrides={"tree_sha": "e" * 40})
        bundle = self._build_bundle("bad_inner_manifest.rastirelease.zip", tar_path=bad_tar)
        with self.assertRaisesRegex(PB.PortableBundleRefused, "tree_sha"):
            PB.verify_portable_bundle(bundle, trust_dir=self.trust_dir, now=self.now + 30)

    def test_unimplemented_external_oidc_kms_provider_rejected(self):
        pol = dict(self.policy)
        pol["allowed_issuer_providers"] = ["external_oidc_kms_ed25519"]
        self._write_policy(pol)
        bundle = self._build_bundle()
        with self.assertRaisesRegex(PB.PortableBundleRefused, "forbidden or unsupported issuer provider"):
            PB.verify_portable_bundle(bundle, trust_dir=self.trust_dir, now=self.now + 30)

    def test_untrusted_signing_key_rejected(self):
        rogue_priv, _ = _make_ed25519_keypair(self.tmp, "rogue_key")
        bundle = self._build_bundle("rogue.rastirelease.zip", private_key_path=rogue_priv)
        with self.assertRaisesRegex(PB.PortableBundleRefused, "signature is invalid or untrusted"):
            PB.verify_portable_bundle(bundle, trust_dir=self.trust_dir, now=self.now + 30)

    def test_revoked_key_id_rejected(self):
        bundle = self._build_bundle()
        revoked_policy = dict(self.policy)
        revoked_policy["revoked_key_ids"] = [self.key_id]
        self._write_policy(revoked_policy)
        with self.assertRaisesRegex(PB.PortableBundleRefused, "revoked"):
            PB.verify_portable_bundle(bundle, trust_dir=self.trust_dir, now=self.now + 30)

    def test_tampered_tarball_rejected(self):
        bundle = self._build_bundle()
        tampered = self.tmp / "tampered.rastirelease.zip"
        with zipfile.ZipFile(bundle, "r") as zin, zipfile.ZipFile(tampered, "w") as zout:
            for info in zin.infolist():
                data = zin.read(info.filename)
                if info.filename == "release.tar.gz":
                    data = data[:-1] + bytes([data[-1] ^ 0xFF])
                zout.writestr(info.filename, data)
        with self.assertRaisesRegex(PB.PortableBundleRefused, "SHA-256"):
            PB.verify_portable_bundle(tampered, trust_dir=self.trust_dir, now=self.now + 30)

    def test_extra_file_and_zip_slip_and_key_inside_bundle_rejected(self):
        bundle = self._build_bundle()
        with_extra = self.tmp / "extra.rastirelease.zip"
        with zipfile.ZipFile(bundle, "r") as zin, zipfile.ZipFile(with_extra, "w") as zout:
            for info in zin.infolist():
                zout.writestr(info.filename, zin.read(info.filename))
            zout.writestr("ci_receipt_allowed_signers", b"fake-key")
        with self.assertRaisesRegex(PB.PortableBundleRefused, "must contain exactly 4 files"):
            PB.verify_portable_bundle(with_extra, trust_dir=self.trust_dir, now=self.now + 30)

    def test_missing_or_failed_or_wrong_attempt_ci_job_rejected(self):
        b_missing = self._build_bundle("missing_job.rastirelease.zip", jobs=self.jobs[:-1], skip_pre_sign_validation=True)
        with self.assertRaisesRegex(PB.PortableBundleRefused, "required CI jobs missing"):
            PB.verify_portable_bundle(b_missing, trust_dir=self.trust_dir, now=self.now + 30)

        failed_jobs = [dict(j) for j in self.jobs]
        failed_jobs[-1]["conclusion"] = "failure"
        b_failed = self._build_bundle("failed_job.rastirelease.zip", jobs=failed_jobs, skip_pre_sign_validation=True)
        with self.assertRaisesRegex(PB.PortableBundleRefused, "did not succeed"):
            PB.verify_portable_bundle(b_failed, trust_dir=self.trust_dir, now=self.now + 30)

        wrong_attempt_jobs = [dict(j) for j in self.jobs]
        wrong_attempt_jobs[0]["attempt"] = 2
        b_attempt = self._build_bundle("wrong_attempt.rastirelease.zip", jobs=wrong_attempt_jobs, skip_pre_sign_validation=True)
        with self.assertRaisesRegex(PB.PortableBundleRefused, "attempt mismatch"):
            PB.verify_portable_bundle(b_attempt, trust_dir=self.trust_dir, now=self.now + 30)

    def test_hmac_or_laptop_issuer_provider_rejected(self):
        for bad_provider in ("hmac", "laptop", "unsigned"):
            b = self._build_bundle(f"{bad_provider}.rastirelease.zip", issuer_provider=bad_provider, skip_pre_sign_validation=True)
            with self.assertRaisesRegex(PB.PortableBundleRefused, "issuer_provider"):
                PB.verify_portable_bundle(b, trust_dir=self.trust_dir, now=self.now + 30)

    def test_expired_receipt_and_expired_trust_snapshot_rejected(self):
        bundle = self._build_bundle(ttl_seconds=3600)
        with self.assertRaisesRegex(PB.PortableBundleRefused, "expired"):
            PB.verify_portable_bundle(bundle, trust_dir=self.trust_dir, now=self.now + 7200)

        expired_policy = dict(self.policy)
        expired_policy["trust_snapshot_expires_at"] = self.now - 10
        self._write_policy(expired_policy)
        with self.assertRaisesRegex(PB.PortableBundleRefused, "trust snapshot has expired"):
            PB.verify_portable_bundle(bundle, trust_dir=self.trust_dir, now=self.now + 10)

    def test_non_ancestor_source_rejected(self):
        bundle = self._build_bundle("non_ancestor.rastirelease.zip", source_is_ancestor=False, skip_pre_sign_validation=True)
        with self.assertRaisesRegex(PB.PortableBundleRefused, "ancestor"):
            PB.verify_portable_bundle(bundle, trust_dir=self.trust_dir, now=self.now + 30)

    def test_review_or_destructive_migration_rejected(self):
        bad_mig = dict(self.mig_report, level="REVIEW", rollback_safe=False)
        bad_mig_path = self.tmp / "bad_mig.json"
        bad_mig_path.write_text(json.dumps(bad_mig, sort_keys=True), encoding="utf-8")
        bad_tar = self.tmp / "bad_mig.tar.gz"
        _make_sample_tar(bad_tar, bad_mig_path.read_bytes())
        bundle = self._build_bundle(
            "review_mig.rastirelease.zip",
            tar_path=bad_tar,
            migration_report_path=bad_mig_path,
            skip_pre_sign_validation=True,
        )
        with self.assertRaisesRegex(PB.PortableBundleRefused, "migration_level"):
            PB.verify_portable_bundle(bundle, trust_dir=self.trust_dir, now=self.now + 30)

    def test_duplicate_json_key_in_receipt_rejected(self):
        raw = b'{"schema_version":1,"schema_version":1}'
        with self.assertRaisesRegex(PB.PortableBundleRefused, "duplicate JSON key"):
            PB.loads_strict_json(raw, max_bytes=4096, label="test")


if __name__ == "__main__":
    unittest.main()
