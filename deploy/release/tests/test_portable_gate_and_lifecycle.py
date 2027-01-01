"""End-to-end Gate, Remote Client, Configuration Conflict, and Official Activate/Rollback
lifecycle tests for Portable Verified Release Bundles (P0-12, P0-13, P0-14, P0-15, P0-16, P0-18).

Exercises the REAL chain with zero manual symlink or st.set_active shortcuts:
    remote_client.py -> local_gate_ssh.py -> fake_sudo.py -> rastisi_gate_local.py
    -> rastisi_gate.py -> rastisi_release.py (stage, activate, status, rollback)
"""

import base64
import hashlib
import json
import os
import stat
import subprocess
import sys
import time
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from harness import PY, STUBS, TOOLS, SandboxTestCase, cleanup_templates, make_artifact  # noqa: E402

sys.path.insert(0, str(TOOLS))
import owner_authorization as OA  # noqa: E402
import portable_bundle as PB  # noqa: E402
import rastisi_common as C  # noqa: E402


REPO_ID = 1458492043
REPO_SLUG = "manouchehr94-ux/Rasti_on_server-14050824"
KEY_ID = "ci-ed25519-2026-01"
CI_RUN_ID = 987654321
CI_RUN_ATTEMPT = 1
POLICY_EPOCH = 3


def tearDownModule():
    cleanup_templates()


