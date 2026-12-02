"""Verify the intake rejects content drift even when its manifest is recomputed."""

import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest

import harness

sys.path.insert(0, str(harness.TOOLS))
import verify_ci_artifact as V


class ArtifactIntakeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        (self.repo / "manage.py").write_text("# original\n")
        self.git("add", "manage.py")
        self.commit("base")
        self.source = self.git("rev-parse", "HEAD")
        (self.repo / "requirements.txt").write_text("# sample\n")
        self.git("add", "requirements.txt")
        self.commit("target")
        self.target = self.git("rev-parse", "HEAD")
        self.tree = self.git("rev-parse", "HEAD^{tree}")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], text=True).strip()

    def commit(self, msg):
        self.git("-c", "user.name=Artifact test", "-c", "user.email=artifact@example.test", "commit", "-qm", msg)

    def archive(self, *, change_app=False, change_guard=False, with_wheel=False):
        pkg = self.root / "package"
        pkg.mkdir()
        app = pkg / "app"
        app.mkdir()
        V.build_release.export_tree(self.repo, self.target, app)
        if change_app:
            (app / "manage.py").write_text("# drift\n")
        (pkg / "wheelhouse").mkdir()
        lock = "# test only\n"
        if with_wheel:
            wheel = pkg / "wheelhouse" / "sample-1.0-py3-none-any.whl"
            wheel.write_bytes(b"synthetic wheel")
            lock = "sample==1.0 --hash=sha256:" + V.C.sha256_file(wheel) + "\n"
        (pkg / "requirements.lock").write_text(lock)
        report = V.migration_guard.analyze_range(self.repo, self.source, self.target)
        if change_guard:
            report["level"] = "REVIEW"
        hashes = V.file_hashes(pkg)
        (pkg / "release-manifest.json").write_text(json.dumps({
            "schema": 1, "sha": self.target, "from_sha": self.source, "tree_sha": self.tree,
            "platform": "linux_x86_64", "python": "3.12", "migration_report": report,
            "files": hashes, "lock_sha256": hashes["requirements.lock"],
        }))
        archive = self.root / "artifact.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            for path in sorted(pkg.iterdir()):
                tar.add(path, arcname=path.name)
        return archive

    def verify(self, archive):
        return V.verify(self.repo, archive, self.target, self.source, V.C.sha256_file(archive))

    def test_exact_package_and_digest(self):
        archive = self.archive()
        result = self.verify(archive)
        self.assertEqual(result["artifact_sha256"], V.C.sha256_file(archive))
        self.assertEqual(result["tree_sha"], self.tree)
        with self.assertRaisesRegex(ValueError, "checksum"):
            V.verify(self.repo, archive, self.target, self.source, "0" * 64)

    def test_exports_only_exact_wheelhouse_and_proof(self):
        archive = self.archive(with_wheel=True)
        dest = self.root / "dependencies"
        proof = V.verify(self.repo, archive, self.target, self.source, V.C.sha256_file(archive), dependencies=dest)
        self.assertEqual(sorted(p.name for p in dest.iterdir()), ["exact-artifact.json", "requirements.lock", "wheelhouse"])
        self.assertEqual(proof["lock_file_sha256"], V.C.sha256_file(dest / "requirements.lock"))
        self.assertEqual(proof, json.loads((dest / "exact-artifact.json").read_text()))

    def test_modified_app_with_matching_manifest_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Git production export"):
            self.verify(self.archive(change_app=True))

    def test_modified_guard_with_matching_manifest_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "official Guard"):
            self.verify(self.archive(change_guard=True))
