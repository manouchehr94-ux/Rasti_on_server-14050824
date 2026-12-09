"""Package B integration tests against REAL PostgreSQL and REAL Restic.

Covers Issue #49 requirements:
  - exact 64-hex snapshot binding and versioned manifest integrity (no tag-recency guessing)
  - isolated DB + full media inventory + encrypted config restore verification
  - post-hotfix synthetic schema (catalog_productimage.upload_token UUID) and DB-to-media reference checks
  - concurrent media write/delete/replacement detection
  - missing required config fail-closed
  - manifest-based retention (4 sets -> 3 newest + pins + legacy/unclassified snapshots preserved; plan-only default)
  - tampered manifest, swapped/stale/wrong-source evidence blocked by Package D interface
  - low disk space fail-closed
  - lock races & deploy.lock inode preservation
  - prune failure & crash-safe retention resume
  - independent monitor & 6h scheduled freshness vs 90-minute release freshness distinction
"""

import fcntl
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent / "release"))
import backup_evidence as EV  # noqa: E402
import rastisi_backup as B  # noqa: E402
import rastisi_common as C  # noqa: E402

PG_BIN = os.environ.get("RASTISI_TEST_PG_BIN", "")
ADMIN_URL = os.environ.get("RASTISI_TEST_PG_ADMIN_URL", "")
RESTIC = os.environ.get("RASTISI_TEST_RESTIC") or shutil.which("restic") or ""
SKIP = not (PG_BIN and ADMIN_URL and RESTIC)

SOURCE_SHA = "96b599604e87c60f8e43aa48a63b73d4f4662b8d"
TARGET_SHA = "97080999e5924f80e7bc0f1d8a15a7b959c9202b"
ARTIFACT_SHA256 = "a" * 64


def admin_env():
    u = urlparse(ADMIN_URL)
    return dict(
        os.environ,
        PGHOST=u.hostname or "",
        PGPORT=str(u.port or 5432),
        PGUSER=u.username or "",
        PGPASSWORD=u.password or "",
        PGDATABASE="postgres",
    )


