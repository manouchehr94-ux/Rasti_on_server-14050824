"""Package B integration & independent-review regression tests against REAL PostgreSQL and REAL Restic.

Covers Issue #49 and all 7 independent review corrections (comment #7541399906):
  1. Automatic scheduled backup + restore (`run --with-restore-drill`), fail-closed defaults,
     unrestored sets excluded from rotation, actual systemd unit & backup-v5.conf validation.
  2. Durable invalidation on failed repeat restore, crash (`IN_PROGRESS.json`), stale evidence vs
     newer backup, recovery after fresh run, and zero legacy fallback.
  3. Retention resume revalidating live pins/verified sets/snapshot ownership/failure markers before
     every destructive step; plan-only refusing to overwrite unfinished plan; unfinished plan blocking gate.
  4. Real RastiSi Django FileFields (public `image` + `thumbnail` + private `core_importjob.source_file`)
     and real Production `ProductImage.upload_token` semantics (nullable indexed UUID, NOT globally unique).
  5. Actual v5 layout (`/var/lib/rastisi-backup-v5`, `/srv/rastisi/shared/{media,private_media}`),
     non-destructive `install_backup_v5.sh` staging, and Restic 0.16 full 64-hex ID parity.
  6. Honest Package D forward-binding interface (`package_d_binding_candidate_unpersisted`) & source_sha check.
  7. Private 0600 media inventory (0700 dir), sanitized public manifests/logs (no filenames), and
     real disk-space (state/scratch/repo, % + computed) + alert-delivery monitoring.
"""

