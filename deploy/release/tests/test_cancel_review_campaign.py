import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cancel_review_campaign as C


class CancelReviewCampaignTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)

        self.base = root / "srv/rastisi"
        (self.base / "state").mkdir(parents=True)
        (self.base / "releases" / C.RELEASE).mkdir(parents=True)
        (self.base / "releases" / "active-rel").mkdir(parents=True)
        (self.base / "current").symlink_to(self.base / "releases" / "active-rel")

        (self.base / "state/deploy.lock").write_text("", encoding="utf-8")
        (self.base / "state/active.json").write_text(
            json.dumps({"current": "active-rel", "sha": C.SOURCE}), encoding="utf-8"
        )
        (self.base / "releases/active-rel/release.json").write_text(
            json.dumps({"sha": C.SOURCE}), encoding="utf-8"
        )
        (self.base / "releases" / C.RELEASE / "release.json").write_text(
            json.dumps({"sha": C.TARGET}), encoding="utf-8"
        )

        self.config = root / "etc/rastisi/deploy.conf"
        self.config.parent.mkdir(parents=True)
        self.config.write_text(
            f"[rastisi]\nbase_dir = {self.base}\nservice = {C.WEB}\n"
            f"backup_database = {C.DB}\nport = {C.PORT}\n"
            f"deploy_user = rastisi-deploy\nsmoke_host = rastisi.ir\n",
            encoding="utf-8",
        )

        self.policy = root / "etc/rastisi/review-lelefi"
        self.policy.mkdir(parents=True)
        (self.policy / "armed").write_text(C.RUN + "\n", encoding="utf-8")
        (self.policy / "started").write_text(C.RUN + "\n", encoding="utf-8")
        (self.policy / "baseline-connect.json").write_text(
            json.dumps(C.EXPECTED_BASELINE_ACL), encoding="utf-8"
        )

        self.fence = root / "etc/rastisi/lelefi-fence"
        (self.fence / "evidence").mkdir(parents=True)
        (self.fence / "evidence/ingress.json").write_text(
            json.dumps({"public_hosts": ["rastisi.ir"]}), encoding="utf-8"
        )
        self.approvals = root / "etc/rastisi/offline-approvals"
        self.approvals.mkdir(parents=True)
        self.env_file = root / "etc/rastisi/rc-20261111.env"
        self.env_file.write_text("DJANGO_DEBUG=False\n", encoding="utf-8")

        self.journal = root / "var/lib/rastisi-review-lelefi/result.json"
        self.journal.parent.mkdir(parents=True)
        self.journal.write_text(
            json.dumps({"release": C.RELEASE, "phase": "failed", "failure": "CalledProcessError"}),
            encoding="utf-8",
        )

        self.vhost = root / "etc/nginx/sites-available/rastisi.conf"
        self.vhost.parent.mkdir(parents=True)
        self.vhost_bytes = b"server { listen 443 ssl; }\n"
        self.vhost.write_bytes(self.vhost_bytes)
        self.vhost_sha = hashlib.sha256(self.vhost_bytes).hexdigest()
        self.vhost_enabled = root / "etc/nginx/sites-enabled/rastisi.conf"
        self.vhost_enabled.parent.mkdir(parents=True)
        self.vhost_enabled.symlink_to(self.vhost)

        self.systemd = root / "etc/systemd/system"
        for unit in (C.WEB, C.WORKER):
            d = self.systemd / f"{unit}.d"
            d.mkdir(parents=True)
            (d / "98-lelefi-fence.conf").write_bytes(
                f"[Service]\nExecCondition={self.fence}/web-start-gate {unit}\n".encode("utf-8")
            )
            (d / "10-release-layout.conf").write_text(
                "[Service]\nWorkingDirectory=/srv/rastisi/current\n", encoding="utf-8"
            )

        self.db_state = {
            "migration_count": 267,
            "forbidden_migrations": [],
            "forbidden_tables": [],
            "forbidden_columns": [],
            "constraints": ["storefront_builder_storefrontpage.storefront_page_unique_type_per_version"],
            "connect_acl": list(C.EXPECTED_BASELINE_ACL),
            "role_connect": {r: True for r in C.EXPECTED_CONNECT_ROLES},
        }
        self.service_states = {
            C.CAMPAIGN_UNIT: "failed",
            C.WEB: "active",
            C.WORKER: "active",
        }
        self.commands = []
        self.local_health_codes = [200, 200]
        self.public_https_results = [{"rastisi.ir": 200}, {"rastisi.ir": 200}]
        self.my_uid = os.getuid()

        patches = [
            mock.patch.object(C, "BASE", self.base),
            mock.patch.object(C, "CONFIG", self.config),
            mock.patch.object(C, "POLICY", self.policy),
            mock.patch.object(C, "FENCE_ROOT", self.fence),
            mock.patch.object(C, "APPROVAL_DIR", self.approvals),
            mock.patch.object(C, "ENV_FILE", self.env_file),
            mock.patch.object(C, "JOURNAL", self.journal),
            mock.patch.object(C, "VHOST", self.vhost),
            mock.patch.object(C, "VHOST_ENABLED", self.vhost_enabled),
            mock.patch.object(C, "SYSTEMD_DIR", self.systemd),
            mock.patch.object(C, "ORIGINAL_VHOST_SHA256", self.vhost_sha),
            mock.patch.object(C, "trusted", side_effect=self._test_trusted),
            mock.patch.object(C, "resolve_uid", return_value=self.my_uid),
            mock.patch.object(C.os, "geteuid", return_value=0),
            mock.patch.object(C, "query_db_state", side_effect=lambda: self.db_state),
            mock.patch.object(C, "check_service_active", side_effect=lambda u: self.service_states[u]),
            mock.patch.object(C, "check_local_health", side_effect=self._next_local_health),
            mock.patch.object(C, "check_public_https", side_effect=self._next_public_https),
            mock.patch.object(C, "run_cmd", side_effect=self._fake_cmd),
            mock.patch.object(C, "open_and_lock_campaign", side_effect=self._test_lock_campaign),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def _test_trusted(self, path: Path, *, expect_dir=False):
        st = path.lstat()
        ok = os.path.isdir(path) if expect_dir else os.path.isfile(path)
        if not ok or path.is_symlink():
            raise ValueError(f"Untrusted path: {path}")

    def _test_lock_campaign(self) -> int:
        lock_path = self.policy / ".campaign.lock"
        if lock_path.is_symlink():
            raise ValueError(f"Untrusted campaign lock: {lock_path}")
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except Exception:
            os.close(fd)
            raise

    def _next_local_health(self, smoke_host: str) -> int:
        self.assertEqual(smoke_host, "rastisi.ir")
        if len(self.local_health_codes) > 1:
            return self.local_health_codes.pop(0)
        return self.local_health_codes[0]

    def _next_public_https(self, hosts: list[str]) -> dict[str, int]:
        self.assertEqual(hosts, ["rastisi.ir"])
        val = self.public_https_results.pop(0) if len(self.public_https_results) > 1 else self.public_https_results[0]
        if isinstance(val, Exception):
            raise val
        return val

    def _fake_cmd(self, args, **kwargs):
        self.commands.append(list(args))
        return mock.Mock(returncode=0, stdout="", stderr="")

    def _assert_locks_are_held(self):
        with (self.base / "state/deploy.lock").open("r") as f:
            with self.assertRaises(BlockingIOError):
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with (self.policy / ".campaign.lock").open("r") as f:
            with self.assertRaises(BlockingIOError):
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_dry_run_verifies_without_mutating_state(self):
        lock_inode = (self.base / "state/deploy.lock").stat().st_ino
        res = C.cancel_campaign(run_id=C.RUN, reason="dry-run check", dry_run=True)
        self.assertTrue(res["ok"])
        self.assertTrue(res["dry_run"])
        self.assertTrue((self.policy / "armed").exists())
        self.assertTrue((self.systemd / f"{C.WEB}.d/98-lelefi-fence.conf").exists())
        self.assertFalse((self.policy / "cancelled.json").exists())
        self.assertEqual((self.base / "state/deploy.lock").stat().st_ino, lock_inode)

    def test_cancellation_happy_path_preserves_evidence_and_releases_only_safe_controls(self):
        lock_inode = (self.base / "state/deploy.lock").stat().st_ino
        res = C.cancel_campaign(run_id=C.RUN, reason="owner cancelled Lelefi")
        self.assertTrue(res["ok"])
        self.assertFalse(res["dry_run"])
        self.assertFalse((self.policy / "armed").exists())
        self.assertTrue((self.policy / "started").exists())
        audit = json.loads((self.policy / "cancelled.json").read_text(encoding="utf-8"))
        self.assertEqual(audit["run_id"], C.RUN)
        self.assertEqual(audit["verified_migration_count"], 267)
        self.assertEqual(audit["verified_smoke_host"], "rastisi.ir")
        self.assertEqual(audit["verified_public_https"], {"rastisi.ir": 200})
        preserved = self.journal.parent / f"result.{C.RUN}.failed.json"
        self.assertTrue(preserved.exists())
        self.assertEqual(json.loads(preserved.read_text())["phase"], "failed")
        self.assertEqual(json.loads(self.journal.read_text())["phase"], "cancelled")
        for unit in (C.WEB, C.WORKER):
            self.assertFalse((self.systemd / f"{unit}.d/98-lelefi-fence.conf").exists())
            self.assertTrue((self.systemd / f"{unit}.d/10-release-layout.conf").exists())
            self.assertTrue((self.policy / f"preserved-{unit}-98-lelefi-fence.conf").exists())
        self.assertTrue((self.base / "releases" / C.RELEASE / "release.json").exists())
        self.assertIn(["/usr/bin/systemctl", "daemon-reload"], self.commands)
        # Never invokes rastisi_release.py status (avoids recursive lock acquisition)
        self.assertFalse(any("rastisi_release.py" in " ".join(c) for c in self.commands))
        self.assertEqual((self.base / "state/deploy.lock").stat().st_ino, lock_inode)

    def test_final_verification_and_journal_write_execute_under_locks(self):
        checked_under_lock = []
        orig_write = C.write_json_atomic

        def check_health_locked(smoke_host):
            self._assert_locks_are_held()
            checked_under_lock.append("health")
            return 200

        def write_locked(path, payload, mode=0o644):
            self._assert_locks_are_held()
            state = payload.get("commit_state") or payload.get("phase")
            if state in ("prepared", "cancelling"):
                self.assertTrue((self.policy / "armed").exists())
            else:
                self.assertFalse((self.policy / "armed").exists())
            checked_under_lock.append(f"write:{path.name}:{state}")
            return orig_write(path, payload, mode=mode)

        with mock.patch.object(C, "check_local_health", side_effect=check_health_locked), \
             mock.patch.object(C, "write_json_atomic", side_effect=write_locked):
            res = C.cancel_campaign(run_id=C.RUN, reason="lock verification")
        self.assertTrue(res["ok"])
        self.assertEqual(
            checked_under_lock,
            [
                "health",
                "health",
                "write:cancelled.json:prepared",
                "write:result.json:cancelling",
                "write:cancelled.json:committed",
                "write:result.json:cancelled",
            ],
        )
        self.assertFalse((self.policy / "armed").exists())

    # --- Fault-injection regression #4: OSError in fsync_dir(POLICY) immediately after armed.unlink() ---
    def test_fault_fsync_dir_after_armed_unlink_rearms_does_not_mark_cancelled_and_allows_retry(self):
        orig_fsync = C.fsync_dir
        injected = [False]

        def flaky_fsync(directory: Path):
            if directory == self.policy and not (self.policy / "armed").exists() and not injected[0]:
                injected[0] = True
                raise OSError("EIO on fsync_dir(POLICY) after armed.unlink()")
            return orig_fsync(directory)

        with mock.patch.object(C, "fsync_dir", side_effect=flaky_fsync):
            with self.assertRaises(OSError):
                C.cancel_campaign(run_id=C.RUN, reason="fsync_dir fault")

        self.assertTrue(injected[0])
        # Fail-closed invariants: armed restored, journal NOT cancelled, cancelled.json NOT committed
        self.assertTrue((self.policy / "armed").exists())
        self.assertEqual((self.policy / "armed").read_text(encoding="utf-8").strip(), C.RUN)
        self.assertTrue((self.policy / "started").exists())
        self.assertEqual(json.loads(self.journal.read_text(encoding="utf-8"))["phase"], "cancelling")
        self.assertEqual(json.loads((self.policy / "cancelled.json").read_text(encoding="utf-8"))["commit_state"], "prepared")
        self.assertTrue((self.journal.parent / f"result.{C.RUN}.failed.json").exists())

        # Retry recovers cleanly and commits
        self.local_health_codes = [200, 200]
        self.public_https_results = [{"rastisi.ir": 200}, {"rastisi.ir": 200}]
        res = C.cancel_campaign(run_id=C.RUN, reason="fsync_dir retry")
        self.assertTrue(res["ok"])
        self.assertFalse((self.policy / "armed").exists())
        self.assertTrue((self.policy / "started").exists())
        self.assertEqual(json.loads(self.journal.read_text(encoding="utf-8"))["phase"], "cancelled")
        self.assertEqual(json.loads((self.policy / "cancelled.json").read_text(encoding="utf-8"))["commit_state"], "committed")

    # --- Fault-injection regression #5: commit-phase journal write failure after armed.unlink() ---
    def test_fault_commit_journal_write_after_armed_unlink_rearms_and_allows_retry(self):
        orig_write = C.write_json_atomic
        injected = [False]

        def flaky_commit_write(path, payload, mode=0o644):
            if path == self.journal and payload.get("phase") == "cancelled" and not injected[0]:
                injected[0] = True
                raise OSError("disk full during final commit")
            return orig_write(path, payload, mode=mode)

        with mock.patch.object(C, "write_json_atomic", side_effect=flaky_commit_write):
            with self.assertRaises(OSError):
                C.cancel_campaign(run_id=C.RUN, reason="commit journal fault")

        self.assertTrue(injected[0])
        self.assertTrue((self.policy / "armed").exists())
        self.assertEqual(json.loads(self.journal.read_text(encoding="utf-8"))["phase"], "cancelling")

        # Retry completes cleanly
        self.local_health_codes = [200, 200]
        self.public_https_results = [{"rastisi.ir": 200}, {"rastisi.ir": 200}]
        res = C.cancel_campaign(run_id=C.RUN, reason="commit journal retry")
        self.assertTrue(res["ok"])
        self.assertFalse((self.policy / "armed").exists())
        self.assertEqual(json.loads(self.journal.read_text(encoding="utf-8"))["phase"], "cancelled")

    # --- Fault-injection regression #6: hard interruption (SIGKILL) after armed.unlink() + unprepared rejection ---
    def test_recovery_from_hard_interruption_after_armed_unlink_and_rejects_unprepared_missing_armed(self):
        # Unprepared missing armed MUST still fail closed
        (self.policy / "armed").unlink()
        with self.assertRaises(ValueError):
            C.cancel_campaign(run_id=C.RUN, reason="missing armed without prepare")

        # Simulate hard crash right after armed.unlink() with verified prepared/cancelling state
        preserved = self.journal.parent / f"result.{C.RUN}.failed.json"
        preserved.write_bytes(self.journal.read_bytes())
        (self.policy / "cancelled.json").write_text(
            json.dumps({"run_id": C.RUN, "release": C.RELEASE, "commit_state": "prepared"}),
            encoding="utf-8",
        )
        self.journal.write_text(
            json.dumps({"release": C.RELEASE, "run_id": C.RUN, "phase": "cancelling"}),
            encoding="utf-8",
        )
        fsync_calls = []
        orig_fsync = C.fsync_dir
        with mock.patch.object(C, "fsync_dir", side_effect=lambda d: (fsync_calls.append(d), orig_fsync(d))[1]):
            res = C.cancel_campaign(run_id=C.RUN, reason="recover hard crash")
        self.assertTrue(res["ok"])
        self.assertIn(self.policy, fsync_calls)
        self.assertFalse((self.policy / "armed").exists())
        self.assertTrue((self.policy / "started").exists())
        self.assertEqual(json.loads(self.journal.read_text(encoding="utf-8"))["phase"], "cancelled")
        self.assertEqual(json.loads((self.policy / "cancelled.json").read_text(encoding="utf-8"))["commit_state"], "committed")

    # --- Fault-injection regression #1: systemctl daemon-reload failure + safe retry ---
    def test_fault_daemon_reload_retains_armed_preserves_evidence_and_allows_retry(self):
        fail_reload = [True]

        def flaky_cmd(args, **kwargs):
            self.commands.append(list(args))
            if args == ["/usr/bin/systemctl", "daemon-reload"] and fail_reload[0]:
                fail_reload[0] = False
                raise subprocess.CalledProcessError(1, args)
            return mock.Mock(returncode=0, stdout="", stderr="")

        with mock.patch.object(C, "run_cmd", side_effect=flaky_cmd):
            with self.assertRaises(subprocess.CalledProcessError):
                C.cancel_campaign(run_id=C.RUN, reason="daemon-reload fault")
            # Fail-closed invariants after daemon-reload failure:
            self.assertTrue((self.policy / "armed").exists())
            self.assertTrue((self.policy / "started").exists())
            self.assertEqual(json.loads(self.journal.read_text())["phase"], "failed")
            self.assertFalse((self.policy / "cancelled.json").exists())
            self.assertTrue((self.journal.parent / f"result.{C.RUN}.failed.json").exists())
            for unit in (C.WEB, C.WORKER):
                self.assertTrue((self.policy / f"preserved-{unit}-98-lelefi-fence.conf").exists())

            # Retry after transient daemon-reload issue recovers cleanly!
            self.local_health_codes = [200, 200]
            self.public_https_results = [{"rastisi.ir": 200}, {"rastisi.ir": 200}]
            res = C.cancel_campaign(run_id=C.RUN, reason="daemon-reload retry")
            self.assertTrue(res["ok"])
            self.assertFalse((self.policy / "armed").exists())
            self.assertEqual(json.loads(self.journal.read_text())["phase"], "cancelled")

    # --- Fault-injection regression #2: write_json_atomic failure retains armed + safe retry ---
    def test_fault_write_json_atomic_retains_armed_and_allows_retry(self):
        orig_write = C.write_json_atomic
        fail_journal = [True]

        def flaky_write(path, payload, mode=0o644):
            if path == self.journal and fail_journal[0]:
                fail_journal[0] = False
                raise OSError("disk full")
            return orig_write(path, payload, mode=mode)

        with mock.patch.object(C, "write_json_atomic", side_effect=flaky_write):
            with self.assertRaises(OSError):
                C.cancel_campaign(run_id=C.RUN, reason="journal write fault")
            # Armed MUST still be retained because canonical journal still reports failed!
            self.assertTrue((self.policy / "armed").exists())
            self.assertEqual(json.loads(self.journal.read_text())["phase"], "failed")

            # Retry completes cleanly
            self.local_health_codes = [200, 200]
            self.public_https_results = [{"rastisi.ir": 200}, {"rastisi.ir": 200}]
            res = C.cancel_campaign(run_id=C.RUN, reason="journal write retry")
            self.assertTrue(res["ok"])
            self.assertFalse((self.policy / "armed").exists())
            self.assertEqual(json.loads(self.journal.read_text())["phase"], "cancelled")

    # --- Fault-injection regression #3: HTTP 503 on final health check retains armed & failed journal ---
    def test_fault_final_health_503_retains_armed_and_does_not_mark_cancelled(self):
        self.local_health_codes = [200, 503]
        with self.assertRaises(ValueError):
            C.cancel_campaign(run_id=C.RUN, reason="503 fault")
        self.assertTrue((self.policy / "armed").exists())
        self.assertEqual(json.loads(self.journal.read_text())["phase"], "failed")
        self.assertFalse((self.policy / "cancelled.json").exists())

        # Once service recovers to 200, retry succeeds
        self.local_health_codes = [200, 200]
        self.public_https_results = [{"rastisi.ir": 200}, {"rastisi.ir": 200}]
        res = C.cancel_campaign(run_id=C.RUN, reason="503 retry")
        self.assertTrue(res["ok"])
        self.assertFalse((self.policy / "armed").exists())
        self.assertEqual(json.loads(self.journal.read_text())["phase"], "cancelled")

    def test_fault_final_public_https_failure_retains_armed_and_failed_journal(self):
        self.public_https_results = [{"rastisi.ir": 200}, ValueError("Public HTTPS check failed: HTTP 503")]
        with self.assertRaises(ValueError):
            C.cancel_campaign(run_id=C.RUN, reason="https fault")
        self.assertTrue((self.policy / "armed").exists())
        self.assertEqual(json.loads(self.journal.read_text())["phase"], "failed")
        self.assertFalse((self.policy / "cancelled.json").exists())


    def test_rejects_deploy_lock_symlink_and_wrong_owner(self):
        lock = self.base / "state/deploy.lock"
        target = self.base / "state/other.lock"
        target.write_text("", encoding="utf-8")
        lock.unlink()
        lock.symlink_to(target)
        with self.assertRaises(ValueError):
            C.cancel_campaign(run_id=C.RUN, reason="symlink lock")
        self.assertTrue((self.policy / "armed").exists())

        lock.unlink()
        lock.write_text("", encoding="utf-8")
        with mock.patch.object(C, "resolve_uid", return_value=self.my_uid + 9999):
            with self.assertRaises(ValueError):
                C.cancel_campaign(run_id=C.RUN, reason="wrong owner")
        self.assertTrue((self.policy / "armed").exists())

    def test_rejects_campaign_lock_symlink(self):
        target = self.policy / "other.lock"
        target.write_text("", encoding="utf-8")
        (self.policy / ".campaign.lock").symlink_to(target)
        with self.assertRaises(ValueError):
            C.cancel_campaign(run_id=C.RUN, reason="campaign symlink")
        self.assertTrue((self.policy / "armed").exists())

    def test_fails_closed_on_stock_alert_table_or_constraint_drift(self):
        self.db_state["forbidden_tables"] = ["catalog_stockalertrequest"]
        with self.assertRaises(ValueError):
            C.cancel_campaign(run_id=C.RUN, reason="stock alert table")
        self.db_state["forbidden_tables"] = []

        self.db_state["constraints"] = ["storefront_builder_storefrontpage.storefront_page_unique_resource_per_version"]
        with self.assertRaises(ValueError):
            C.cancel_campaign(run_id=C.RUN, reason="constraint changed")
        self.assertTrue((self.policy / "armed").exists())

    def test_fails_closed_on_wrong_run_id(self):
        with self.assertRaises(ValueError):
            C.cancel_campaign(run_id="20261203T000000Z-deadbeef", reason="wrong")
        self.assertTrue((self.policy / "armed").exists())

    def test_fails_closed_when_closed_marker_exists(self):
        (self.fence / "closed.json").write_text("{}", encoding="utf-8")
        with self.assertRaises(ValueError):
            C.cancel_campaign(run_id=C.RUN, reason="fenced")
        self.assertTrue((self.policy / "armed").exists())

    def test_fails_closed_on_nginx_hash_mismatch(self):
        self.vhost.write_bytes(b"server { return 503; }\n")
        with self.assertRaises(ValueError):
            C.cancel_campaign(run_id=C.RUN, reason="vhost changed")
        self.assertTrue((self.policy / "armed").exists())

    def test_fails_closed_on_unexpected_migration_count_or_column(self):
        self.db_state["migration_count"] = 268
        with self.assertRaises(ValueError):
            C.cancel_campaign(run_id=C.RUN, reason="extra migration")
        self.db_state["migration_count"] = 267
        self.db_state["forbidden_columns"] = ["catalog_product.subtitle"]
        with self.assertRaises(ValueError):
            C.cancel_campaign(run_id=C.RUN, reason="extra column")
        self.assertTrue((self.policy / "armed").exists())

    def test_fails_closed_on_database_acl_mismatch(self):
        self.db_state["connect_acl"] = []
        with self.assertRaises(ValueError):
            C.cancel_campaign(run_id=C.RUN, reason="acl revoked")
        self.assertTrue((self.policy / "armed").exists())

    def test_fails_closed_when_campaign_service_still_active(self):
        self.service_states[C.CAMPAIGN_UNIT] = "active"
        with self.assertRaises(ValueError):
            C.cancel_campaign(run_id=C.RUN, reason="running")
        self.assertTrue((self.policy / "armed").exists())

    def test_fails_closed_when_deploy_lock_held(self):
        with (self.base / "state/deploy.lock").open("r") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(BlockingIOError):
                C.cancel_campaign(run_id=C.RUN, reason="locked")
        self.assertTrue((self.policy / "armed").exists())

    def test_fails_closed_on_tampered_dropin_content(self):
        (self.systemd / f"{C.WEB}.d/98-lelefi-fence.conf").write_text(
            "[Service]\nExecStart=/bin/true\n", encoding="utf-8"
        )
        with self.assertRaises(ValueError):
            C.cancel_campaign(run_id=C.RUN, reason="tampered dropin")
        self.assertTrue((self.policy / "armed").exists())

    def test_fails_closed_when_lelefi_flag_enabled_or_approval_exists(self):
        self.env_file.write_text("RASTISI_ENABLE_CRAFT_TEMPLATE=1\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            C.cancel_campaign(run_id=C.RUN, reason="flag enabled")
        self.env_file.write_text("DJANGO_DEBUG=False\n", encoding="utf-8")
        (self.approvals / f"{C.RUN}.json").write_text("{}", encoding="utf-8")
        with self.assertRaises(ValueError):
            C.cancel_campaign(run_id=C.RUN, reason="approval exists")
        self.assertTrue((self.policy / "armed").exists())



class HealthProbeContractTests(unittest.TestCase):
    def test_local_health_sends_production_host_header(self):
        captured = []

        def fake_curl(args, **kwargs):
            captured.append(args)
            return mock.Mock(returncode=0, stdout="200", stderr="")

        with mock.patch.object(C, "run_cmd", side_effect=fake_curl):
            code = C.check_local_health("rastisi.ir")
        self.assertEqual(code, 200)
        self.assertIn("Host: rastisi.ir", captured[0])
        self.assertIn("http://127.0.0.1:18082/", captured[0])

    def test_public_https_checks_status_and_rejects_fence_header(self):
        with mock.patch.object(
            C, "run_cmd",
            return_value=mock.Mock(returncode=0, stdout="HTTP/2 200\r\nserver: nginx\r\n\n200", stderr=""),
        ):
            self.assertEqual(C.check_public_https(["rastisi.ir"]), {"rastisi.ir": 200})

        with mock.patch.object(
            C, "run_cmd",
            return_value=mock.Mock(returncode=0, stdout="HTTP/2 200\r\nX-Rastisi-Fence: active\r\n\n200", stderr=""),
        ):
            with self.assertRaises(ValueError):
                C.check_public_https(["rastisi.ir"])

        with mock.patch.object(
            C, "run_cmd",
            return_value=mock.Mock(returncode=0, stdout="HTTP/2 503\r\n\n503", stderr=""),
        ):
            with self.assertRaises(ValueError):
                C.check_public_https(["rastisi.ir"])



class ReleaseGuardIntegrationTests(unittest.TestCase):
    """Tests actual rastisi_release.check_review_campaign / do_activate / cmd_rollback
    integrated with cancel_review_campaign across every intermediate and fault state."""

    def setUp(self):
        # Reuse the fixture builder from CancelReviewCampaignTests without duplicating its test methods
        self._fx = CancelReviewCampaignTests(methodName="test_dry_run_verifies_without_mutating_state")
        self._fx.setUp()
        self.addCleanup(self._fx.doCleanups)
        for attr in ("base", "config", "policy", "fence", "approvals", "env_file", "journal",
                     "vhost", "vhost_enabled", "systemd", "db_state", "service_states",
                     "commands", "local_health_codes", "public_https_results"):
            setattr(self, attr, getattr(self._fx, attr))

        import rastisi_release as R
        self.R = R
        self.cfg = mock.Mock(
            base=self.base,
            releases=self.base / "releases",
            venvs=self.base / "venvs",
            staging=self.base / "staging",
            state=self.base / "state",
        )
        guard_patches = [
            mock.patch.object(R, "REVIEW_LELEFI_SCOPE_BASE", str(self.base)),
            mock.patch.object(R, "REVIEW_LELEFI_POLICY", self.policy),
            mock.patch.object(R, "REVIEW_LELEFI_FENCE_CLOSED", self.fence / "closed.json"),
            mock.patch.object(R, "REVIEW_LELEFI_JOURNAL", self.journal),
            mock.patch.object(R, "REVIEW_LELEFI_SYSTEMD_DIR", self.systemd),
        ]
        for gp in guard_patches:
            gp.start()
            self.addCleanup(gp.stop)

    def _assert_guard_blocks(self):
        with self.assertRaises(self.R.Abort) as ctx:
            self.R.check_review_campaign(self.cfg)
        self.assertEqual(ctx.exception.code, self.R.C.EXIT_BUSY)
        # Actual do_activate entry point fails closed at check_review_campaign
        with self.assertRaises(self.R.Abort) as ctx_act:
            self.R.do_activate(self.cfg, mock.Mock(), mock.Mock(), mock.Mock())
        self.assertEqual(ctx_act.exception.code, self.R.C.EXIT_BUSY)
        # Actual cmd_rollback entry point acquires deploy.lock, hits check_review_campaign, and returns EXIT_BUSY
        rb_args = mock.Mock(run_id="rb-test-run", target=None, allow_unsafe_target=False)
        with mock.patch("builtins.print"):
            rc = self.R.cmd_rollback(self.cfg, rb_args)
        self.assertEqual(rc, self.R.C.EXIT_BUSY)

    def test_abrupt_interruption_after_armed_unlink_blocks_activate_and_rollback_until_recovery(self):
        # Reproduce Finding #1 & #2: abrupt interruption right after armed.unlink()
        # leaves armed=absent, journal=cancelling, cancelled.json=prepared.
        orig_fsync = C.fsync_dir

        def crash_after_unlink(directory: Path):
            if directory == self.policy and not (self.policy / "armed").exists():
                raise BaseException("simulated SIGKILL immediately after armed.unlink()")
            return orig_fsync(directory)

        with mock.patch.object(C, "fsync_dir", side_effect=crash_after_unlink):
            with self.assertRaises(BaseException):
                C.cancel_campaign(run_id=C.RUN, reason="abrupt interruption")

        self.assertFalse((self.policy / "armed").exists())
        self.assertEqual(json.loads(self.journal.read_text(encoding="utf-8"))["phase"], "cancelling")
        self.assertEqual(json.loads((self.policy / "cancelled.json").read_text(encoding="utf-8"))["commit_state"], "prepared")

        # Actual release guard MUST block both activation and rollback!
        self._assert_guard_blocks()

        # Recovery completes cleanly and unlocks the release guard
        self._fx.local_health_codes = [200, 200]
        self._fx.public_https_results = [{"rastisi.ir": 200}, {"rastisi.ir": 200}]
        res = C.cancel_campaign(run_id=C.RUN, reason="recover abrupt interruption")
        self.assertTrue(res["ok"])
        self.R.check_review_campaign(self.cfg)  # Now allowed!

    def test_fsync_dir_failure_after_journal_replace_blocks_guard_and_recovers_on_retry(self):
        # Reproduce Finding #3: fsync_dir(JOURNAL.parent) raises OSError AFTER
        # os.replace(tmp, JOURNAL) has already replaced result.json with phase='cancelled'.
        orig_fsync = C.fsync_dir
        injected = [False]

        def fail_final_journal_dir_fsync(directory: Path):
            if (
                directory == self.journal.parent
                and not injected[0]
                and json.loads(self.journal.read_text(encoding="utf-8")).get("phase") == "cancelled"
            ):
                injected[0] = True
                raise OSError("EIO on fsync_dir(JOURNAL.parent) after final os.replace")
            return orig_fsync(directory)

        with mock.patch.object(C, "fsync_dir", side_effect=fail_final_journal_dir_fsync):
            with self.assertRaises(OSError):
                C.cancel_campaign(run_id=C.RUN, reason="final journal dir fsync fault")

        self.assertTrue(injected[0])
        # Observed state: armed restored, journal='cancelled', cancelled.json='prepared'
        self.assertTrue((self.policy / "armed").exists())
        self.assertEqual(json.loads(self.journal.read_text(encoding="utf-8"))["phase"], "cancelled")
        self.assertEqual(json.loads((self.policy / "cancelled.json").read_text(encoding="utf-8"))["commit_state"], "prepared")

        # Actual release guard MUST block activation and rollback!
        self._assert_guard_blocks()

        # Retry MUST succeed cleanly (not rejected by verify_prerequisites) and unlock guard
        self._fx.local_health_codes = [200, 200]
        self._fx.public_https_results = [{"rastisi.ir": 200}, {"rastisi.ir": 200}]
        res = C.cancel_campaign(run_id=C.RUN, reason="retry after journal dir fsync fault")
        self.assertTrue(res["ok"])
        self.assertFalse((self.policy / "armed").exists())
        self.assertEqual(json.loads(self.journal.read_text(encoding="utf-8"))["phase"], "cancelled")
        self.assertEqual(json.loads((self.policy / "cancelled.json").read_text(encoding="utf-8"))["commit_state"], "committed")
        self.R.check_review_campaign(self.cfg)  # Now allowed!

    def test_release_guard_blocks_all_incomplete_states_and_allows_terminal_states(self):
        # 1. Initially armed -> blocked
        self._assert_guard_blocks()

        # 2. armed absent, drop-ins still present -> blocked
        (self.policy / "armed").unlink()
        self._assert_guard_blocks()

        # Remove drop-ins for remaining state checks
        for unit in (C.WEB, C.WORKER):
            (self.systemd / f"{unit}.d/98-lelefi-fence.conf").unlink()

        # 3. started present, armed absent, journal still 'failed' -> blocked
        self._assert_guard_blocks()

        # 4. journal='cancelled', cancelled.json='prepared' (even with armed absent) -> blocked
        self.journal.write_text(json.dumps({"release": C.RELEASE, "run_id": C.RUN, "phase": "cancelled"}), encoding="utf-8")
        (self.policy / "cancelled.json").write_text(
            json.dumps({"release": C.RELEASE, "run_id": C.RUN, "commit_state": "prepared"}), encoding="utf-8"
        )
        self._assert_guard_blocks()

        # 5. journal='cancelling', cancelled.json='committed' -> blocked
        self.journal.write_text(json.dumps({"release": C.RELEASE, "run_id": C.RUN, "phase": "cancelling"}), encoding="utf-8")
        (self.policy / "cancelled.json").write_text(
            json.dumps({"release": C.RELEASE, "run_id": C.RUN, "commit_state": "committed"}), encoding="utf-8"
        )
        self._assert_guard_blocks()

        # 6. run_id mismatch -> blocked
        self.journal.write_text(json.dumps({"release": C.RELEASE, "run_id": "other-run", "phase": "cancelled"}), encoding="utf-8")
        self._assert_guard_blocks()

        # 7. Durably committed cancellation -> ALLOWED
        self.journal.write_text(json.dumps({"release": C.RELEASE, "run_id": C.RUN, "phase": "cancelled"}), encoding="utf-8")
        self.R.check_review_campaign(self.cfg)

        # 8. Normally reopened campaign (no cancelled.json, phase='reopened') -> ALLOWED
        (self.policy / "cancelled.json").unlink()
        self.journal.write_text(json.dumps({"release": C.RELEASE, "phase": "reopened"}), encoding="utf-8")
        self.R.check_review_campaign(self.cfg)

        # 9. Clean host (no started, no armed, no cancelled.json) -> ALLOWED
        (self.policy / "started").unlink()
        self.R.check_review_campaign(self.cfg)


    def test_unprivileged_guard_allows_cancelled_campaign_with_unreadable_started_marker(self):
        # Complete cancellation first (as root in production), then simulate UMask=0077
        # root-only started marker by removing all read bits (chmod 0000) under real unprivileged UID.
        res = C.cancel_campaign(run_id=C.RUN, reason="unprivileged permission test")
        self.assertTrue(res["ok"])
        started = self.policy / "started"
        started.chmod(0o000)
        self.addCleanup(lambda: started.exists() and started.chmod(0o600))
        # Confirm kernel actually denies reading started as current unprivileged user
        if os.geteuid() != 0:
            with self.assertRaises(PermissionError):
                started.read_text(encoding="utf-8")
        # Actual check_review_campaign() MUST succeed without reading started!
        self.R.check_review_campaign(self.cfg)

    def test_unprivileged_guard_allows_normal_reopened_campaign_with_dropins_and_unreadable_started(self):
        # Normal review_campaign.sequence() + review_lelefi_hooks.reopen() leaves:
        # - armed absent
        # - closed.json absent
        # - started present with mode 0600 root:root (unreadable by rastisi-deploy)
        # - BOTH 98-lelefi-fence.conf drop-ins STILL PRESENT
        # - cancelled.json absent
        # - result.json phase == 'reopened'
        (self.policy / "armed").unlink()
        self.journal.write_text(json.dumps({"release": C.RELEASE, "phase": "reopened"}), encoding="utf-8")
        started = self.policy / "started"
        started.chmod(0o000)
        self.addCleanup(lambda: started.exists() and started.chmod(0o600))
        if os.geteuid() != 0:
            with self.assertRaises(PermissionError):
                started.read_text(encoding="utf-8")
        # Both drop-ins are still present, yet normal reopened campaign MUST be allowed!
        for unit in (C.WEB, C.WORKER):
            self.assertTrue((self.systemd / f"{unit}.d/98-lelefi-fence.conf").exists())
        self.R.check_review_campaign(self.cfg)

        # However, if closed.json is still present, reopened MUST still be blocked!
        (self.fence / "closed.json").write_text("{}", encoding="utf-8")
        self._assert_guard_blocks()


if __name__ == "__main__":
    unittest.main()