def psql(db, sql):
    env = admin_env()
    env["PGDATABASE"] = db
    proc = subprocess.run(
        [os.path.join(PG_BIN, "psql"), "-X", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-c", sql],
        capture_output=True,
        text=True,
        env=env,
    )
    if proc.returncode != 0:
        raise AssertionError(proc.stderr)
    return proc.stdout.strip()


@unittest.skipIf(SKIP, "needs PostgreSQL client tools, an admin URL and restic")
class PackageBIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="rastisi-pkgb-"))
        self.addCleanup(shutil.rmtree, str(self.root), True)
        self.db = "pkgb_%d" % (int(time.time() * 1000) % 100000000)
        psql("postgres", 'CREATE DATABASE "%s"' % self.db)
        self.addCleanup(lambda: psql("postgres", 'DROP DATABASE IF EXISTS "%s"' % self.db))

        # Post-hotfix synthetic schema including catalog_productimage.upload_token UUID and django_migrations
        psql(
            self.db,
            """
            CREATE TABLE django_migrations(id serial primary key, app text not null, name text not null);
            INSERT INTO django_migrations(app, name) VALUES
                ('catalog', '0046_stock_alert_requests'),
                ('catalog', '0047_productimage_upload_token'),
                ('catalog', '0048_merge_product_media_hotfix');
            CREATE TABLE stores_store(id serial primary key, name text not null);
            CREATE TABLE orders_order(id serial primary key, buyer text not null, total int not null);
            CREATE TABLE auth_user(id serial primary key, username text not null);
            CREATE TABLE catalog_productimage(
                id serial primary key,
                image text not null,
                upload_token uuid unique
            );
            INSERT INTO stores_store(name) SELECT 'store-' || g FROM generate_series(1, 10) g;
            INSERT INTO orders_order(buyer, total) SELECT 'buyer-' || g, g * 500 FROM generate_series(1, 50) g;
            INSERT INTO auth_user(username) SELECT 'user-' || g FROM generate_series(1, 8) g;
            """,
        )
        self.media = self.root / "media"
        (self.media / "stores").mkdir(parents=True)
        for i in range(5):
            rel = "stores/prod_%02d.jpg" % i
            (self.media / rel).write_bytes(os.urandom(1500) + ("IMG%d" % i).encode())
            psql(
                self.db,
                "INSERT INTO catalog_productimage(image, upload_token) VALUES ('%s', '%s')" % (rel, uuid.uuid4()),
            )

        u = urlparse(ADMIN_URL)
        self.env_file = self.root / "app.env"
        url = "postgres://%s%s@%s:%s/%s" % (
            u.username or "",
            (":" + u.password) if u.password else "",
            u.hostname,
            u.port or 5432,
            self.db,
        )
        self.env_file.write_text("DATABASE_URL=%s\nDJANGO_SECRET_KEY=CANARY-pkgb-secret-9999\n" % url, encoding="utf-8")

        self.deploy_conf = self.root / "deploy.conf"
        self.deploy_conf.write_text("[rastisi]\nservice=rastisi.service\n", encoding="utf-8")

        self.active_json = self.root / "active.json"
        self.active_json.write_text(json.dumps({"sha": SOURCE_SHA, "release": "20261209T000000Z-96b599604e87"}), encoding="utf-8")

        self.deploy_lock = self.root / "deploy.lock"
        self.deploy_lock.touch()

        self.pw_file = self.root / "restic.pw"
        self.pw_file.write_text("CANARY-pkgb-restic-pw-8888", encoding="utf-8")
        os.chmod(str(self.pw_file), 0o600)

        self.repo = self.root / "repo"
        self.state = self.root / "state"
        self.conf_path = self.root / "backup.conf"
        self.write_conf()

        self.env = dict(os.environ, RASTISI_BACKUP_CONF=str(self.conf_path))
        subprocess.run(
            [RESTIC, "init"],
            env=dict(self.env, RESTIC_REPOSITORY=str(self.repo), RESTIC_PASSWORD_FILE=str(self.pw_file)),
            check=True,
            capture_output=True,
        )

    def write_conf(self, **overrides):
        cfg = {
            "env_file": str(self.env_file),
            "state_dir": str(self.state),
            "deploy_lock_file": str(self.deploy_lock),
            "active_release_file": str(self.active_json),
            "restic_repository": str(self.repo),
            "restic_password_file": str(self.pw_file),
            "restic_cmd": RESTIC,
            "media_root": str(self.media),
            "pg_bin_dir": PG_BIN,
            "config_files": "%s, %s" % (self.env_file, self.deploy_conf),
            "check_read_data_subset": "100%",
            "min_dump_bytes": "1024",
            "min_free_mb": "16",
            "require_restore_for_release": "yes",
            "fail_on_concurrent_media_change": "yes",
            "retention": "yes",
            "retention_mode": "plan-only",
            "keep_sets": "3",
            "scheduled_max_age_minutes": "480",
            "release_max_age_minutes": "90",
            "drill_admin_url": ADMIN_URL,
            "critical_tables": "stores_store,orders_order,auth_user,catalog_productimage",
            "tmp_dir": str(self.root),
            "check_timer": "no",
        }
        cfg.update(overrides)
        lines = ["[backup]"] + ["%s = %s" % (k, v) for k, v in cfg.items()]
        self.conf_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def script(self, *args, check=None):
        proc = subprocess.run(
            [sys.executable, str(HERE.parent / "rastisi_backup.py")] + list(args),
            capture_output=True,
            text=True,
            env=self.env,
            timeout=900,
        )
        if check is not None:
            self.assertEqual(proc.returncode, check, proc.stdout + proc.stderr)
        return proc

    def repo_snapshot_ids(self):
        out = subprocess.run(
            [RESTIC, "snapshots", "--json"],
            env=dict(self.env, RESTIC_REPOSITORY=str(self.repo), RESTIC_PASSWORD_FILE=str(self.pw_file)),
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        return {s["id"] for s in json.loads(out or "[]")}

    def test_exact_snapshot_binding_manifest_and_post_hotfix_isolated_restore(self):
        self.script("run", check=0)
        last = json.loads((self.state / "last_backup.json").read_text())
        set_id = last["backup_set_id"]
        self.assertRegex(set_id, B.BACKUP_SET_ID_RE)
        self.assertFalse(last["release_eligible"], "must not be release-eligible before isolated restore drill")
        self.assertFalse((self.state / "release_evidence.json").exists())

        manifest = json.loads((self.state / "manifests" / ("%s.json" % set_id)).read_text())
        self.assertEqual(manifest["manifest_version"], 2)
        self.assertEqual(manifest["source_sha"], SOURCE_SHA)
        for kind in ("db", "media", "config"):
            self.assertRegex(manifest["snapshots"][kind]["id"], B.FULL_SNAPSHOT_ID_RE)
        self.assertEqual(manifest["snapshots"]["db"]["migrations_count"], 3)

        # Isolated restore drill verifies DB + full media inventory + DB-to-media refs + post-hotfix invariants + config
        self.script("restore-drill", "--set-id", set_id, check=0)
        manifest_after = json.loads((self.state / "manifests" / ("%s.json" % set_id)).read_text())
        self.assertTrue(manifest_after["release_eligible"])
        self.assertTrue(manifest_after["evidence"]["restore_drill_ok"])
        report = manifest_after["evidence"]["restore_report"]
        self.assertEqual(report["media"]["checked"], 5)
        self.assertEqual(report["media"]["db_media_refs_checked"], 5)
        self.assertTrue(report["invariants"]["productimage_upload_token_unique"])
        self.assertTrue(report["config"]["inventory_verified"])

        # Package D integration interface validates exact binding
        ok, why, binding = EV.verify_release_evidence(
            self.state,
            from_sha=SOURCE_SHA,
            target_sha=TARGET_SHA,
            artifact_sha256=ARTIFACT_SHA256,
            max_age_minutes=90,
            require_restore=True,
        )
        self.assertTrue(ok, why)
        self.assertEqual(binding["backup_set_id"], set_id)
        self.assertEqual(binding["source_sha"], SOURCE_SHA)
        self.assertEqual(binding["target_sha"], TARGET_SHA)
        self.assertEqual(binding["artifact_sha256"], ARTIFACT_SHA256)

    def test_missing_required_config_fails_closed(self):
        self.write_conf(config_files="%s, %s" % (self.env_file, self.root / "missing.conf"))
        proc = self.script("run")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("required config file(s) missing", proc.stdout)
        self.assertTrue((self.state / "BACKUP_FAILED").exists())
        self.assertFalse((self.state / "release_evidence.json").exists())

    def test_mismatched_media_and_missing_db_media_ref_fails_restore(self):
        psql(
            self.db,
            "INSERT INTO catalog_productimage(image, upload_token) VALUES ('stores/ghost_missing.jpg', '%s')" % uuid.uuid4(),
        )
        self.script("run", check=0)
        proc = self.script("restore-drill")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("absent from restored media snapshot", proc.stdout)
        self.assertFalse((self.state / "release_evidence.json").exists())

    def test_concurrent_media_write_delete_replacement_detected(self):
        conf = B.Conf(str(self.conf_path))
        orig_backup = B.restic_backup_exact

        def mutating_backup(tools, path, tags, host_label, timeout):
            res = orig_backup(tools, path, tags, host_label, timeout)
            if "media" in tags:
                # Simulate concurrent write + deletion during media snapshot
                (self.media / "stores" / "concurrent_new.jpg").write_bytes(b"race")
                (self.media / "stores" / "prod_00.jpg").unlink()
            return res

        with patch.object(B, "restic_backup_exact", side_effect=mutating_backup):
            rc = B.cmd_run(conf, type("Args", (), {"with_restore_drill": False})())
        self.assertEqual(rc, 1)
        self.assertTrue((self.state / "BACKUP_FAILED").exists())
        self.assertFalse((self.state / "release_evidence.json").exists())

    def test_four_verified_sets_retention_keeps_three_plus_pin_and_legacy_snapshots(self):
        # 1. Create a legacy/unclassified snapshot directly in restic (must NEVER be deleted)
        legacy_dir = self.root / "legacy"
        legacy_dir.mkdir()
        (legacy_dir / "old.txt").write_text("legacy-data", encoding="utf-8")
        proc = subprocess.run(
            [RESTIC, "backup", "--json", "--tag", "legacy-manual", str(legacy_dir)],
            env=dict(self.env, RESTIC_REPOSITORY=str(self.repo), RESTIC_PASSWORD_FILE=str(self.pw_file)),
            capture_output=True,
            text=True,
            check=True,
        )
        legacy_snaps = self.repo_snapshot_ids()
        self.assertEqual(len(legacy_snaps), 1)
        legacy_id = next(iter(legacy_snaps))

        # 2. Create 4 complete verified+restored backup sets
        set_ids = []
        for idx in range(4):
            psql(self.db, "INSERT INTO stores_store(name) VALUES ('batch-%d')" % idx)
            self.script("run", "--with-restore-drill", check=0)
            last = json.loads((self.state / "last_backup.json").read_text())
            set_ids.append(last["backup_set_id"])
            time.sleep(1.1)  # distinct UTC second in backup_set_id/finished_at

        s1, s2, s3, s4 = set_ids
        s1_manifest = json.loads((self.state / "manifests" / ("%s.json" % s1)).read_text())
        s1_snaps = {s1_manifest["snapshots"][k]["id"] for k in ("db", "media", "config")}

        # 3. Pin oldest set S1; default plan-only retention must keep S4,S3,S2 + pinned S1 + legacy (0 deletions)
        self.script("pin", s1, "--reason", "release-milestone", check=0)
        plan_out = json.loads(self.script("retention", check=0).stdout)
        self.assertEqual(plan_out["retained_set_ids"], [s4, s3, s2])
        self.assertEqual(plan_out["pinned_set_ids"], [s1])
        self.assertEqual(plan_out["forget_snapshot_ids"], [])
        self.assertIn(legacy_id, plan_out["legacy_snapshot_ids"])

        # 4. Unpin S1, pin S2; plan-only still deletes nothing; explicit --apply deletes ONLY S1's 3 snapshots
        self.script("unpin", s1, check=0)
        self.script("pin", s2, "--reason", "keep-s2", check=0)
        before_ids = self.repo_snapshot_ids()
        plan_dry = json.loads(self.script("retention", check=0).stdout)
        self.assertEqual(set(plan_dry["forget_snapshot_ids"]), s1_snaps)
        self.assertEqual(self.repo_snapshot_ids(), before_ids, "plan-only retention must be non-destructive")

        applied = json.loads(self.script("retention", "--apply", check=0).stdout)
        self.assertEqual(applied["status"], "completed")
        after_ids = self.repo_snapshot_ids()
        self.assertTrue(s1_snaps.isdisjoint(after_ids), "expired S1 snapshots should be removed")
        self.assertIn(legacy_id, after_ids, "legacy/unclassified snapshot MUST be preserved")
        for kept in (s2, s3, s4):
            m = json.loads((self.state / "manifests" / ("%s.json" % kept)).read_text())
            for k in ("db", "media", "config"):
                self.assertIn(m["snapshots"][k]["id"], after_ids)

    def test_tampered_manifest_stale_swapped_and_wrong_source_evidence_blocked(self):
        self.script("run", "--with-restore-drill", check=0)
        ev_path = self.state / "release_evidence.json"
        ev = json.loads(ev_path.read_text())
        set_id = ev["backup_set_id"]
        m_path = self.state / "manifests" / ("%s.json" % set_id)
        orig_m = m_path.read_text()

        # Wrong source_sha blocked
        ok, why, _ = EV.verify_release_evidence(self.state, from_sha="1" * 40)
        self.assertFalse(ok)
        self.assertIn("does not match active release", why)

        # Stale evidence (>90 min) blocked
        ok, why, _ = EV.verify_release_evidence(self.state, from_sha=SOURCE_SHA, now_ts=time.time() + 120 * 60)
        self.assertFalse(ok)
        self.assertIn("release limit 90", why)

        # Tampered manifest blocked
        m = json.loads(orig_m)
        m["database"] = "tampered_db"
        m_path.write_text(json.dumps(m), encoding="utf-8")
        ok, why, _ = EV.verify_release_evidence(self.state, from_sha=SOURCE_SHA)
        self.assertFalse(ok)
        self.assertIn("integrity check failed", why)

        # Swapped manifest (re-signed with different hash than evidence) blocked
        m["manifest_sha256"] = EV.canonical_sha256(m, exclude_keys=("manifest_sha256",))
        m_path.write_text(json.dumps(m), encoding="utf-8")
        ok, why, _ = EV.verify_release_evidence(self.state, from_sha=SOURCE_SHA)
        self.assertFalse(ok)
        self.assertIn("manifest_sha256 mismatch", why)
        m_path.write_text(orig_m, encoding="utf-8")

    def test_low_disk_space_fails_closed(self):
        self.write_conf(min_free_mb="999999999")
        proc = self.script("run")
        self.assertNotEqual(proc.returncode, 0)
        self.assertTrue((self.state / "BACKUP_FAILED").exists())
        self.assertFalse((self.state / "release_evidence.json").exists())

    def test_lock_races_and_deploy_lock_inode_preserved(self):
        inode_before = self.deploy_lock.stat().st_ino
        self.script("run", check=0)
        self.assertEqual(self.deploy_lock.stat().st_ino, inode_before, "deploy.lock inode must never change")

        with self.deploy_lock.open("r+") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            proc = self.script("run")
            self.assertEqual(proc.returncode, 75)
            self.assertFalse((self.state / "BACKUP_FAILED").exists())

    def test_prune_failure_and_crash_safe_retry_resume(self):
        for idx in range(4):
            psql(self.db, "INSERT INTO stores_store(name) VALUES ('pf-%d')" % idx)
            self.script("run", "--with-restore-drill", check=0)
            time.sleep(1.1)

        conf = B.Conf(str(self.conf_path))
        tools = B.Tools(conf)
        orig_restic = tools.restic_run

        def fail_on_prune(*args, **kw):
            if args and args[0] == "prune":
                raise B.BackupError("simulated restic prune I/O error")
            return orig_restic(*args, **kw)

        with patch.object(tools, "restic_run", side_effect=fail_on_prune), patch.object(B, "alert"):
            with self.assertRaises(B.BackupError):
                B._run_retention_locked(conf, tools, apply_plan=True, keep_sets=3)

        self.assertTrue((self.state / "RETENTION_FAILED").exists())
        plan = json.loads((self.state / "retention_plan.json").read_text())
        self.assertEqual(plan["status"], "prune_failed")

        # Release evidence must block while RETENTION_FAILED exists
        ok, why, _ = EV.verify_release_evidence(self.state, from_sha=SOURCE_SHA)
        self.assertFalse(ok)
        self.assertIn("retention/prune failure", why)

        # Crash-safe resume with working restic completes prune and clears RETENTION_FAILED
        resumed = json.loads(self.script("retention", "--apply", check=0).stdout)
        self.assertEqual(resumed["status"], "completed")
        self.assertFalse((self.state / "RETENTION_FAILED").exists())
        ok, why, _ = EV.verify_release_evidence(self.state, from_sha=SOURCE_SHA)
        self.assertTrue(ok, why)

    def test_monitor_and_scheduled_vs_release_freshness_distinction(self):
        self.script("run", "--with-restore-drill", check=0)
        # Backdate finished_at by 120 minutes: valid for 6h scheduled cadence (480m), stale for 90m release gate
        ts_120m = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 120 * 60))
        last = json.loads((self.state / "last_backup.json").read_text())
        last["finished_at"] = ts_120m
        (self.state / "last_backup.json").write_text(json.dumps(last), encoding="utf-8")

        st_proc = self.script("status", check=0)
        st = json.loads(st_proc.stdout)
        self.assertTrue(st["scheduled_fresh"])
        self.assertFalse(st["release_fresh"])
        self.script("monitor", check=0)

        # Backdate beyond 480m scheduled window -> monitor alerts and exits 1
        ts_500m = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 500 * 60))
        last["finished_at"] = ts_500m
        (self.state / "last_backup.json").write_text(json.dumps(last), encoding="utf-8")
        mon_fail = self.script("monitor")
        self.assertEqual(mon_fail.returncode, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