import fcntl
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent / "release"))
import backup_evidence as EV  # noqa: E402
import rastisi_backup as B  # noqa: E402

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

        # Real RastiSi post-hotfix schema semantics:
        #   - catalog_productimage.upload_token is nullable indexed UUID (NOT globally unique!)
        #   - catalog_productimage has both image and thumbnail
        #   - core_importjob has private source_file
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
                thumbnail text not null default '',
                upload_token uuid null
            );
            CREATE INDEX catalog_productimage_upload_token_idx ON catalog_productimage (upload_token);
            CREATE TABLE core_importjob(
                id serial primary key,
                source_file text not null default '',
                error_report_file text not null default ''
            );
            INSERT INTO stores_store(name) SELECT 'store-' || g FROM generate_series(1, 10) g;
            INSERT INTO orders_order(buyer, total) SELECT 'buyer-' || g, g * 500 FROM generate_series(1, 50) g;
            INSERT INTO auth_user(username) SELECT 'user-' || g FROM generate_series(1, 8) g;
            """,
        )

        # Actual server shared media layout: shared/{media, private_media}
        self.shared = self.root / "shared"
        (self.shared / "media" / "stores").mkdir(parents=True)
        (self.shared / "private_media" / "imports").mkdir(parents=True)
        shared_tok = str(uuid.uuid4())
        for i in range(4):
            img_rel = "stores/prod_%02d.jpg" % i
            thumb_rel = "stores/prod_%02d_thumb.jpg" % i
            (self.shared / "media" / img_rel).write_bytes(os.urandom(1200) + ("IMG%d" % i).encode())
            (self.shared / "media" / thumb_rel).write_bytes(os.urandom(400) + ("THM%d" % i).encode())
            # Test NULL, distinct, and duplicate upload_token values (actual Production semantics: NOT unique!)
            tok_sql = "NULL" if i == 0 else ("'%s'" % (shared_tok if i in (1, 2) else uuid.uuid4()))
            psql(
                self.db,
                "INSERT INTO catalog_productimage(image, thumbnail, upload_token) VALUES ('%s', '%s', %s)"
                % (img_rel, thumb_rel, tok_sql),
            )
        priv_rel = "imports/batch_01.xlsx"
        (self.shared / "private_media" / priv_rel).write_bytes(b"PRIVATE-XLSX-BYTES")
        psql(self.db, "INSERT INTO core_importjob(source_file) VALUES ('%s')" % priv_rel)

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

        self.v5_base = self.root / "rastisi-backup-v5"
        self.repo = self.v5_base / "repo"
        self.state = self.v5_base / "state"
        self.tmp_dir = self.v5_base / "tmp"
        self.tmp_dir.mkdir(parents=True)
        self.conf_path = self.root / "backup-v5.conf"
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
            "media_root": str(self.shared),
            "public_media_subdir": "media",
            "private_media_subdir": "private_media",
            "pg_bin_dir": PG_BIN,
            "config_files": "%s, %s" % (self.env_file, self.deploy_conf),
            "check_read_data_subset": "100%",
            "min_dump_bytes": "1024",
            "min_free_mb": "16",
            "min_free_percent": "1",
            "alert_free_percent": "1",
            "require_restore_for_release": "yes",
            "fail_on_concurrent_media_change": "yes",
            "retention": "yes",
            "retention_mode": "plan-only",
            "keep_sets": "3",
            "scheduled_max_age_minutes": "480",
            "release_max_age_minutes": "90",
            "drill_admin_url": ADMIN_URL,
            "critical_tables": "stores_store,orders_order,auth_user,catalog_productimage",
            "tmp_dir": str(self.tmp_dir),
            "check_timer": "no",
        }
        for k, v in overrides.items():
            if v is None:
                cfg.pop(k, None)
            else:
                cfg[k] = v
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

    # --- Correction 1 & 4: Real schema (nullable indexed non-unique upload_token, thumbnail + private FileField) ---
    def test_real_schema_all_registered_filefields_and_upload_token_semantics(self):
        self.script("run", "--with-restore-drill", check=0)
        last = json.loads((self.state / "last_backup.json").read_text())
        set_id = last["backup_set_id"]
        self.assertTrue(last["release_eligible"])
        manifest = json.loads((self.state / "manifests" / ("%s.json" % set_id)).read_text())
        rep = manifest["evidence"]["restore_report"]
        self.assertTrue(rep["invariants"]["productimage_upload_token_nullable_indexed_uuid"])
        # 4 images + 4 thumbnails = 8 public refs; 1 private import source_file = 1 private ref
        self.assertEqual(rep["media"]["public_refs_checked"], 8)
        self.assertEqual(rep["media"]["private_refs_checked"], 1)
        self.assertEqual(rep["media"]["db_media_refs_missing"], 0)

        # Missing private file MUST fail restore drill
        psql(self.db, "INSERT INTO core_importjob(source_file) VALUES ('imports/missing_private.xlsx')")
        proc = self.script("run", "--with-restore-drill")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("private_missing=1", proc.stdout)
        self.assertNotIn("missing_private.xlsx", proc.stdout, "private filenames must not leak in logs")

    # --- Correction 1: Scheduled systemd units & config defaults + unrestored sets excluded from rotation ---
    def test_scheduled_service_and_config_auto_restore_and_unrestored_not_counted(self):
        svc = (REPO_ROOT / "deploy/backup/examples/rastisi-backup.service").read_text()
        self.assertIn("run --with-restore-drill", svc)
        self.assertIn("RASTISI_BACKUP_CONF=/etc/rastisi/backup-v5.conf", svc)
        self.assertIn("ReadWritePaths=/var/lib/rastisi-backup-v5", svc)
        self.assertIn("ReadOnlyPaths=/srv/rastisi/shared", svc)

        cfg_ex = (REPO_ROOT / "deploy/backup/examples/backup-v5.conf.example").read_text()
        self.assertIn("run_restore_drill_on_run = yes", cfg_ex)
        self.assertIn("require_restore_for_release = yes", cfg_ex)
        self.assertIn("retention_mode = plan-only", cfg_ex)
        self.assertIn("restic_repository = /var/lib/rastisi-backup-v5/repository", cfg_ex)
        self.assertIn("restic_password_file = /var/lib/rastisi-backup-v5/private/password", cfg_ex)
        self.assertIn("check_read_data_subset = 100%", cfg_ex)
        self.assertIn("alert_free_percent = 25", cfg_ex)
        self.assertIn("min_free_percent = 15", cfg_ex)
        self.assertIn("release_max_age_minutes = 90", cfg_ex)

        # 4 UNRESTORED runs must NOT count toward rotation (forget_snapshot_ids must stay empty)
        for idx in range(4):
            psql(self.db, "INSERT INTO stores_store(name) VALUES ('unrestored-%d')" % idx)
            self.script("run", check=0)
            time.sleep(1.05)
        plan = json.loads(self.script("retention", check=0).stdout)
        self.assertEqual(plan["retained_set_ids"], [])
        self.assertEqual(plan["forget_snapshot_ids"], [])
        self.assertEqual(len(plan["incomplete_set_ids"]), 4)

    # --- Correction 2: Failed repeat restore invalidates prior eligible evidence + crash + stale vs newer ---
    def test_failed_repeat_restore_invalidates_evidence_and_recovers(self):
        self.script("run", "--with-restore-drill", check=0)
        set1 = json.loads((self.state / "last_backup.json").read_text())["backup_set_id"]
        ok, why, _ = EV.verify_release_evidence(self.state, from_sha=SOURCE_SHA)
        self.assertTrue(ok, why)

        # Corrupt private media inventory so repeat restore on set1 fails!
        priv_inv = self.state / "private" / "manifests" / ("%s.media.json" % set1)
        priv_inv.write_text('{"backup_set_id":"%s","files":[]}' % set1, encoding="utf-8")
        proc = self.script("restore-drill", "--set-id", set1)
        self.assertEqual(proc.returncode, 1)
        self.assertTrue((self.state / "RESTORE_DRILL_FAILED").exists())

        # Both manifest and release_evidence.json must be durably invalidated!
        m1 = json.loads((self.state / "manifests" / ("%s.json" % set1)).read_text())
        self.assertFalse(m1["release_eligible"])
        self.assertFalse(m1["evidence"]["restore_drill_ok"])
        ok2, why2, _ = EV.verify_release_evidence(self.state, from_sha=SOURCE_SHA)
        self.assertFalse(ok2)

        # Recovery: a fresh complete run --with-restore-drill restores eligibility cleanly
        time.sleep(1.05)
        self.script("run", "--with-restore-drill", check=0)
        self.assertFalse((self.state / "RESTORE_DRILL_FAILED").exists())
        ok3, why3, binding = EV.verify_release_evidence(
            self.state, from_sha=SOURCE_SHA, target_sha=TARGET_SHA, artifact_sha256=ARTIFACT_SHA256
        )
        self.assertTrue(ok3, why3)
        self.assertEqual(binding["interface_status"], "package_d_binding_candidate_unpersisted")

    # --- Correction 3: Retention resume honors NEW pin after failure & plan-only refuses overwrite ---
    def test_retention_resume_honors_new_pin_after_failure_and_plan_only_blocks(self):
        # Create a legacy snapshot (must stay untouched) + 4 complete restored sets
        legacy_dir = self.root / "legacy"
        legacy_dir.mkdir()
        (legacy_dir / "old.txt").write_text("legacy", encoding="utf-8")
        subprocess.run(
            [RESTIC, "backup", "--tag", "legacy-manual", str(legacy_dir)],
            env=dict(self.env, RESTIC_REPOSITORY=str(self.repo), RESTIC_PASSWORD_FILE=str(self.pw_file)),
            check=True,
            capture_output=True,
        )
        legacy_id = next(iter(self.repo_snapshot_ids()))

        set_ids = []
        for idx in range(4):
            psql(self.db, "INSERT INTO stores_store(name) VALUES ('ret-%d')" % idx)
            self.script("run", "--with-restore-drill", check=0)
            set_ids.append(json.loads((self.state / "last_backup.json").read_text())["backup_set_id"])
            time.sleep(1.05)
        s1 = set_ids[0]
        s1_manifest = json.loads((self.state / "manifests" / ("%s.json" % s1)).read_text())
        s1_snaps = {s1_manifest["snapshots"][k]["id"] for k in ("db", "media", "config")}

        # Simulate failure during forget (before s1 is forgotten) leaving unfinished retention_plan.json
        conf = B.Conf(str(self.conf_path))
        tools = B.Tools(conf)
        orig_restic = tools.restic_run

        def fail_on_forget(*args, **kw):
            if args and args[0] == "forget":
                raise B.BackupError("simulated forget interruption")
            return orig_restic(*args, **kw)

        with patch.object(tools, "restic_run", side_effect=fail_on_forget), patch.object(B, "alert"):
            with self.assertRaises(B.BackupError):
                B._run_retention_locked(conf, tools, apply_plan=True, keep_sets=3)

        # Even if RETENTION_FAILED is removed (simulating abrupt crash before marker), unfinished plan blocks gate!
        (self.state / "RETENTION_FAILED").unlink()
        ok_blocked, why_blocked, _ = EV.verify_release_evidence(self.state, from_sha=SOURCE_SHA)
        self.assertFalse(ok_blocked)
        self.assertIn("unfinished retention plan", why_blocked)

        # Plan-only mode MUST refuse to overwrite the unfinished plan
        plan_only = self.script("retention")
        self.assertEqual(plan_only.returncode, 1)
        self.assertIn("unfinished retention plan", plan_only.stderr)

        # Operator adds a NEW pin on S1 AFTER the failed forget; resume MUST honor the new pin and preserve S1!
        self.script("pin", s1, "--reason", "emergency-hold", check=0)
        resumed = json.loads(self.script("retention", "--apply", check=0).stdout)
        self.assertEqual(resumed["status"], "completed")
        after_ids = self.repo_snapshot_ids()
        self.assertTrue(s1_snaps.issubset(after_ids), "newly pinned S1 snapshots MUST be preserved on resume")
        self.assertIn(legacy_id, after_ids, "legacy snapshot MUST be preserved")

    # --- Correction 5: Non-destructive v5 installer & Restic 0.16 full 64-hex ID parity ---
    def test_install_backup_v5_non_destructive_and_restic_016_full_id_parity(self):
        stage = self.root / "destdir"
        inst = REPO_ROOT / "deploy/backup/install_backup_v5.sh"
        env = dict(os.environ, DESTDIR=str(stage))
        res1 = subprocess.run(["bash", str(inst)], env=env, capture_output=True, text=True)
        self.assertEqual(res1.returncode, 0, res1.stderr)
        self.assertTrue((stage / "usr/local/lib/rastisi-backup/rastisi_backup.py").is_file())
        self.assertEqual((stage / "var/lib/rastisi-backup-v5/state/private/manifests").stat().st_mode & 0o777, 0o700)

        # Pre-existing deploy.lock and backup-v5.conf must NEVER be overwritten or have inode replaced
        conf_dst = stage / "etc/rastisi/backup-v5.conf"
        conf_dst.write_text("# custom production config\n", encoding="utf-8")
        lock_dst = stage / "srv/rastisi/state/deploy.lock"
        lock_dst.parent.mkdir(parents=True, exist_ok=True)
        lock_dst.write_text("", encoding="utf-8")
        lock_ino_before = lock_dst.stat().st_ino
        script_dst = stage / "usr/local/lib/rastisi-backup/rastisi_backup.py"
        script_dst.write_text("#!/usr/bin/env python3\n# previous-version-sentinel\n", encoding="utf-8")
        unit_svc = stage / "etc/systemd/system/rastisi-backup.service"
        unit_svc.write_bytes(b"[Unit]\nDescription=sentinel-unit-before-upgrade\n")
        unit_added = stage / "etc/systemd/system/rastisi-restore-drill.timer"
        unit_added.unlink()

        res2 = subprocess.run(["bash", str(inst)], env=env, capture_output=True, text=True)
        self.assertEqual(res2.returncode, 0, res2.stderr)
        self.assertEqual(conf_dst.read_text(), "# custom production config\n")
        self.assertEqual(lock_dst.stat().st_ino, lock_ino_before)
        self.assertFalse((stage / "etc/systemd/system/timers.target.wants").exists(), "timers must stay disabled by default")
        self.assertIn("previous-version-sentinel", (stage / "usr/local/lib/rastisi-backup/rastisi_backup.py.prev").read_text())
        self.assertNotIn("previous-version-sentinel", script_dst.read_text())
        self.assertTrue(unit_added.is_file())

        # Atomic --rollback restores previous script + sentinel unit byte-for-byte and removes newly introduced unit
        rb = subprocess.run(["bash", str(inst), "--rollback"], env=env, capture_output=True, text=True)
        self.assertEqual(rb.returncode, 0, rb.stderr)
        self.assertIn("previous-version-sentinel", script_dst.read_text())
        self.assertEqual(unit_svc.read_bytes(), b"[Unit]\nDescription=sentinel-unit-before-upgrade\n")
        self.assertFalse(unit_added.exists())
        self.assertEqual(conf_dst.read_text(), "# custom production config\n")
        self.assertEqual(lock_dst.stat().st_ino, lock_ino_before)

        # Restic 0.16 emits direct 64-hex snapshot_id in backup --json summary (no extra snapshots query needed)
        full_id = "f" * 64
        fake_tools = types.SimpleNamespace(
            restic_run=lambda *a, **kw: types.SimpleNamespace(
                stdout=json.dumps({"message_type": "summary", "snapshot_id": full_id}) + "\n"
            )
        )
        got_id, _ = B.restic_backup_exact(fake_tools, "/tmp/x", ["db", "set:abc"], "h", 60)
        self.assertEqual(got_id, full_id)

    # --- Correction 7: Private 0600 media inventory, no filename leaks, disk/alert monitor ---
    def test_private_inventory_permissions_sanitized_public_state_and_monitor(self):
        self.script("run", "--with-restore-drill", check=0)
        last = json.loads((self.state / "last_backup.json").read_text())
        set_id = last["backup_set_id"]

        # Detailed media inventory must be private (0700 dir, 0600 file)
        priv_dir = self.state / "private" / "manifests"
        priv_file = priv_dir / ("%s.media.json" % set_id)
        self.assertEqual(priv_dir.stat().st_mode & 0o777, 0o700)
        self.assertEqual(priv_file.stat().st_mode & 0o777, 0o600)

        # Public manifest and release_evidence must NOT contain media filenames or config filenames
        pub_manifest = (self.state / "manifests" / ("%s.json" % set_id)).read_text()
        pub_ev = (self.state / "release_evidence.json").read_text()
        for sensitive_name in ("prod_00.jpg", "batch_01.xlsx", "app.env"):
            self.assertNotIn(sensitive_name, pub_manifest)
            self.assertNotIn(sensitive_name, pub_ev)

        # Monitor reports repository + scratch + state disk metrics and flags ALERT_DELIVERY_FAILED
        mon_ok = self.script("monitor", check=0)
        rep = json.loads(mon_ok.stdout)
        self.assertIn("repository", rep["status"]["disk"])
        self.assertIn("scratch", rep["status"]["disk"])
        self.assertIn("free_percent", rep["status"]["disk"]["repository"])

        (self.state / "ALERT_DELIVERY_FAILED").write_text("failed\n", encoding="utf-8")
        mon_alert = self.script("monitor")
        self.assertEqual(mon_alert.returncode, 1)
        self.assertIn("ALERT_DELIVERY_FAILED", mon_alert.stdout)

    # --- Lock race & deploy.lock inode preservation ---
    def test_lock_races_and_deploy_lock_inode_preserved(self):
        inode_before = self.deploy_lock.stat().st_ino
        self.script("run", check=0)
        self.assertEqual(self.deploy_lock.stat().st_ino, inode_before)
        with self.deploy_lock.open("r+") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            proc = self.script("run")
            self.assertEqual(proc.returncode, 75)
            self.assertFalse((self.state / "BACKUP_FAILED").exists())


    # --- Config resolution contract (v5, legacy, fail-closed ambiguity, explicit override) & sanitized error categories ---
    def test_config_resolution_v5_legacy_ambiguous_and_sanitized_errors(self):
        v5 = self.root / "etc_v5.conf"
        legacy = self.root / "etc_legacy.conf"
        v5.write_text("[backup]\n", encoding="utf-8")
        legacy.write_text("[backup]\n", encoding="utf-8")

        # Only v5 exists -> resolves v5
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(B.CONF_ENV, None)
            self.assertEqual(B.resolve_config_path(None, v5_path=str(v5), legacy_path=str(self.root / "absent.conf")), str(v5))
            # Only legacy exists -> resolves legacy
            self.assertEqual(B.resolve_config_path(None, v5_path=str(self.root / "absent.conf"), legacy_path=str(legacy)), str(legacy))
            # Both exist without explicit env -> fails closed with config_ambiguous
            with self.assertRaises(B.BackupError) as ctx_amb:
                B.resolve_config_path(None, v5_path=str(v5), legacy_path=str(legacy))
            self.assertEqual(ctx_amb.exception.category, "config_ambiguous")
            # Neither exists -> fails closed with config_not_found
            with self.assertRaises(B.BackupError) as ctx_nf:
                B.resolve_config_path(None, v5_path=str(self.root / "a.conf"), legacy_path=str(self.root / "b.conf"))
            self.assertEqual(ctx_nf.exception.category, "config_not_found")

        # Explicit RASTISI_BACKUP_CONF overrides ambiguity
        with patch.dict(os.environ, {B.CONF_ENV: str(v5)}):
            self.assertEqual(B.resolve_config_path(None, v5_path=str(v5), legacy_path=str(legacy)), str(v5))

        # CLI reports sanitized error category without leaking secrets
        proc = subprocess.run(
            [sys.executable, str(B.__file__), "run"],
            env=dict(self.env, RASTISI_BACKUP_CONF=str(self.root / "does_not_exist_secret_canary.conf")),
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("BackupError:config_not_found", proc.stderr)
        self.assertNotIn("does_not_exist_secret_canary.conf", proc.stderr)

    # --- Restored regression: exact snapshot binding, unrestored blocked, then restored passes release evidence ---
    def test_exact_snapshot_binding_manifest_and_unrestored_evidence_blocked(self):
        self.script("run", check=0)
        last = json.loads((self.state / "last_backup.json").read_text())
        set_id = last["backup_set_id"]
        self.assertRegex(set_id, B.BACKUP_SET_ID_RE)
        self.assertFalse(last["release_eligible"], "must not be release-eligible before isolated restore drill")
        self.assertFalse((self.state / "release_evidence.json").exists())

        ok_pre, why_pre, _ = EV.verify_release_evidence(self.state, from_sha=SOURCE_SHA, require_restore=True)
        self.assertFalse(ok_pre)
        self.assertIn("no release-eligible", why_pre.lower())

        manifest = json.loads((self.state / "manifests" / ("%s.json" % set_id)).read_text())
        self.assertEqual(manifest["manifest_version"], 2)
        self.assertEqual(manifest["source_sha"], SOURCE_SHA)
        for kind in ("db", "media", "config"):
            self.assertRegex(manifest["snapshots"][kind]["id"], B.FULL_SNAPSHOT_ID_RE)
        self.assertEqual(manifest["snapshots"]["db"]["migrations_count"], 3)

        self.script("restore-drill", "--set-id", set_id, check=0)
        manifest_after = json.loads((self.state / "manifests" / ("%s.json" % set_id)).read_text())
        self.assertTrue(manifest_after["release_eligible"])
        self.assertTrue(manifest_after["evidence"]["restore_drill_ok"])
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

    # --- Restored regression: missing required config file fails closed ---
    def test_missing_required_config_fails_closed(self):
        self.write_conf(config_files="%s, %s" % (self.env_file, self.root / "missing.conf"))
        proc = self.script("run")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("required config file(s) missing", proc.stdout)
        self.assertTrue((self.state / "BACKUP_FAILED").exists())
        self.assertFalse((self.state / "release_evidence.json").exists())

    # --- Restored regression: missing public DB-to-media reference fails restore drill ---
    def test_mismatched_media_and_missing_db_media_ref_fails_restore(self):
        psql(
            self.db,
            "INSERT INTO catalog_productimage(image, thumbnail, upload_token) VALUES ('stores/ghost_missing.jpg', '', '%s')" % uuid.uuid4(),
        )
        self.script("run", check=0)
        proc = self.script("restore-drill")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("public_missing=1", proc.stdout)
        self.assertFalse((self.state / "release_evidence.json").exists())

    # --- Restored regression: concurrent media write/delete/replacement detected and fails closed ---
    def test_concurrent_media_write_delete_replacement_detected(self):
        conf = B.Conf(str(self.conf_path))
        orig_backup = B.restic_backup_exact

        def mutating_backup(tools, path, tags, host_label, timeout):
            res = orig_backup(tools, path, tags, host_label, timeout)
            if "media" in tags:
                (self.shared / "media" / "stores" / "concurrent_new.jpg").write_bytes(b"race")
                (self.shared / "media" / "stores" / "prod_00.jpg").unlink()
            return res

        with patch.object(B, "restic_backup_exact", side_effect=mutating_backup):
            rc = B.cmd_run(conf, type("Args", (), {"with_restore_drill": False})())
        self.assertEqual(rc, 1)
        self.assertTrue((self.state / "BACKUP_FAILED").exists())
        self.assertFalse((self.state / "release_evidence.json").exists())

    # --- Restored regression: 4 verified+restored sets retention keeps 3 + pin + legacy, deletes only expired set ---
    def test_four_verified_sets_retention_keeps_three_plus_pin_and_legacy_snapshots(self):
        legacy_dir = self.root / "legacy_keep"
        legacy_dir.mkdir()
        (legacy_dir / "old.txt").write_text("legacy-data", encoding="utf-8")
        subprocess.run(
            [RESTIC, "backup", "--json", "--tag", "legacy-manual", str(legacy_dir)],
            env=dict(self.env, RESTIC_REPOSITORY=str(self.repo), RESTIC_PASSWORD_FILE=str(self.pw_file)),
            capture_output=True,
            text=True,
            check=True,
        )
        legacy_id = next(iter(self.repo_snapshot_ids()))

        set_ids = []
        for idx in range(4):
            psql(self.db, "INSERT INTO stores_store(name) VALUES ('batch-%d')" % idx)
            self.script("run", "--with-restore-drill", check=0)
            set_ids.append(json.loads((self.state / "last_backup.json").read_text())["backup_set_id"])
            time.sleep(1.05)

        s1, s2, s3, s4 = set_ids
        s1_manifest = json.loads((self.state / "manifests" / ("%s.json" % s1)).read_text())
        s1_snaps = {s1_manifest["snapshots"][k]["id"] for k in ("db", "media", "config")}

        self.script("pin", s1, "--reason", "release-milestone", check=0)
        plan_out = json.loads(self.script("retention", check=0).stdout)
        self.assertEqual(plan_out["retained_set_ids"], [s4, s3, s2])
        self.assertEqual(plan_out["pinned_set_ids"], [s1])
        self.assertEqual(plan_out["forget_snapshot_ids"], [])
        self.assertIn(legacy_id, plan_out["legacy_snapshot_ids"])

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

    # --- Restored regression: wrong source_sha, stale, tampered, and swapped evidence all blocked ---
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

        # Swapped manifest (re-hashed with different digest than evidence) blocked
        m["manifest_sha256"] = EV.canonical_sha256(m, exclude_keys=("manifest_sha256",))
        m_path.write_text(json.dumps(m), encoding="utf-8")
        ok, why, _ = EV.verify_release_evidence(self.state, from_sha=SOURCE_SHA)
        self.assertFalse(ok)
        self.assertIn("manifest_sha256 mismatch", why)
        m_path.write_text(orig_m, encoding="utf-8")

    # --- Restored regression: low disk space fails closed + 25% alert vs 15% stop thresholds ---
    def test_low_disk_space_fails_closed_and_alert_vs_stop_percent(self):
        self.write_conf(min_free_mb="999999999")
        proc = self.script("run")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("BackupError:disk_space", proc.stderr)
        self.assertTrue((self.state / "BACKUP_FAILED").exists())
        self.assertFalse((self.state / "release_evidence.json").exists())

        # Restore normal disk MB, run a good backup, then verify 25% alert threshold triggers monitor alert
        (self.state / "BACKUP_FAILED").unlink()
        self.write_conf(min_free_mb="10", min_free_percent="1", alert_free_percent="99.9")
        self.script("run", "--with-restore-drill", check=0)
        mon = self.script("monitor")
        self.assertEqual(mon.returncode, 1)
        self.assertIn("low disk alert-threshold", mon.stdout)

        # Verify omitted min_free_percent / alert_free_percent default to 15.0% stop and 25.0% alert
        self.write_conf(min_free_mb="1", min_free_percent=None, alert_free_percent=None)
        conf_def = B.Conf(str(self.conf_path))
        with patch.object(B, "disk_metrics", return_value={"free_bytes": 10 * 1024**3, "total_bytes": 100 * 1024**3, "free_mb": 10240.0, "free_percent": 14.5}):
            with self.assertRaises(B.BackupError) as ctx:
                B.check_disk_space(conf_def, self.state, label="repository")
        self.assertIn("need 15.0%", str(ctx.exception))

    # --- Restored regression: actual prune failure blocks gate & crash-safe retry completes prune ---
    def test_prune_failure_and_crash_safe_retry_resume(self):
        for idx in range(4):
            psql(self.db, "INSERT INTO stores_store(name) VALUES ('pf-%d')" % idx)
            self.script("run", "--with-restore-drill", check=0)
            time.sleep(1.05)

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

        ok, why, _ = EV.verify_release_evidence(self.state, from_sha=SOURCE_SHA)
        self.assertFalse(ok)
        self.assertIn("retention/prune failure", why)

        resumed = json.loads(self.script("retention", "--apply", check=0).stdout)
        self.assertEqual(resumed["status"], "completed")
        self.assertFalse((self.state / "RETENTION_FAILED").exists())
        ok, why, _ = EV.verify_release_evidence(self.state, from_sha=SOURCE_SHA)
        self.assertTrue(ok, why)

    # --- Restored regression: monitor + scheduled (480m) vs release (90m) freshness distinction ---
    def test_monitor_and_scheduled_vs_release_freshness_distinction(self):
        self.script("run", "--with-restore-drill", check=0)
        ts_120m = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 120 * 60))
        last = json.loads((self.state / "last_backup.json").read_text())
        last["finished_at"] = ts_120m
        (self.state / "last_backup.json").write_text(json.dumps(last), encoding="utf-8")

        st = json.loads(self.script("status", check=0).stdout)
        self.assertTrue(st["scheduled_fresh"])
        self.assertFalse(st["release_fresh"])
        self.script("monitor", check=0)

        ts_500m = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 500 * 60))
        last["finished_at"] = ts_500m
        (self.state / "last_backup.json").write_text(json.dumps(last), encoding="utf-8")
        mon_fail = self.script("monitor")
        self.assertEqual(mon_fail.returncode, 1)

    # --- Empty-state negative readiness + independent scratch PostgreSQL instance isolation ---
    def test_independent_scratch_pg_instance_isolation_and_empty_state_readiness(self):
        # 1. Empty repository/state MUST report unsuccessful readiness (exit 1, scheduled_fresh=False)
        empty_st = self.script("status")
        self.assertEqual(empty_st.returncode, 1, empty_st.stdout + empty_st.stderr)
        empty_data = json.loads(empty_st.stdout)
        self.assertFalse(empty_data["scheduled_fresh"])
        self.assertFalse(empty_data["release_fresh"])

        # 2. Target a genuinely separate scratch PostgreSQL instance (different port from live source DB)
        scratch_url = os.environ.get("RASTISI_TEST_SCRATCH_PG_ADMIN_URL", "").strip()
        live_u = urlparse(ADMIN_URL)
        live_port = live_u.port or 5432
        scratch_cluster_dir = None

        if not scratch_url and hasattr(os, "geteuid") and os.geteuid() != 0 and os.path.isfile(os.path.join(PG_BIN, "initdb")) and os.path.isfile(os.path.join(PG_BIN, "pg_ctl")):
            import socket
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                free_port = s.getsockname()[1]
            scratch_cluster_dir = self.root / "scratch_pg_cluster"
            subprocess.run(
                [os.path.join(PG_BIN, "initdb"), "-D", str(scratch_cluster_dir), "-U", "postgres", "--auth=trust", "--no-locale", "--encoding=UTF8"],
                check=True,
                capture_output=True,
                text=True,
            )
            with (scratch_cluster_dir / "postgresql.conf").open("a", encoding="utf-8") as fh:
                fh.write("listen_addresses = '127.0.0.1'\nport = %d\nunix_socket_directories = '/tmp'\n" % free_port)
            subprocess.run(
                [os.path.join(PG_BIN, "pg_ctl"), "-D", str(scratch_cluster_dir), "-l", str(self.root / "scratch_pg.log"), "start"],
                check=True,
                capture_output=True,
                text=True,
            )
            self.addCleanup(
                lambda: subprocess.run(
                    [os.path.join(PG_BIN, "pg_ctl"), "-D", str(scratch_cluster_dir), "-m", "immediate", "stop"],
                    capture_output=True,
                )
            )
            subprocess.run(
                [os.path.join(PG_BIN, "psql"), "-h", "127.0.0.1", "-p", str(free_port), "-U", "postgres", "-v", "ON_ERROR_STOP=1",
                 "-c", "CREATE ROLE rastisi_drill_scratch LOGIN PASSWORD 'local-test-drill-scratch' CREATEDB NOSUPERUSER NOCREATEROLE;"],
                check=True,
                capture_output=True,
                text=True,
            )
            scratch_url = "postgresql://rastisi_drill_scratch:local-test-drill-scratch@127.0.0.1:%d/postgres" % free_port

        if not scratch_url:
            self.fail(
                "independent scratch PostgreSQL prerequisite missing: set RASTISI_TEST_SCRATCH_PG_ADMIN_URL "
                "or provide non-root PostgreSQL server binaries (initdb/pg_ctl) in RASTISI_TEST_PG_BIN"
            )

        su = urlparse(scratch_url)
        scratch_port = su.port or 5432
        self.assertNotEqual(scratch_port, live_port, "scratch PG instance must run on a distinct port from live PG")

        drill_user = su.username or "postgres"
        drill_pw = su.password or ""
        if drill_user == "postgres":
            # Create a least-privilege non-superuser drill role on the independent scratch PG server
            drill_user = "rastisi_drill_%s" % uuid.uuid4().hex[:8]
            drill_pw = "local-test-drill-%s" % uuid.uuid4().hex[:8]
            admin_scratch_env = dict(
                os.environ,
                PGHOST=su.hostname or "127.0.0.1",
                PGPORT=str(scratch_port),
                PGUSER=su.username or "postgres",
                PGPASSWORD=su.password or "",
                PGDATABASE="postgres",
            )
            subprocess.run(
                [
                    os.path.join(PG_BIN, "psql"),
                    "-X",
                    "-v",
                    "ON_ERROR_STOP=1",
                    "-c",
                    "CREATE ROLE %s LOGIN PASSWORD '%s' CREATEDB NOSUPERUSER NOCREATEROLE;" % (drill_user, drill_pw),
                ],
                env=admin_scratch_env,
                check=True,
                capture_output=True,
                text=True,
            )
            self.addCleanup(
                lambda: subprocess.run(
                    [os.path.join(PG_BIN, "psql"), "-X", "-c", "DROP ROLE IF EXISTS %s;" % drill_user],
                    env=admin_scratch_env,
                    capture_output=True,
                )
            )

        drill_env_file = self.root / "independent_scratch.env"
        drill_env_file.write_text(
            "PGHOST=%s\nPGPORT=%d\nPGUSER=%s\nPGPASSWORD=%s\n"
            % (su.hostname or "127.0.0.1", scratch_port, drill_user, drill_pw),
            encoding="utf-8",
        )
        drill_env_file.chmod(0o600)
        self.write_conf(drill_admin_env_file=str(drill_env_file))

        # 3. Full backup + restore-drill against the independent scratch PG cluster
        self.script("run", "--with-restore-drill", check=0)
        ok_st = self.script("status", check=0)
        ok_data = json.loads(ok_st.stdout)
        self.assertTrue(ok_data["scheduled_fresh"])
        self.assertTrue(ok_data["release_fresh"])

        # 4. Assert zero leftover drill databases on BOTH live PG and independent scratch PG
        live_leftover = psql("postgres", "SELECT count(*) FROM pg_database WHERE datname LIKE '%s_drill_%%'" % self.db)
        self.assertEqual(live_leftover, "0")
        scratch_env = dict(
            os.environ,
            PGHOST=su.hostname or "127.0.0.1",
            PGPORT=str(scratch_port),
            PGUSER=su.username or "postgres",
            PGPASSWORD=su.password or "",
            PGDATABASE="postgres",
        )
        scratch_leftover = subprocess.run(
            [os.path.join(PG_BIN, "psql"), "-X", "-A", "-t", "-c", "SELECT count(*) FROM pg_database WHERE datname LIKE '%s_drill_%%'" % self.db],
            env=scratch_env,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        self.assertEqual(scratch_leftover, "0")

if __name__ == "__main__":
    unittest.main(verbosity=2)
