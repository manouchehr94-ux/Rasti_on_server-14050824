"""Unit tests for same-SHA release-manifest.json integrity & preflight ordering (F01, F02)."""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parent.parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import rastisi_common as C  # noqa: E402
import rastisi_release as R  # noqa: E402


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _build_staged_release_dir(
    root: Path,
    release_id: str,
    sha: str,
    *,
    artifact_sha256: str = "a" * 64,
    extra_files: dict[str, bytes] | None = None,
    include_wheelhouse_manifest_entry: bool = True,
) -> tuple[Path, dict]:
    rel_dir = root / release_id
    (rel_dir / "app").mkdir(parents=True, exist_ok=True)
    files_map: dict[str, bytes] = {
        "app/manage.py": b"#!/usr/bin/env python3\nprint('ok')\n",
        "requirements.lock": b"Django==5.2.0\n",
    }
    if extra_files:
        files_map.update(extra_files)
    manifest_files: dict[str, str] = {}
    for rel, content in files_map.items():
        fp = rel_dir / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_bytes(content)
        manifest_files[rel] = _sha256_bytes(content)
    if include_wheelhouse_manifest_entry:
        # Mirrors build_release.py + stage_locked(): wheelhouse/* is listed in release-manifest.json
        # at build time and removed during staging after the venv is built.
        manifest_files["wheelhouse/django-5.2.0-py3-none-any.whl"] = "b" * 64

    manifest = {
        "schema": 1,
        "sha": sha,
        "files": manifest_files,
        "migration_report": {"level": "NONE", "new_migrations": [], "rollback_safe": True},
    }
    (rel_dir / "release-manifest.json").write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
    meta = {
        "schema": 1,
        "id": release_id,
        "sha": sha,
        "artifact_sha256": artifact_sha256,
        "manifest_sha256": C.sha256_file(rel_dir / "release-manifest.json"),
        "kind": "release",
        "migration_report": manifest["migration_report"],
    }
    (rel_dir / "release.json").write_text(json.dumps(meta, sort_keys=True), encoding="utf-8")
    return rel_dir, meta


