#!/usr/bin/env python3
"""Real-application rehearsal of the whole release system. NO mocks of the application, database, cache, web server or probes:

  real Django project (the production commit), real Gunicorn, real PostgreSQL, real Redis, real rastisi_probe.py / rastisi_smoke.py,
  real build_release.py artifacts (hashed wheelhouse), real stage/activate/rollback through the SSH gate code path, real restic backup.

Only systemd is replaced by selftest/fake_service_manager.py (one unit, restart semantics identical in the way that matters:
the working directory is resolved from <base>/current at restart time).

Scenario (each step asserts and prints):
  0  production-as-it-is: commit PROD deployed the OLD way (checkout + venv + gunicorn), DB migrated, customer data created
  1  cutover: register the running deployment as release 'legacy-*' (nothing moved, nothing restarted by the tool)
  2  deploy the CAPTCHA commit through the gate (stage over stdin, detached activate, follow): no migrations, verified, previous kept
  3  roll back to the legacy release; verified; roll forward again
  4  deploy a deliberately broken commit: post-switch smoke fails -> automatic rollback to the CAPTCHA release
  5  Redis down -> pre-flight stops the deploy, nothing changes; Redis back
  6  additive migration: refused without a verified backup; real restic backup; deployed; rollback of the CODE keeps the column and the
     old code runs against the new schema
  7  the actual candidate commit: real backup and exact-SHA activation for compatible changes; unsafe online changes are refused
  8  persistent data (database rows, media, uploaded files) identical to step 0 throughout; no secret anywhere in logs/history

Needs: RASTISI_TEST_PG_BIN, RASTISI_TEST_PG_ADMIN_URL (disposable server), RASTISI_TEST_REDIS_BIN (redis-server), RASTISI_TEST_RESTIC,
       network for pip (only when the wheelhouse is built), PROD_SHA / CAPTCHA_SHA (fixed historical commits), CANDIDATE_SHA (default: HEAD).
"""

import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent
REPO = TOOLS.parent.parent
sys.path.insert(0, str(TOOLS))
import rastisi_common as C  # noqa: E402

PY = sys.executable
PROD_SHA = os.environ.get("PROD_SHA", "86742072855eb0d937a63be0c7662919d0dbef87")
# The rollback/no-migration scenario is historical; HEAD may legitimately migrate.
CAPTCHA_SHA = os.environ.get("CAPTCHA_SHA", "a42e4e2d6ad42a04d161685e0b05a8f320ec37a7")
CANDIDATE_SHA = os.environ.get("CANDIDATE_SHA") or subprocess.check_output(["git", "-C", str(REPO), "rev-parse", "HEAD"], text=True).strip()
PG_BIN = os.environ.get("RASTISI_TEST_PG_BIN", "")
ADMIN_URL = os.environ.get("RASTISI_TEST_PG_ADMIN_URL", "")
SCRATCH_ADMIN_URL = os.environ.get("RASTISI_TEST_SCRATCH_PG_ADMIN_URL", "")
REDIS_BIN = os.environ.get("RASTISI_TEST_REDIS_BIN", "")
RESTIC = os.environ.get("RASTISI_TEST_RESTIC", "")
PORT = 18992
REDIS_PORT = 6393
HOST = "rastisi.localhost"
CANARY_DB_PW = "CANARYselftestdbpw8841"
SKIP = not (PG_BIN and ADMIN_URL and REDIS_BIN and RESTIC)


def sh(cmd, env=None, cwd=None, check=True, timeout=1800, input_bytes=None):
    proc = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, timeout=timeout, input=input_bytes)
    if check and proc.returncode != 0:
        raise AssertionError("command failed (%d): %s\n%s\n%s" % (proc.returncode, " ".join(map(str, cmd))[:200],
                                                                  proc.stdout.decode(errors="replace")[-1500:], proc.stderr.decode(errors="replace")[-2500:]))
    return proc


