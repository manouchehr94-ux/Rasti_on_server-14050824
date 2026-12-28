import copy
import hashlib
import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import Mock
import urllib.error
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fetch_offline_cloud_candidate as c


class FakeAPI:
    def __init__(self, base, run, jobs, artifact, zip_path):
        self.base = base
        self.run = run
        self.jobs = jobs
        self.artifact = artifact
        self.zip_path = zip_path
        self.main = run["head_sha"]
        self.downloaded = False

    def get(self, path):
        if path.endswith("/branches/main"):
            return {"commit": {"sha": self.main}}
        if path.endswith("/jobs?per_page=100"):
            return {"total_count": len(self.jobs), "jobs": self.jobs}
        if path.endswith("/artifacts?per_page=100"):
            return {"total_count": 1, "artifacts": [self.artifact]}
        if path.endswith("/actions/runs/99"):
            return self.run
        raise AssertionError(path)

    def download(self, path, dest):
        self.assert_path = path
        self.downloaded = True
        dest.write_bytes(self.zip_path.read_bytes())


class CloudCandidateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = "a" * 40
        self.target = "b" * 40
        self.repo = "owner/repo"
        self.archive = self.root / f"rastisi-{self.target[:12]}.tar.gz"
        manifest = {
            "schema": 1, "platform": "linux_x86_64", "python": "3.12",
            "sha": self.target, "from_sha": self.source, "tree_sha": "c" * 40,
            "lock_sha256": "d" * 64,
            "migration_report": {"level": "DESTRUCTIVE", "rollback_safe": False,
                                 "from_sha": self.source, "to_sha": self.target},
        }
        raw = json.dumps(manifest).encode()
        with tarfile.open(self.archive, "w:gz") as t:
            entry = tarfile.TarInfo("release-manifest.json")
            entry.size = len(raw)
            t.addfile(entry, io.BytesIO(raw))
        self.env = {"GITHUB_SHA": self.target, "GITHUB_REF": "refs/heads/main",
                    "GITHUB_REPOSITORY": self.repo, "REPOSITORY_ID": "7",
                    "GITHUB_RUN_ID": "99", "GITHUB_RUN_ATTEMPT": "2"}
        self.evidence = {**c.manifest_identity(self.archive),
                         "artifact_sha256": c.sha256(self.archive)}
        self.record = c.create_record(self.archive, self.evidence, self.env)
        self.zip_path = self.root / "artifact.zip"
        self.run = {"id": 99, "run_attempt": 2, "repository": {"id": 7, "full_name": self.repo},
                    "head_repository": {"id": 7}, "path": c.WORKFLOW_PATH,
                    "name": c.WORKFLOW, "display_title": f"{c.WORKFLOW} {self.target}",
                    "head_sha": self.target, "head_branch": "main",
                    "event": "workflow_dispatch", "status": "completed", "conclusion": "success"}
        self.jobs = [{"name": n, "status": "completed", "conclusion": "success",
                      "run_id": 99, "run_attempt": 2} for n in c.REQUIRED_JOBS]
        self.artifact = {"id": 123, "name": f"offline-cloud-release-{self.target}-2",
                         "expired": False, "workflow_run": {"id": 99, "head_sha": self.target}}
        self.write_zip()
        self.api = FakeAPI("/repos/" + self.repo, self.run, self.jobs, self.artifact, self.zip_path)
        self.active = self.root / "active.json"
        self.active.write_text(json.dumps({"sha": self.source}))
        self.out = self.root / "out"

    def write_zip(self, extra=None):
        with zipfile.ZipFile(self.zip_path, "w") as z:
            z.writestr("candidate.json", json.dumps(self.record))
            z.write(self.archive, self.archive.name)
            if extra:
                z.writestr(extra, "unexpected")
        self.artifact.update(size_in_bytes=self.zip_path.stat().st_size,
                             digest="sha256:" + c.sha256(self.zip_path))

    def fetch(self):
        return c.fetch(self.api, self.repo, 99, self.source, self.target, self.out, self.active)

    def refused(self, message):
        with self.assertRaisesRegex(ValueError, message):
            self.fetch()
        self.assertFalse(self.out.exists())

    def test_exact_package_only(self):
        result = self.fetch()
        self.assertEqual(c.sha256(self.out / self.archive.name), self.evidence["artifact_sha256"])
        self.assertEqual(result["artifact_ci_ref"], "https://github.com/owner/repo/actions/runs/99/attempts/2")
        self.assertEqual(result["migration_level"], "DESTRUCTIVE")
        self.assertEqual({p.name for p in self.out.iterdir()}, {"candidate.json", self.archive.name})

    def test_exact_run_name_returned_by_live_api(self):
        self.run["name"] = f"{c.WORKFLOW} {self.target}"
        result = self.fetch()
        self.assertEqual(result["sha"], self.target)
        self.assertTrue(self.api.downloaded)

    def test_unrelated_or_wrong_sha_run_name_refused(self):
        for name in ("Other workflow", f"{c.WORKFLOW} {'e' * 40}",
                     f"{c.WORKFLOW} {self.target} extra"):
            with self.subTest(name=name):
                self.run["name"] = name
                self.refused("not a successful")
                self.assertFalse(self.api.downloaded)

    def test_exact_run_name_does_not_override_wrong_identity(self):
        self.run["name"] = f"{c.WORKFLOW} {self.target}"
        for key, value in (("path", ".github/workflows/ci.yml"),
                           ("display_title", c.WORKFLOW),
                           ("head_sha", "e" * 40),
                           ("head_branch", "feature"),
                           ("event", "push"),
                           ("conclusion", "failure")):
            with self.subTest(key=key):
                original = self.run[key]
                self.run[key] = value
                self.refused("not a successful")
                self.assertFalse(self.api.downloaded)
                self.run[key] = original

    def test_failed_or_pending_workflow(self):
        for status, conclusion in [("completed", "failure"), ("in_progress", None)]:
            self.run.update(status=status, conclusion=conclusion)
            self.refused("not a successful")
        self.assertFalse(self.api.downloaded)

    def test_skipped_required_rehearsal(self):
        self.jobs[-1]["conclusion"] = "skipped"
        self.refused("required exact CI job")

    def test_wrong_workflow(self):
        self.run["path"] = ".github/workflows/ci.yml"
        self.refused("not a successful")

    def test_stale_main(self):
        self.api.main = "e" * 40
        self.refused("main moved")

    def test_wrong_production_source(self):
        self.active.write_text(json.dumps({"sha": "e" * 40}))
        self.refused("production source changed")

    def test_prior_attempt_artifact(self):
        self.artifact["name"] = f"offline-cloud-release-{self.target}-1"
        self.refused("exact attempt")

    def test_expired_artifact(self):
        self.artifact["expired"] = True
        self.refused("invalid artifact")

    def test_wrong_zip_digest(self):
        self.artifact["digest"] = "sha256:" + "f" * 64
        self.refused("ZIP digest")

    def test_wrong_record_binding(self):
        self.record["from_sha"] = "e" * 40
        self.write_zip()
        self.refused("record identity mismatch")

    def test_wrong_package_digest(self):
        self.record["artifact_sha256"] = "e" * 64
        self.write_zip()
        self.refused("tarball digest")

    def test_wrong_manifest_hash(self):
        self.record["manifest_sha256"] = "e" * 64
        self.write_zip()
        self.refused("manifest differs")

    def test_unexpected_member(self):
        self.write_zip("../unexpected")
        self.refused("unexpected or duplicate")

    def test_no_overwrite(self):
        self.out.mkdir()
        (self.out / "untouched").write_text("keep")
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.fetch()
        self.assertEqual((self.out / "untouched").read_text(), "keep")

    def test_artifact_redirect_does_not_forward_token(self):
        client = c.GitHub("test-read-only-value")
        client.opener = Mock()
        redirect = urllib.error.HTTPError(
            "https://api.github.com/repos/owner/repo/actions/artifacts/123/zip",
            302, "redirect", {"Location": "https://owned.blob.core.windows.net/signed"}, None)
        response = io.BytesIO(b"payload")
        client.opener.open.side_effect = [redirect, response]
        dest = self.root / "download.zip"
        client.download("/repos/owner/repo/actions/artifacts/123/zip", dest)
        requests = [call.args[0] for call in client.opener.open.call_args_list]
        self.assertIsNotNone(requests[0].get_header("Authorization"))
        self.assertIsNone(requests[1].get_header("Authorization"))
        self.assertEqual(dest.read_bytes(), b"payload")

    def test_artifact_redirect_refuses_untrusted_host(self):
        client = c.GitHub("test-read-only-value")
        client.opener = Mock()
        client.opener.open.side_effect = urllib.error.HTTPError(
            "https://api.github.com/repos/owner/repo/actions/artifacts/123/zip",
            302, "redirect", {"Location": "https://evil.example/signed"}, None)
        with self.assertRaisesRegex(ValueError, "untrusted artifact storage"):
            client.download("/repos/owner/repo/actions/artifacts/123/zip", self.root / "bad.zip")
        self.assertEqual(client.opener.open.call_count, 1)
        self.assertFalse((self.root / "bad.zip").exists())

    def test_record_refuses_mismatched_ci(self):
        evidence = copy.deepcopy(self.evidence)
        evidence["lock_sha256"] = "e" * 64
        with self.assertRaisesRegex(ValueError, "differs from exact CI"):
            c.create_record(self.archive, evidence, self.env)

    def test_record_refuses_nonmain(self):
        env = dict(self.env, GITHUB_REF="refs/heads/feature")
        with self.assertRaisesRegex(ValueError, "dispatch commit on main"):
            c.create_record(self.archive, self.evidence, env)


if __name__ == "__main__":
    unittest.main()