class SameShaManifestAndPreflightTests(unittest.TestCase):
    SHA = "1" * 40

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.releases = Path(self.tmp.name) / "releases"
        self.releases.mkdir()

    def test_healthy_active_release_passes_with_real_release_manifest_and_removed_wheelhouse(self):
        cur_dir, cur_meta = _build_staged_release_dir(self.releases, "20261221T090517Z-111111111111", self.SHA)
        issues = R.verify_active_release_manifest(cur_dir, cur_meta)
        self.assertEqual(issues, [])

    def test_independent_same_sha_builds_with_different_outer_artifact_sha256_but_same_content_pass(self):
        cur_dir, cur_meta = _build_staged_release_dir(
            self.releases, "20261221T090517Z-111111111111", self.SHA, artifact_sha256="a" * 64
        )
        rel_dir, rel_meta = _build_staged_release_dir(
            self.releases, "20261221T100517Z-111111111111", self.SHA, artifact_sha256="f" * 64
        )
        issues = R.verify_active_release_manifest(cur_dir, cur_meta, rel_dir=rel_dir, rel_meta=rel_meta)
        self.assertEqual(issues, [])

    def test_corrupted_file_fails_closed(self):
        cur_dir, cur_meta = _build_staged_release_dir(self.releases, "20261221T090517Z-111111111111", self.SHA)
        (cur_dir / "app/manage.py").write_bytes(b"TAMPERED\n")
        issues = R.verify_active_release_manifest(cur_dir, cur_meta)
        self.assertTrue(any(i.startswith("manifest_corrupt:app/manage.py") for i in issues), issues)

    def test_missing_or_tampered_release_manifest_fails_closed(self):
        cur_dir, cur_meta = _build_staged_release_dir(self.releases, "20261221T090517Z-111111111111", self.SHA)
        (cur_dir / "release-manifest.json").unlink()
        self.assertIn("release-manifest.json", R.verify_active_release_manifest(cur_dir, cur_meta))

        # Wrong SHA in release-manifest.json
        (cur_dir / "release-manifest.json").write_text(
            json.dumps({"schema": 1, "sha": "2" * 40, "files": {"app/manage.py": "0" * 64}}),
            encoding="utf-8",
        )
        self.assertIn("manifest_digest_mismatch", R.verify_active_release_manifest(cur_dir, cur_meta))
        v12_meta = {k: v for k, v in cur_meta.items() if k != "manifest_sha256"}
        self.assertIn("release-manifest.json", R.verify_active_release_manifest(cur_dir, v12_meta))

    def test_invalid_or_traversal_manifest_paths_fail_closed(self):
        cur_dir, cur_meta = _build_staged_release_dir(self.releases, "20261221T090517Z-111111111111", self.SHA)
        bad_manifest = {
            "schema": 1,
            "sha": self.SHA,
            "files": {
                "../escape.py": "0" * 64,
                "/etc/passwd": "0" * 64,
            },
        }
        (cur_dir / "release-manifest.json").write_text(json.dumps(bad_manifest), encoding="utf-8")
        self.assertIn("manifest_digest_mismatch", R.verify_active_release_manifest(cur_dir, cur_meta))
        v12_meta = {k: v for k, v in cur_meta.items() if k != "manifest_sha256"}
        issues = R.verify_active_release_manifest(cur_dir, v12_meta)
        self.assertTrue(any(i.startswith("manifest_invalid_path:") for i in issues), issues)

    def test_same_sha_content_mismatch_between_active_and_staged_fails_closed(self):
        cur_dir, cur_meta = _build_staged_release_dir(
            self.releases, "20261221T090517Z-111111111111", self.SHA, extra_files={"app/views.py": b"v1\n"}
        )
        rel_dir, rel_meta = _build_staged_release_dir(
            self.releases, "20261221T100517Z-111111111111", self.SHA, extra_files={"app/views.py": b"v2\n"}
        )
        issues = R.verify_active_release_manifest(cur_dir, cur_meta, rel_dir=rel_dir, rel_meta=rel_meta)
        self.assertIn("manifest_content_mismatch:app/views.py", issues)

    def test_do_activate_same_sha_runs_preflight_and_stops_with_exit_policy_on_redis_outage(self):
        """F02 regression: same-SHA second copy must hit preflight and stop with EXIT_POLICY (4) when Redis is down."""
        cur_id = "20261221T090517Z-111111111111"
        rel_id = "20261221T100517Z-111111111111"
        _build_staged_release_dir(self.releases, cur_id, self.SHA, artifact_sha256="a" * 64)
        _build_staged_release_dir(self.releases, rel_id, self.SHA, artifact_sha256="b" * 64)

        cfg = types.SimpleNamespace(
            releases=self.releases,
            base=Path(self.tmp.name),
            get=lambda k, d=None: {"jobs_follow_current": "true", "edge_probe_enabled": "false"}.get(k, d),
            int=lambda k, d=0: {"min_free_mb": 1, "health_timeout": 10}.get(k, d),
        )
        st = types.SimpleNamespace(
            in_progress_file=Path(self.tmp.name) / "in_progress.json",
            incident=lambda: None,
        )

        def fake_app(cmd, *a, **kw):
            if cmd == "healthcheck":
                return False, {"failures": ["redis: connection refused"]}
            return True, {"ok": True}

        runner = types.SimpleNamespace(
            say=lambda *a, **kw: None,
            tool=types.SimpleNamespace(app=fake_app),
            finish=lambda code, result, **kw: code,
        )
        args = types.SimpleNamespace(id=rel_id, expect_sha=None, from_sha=None, dry_run=False)

        with mock.patch.object(R, "check_review_campaign"), \
             mock.patch.object(R, "current_release_id", return_value=cur_id):
            with self.assertRaises(R.Abort) as ctx:
                R.do_activate(cfg, st, runner, args)
        self.assertEqual(ctx.exception.code, C.EXIT_POLICY)
        self.assertIn("redis", str(ctx.exception).lower())

    def test_do_activate_same_sha_healthy_verifies_without_restart(self):
        """F01 regression: healthy same-SHA activation passes preflight + verify_release with EXIT_OK and restarted=False."""
        cur_id = "20261221T090517Z-111111111111"
        _build_staged_release_dir(self.releases, cur_id, self.SHA)
        cfg = types.SimpleNamespace(
            releases=self.releases,
            base=Path(self.tmp.name),
            get=lambda k, d=None: {"jobs_follow_current": "true", "edge_probe_enabled": "false"}.get(k, d),
            int=lambda k, d=0: {"min_free_mb": 1, "health_timeout": 10}.get(k, d),
        )
        st = types.SimpleNamespace(
            in_progress_file=Path(self.tmp.name) / "in_progress.json",
            incident=lambda: None,
        )
        finished = {}
        runner = types.SimpleNamespace(
            say=lambda *a, **kw: None,
            tool=types.SimpleNamespace(app=lambda *a, **kw: (True, {"ok": True})),
            finish=lambda code, result, **kw: (finished.update({"code": code, "result": result, **kw}), code)[1],
        )
        args = types.SimpleNamespace(id=cur_id, expect_sha=None, from_sha=None, dry_run=False)

        with mock.patch.object(R, "check_review_campaign"), \
             mock.patch.object(R, "current_release_id", return_value=cur_id), \
             mock.patch.object(R, "verify_release", return_value=(True, "ok")):
            rc = R.do_activate(cfg, st, runner, args)
        self.assertEqual(rc, C.EXIT_OK)
        self.assertFalse(finished["restarted"])
        self.assertEqual(finished["result"], "already-active")

    def test_simultaneous_file_and_manifest_edit_is_caught_by_pinned_digest_and_staged_comparison(self):
        """Case 1: editing both app/manage.py AND its hash in release-manifest.json must fail closed."""
        cur_dir, cur_meta = _build_staged_release_dir(self.releases, "20261221T090517Z-111111111111", self.SHA)
        pinned_sha = cur_meta["manifest_sha256"]

        # Tamper with file AND update its hash inside release-manifest.json
        new_bytes = b"#!/usr/bin/env python3\nprint('BACKDOOR')\n"
        (cur_dir / "app/manage.py").write_bytes(new_bytes)
        m = json.loads((cur_dir / "release-manifest.json").read_text(encoding="utf-8"))
        m["files"]["app/manage.py"] = _sha256_bytes(new_bytes)
        (cur_dir / "release-manifest.json").write_text(json.dumps(m, sort_keys=True), encoding="utf-8")

        # 1a. Caught via independent pinned manifest_sha256 (state/active.json or release.json)
        issues_pinned = R.verify_active_release_manifest(cur_dir, cur_meta, expected_manifest_sha256=pinned_sha)
        self.assertIn("manifest_digest_mismatch", issues_pinned)

        # 1b. Even for a v12 legacy release (no manifest_sha256), caught when compared against a freshly staged same-SHA release
        v12_meta = {k: v for k, v in cur_meta.items() if k != "manifest_sha256"}
        rel_dir, rel_meta = _build_staged_release_dir(self.releases, "20261221T100517Z-111111111111", self.SHA)
        issues_v12 = R.verify_active_release_manifest(cur_dir, v12_meta, rel_dir=rel_dir, rel_meta=rel_meta)
        self.assertIn("manifest_content_mismatch:app/manage.py", issues_v12)

    def test_deleted_manifest_entry_is_caught(self):
        """Case 2: removing a modified file's entry from release-manifest.json must fail closed."""
        cur_dir, cur_meta = _build_staged_release_dir(
            self.releases, "20261221T090517Z-111111111111", self.SHA, extra_files={"app/views.py": b"v1\n"}
        )
        v12_meta = {k: v for k, v in cur_meta.items() if k != "manifest_sha256"}
        (cur_dir / "app/views.py").write_bytes(b"TAMPERED\n")
        m = json.loads((cur_dir / "release-manifest.json").read_text(encoding="utf-8"))
        m["files"].pop("app/views.py")
        (cur_dir / "release-manifest.json").write_text(json.dumps(m, sort_keys=True), encoding="utf-8")

        # Caught by pinned digest on v13
        self.assertIn("manifest_digest_mismatch", R.verify_active_release_manifest(cur_dir, cur_meta))
        # Caught by unexpected_app_file even without manifest_sha256 (v12)
        issues_v12 = R.verify_active_release_manifest(cur_dir, v12_meta)
        self.assertIn("unexpected_app_file:app/views.py", issues_v12)

    def test_extra_executable_or_code_file_added_under_app_outside_manifest_is_caught(self):
        """Case 3: adding an extra file under app/ outside release-manifest.json must fail closed."""
        cur_dir, cur_meta = _build_staged_release_dir(self.releases, "20261221T090517Z-111111111111", self.SHA)
        extra = cur_dir / "app/injected.py"
        extra.write_bytes(b"print('injected')\n")
        extra.chmod(0o755)
        issues = R.verify_active_release_manifest(cur_dir, cur_meta)
        self.assertIn("unexpected_app_file:app/injected.py", issues)

    def test_parent_directory_symlink_staying_inside_release_dir_is_caught(self):
        """Case 4: symlink in a parent directory component (even resolving inside cur_dir) must fail closed."""
        cur_dir, cur_meta = _build_staged_release_dir(
            self.releases, "20261221T090517Z-111111111111", self.SHA, extra_files={"app/real_pkg/mod.py": b"x = 1\n"}
        )
        # Create symlink app/link_pkg -> real_pkg (resolves strictly inside cur_dir)
        (cur_dir / "app/link_pkg").symlink_to("real_pkg")

        # 4a. Caught by app/ walk even if not in manifest
        issues_walk = R.verify_active_release_manifest(cur_dir, cur_meta)
        self.assertIn("unexpected_app_symlink:app/link_pkg", issues_walk)

        # 4b. Caught directly by _safe_manifest_member when referenced as a parent component
        self.assertIsNone(R._safe_manifest_member(cur_dir, "app/link_pkg/mod.py"))

    def test_legitimate_pycache_and_external_venv_symlink_are_allowed(self):
        """Legitimate compileall __pycache__/*.pyc and top-level venv symlink must NOT trigger false failures."""
        cur_dir, cur_meta = _build_staged_release_dir(self.releases, "20261221T090517Z-111111111111", self.SHA)
        pycache = cur_dir / "app/__pycache__"
        pycache.mkdir()
        (pycache / "manage.cpython-312.pyc").write_bytes(b"\x00\x00pyc")
        venv_target = Path(self.tmp.name) / "venvs" / "abc123"
        venv_target.mkdir(parents=True)
        (cur_dir / "venv").symlink_to(venv_target)

        issues = R.verify_active_release_manifest(cur_dir, cur_meta, expected_manifest_sha256=cur_meta["manifest_sha256"])
        self.assertEqual(issues, [])


if __name__ == "__main__":
    unittest.main()