@unittest.skipIf(SKIP, "needs PostgreSQL, Redis, restic (see module docstring)")
class RealApplicationRehearsal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(tempfile.mkdtemp(prefix="rastisi-real-"))
        cls.base = cls.root / "srv"
        cls.state = cls.base / "state"
        cls.shared = cls.root / "shared"
        cls.media = cls.shared / "media"
        cls.private_media = cls.shared / "private_media"
        cls.static = cls.root / "static"
        cls.svc_state = cls.root / "svc"
        cls.backup_state = cls.root / "backup-state"
        cls.backup_tmp = cls.root / "backup-tmp"
        cls.dist = cls.root / "dist"
        cls.db = "selftest_%d" % int(time.time())
        u = urlparse(ADMIN_URL)
        cls.pg_env = dict(os.environ, PGHOST=u.hostname or "", PGPORT=str(u.port or 5432), PGUSER=u.username or "", PGPASSWORD=u.password or "", PGDATABASE=cls.db)
        for d in (cls.base, cls.media, cls.private_media, cls.static, cls.svc_state, cls.backup_state, cls.backup_tmp, cls.dist):
            d.mkdir(parents=True)
        cls.scratch_admin_env = None
        cls.scratch_drill_user = None
        cls.scratch_drill_pw = None
        cls.bconf = None
        cls.redis_dir = cls.root / "redis"
        cls.redis_dir.mkdir()
        cls.redis = None
        cls.start_redis()
        sh([os.path.join(PG_BIN, "psql"), "-X", "-c", 'CREATE DATABASE "%s"' % cls.db], env=dict(cls.pg_env, PGDATABASE="postgres"))
        pw = (":" + CANARY_DB_PW) if False else (":" + u.password if u.password else "")
        cls.database_url = "postgres://%s%s@%s:%s/%s" % (u.username or "", pw, u.hostname, u.port or 5432, cls.db)
        cls.env_file = cls.root / "app.env"
        cls.env_file.write_text("\n".join([
            "DJANGO_DEBUG=False", "DJANGO_SECRET_KEY=CANARY-selftest-secret-%s" % hashlib.sha1(os.urandom(8)).hexdigest(),
            "DATABASE_URL=%s" % cls.database_url, "DJANGO_ALLOWED_HOSTS=%s,.%s,127.0.0.1" % (HOST, HOST),
            "RASTISI_RATE_LIMIT_CACHE_URL=redis://:localtestpw@127.0.0.1:%d/1" % REDIS_PORT,
            "TURNSTILE_SITE_KEY=1x00000000000000000000AA", "TURNSTILE_SECRET_KEY=1x0000000000000000000000000000AA", "TURNSTILE_EXPECTED_HOSTNAMES=%s" % HOST,
            "PAYMENT_CREDENTIAL_KEY=%s" % subprocess.check_output([PY, "-c", "from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())"], text=True).strip(),
            "DJANGO_STATIC_ROOT=%s" % cls.static, "DJANGO_MEDIA_ROOT=%s" % cls.media, "DJANGO_PRIVATE_MEDIA_ROOT=%s" % cls.private_media,
            "RASTISI_PLATFORM_PRIMARY_HOST=%s" % HOST, "RASTISI_ADMIN_DOMAIN_SUFFIX=%s" % HOST, "RASTISI_CAPTCHA_ENABLED=true",
        ]) + "\n")
        os.chmod(str(cls.env_file), 0o600)
        cls.manager = [PY, str(HERE / "fake_service_manager.py"), str(cls.svc_state), str(cls.base), str(cls.env_file), str(PORT)]
        cls.conf = cls.root / "deploy.conf"
        cls.conf.write_text("\n".join([
            "[rastisi]", "jobs_follow_current = true", "edge_probe_enabled = false", "base_dir = %s" % cls.base, "app_user = tester", "service = rastisi-selftest.service", "env_file = %s" % cls.env_file,
            "port = %d" % PORT, "static_root = %s" % cls.static, "python = %s" % PY,
            "app_runner = %s %s" % (PY, TOOLS / "rastisi_app_task.py"), "systemctl = %s" % " ".join(cls.manager),
            "systemctl_show = %s" % " ".join(cls.manager), "smoke_host = %s" % HOST, "health_timeout = 60", "migrate_timeout = 900",
            "backup_database = %s" % cls.db, "backup_record = %s" % (cls.backup_state / "last_backup.json"), "backup_max_age_minutes = 30", "min_free_mb = 50", "keep_releases = 4",
        ]) + "\n")
        cls.env = dict(os.environ, RASTISI_DEPLOY_CONF=str(cls.conf), RASTISI_ALLOW_ROOT_FOR_TESTS="1", PYTHONDONTWRITEBYTECODE="1")
        cls._cleaned = False
        cls.addClassCleanup(cls.tearDownClass)
        # scratch clone for synthetic commits (a broken one, one with an additive migration)
        cls.clone = cls.root / "clone"
        sh(["git", "clone", "-q", "--shared", "--no-checkout", str(REPO), str(cls.clone)])
        sh(["git", "-C", str(cls.clone), "config", "user.email", "selftest@example.com"])
        sh(["git", "-C", str(cls.clone), "config", "user.name", "selftest"])
        cls.logs = []
        cls.ids = {}

    @classmethod
    def tearDownClass(cls):
        if cls._cleaned:
            return
        cls._cleaned = True
        sh(cls.manager + ["stop"], check=False)
        if cls.redis:
            cls.redis.terminate()
            try:
                cls.redis.wait(10)
            except subprocess.TimeoutExpired:
                cls.redis.kill()
        sh([os.path.join(PG_BIN, "psql"), "-X", "-c", 'DROP DATABASE IF EXISTS "%s"' % cls.db], env=dict(cls.pg_env, PGDATABASE="postgres"), check=False)
        if cls.scratch_admin_env and cls.scratch_drill_user:
            sh([os.path.join(PG_BIN, "psql"), "-X", "-c", 'DROP ROLE IF EXISTS "%s"' % cls.scratch_drill_user], env=cls.scratch_admin_env, check=False)
        for p in sorted(cls.base.rglob("*"), reverse=True):
            try:
                if p.is_dir() and not p.is_symlink():
                    os.chmod(str(p), 0o755)
            except OSError:
                pass
        if not os.environ.get("KEEP_SELFTEST_DIR"):
            shutil.rmtree(str(cls.root), ignore_errors=True)

    # ------------------------------------------------------------------------------------------------------- infrastructure
    @classmethod
    def start_redis(cls):
        cls.redis = subprocess.Popen([REDIS_BIN, "--port", str(REDIS_PORT), "--bind", "127.0.0.1", "--requirepass", "localtestpw", "--save", "", "--appendonly", "no",
                                      "--dir", str(cls.redis_dir)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(50):
            try:
                import socket
                socket.create_connection(("127.0.0.1", REDIS_PORT), 0.2).close()
                return
            except OSError:
                time.sleep(0.1)
        raise AssertionError("redis did not start")

    @classmethod
    def stop_redis(cls):
        cls.redis.terminate()
        cls.redis.wait(10)

    def tool(self, script, *args, check=True, input_bytes=None, env=None):
        proc = sh([PY, str(TOOLS / script)] + [str(a) for a in args], env=dict(self.env, **(env or {})), check=check, input_bytes=input_bytes)
        self.logs += [proc.stdout.decode(errors="replace"), proc.stderr.decode(errors="replace")]
        return proc

    def gate(self, command, input_bytes=None):
        return sh([PY, str(TOOLS / "rastisi_gate.py")], env=dict(self.env, SSH_ORIGINAL_COMMAND=command), input_bytes=input_bytes, check=False)

    def status(self):
        return json.loads(self.tool("rastisi_release.py", "status").stdout)

    def psql(self, sql, db=None):
        env = dict(self.pg_env)
        if db:
            env["PGDATABASE"] = db
        return sh([os.path.join(PG_BIN, "psql"), "-X", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-c", sql], env=env).stdout.decode().strip()

    def http(self, path, host=HOST, timeout=15):
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (PORT, path), headers={"Host": host, "X-Forwarded-Proto": "https"})
        try:
            r = urllib.request.urlopen(req, timeout=timeout)
            return r.status, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace")

    def build(self, repo, sha, from_sha):
        out = self.dist / sha[:12]
        sh([PY, str(TOOLS / "build_release.py"), "--repo", str(repo), "--sha", sha, "--from-sha", from_sha, "--out", str(out), "--python-version",
            "%d.%d" % sys.version_info[:2]], timeout=900)
        art = next(out.glob("*.tar.gz"))
        return art, hashlib.sha256(art.read_bytes()).hexdigest()

    def stage_via_gate(self, art, sha, digest):
        proc = self.gate("stage %s %s" % (sha, digest), input_bytes=art.read_bytes())
        self.assertEqual(proc.returncode, 0, proc.stderr.decode())
        return json.loads(proc.stdout.decode().strip().splitlines()[-1])["release"]

    def activate_via_gate(self, rid, sha, from_sha, flags=""):
        proc = self.gate("activate %s %s %s %s" % (rid, sha, from_sha or "-", flags))
        self.assertEqual(proc.returncode, 0, proc.stderr.decode())
        run_id = proc.stdout.decode().split()[1]
        offset, text = 0, ""
        for _ in range(900):
            f = self.gate("follow %s %d" % (run_id, offset)).stdout.decode().splitlines()
            text += "\n".join(l for l in f if not l.startswith(("OFFSET ", "STATE ")))
            offset = int([l for l in f if l.startswith("OFFSET ")][-1].split()[1])
            state = [l for l in f if l.startswith("STATE ")][-1]
            if state.startswith("STATE done"):
                self.logs.append(text)
                return int(state.split()[2]), text
            time.sleep(1)
        self.fail("activation did not finish")

    def serving_release(self):
        pid = int(sh(self.manager + ["show", "-p", "MainPID", "--value", "x"]).stdout.decode().strip())
        cwd = os.path.realpath(os.readlink("/proc/%d/cwd" % pid))
        return cwd

    def fingerprint(self):
        rows = self.psql("SELECT (SELECT count(*) FROM auth_user)||'/'||(SELECT count(*) FROM stores_store)||'/'||(SELECT count(*) FROM portal_contactmessage)||'/'||"
                         "(SELECT md5(string_agg(username, ',' ORDER BY id)) FROM auth_user)||'/'||(SELECT md5(string_agg(slug, ',' ORDER BY id)) FROM stores_store)")
        files = hashlib.sha256()
        for p in sorted(self.shared.rglob("*")):
            if p.is_file():
                files.update(p.relative_to(self.shared).as_posix().encode() + p.read_bytes())
        return rows, files.hexdigest()

    # ------------------------------------------------------------------------------------------------------------ the scenario
    def test_00_production_as_it_is_today_old_style_deployment(self):
        art, digest = self.build(REPO, PROD_SHA, "")
        legacy_app = self.root / "legacy" / "app"
        legacy_venv = self.root / "legacy" / "venv"
        legacy_app.parent.mkdir()
        legacy_app.mkdir()
        sh(["tar", "-xzf", str(art), "-C", str(legacy_app.parent), "app", "requirements.lock", "wheelhouse"])
        # `app` came out as legacy/app already
        sh([PY, "-m", "venv", str(legacy_venv)])
        sh([str(legacy_venv / "bin" / "pip"), "install", "-q", "--no-index", "--find-links", str(legacy_app.parent / "wheelhouse"), "--require-hashes", "--no-deps",
            "-r", str(legacy_app.parent / "requirements.lock")], timeout=900)
        env = dict(os.environ, **C.parse_env_file(str(self.env_file)), PYTHONDONTWRITEBYTECODE="1")
        sh([str(legacy_venv / "bin" / "python"), "manage.py", "migrate", "--noinput"], cwd=str(legacy_app), env=env, timeout=1800)
        sh([str(legacy_venv / "bin" / "python"), "manage.py", "collectstatic", "--noinput", "-v", "0"], cwd=str(legacy_app), env=env, timeout=600)
        # customer data that no deployment may ever disturb
        script = ("from django.contrib.auth import get_user_model; from apps.stores.models import Store; from apps.portal.models import ContactMessage;"
                  "U=get_user_model(); [U.objects.create_user(username='customer-%d' % i, password='x-%d-Zz9!' % i) for i in range(5)];"
                  "[Store.objects.create(name='Shop %d' % i, slug='shop-selftest-%d' % i, status=Store.Status.ACTIVE) for i in range(3)];"
                  "ContactMessage.objects.create(full_name='Real Customer', email='c@example.com', subject='hello', message='an actual message from a customer')")
        sh([str(legacy_venv / "bin" / "python"), "manage.py", "shell", "-c", script], cwd=str(legacy_app), env=env, timeout=300)
        (self.media / "stores").mkdir()
        for i in range(12):
            (self.media / "stores" / ("logo-%d.png" % i)).write_bytes(os.urandom(3000))
        (self.private_media / "claims").mkdir()
        (self.private_media / "claims" / "receipt-canary.bin").write_bytes(os.urandom(1024))
        type(self).fp_before = self.fingerprint()
        self.assertTrue(self.fp_before[0].startswith("5/4/1/"), self.fp_before)    # 3 created + the migration-seeded akhlaghi store
        admin_sub = self.psql("SELECT admin_subdomain FROM stores_store WHERE slug='shop-selftest-0'")
        self.assertTrue(admin_sub, "selftest store must have an admin_subdomain for Studio V4 smoke host isolation")
        type(self).studio_host = "%s.%s" % (admin_sub, HOST)
        with open(str(self.conf), "a", encoding="utf-8") as fh:
            fh.write("studio_smoke_host = %s\n" % type(self).studio_host)
        type(self).legacy = (legacy_app, legacy_venv)

    def test_01_cutover_registers_the_running_deployment_without_touching_it(self):
        legacy_app, legacy_venv = self.legacy
        before = sorted((p.name, p.stat().st_mtime_ns) for p in legacy_app.iterdir())
        dry = self.tool("rastisi_release.py", "cutover", "--legacy-app", legacy_app, "--legacy-venv", legacy_venv, "--sha", PROD_SHA)
        self.assertIn("dry run", dry.stdout.decode())
        self.assertFalse((self.base / "current").exists())
        self.tool("rastisi_release.py", "cutover", "--legacy-app", legacy_app, "--legacy-venv", legacy_venv, "--sha", PROD_SHA, "--apply")
        self.assertEqual(before, sorted((p.name, p.stat().st_mtime_ns) for p in legacy_app.iterdir()), "the legacy directory must not be modified")
        # what the systemd drop-in change does on the real server: start the service from <base>/current
        sh(self.manager + ["restart"])
        for _ in range(60):
            code, body = self.http("/login/")
            if code == 200:
                break
            time.sleep(1)
        self.assertEqual(code, 200)
        self.assertIn("altcha-widget", body, "the cleaned production baseline already uses ALTCHA")
        self.assertEqual(self.status()["current"], "legacy-" + PROD_SHA[:12])

    def test_02_deploy_the_captcha_release_through_the_gate(self):
        art, digest = self.build(REPO, CAPTCHA_SHA, PROD_SHA)
        report = json.loads(next((self.dist / CAPTCHA_SHA[:12]).glob("migration-report.json")).read_text())
        self.assertEqual((report["level"], report["new_migrations"]), ("NONE", []))
        rid = self.stage_via_gate(art, CAPTCHA_SHA, digest)
        self.ids["captcha"] = rid
        # make sure an old backup/none does not matter for a release without migrations
        code, text = self.activate_via_gate(rid, CAPTCHA_SHA, PROD_SHA)
        self.assertEqual(code, 0, text)
        self.assertIn("no pending migrations", text)
        self.assertIn("DONE", text)
        self.assertTrue(self.serving_release().endswith("%s/app" % rid), self.serving_release())
        status, body = self.http("/login/")
        self.assertEqual(status, 200)
        self.assertIn("altcha-widget", body)
        self.assertNotIn("cf-turnstile", body)
        self.assertNotIn("challenges.cloudflare.com", body)
        st = self.status()
        self.assertEqual(st["previous"], "legacy-" + PROD_SHA[:12])
        self.assertTrue(st["active"]["rollback_safe_to_previous"])
        self.assertEqual(self.fingerprint(), self.fp_before)

    def test_03_rollback_to_the_legacy_release_and_forward_again(self):
        proc = self.tool("rastisi_release.py", "rollback", "--to", "previous")
        self.assertIn('"ok": true', proc.stdout.decode())
        self.assertTrue(self.serving_release().endswith("legacy/app"), self.serving_release())
        status, body = self.http("/login/")
        self.assertEqual(status, 200)
        self.assertIn("altcha-widget", body)
        self.assertEqual(self.fingerprint(), self.fp_before)
        self.tool("rastisi_release.py", "rollback", "--to", self.ids["captcha"], "--unsafe-ack", "I-UNDERSTAND-THE-DATABASE-MAY-NOT-MATCH-THE-OLD-CODE")
        self.assertTrue(self.serving_release().endswith("%s/app" % self.ids["captcha"]))
        self.assertIn("altcha-widget", self.http("/login/")[1])

    def synthetic_commit(self, message, edits):
        sh(["git", "-C", str(self.clone), "fetch", "-q", "--no-tags", str(REPO), CAPTCHA_SHA])
        sh(["git", "-C", str(self.clone), "checkout", "-q", "--detach", CAPTCHA_SHA])
        for rel, mutate in edits.items():
            p = self.clone / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(mutate(p.read_text() if p.exists() else ""))
        sh(["git", "-C", str(self.clone), "add", "-A"])
        sh(["git", "-C", str(self.clone), "commit", "-q", "-m", message])
        return sh(["git", "-C", str(self.clone), "rev-parse", "HEAD"]).stdout.decode().strip()

    def test_04_a_broken_release_is_rolled_back_automatically(self):
        def break_login(src):
            marker = "def login_view(request):\n"
            assert marker in src
            return src.replace(marker, marker + "    raise RuntimeError('selftest: simulated bad release')\n", 1)
        sha = self.synthetic_commit("selftest: break the login page", {"apps/portal/views.py": break_login})
        art, digest = self.build(self.clone, sha, CAPTCHA_SHA)
        rid = self.stage_via_gate(art, sha, digest)
        code, text = self.activate_via_gate(rid, sha, CAPTCHA_SHA)
        self.assertEqual(code, C.EXIT_FAILED_SAFE, text)
        self.assertIn("rolling back", text)
        self.assertTrue(self.serving_release().endswith("%s/app" % self.ids["captcha"]), self.serving_release())
        self.assertEqual(self.http("/login/")[0], 200, "the site must be back to normal")
        st = self.status()
        self.assertIsNone(st["incident"])
        self.assertEqual({r["id"]: r["status"] for r in st["releases"]}[rid], "failed")
        self.assertEqual(self.fingerprint(), self.fp_before)

    def test_05_redis_outage_stops_the_deploy_before_anything_changes(self):
        art, digest = self.build(REPO, CAPTCHA_SHA, PROD_SHA)
        rid = self.stage_via_gate(art, CAPTCHA_SHA, digest)            # a second copy of the same commit as a staged release
        restarts_marker = self.serving_release()
        self.stop_redis()
        try:
            proc = self.tool("rastisi_release.py", "activate", "--id", rid, check=False)
            text = proc.stdout.decode() + proc.stderr.decode()
            self.assertEqual(proc.returncode, C.EXIT_POLICY, text)
            self.assertIn("redis", text.lower())
        finally:
            type(self).start_redis()
        self.assertEqual(self.serving_release(), restarts_marker)

    def ensure_package_b_backup_setup(self):
        if self.bconf and self.bconf.is_file():
            return self.bconf
        self.assertTrue(SCRATCH_ADMIN_URL, "RASTISI_TEST_SCRATCH_PG_ADMIN_URL must point to an independent scratch PostgreSQL instance")
        live_u = urlparse(ADMIN_URL)
        scratch_u = urlparse(SCRATCH_ADMIN_URL)
        live_port = live_u.port or 5432
        scratch_port = scratch_u.port or 5432
        self.assertNotEqual(scratch_port, live_port, "scratch PostgreSQL must run on a distinct port from live PostgreSQL")

        type(self).scratch_admin_env = dict(
            os.environ,
            PGHOST=scratch_u.hostname or "127.0.0.1",
            PGPORT=str(scratch_port),
            PGUSER=scratch_u.username or "postgres",
            PGPASSWORD=scratch_u.password or "",
            PGDATABASE="postgres",
        )
        drill_user = "rastisi_real_drill_%s" % hashlib.sha1(os.urandom(6)).hexdigest()[:8]
        drill_pw = "CANARY-scratch-drill-%s" % hashlib.sha1(os.urandom(8)).hexdigest()
        sh(
            [
                os.path.join(PG_BIN, "psql"),
                "-X",
                "-v",
                "ON_ERROR_STOP=1",
                "-c",
                "CREATE ROLE %s LOGIN PASSWORD '%s' CREATEDB NOSUPERUSER NOCREATEROLE;" % (drill_user, drill_pw),
            ],
            env=self.scratch_admin_env,
        )
        type(self).scratch_drill_user = drill_user
        type(self).scratch_drill_pw = drill_pw

        drill_env_file = self.root / "drill-scratch.env"
        drill_env_file.write_text(
            "PGHOST=%s\nPGPORT=%d\nPGUSER=%s\nPGPASSWORD=%s\n"
            % (scratch_u.hostname or "127.0.0.1", scratch_port, drill_user, drill_pw),
            encoding="utf-8",
        )
        os.chmod(str(drill_env_file), 0o600)

        repo = self.root / "offsite"
        pwf = self.root / "restic.pw"
        pwf.write_text("selftest-restic-password", encoding="utf-8")
        os.chmod(str(pwf), 0o600)
        sh([RESTIC, "init"], env=dict(os.environ, RESTIC_REPOSITORY=str(repo), RESTIC_PASSWORD_FILE=str(pwf)))

        bconf = self.root / "backup.conf"
        bconf.write_text(
            "\n".join([
                "[backup]",
                "env_file = %s" % self.env_file,
                "state_dir = %s" % self.backup_state,
                "active_release_file = %s" % (self.state / "active.json"),
                "deploy_lock_file = %s" % (self.state / "deploy.lock"),
                "media_root = %s" % self.shared,
                "public_media_subdir = media",
                "private_media_subdir = private_media",
                "restic_repository = %s" % repo,
                "restic_password_file = %s" % pwf,
                "restic_cmd = %s" % RESTIC,
                "pg_bin_dir = %s" % PG_BIN,
                "config_files = %s, %s, %s" % (self.env_file, self.conf, bconf),
                "tmp_dir = %s" % self.backup_tmp,
                "drill_admin_env_file = %s" % drill_env_file,
                "critical_tables = stores_store,portal_contactmessage,auth_user",
                "check_read_data_subset = 100%",
                "require_restore_for_release = yes",
                "retention = yes",
                "retention_mode = plan-only",
            ]) + "\n",
            encoding="utf-8",
        )
        type(self).bconf = bconf
        return bconf

    def assert_no_leftover_drill_dbs(self):
        live_leftover = self.psql("SELECT count(*) FROM pg_database WHERE datname LIKE '%s_drill_%%'" % self.db, db="postgres")
        self.assertEqual(live_leftover, "0", "live PostgreSQL must never hold drill databases")
        scratch_leftover = sh(
            [os.path.join(PG_BIN, "psql"), "-X", "-A", "-t", "-c", "SELECT count(*) FROM pg_database WHERE datname LIKE '%s_drill_%%'" % self.db],
            env=self.scratch_admin_env,
        ).stdout.decode().strip()
        self.assertEqual(scratch_leftover, "0", "independent scratch PostgreSQL must clean up all drill databases")

    def assert_release_evidence_bound(self, expected_active_sha):
        ev_path = self.backup_state / "release_evidence.json"
        self.assertTrue(ev_path.is_file(), "release_evidence.json must be produced by actual restore verification")
        ev = json.loads(ev_path.read_text(encoding="utf-8"))
        self.assertTrue(ev["release_eligible"], ev)
        self.assertEqual(ev["source_sha"], expected_active_sha, ev)
        m_path = self.backup_state / "manifests" / ("%s.json" % ev["backup_set_id"])
        self.assertTrue(m_path.is_file(), "manifest missing for release_evidence")
        manifest = json.loads(m_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["manifest_sha256"], ev["manifest_sha256"])
        self.assertEqual(manifest["source_sha"], expected_active_sha)
        self.assertTrue(manifest["evidence"]["restore_drill_ok"])

    def test_06_additive_migration_needs_a_real_backup_and_survives_a_code_rollback(self):
        def add_migration(_old):
            return ("from django.db import migrations, models\n\n\nclass Migration(migrations.Migration):\n    dependencies = [('portal', '0020_platformconfiguration_trial_enabled')]\n"
                    "    operations = [\n        migrations.AddField(model_name='contactmessage', name='selftest_note', field=models.CharField(max_length=40, null=True, blank=True)),\n    ]\n")
        sha = self.synthetic_commit("selftest: additive migration", {"apps/portal/migrations/0021_selftest_note.py": add_migration})
        art, digest = self.build(self.clone, sha, CAPTCHA_SHA)
        report = json.loads(next((self.dist / sha[:12]).glob("migration-report.json")).read_text())
        self.assertEqual((report["level"], report["new_migrations"]), ("ADDITIVE", ["portal.0021_selftest_note"]))
        rid = self.stage_via_gate(art, sha, digest)
        code, text = self.activate_via_gate(rid, sha, CAPTCHA_SHA)
        self.assertEqual(code, C.EXIT_POLICY, "must be refused without a verified backup:\n" + text)
        self.assertIn("backup", text.lower())
        self.assertNotIn("selftest_note", self.psql("SELECT column_name FROM information_schema.columns WHERE table_name='portal_contactmessage'"))

        # Package B contract: real backup run WITHOUT restore-drill produces verified-but-unrestored set -> MUST STILL REFUSE
        bconf = self.ensure_package_b_backup_setup()
        run_proc = sh([PY, str(TOOLS.parent / "backup" / "rastisi_backup.py"), "run"], env=dict(os.environ, RASTISI_BACKUP_CONF=str(bconf)), timeout=1800)
        self.logs += [run_proc.stdout.decode(errors="replace"), run_proc.stderr.decode(errors="replace")]
        last_pre = json.loads((self.backup_state / "last_backup.json").read_text(encoding="utf-8"))
        self.assertTrue(last_pre["verified"])
        self.assertFalse(last_pre["release_eligible"], "unrestored backup must not be release-eligible")
        self.assertFalse((self.backup_state / "release_evidence.json").exists())
        code, text = self.activate_via_gate(rid, sha, CAPTCHA_SHA)
        self.assertEqual(code, C.EXIT_POLICY, "verified-but-unrestored backup MUST be refused:\n" + text)
        self.assertIn("no release-eligible backup evidence", text.lower())
        self.assertNotIn("selftest_note", self.psql("SELECT column_name FROM information_schema.columns WHERE table_name='portal_contactmessage'"))

        # Real isolated restore-drill on independent scratch PostgreSQL (port 5433) produces release-eligible evidence bound to active CAPTCHA_SHA
        drill_pre = sh([PY, str(TOOLS.parent / "backup" / "rastisi_backup.py"), "restore-drill"], env=dict(os.environ, RASTISI_BACKUP_CONF=str(bconf)), timeout=1800)
        self.logs += [drill_pre.stdout.decode(errors="replace"), drill_pre.stderr.decode(errors="replace")]
        self.assertIn("restore drill OK", drill_pre.stdout.decode())
        self.assert_release_evidence_bound(CAPTCHA_SHA)
        self.assert_no_leftover_drill_dbs()

        # Now activation of ADDITIVE migration succeeds with exact Package B evidence
        code, text = self.activate_via_gate(rid, sha, CAPTCHA_SHA)
        self.assertEqual(code, 0, text)
        self.assertIn("portal.0021_selftest_note", text)
        self.assertIn("selftest_note", self.psql("SELECT column_name FROM information_schema.columns WHERE table_name='portal_contactmessage'"))
        st = self.status()
        self.assertEqual(st["active"]["migrations_applied"], ["portal.0021_selftest_note"])
        self.assertTrue(st["active"]["rollback_safe_to_previous"])
        # the NEW code wrote a row using the new column ...
        self.psql("UPDATE portal_contactmessage SET selftest_note='written by new code'")
        # ... now roll the CODE back: the old code must run happily against the newer (additive) schema and the data must stay
        self.tool("rastisi_release.py", "rollback", "--to", "previous", "--unsafe-ack", "I-UNDERSTAND-THE-DATABASE-MAY-NOT-MATCH-THE-OLD-CODE")
        self.assertTrue(self.serving_release().endswith("%s/app" % self.ids["captcha"]))
        self.assertEqual(self.http("/login/")[0], 200)
        self.assertEqual(self.http("/contact/")[0], 200, "old code must serve forms against the additive schema")
        self.assertEqual(self.psql("SELECT selftest_note FROM portal_contactmessage"), "written by new code")
        # and a repeat drill proves the backup still restores cleanly on independent scratch PostgreSQL
        drill = sh([PY, str(TOOLS.parent / "backup" / "rastisi_backup.py"), "restore-drill"], env=dict(os.environ, RASTISI_BACKUP_CONF=str(bconf)), timeout=1800)
        self.logs += [drill.stdout.decode(errors="replace"), drill.stderr.decode(errors="replace")]
        self.assertIn("restore drill OK", drill.stdout.decode())
        self.assert_no_leftover_drill_dbs()

    def test_07_deploy_the_actual_candidate_with_its_reviewed_migration_policy(self):
        art, digest = self.build(REPO, CANDIDATE_SHA, CAPTCHA_SHA)
        report = json.loads((self.dist / CANDIDATE_SHA[:12] / "migration-report.json").read_text())
        rid = self.stage_via_gate(art, CANDIDATE_SHA, digest)
        if report["level"] not in ("NONE", "ADDITIVE"):
            # A reviewed offline procedure is required for unsafe online changes.
            # Neither a real backup nor approval flags may bypass that boundary.
            for flags in ("", "allow-migrations"):
                if report.get("requires_destructive_ack"):
                    flags += " destructive-ack=" + report["destructive_ack_phrase"]
                code, text = self.activate_via_gate(rid, CANDIDATE_SHA, CAPTCHA_SHA, flags.strip())
                self.assertEqual(code, C.EXIT_POLICY, text)
                self.assertIn("separately reviewed offline migration procedure", text)
                self.assertEqual(self.status()["current_sha"], CAPTCHA_SHA)
            self.assertEqual(self.fingerprint(), self.fp_before)
            return
        if report["new_migrations"]:
            bconf = self.ensure_package_b_backup_setup()
            active_sha = self.status()["current_sha"]
            proc = sh(
                [PY, str(TOOLS.parent / "backup" / "rastisi_backup.py"), "run", "--with-restore-drill"],
                env=dict(os.environ, RASTISI_BACKUP_CONF=str(bconf)),
                timeout=1800,
            )
            self.logs += [proc.stdout.decode(errors="replace"), proc.stderr.decode(errors="replace")]
            self.assert_release_evidence_bound(active_sha)
            self.assert_no_leftover_drill_dbs()
        code, text = self.activate_via_gate(rid, CANDIDATE_SHA, CAPTCHA_SHA)
        self.assertEqual(code, 0, text)
        self.assertEqual(self.status()["current_sha"], CANDIDATE_SHA)
        self.assertEqual(self.http("/login/")[0], 200)
        self.assertEqual(self.http("/contact/")[0], 200)
        self.assertEqual(self.http("/admin-portal/storefront-builder/r4/v4/", host=HOST)[0], 404)
        self.assertEqual(self.fingerprint(), self.fp_before)

    def test_08_persistent_data_untouched_and_no_secret_anywhere(self):
        self.assertEqual(self.fingerprint()[1], self.fp_before[1], "media files must be byte-identical")
        rows_now = self.fingerprint()[0]
        self.assertEqual(rows_now, self.fp_before[0], "customer rows must be identical")
        text = "\n".join(self.logs)
        for root_dir in (self.state, self.backup_state):
            for p in list(root_dir.rglob("*")):
                if p.is_file() and p.stat().st_size < 3_000_000:
                    text += p.read_text(errors="replace")
        env = C.parse_env_file(str(self.env_file))
        for name in ("DJANGO_SECRET_KEY", "PAYMENT_CREDENTIAL_KEY"):
            self.assertNotIn(env[name], text, name + " leaked")
        self.assertNotIn("localtestpw", text)
        self.assertNotIn("selftest-restic-password", text)
        if self.scratch_drill_pw:
            self.assertNotIn(self.scratch_drill_pw, text)
        events = [json.loads(l)["event"] for l in (self.state / "history.jsonl").read_text().splitlines()]
        self.assertIn("cutover", events)
        self.assertGreaterEqual(events.count("activate"), 3)
        self.assertGreaterEqual(events.count("rollback"), 2)

    def test_09_offline_probe_rejects_an_idle_client_on_real_postgres(self):
        import psycopg

        sh(self.manager + ["stop"])
        rid = self.status()["current"]
        self.tool("rastisi_app_task.py", "offline-db-idle", "--release", rid)
        with psycopg.connect(self.database_url, autocommit=True) as competing_client:
            competing_client.execute("SELECT 1")
            result = self.tool("rastisi_app_task.py", "offline-db-idle", "--release", rid, check=False)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(json.loads(result.stdout)["ok"])
        self.tool("rastisi_app_task.py", "offline-db-idle", "--release", rid)


if __name__ == "__main__":
    unittest.main(verbosity=2, failfast=True)