def _gen_ed25519(dest_dir: Path, name: str) -> tuple[Path, Path]:
    priv = dest_dir / name
    subprocess.run(
        ["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(priv)],
        check=True,
        capture_output=True,
    )
    return priv, priv.with_suffix(".pub")


def _all_required_jobs(run_id: int, attempt: int) -> list[dict]:
    return [
        {
            "id": 1000 + idx,
            "run_id": run_id,
            "name": name,
            "status": "completed",
            "conclusion": "success",
            "attempt": attempt,
        }
        for idx, name in enumerate(PB.BASELINE_REQUIRED_CI_JOBS, start=1)
    ]


class PortableGateAndLifecycleTests(SandboxTestCase):
    def setUp(self):
        super().setUp()
        self.sudo_log = self.sbx.root / "sudo.log"
        # Independent Owner SSH key
        self.owner_key, self.owner_pub = _gen_ed25519(self.sbx.root, "owner-key")
        (self.sbx.root / "owner-allowed-signers").write_text(
            "rastisi-owner " + self.owner_pub.read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        (self.sbx.root / "owner-grants").mkdir(mode=0o700)

        # CI Receipt Ed25519 key & root-controlled trust anchor directory
        self.ci_key, self.ci_pub = _gen_ed25519(self.sbx.root, "ci-receipt-key")
        self.trust_dir = self.sbx.root / "portable-trust"
        self.trust_dir.mkdir(mode=0o755)
        pub_parts = self.ci_pub.read_text(encoding="utf-8").strip().split()
        signers_line = (
            f'{PB.SSH_PRINCIPAL}:{KEY_ID} namespaces="{PB.SSH_NAMESPACE}" {pub_parts[0]} {pub_parts[1]}\n'
        )
        (self.trust_dir / PB.ALLOWED_SIGNERS_FILENAME).write_text(signers_line, encoding="utf-8")
        os.chmod(self.trust_dir / PB.ALLOWED_SIGNERS_FILENAME, 0o644)
        now = int(time.time())
        policy = {
            "schema_version": 1,
            "policy_id": "rastisi-online-release-policy",
            "policy_version": 1,
            "policy_epoch": POLICY_EPOCH,
            "trusted_repository_id": REPO_ID,
            "allowed_workflow_paths": [".github/workflows/release-candidate.yml"],
            "allowed_issuer_providers": ["github_actions_env_ed25519"],
            "allowed_key_ids": [KEY_ID],
            "revoked_key_ids": [],
            "required_jobs": list(PB.BASELINE_REQUIRED_CI_JOBS),
            "max_receipt_age_seconds": 72 * 3600,
            "max_clock_skew_seconds": 300,
            "trust_snapshot_issued_at": now - 300,
            "trust_snapshot_expires_at": now + 365 * 86400,
        }
        (self.trust_dir / PB.TRUST_POLICY_FILENAME).write_text(json.dumps(policy, indent=2), encoding="utf-8")
        os.chmod(self.trust_dir / PB.TRUST_POLICY_FILENAME, 0o644)

        # Configure deploy.conf for portable_bundle mode
        with self.sbx.conf.open("a", encoding="utf-8") as fh:
            fh.write(
                "\n".join([
                    "release_source = portable_bundle",
                    f"portable_trust_dir = {self.trust_dir}",
                    f"trusted_repository_id = {REPO_ID}",
                    f"repository = {REPO_SLUG}",
                ]) + "\n"
            )

        wrapper = self.sbx.root / "fake-sudo"
        wrapper.write_text('#!/bin/sh\nexec "%s" "%s" "$@"\n' % (PY, STUBS / "fake_sudo.py"), encoding="utf-8")
        wrapper.chmod(wrapper.stat().st_mode | stat.S_IXUSR)

        self.env = dict(
            self.sbx.env,
            GATE=str(TOOLS / "rastisi_gate.py"),
            RASTISI_RETRY_DELAY="0.1",
            RASTISI_SSH="%s %s" % (PY, TOOLS / "local_gate_ssh.py"),
            RASTISI_GATE_SUDO=str(wrapper),
            RASTISI_GATE_PYTHON=PY,
            RASTISI_GATE_BRIDGE=str(TOOLS / "rastisi_gate_local.py"),
            FAKE_SUDO_BRIDGE=str(TOOLS / "rastisi_gate_local.py"),
            FAKE_SUDO_CALLER="tester",
            FAKE_SUDO_LOG=str(self.sudo_log),
            RASTISI_PORTABLE_TRUST_TEST="1",
        )

    def client(self, *args, env=None, timeout=240):
        return subprocess.run(
            [PY, str(TOOLS / "remote_client.py")] + [str(a) for a in args],
            capture_output=True,
            text=True,
            env=env or self.env,
            timeout=timeout,
        )

    def gate(self, command, *, env=None, data=b""):
        return subprocess.run(
            [PY, str(TOOLS / "local_gate_ssh.py"), command],
            input=data,
            capture_output=True,
            env=env or self.env,
        )

    def _build_portable_bundle(self, *, target_sha=None, level="NONE"):
        tar_path, sha, tar_sha256 = make_artifact(self.sbx.root, sha=target_sha, level=level)
        mig_path = self.sbx.root / f"mig-{sha[:12]}.json"
        mig_obj = {
            "level": level,
            "from_sha": self.legacy_sha,
            "to_sha": sha,
            "new_migrations": [],
            "rollback_safe": True,
        }
        mig_path.write_text(json.dumps(mig_obj), encoding="utf-8")
        out_zip = self.sbx.root / f"rastisi-{sha[:12]}-run{CI_RUN_ID}-a{CI_RUN_ATTEMPT}.rastirelease.zip"
        tooling_ver = (TOOLS / "TOOLING_VERSION").read_text(encoding="utf-8").strip()
        res = PB.build_and_package_portable_bundle(
            tar_path=tar_path,
            migration_report_path=mig_path,
            jobs=_all_required_jobs(CI_RUN_ID, CI_RUN_ATTEMPT),
            required_jobs=list(PB.BASELINE_REQUIRED_CI_JOBS),
            allowed_workflow_paths=[".github/workflows/release-candidate.yml"],
            private_key_path=self.ci_key,
            output_path=out_zip,
            repository_id=REPO_ID,
            repository_slug=REPO_SLUG,
            source_sha=self.legacy_sha,
            target_sha=sha,
            tree_sha="0" * 40,
            main_head_sha=sha,
            main_observed_at="2026-12-30T12:00:00Z",
            source_is_ancestor=True,
            workflow_path=".github/workflows/release-candidate.yml",
            workflow_ref=f"{REPO_SLUG}/.github/workflows/release-candidate.yml@refs/heads/main",
            workflow_sha=sha,
            run_id=CI_RUN_ID,
            run_attempt=CI_RUN_ATTEMPT,
            tooling_version_required=tooling_ver,
            key_id=KEY_ID,
            artifact_id=424242,
            policy_epoch=POLICY_EPOCH,
        )
        return out_zip, sha, tar_sha256, res["bundle_sha256"], res["receipt_sha256"]

    def _prepare_backup(self, *, target_sha, artifact_sha256):
        from test_backup_evidence import BackupEvidenceTests

        fixture = BackupEvidenceTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.write_valid_set(source_sha=self.legacy_sha)
        with self.sbx.conf.open("a", encoding="utf-8") as fh:
            fh.write(
                f"backup_mode = restic\n"
                f"backup_record = {fixture.state / 'last_backup.json'}\n"
                f"backup_require_manifest = true\n"
                f"backup_require_restore = true\n"
            )
        return json.loads((fixture.state / "release_evidence.json").read_text(encoding="utf-8"))

    def _issue_v2_grant(self, run_id, operation, rid, *, evidence=None, receipt_sha256="", **overrides):
        active = json.loads((self.sbx.base / "state/active.json").read_text(encoding="utf-8"))
        meta = json.loads((self.sbx.base / "releases" / rid / "release.json").read_text(encoding="utf-8"))
        now = int(time.time())
        grant = {
            "schema": 2,
            "repository": REPO_SLUG,
            "repository_id": REPO_ID,
            "host_id": OA.host_id(),
            "operation": operation,
            "run_id": run_id,
            "release_id": rid,
            "source_sha": active["sha"],
            "target_sha": meta["sha"],
            "artifact_sha256": meta.get("artifact_sha256", ""),
            "ci_run_id": str(CI_RUN_ID) if operation == "activate" else "",
            "ci_run_attempt": CI_RUN_ATTEMPT if operation == "activate" else 0,
            "receipt_sha256": receipt_sha256 if operation == "activate" else "",
            "policy_epoch": POLICY_EPOCH if operation == "activate" else 0,
            "release_source": "portable_bundle",
            "migration_level": meta["migration_report"]["level"] if operation == "activate" else "",
            "backup_set_id": (evidence or {}).get("backup_set_id", ""),
            "manifest_sha256": (evidence or {}).get("manifest_sha256", ""),
            "evidence_sha256": (evidence or {}).get("evidence_sha256", ""),
            "issued_at": now - 5,
            "expires_at": now + 600,
        }
        grant.update(overrides)
        if grant["schema"] == 1:
            grant = {k: v for k, v in grant.items() if k in OA.KEYS}
        payload = json.dumps(grant, sort_keys=True, separators=(",", ":")).encode("utf-8")
        path = self.sbx.root / ("v2-payload-" + run_id)
        path.write_bytes(payload)
        sig = Path(str(path) + ".sig")
        sig.unlink(missing_ok=True)
        subprocess.run(
            ["/usr/bin/ssh-keygen", "-Y", "sign", "-f", str(self.owner_key), "-n", OA.NAMESPACE, str(path)],
            check=True,
            capture_output=True,
        )
        envelope = {"payload": base64.b64encode(payload).decode("ascii"), "signature": sig.read_text(encoding="ascii")}
        output = self.sbx.root / "owner-grants" / (run_id + ".json")
        output.write_text(json.dumps(envelope), encoding="utf-8")
        return output

    def test_p013_stage_portable_verb_through_real_gate_and_tempfile(self):
        """P0-13: Invoking stage-portable verb directly through local_gate_ssh -> rastisi_gate_local -> rastisi_gate works (tempfile imported) and fails closed on bad digest."""
        bundle_zip, sha, tar_sha, bundle_sha, receipt_sha = self._build_portable_bundle()
        self.sbx._seed_venv()

        # Negative: wrong bundle_sha256 fails closed at the gate
        bad = self.gate(f"stage-portable {sha} {tar_sha} {'0' * 64}", data=bundle_zip.read_bytes())
        self.assertEqual(bad.returncode, C.EXIT_POLICY)
        self.assertIn(b"checksum mismatch", bad.stderr)

        # Positive: valid bundle through stage-portable verb stages cleanly
        ok = self.gate(f"stage-portable {sha} {tar_sha} {bundle_sha}", data=bundle_zip.read_bytes())
        self.assertEqual(ok.returncode, 0, ok.stdout.decode() + ok.stderr.decode())
        res = json.loads(ok.stdout.decode().strip().splitlines()[-1])
        rid = res["release"]
        meta = json.loads((self.sbx.base / "releases" / rid / "release.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["release_source"], "portable_bundle")
        self.assertEqual(meta["receipt_sha256"], receipt_sha)
        self.assertTrue((self.sbx.base / "releases" / rid / "portable-bundle.zip").is_file())
        self.assertTrue((self.sbx.base / "releases" / rid / "portable-receipt" / "final-receipt.json").is_file())
        self.assertTrue((self.sbx.base / "releases" / rid / "portable-receipt" / "final-receipt.sig").is_file())

    def test_hybrid_real_direct_and_portable_stage_distinct_owner_proof(self):
        self.sbx.conf.write_text(self.sbx.conf.read_text().replace(
            "release_source = portable_bundle", "release_source = hybrid"))
        bundle, sha, tar_sha, _, receipt_sha = self._build_portable_bundle()
        tar = self.sbx.root / "direct.tar.gz"
        import zipfile
        with zipfile.ZipFile(bundle) as archive:
            tar.write_bytes(archive.read("release.tar.gz"))
        self.sbx._seed_venv()
        direct = self.client("stage", "--sha", sha, "--sha256", tar_sha, "--artifact", str(tar),
                             "--run", "20261230T120000Z-" + "31" * 16)
        self.assertEqual(direct.returncode, 0, direct.stdout + direct.stderr)
        direct_id = direct.stdout.strip().splitlines()[-1]
        # Both paths have the exact same target and tar, but their proof identities differ.
        time.sleep(1.1)
        portable = self.client("stage", "--sha", sha, "--sha256", tar_sha, "--portable-bundle", str(bundle),
                               "--run", "20261230T120000Z-" + "32" * 16)
        self.assertEqual(portable.returncode, 0, portable.stdout + portable.stderr)
        portable_id = portable.stdout.strip().splitlines()[-1]
        self.assertNotEqual(direct_id, portable_id)
        evidence = self._prepare_backup(target_sha=sha, artifact_sha256=tar_sha)
        wrong = "20261230T120500Z-" + "33" * 16
        self._issue_v2_grant(wrong, "activate", portable_id, evidence=evidence, schema=1)
        denied = self.client("activate", "--release", portable_id, "--sha", sha, "--from-sha", self.legacy_sha,
                             "--owner-ci-run", str(CI_RUN_ID), "--run", wrong)
        self.assertEqual(denied.returncode, C.EXIT_POLICY, denied.stdout + denied.stderr)
        self.assertIn("schema v2", denied.stdout + denied.stderr)
        right = "20261230T120500Z-" + "34" * 16
        self._issue_v2_grant(right, "activate", direct_id, evidence=evidence, schema=1)
        ok = self.client("activate", "--release", direct_id, "--sha", sha, "--from-sha", self.legacy_sha,
                         "--owner-ci-run", str(CI_RUN_ID), "--run", right)
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertServing(direct_id)

    def test_hybrid_full_portable_lifecycle_with_direct_gate_available(self):
        self.sbx.conf.write_text(self.sbx.conf.read_text().replace(
            "release_source = portable_bundle", "release_source = hybrid"))
        self.test_p012_p014_p016_full_official_portable_stage_activate_health_and_rollback(hybrid=True)

    def test_p012_p014_p016_full_official_portable_stage_activate_health_and_rollback(self, hybrid=False):
        """P0-12/P0-14/P0-16: Full real chain remote_client -> local_gate_ssh -> rastisi_gate_local -> rastisi_gate -> rastisi_release
        including resumable upload, idempotency, official activate, health check, negative rollback grants, and official rollback to legacy."""
        legacy_id = self.current()
        bundle_zip, sha, tar_sha, _bundle_sha, receipt_sha = self._build_portable_bundle()
        self.sbx._seed_venv()

        # P0-15: Legacy tar upload verb is strictly blocked by Gate in portable_bundle mode
        leg_block = self.gate(f"upload-offset {sha} {tar_sha} 1024")
        if hybrid:
            self.assertEqual(leg_block.returncode, 0, leg_block.stderr)
        else:
            self.assertEqual(leg_block.returncode, C.EXIT_POLICY)
            self.assertIn(b"disabled in portable_bundle mode", leg_block.stderr)

        # P0-12: Symlink path refused by remote_client (O_NOFOLLOW)
        sym = self.sbx.root / "sym.zip"
        sym.symlink_to(bundle_zip)
        sym_proc = self.client("stage", "--sha", sha, "--sha256", tar_sha, "--portable-bundle", str(sym))
        self.assertEqual(sym_proc.returncode, C.EXIT_POLICY)

        # P0-12: Real resumable chunked stage via remote_client --portable-bundle with idempotency run key
        stage_run = "20261230T120000Z-" + "aa" * 16
        proc = self.client("stage", "--sha", sha, "--sha256", tar_sha, "--portable-bundle", str(bundle_zip), "--run", stage_run)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("RASTISI_PROGRESS_V1 stage.upload", proc.stderr)
        rid = proc.stdout.strip().splitlines()[-1]
        self.assertTrue(C.RELEASE_ID_RE.fullmatch(rid), rid)

        # Idempotent retry with same run key returns exact same release without re-staging
        proc_retry = self.client("stage", "--sha", sha, "--sha256", tar_sha, "--portable-bundle", str(bundle_zip), "--run", stage_run)
        self.assertEqual(proc_retry.returncode, 0, proc_retry.stdout + proc_retry.stderr)
        self.assertEqual(proc_retry.stdout.strip().splitlines()[-1], rid)

        # Package B backup + isolated restore drill
        evidence = self._prepare_backup(target_sha=sha, artifact_sha256=tar_sha)

        # Official Activate with real SSH Schema v2 grant
        act_run = "20261230T120500Z-" + "bb" * 16
        self._issue_v2_grant(act_run, "activate", rid, evidence=evidence, receipt_sha256=receipt_sha)
        act_proc = self.client(
            "activate", "--release", rid, "--sha", sha, "--from-sha", self.legacy_sha,
            "--owner-ci-run", str(CI_RUN_ID), "--run", act_run,
        )
        self.assertEqual(act_proc.returncode, 0, act_proc.stdout + act_proc.stderr)
        self.assertIn("RESULT: OK", act_proc.stdout)
        self.assertServing(rid)

        # Health check via official status command
        st_proc = self.client("status")
        self.assertEqual(st_proc.returncode, 0)
        st_data = json.loads(st_proc.stdout)
        self.assertEqual(st_data["active"]["current"], rid)
        self.assertEqual(st_data["active"]["sha"], sha)

        # Replay of consumed activation grant MUST be refused if invoked directly on verify_and_consume
        with unittest.mock.patch.dict(os.environ, {"RASTISI_OWNER_GRANT_TEST": "1", "RASTISI_ALLOW_ROOT_FOR_TESTS": "1"}):
            cfg = C.Config(self.sbx.conf)
            import rastisi_release as RR
            with self.assertRaises(OA.GrantRefused):
                OA.verify_and_consume(
                    cfg, RR.State(cfg), act_run, "activate", rid,
                    source_sha=self.legacy_sha, target_sha=sha, ci_run_id=str(CI_RUN_ID),
                )

        # P0-16 Negative Rollback Authorization Matrix (all MUST fail closed, leaving rid active)
        neg_cases = [
            ("wrong_source_sha", {"source_sha": "f" * 40}),
            ("wrong_target_sha", {"target_sha": "e" * 40}),
            ("wrong_release_id", {"release_id": rid}),
            ("wrong_repo_id", {"repository_id": 9999999}),
            ("expired", {"expires_at": int(time.time()) - 10}),
            ("tampered_sig", {"__tamper__": True}),
        ]
        for idx, (label, patch) in enumerate(neg_cases, start=1):
            bad_rb_run = "20261230T121000Z-" + ("%032x" % idx)
            if patch.get("__tamper__"):
                gf = self._issue_v2_grant(bad_rb_run, "rollback", legacy_id)
                env_obj = json.loads(gf.read_text(encoding="utf-8"))
                body = json.loads(base64.b64decode(env_obj["payload"]))
                body["expires_at"] += 5
                env_obj["payload"] = base64.b64encode(json.dumps(body).encode("utf-8")).decode("ascii")
                gf.write_text(json.dumps(env_obj), encoding="utf-8")
            else:
                self._issue_v2_grant(bad_rb_run, "rollback", legacy_id, **patch)
            rb_fail = self.client("rollback", "--to", legacy_id, "--run", bad_rb_run)
            self.assertEqual(rb_fail.returncode, C.EXIT_POLICY, f"{label}: {rb_fail.stdout} {rb_fail.stderr}")
            self.assertServing(rid)

        # P0-14 / P0-16: Official Rollback from Portable release back to previously approved Legacy release
        rb_run = "20261230T121500Z-" + "cc" * 16
        self._issue_v2_grant(rb_run, "rollback", legacy_id)
        rb_proc = self.client("rollback", "--to", legacy_id, "--run", rb_run)
        self.assertEqual(rb_proc.returncode, 0, rb_proc.stdout + rb_proc.stderr)
        self.assertIn("RESULT: OK", rb_proc.stdout)
        self.assertServing(legacy_id)
        st_after = json.loads(self.client("status").stdout)
        self.assertEqual(st_after["active"]["current"], legacy_id)
        self.assertEqual(st_after["active"]["sha"], self.legacy_sha)

    def test_p015_conflicting_or_invalid_release_source_fails_closed(self):
        """P0-15: Conflicting deploy.conf/env release source keys and invalid values fail closed; legacy release cannot activate in portable_bundle mode."""
        # Conflicting env variables
        with self.assertRaises(C.ConfigError):
            C.resolve_release_source(env={"RASTISI_RELEASE_SOURCE": "portable_bundle", "RASTISI_RELEASE_SOURCE_PROFILE": "github_live"})
        # Invalid env value
        self.assertEqual(C.resolve_release_source(env={"RASTISI_RELEASE_SOURCE": "hybrid"}), "hybrid")
        with self.assertRaises(C.ConfigError):
            C.resolve_release_source(env={"RASTISI_RELEASE_SOURCE": "invalid"})
        # Conflict between deploy.conf (portable_bundle) and env (github_live)
        cfg = C.Config(self.sbx.conf)
        with self.assertRaises(C.ConfigError):
            C.resolve_release_source(cfg, env={"RASTISI_RELEASE_SOURCE": "github_live"})
        # Conflicting deploy.conf keys
        bad_conf = self.sbx.root / "conflict.conf"
        bad_conf.write_text(self.sbx.conf.read_text(encoding="utf-8") + "release_source_profile = github_live\n", encoding="utf-8")
        with self.assertRaises(C.ConfigError):
            C.resolve_release_source(C.Config(bad_conf), env={})

        # Legacy-staged release cannot be activated when deploy.conf is portable_bundle
        fake_leg_id = "20261230T110000Z-" + "1" * 12
        fake_leg_dir = self.sbx.base / "releases" / fake_leg_id
        fake_leg_dir.mkdir(parents=True)
        (fake_leg_dir / "release.json").write_text(
            json.dumps({"id": fake_leg_id, "sha": "1" * 40, "kind": "release", "migration_report": {"level": "NONE", "new_migrations": []}}),
            encoding="utf-8",
        )
        proc = self.sbx.release("activate", "--id", fake_leg_id, "--expect-sha", "1" * 40, "--from-sha", self.legacy_sha)
        self.assertEqual(proc.returncode, C.EXIT_POLICY, proc.stdout + proc.stderr)
        self.assertIn("refuses activating non-portable", proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
