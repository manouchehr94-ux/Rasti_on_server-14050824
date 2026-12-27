"""Real-identity tests: the installer plus the agent/spool trust boundary with SEPARATE UNIX USERS.

Run as root (CI: ``sudo -E python3 -m unittest discover -s deploy/domains/tests -t .``). Skipped, loudly and by design, when not root or
when the two test users do not exist, so an unprivileged developer machine never reports a false pass.

    RASTISI_TEST_APP_USER    the "application" identity   (default: nobody)
    RASTISI_TEST_OTHER_USER  an unrelated local identity  (default: daemon)

What is real here: ``install.sh`` (bash, root), file ownership and modes, kernel permission checks (the "application" code runs in a
forked process after ``setgroups/setgid/setuid``, so every denial below is an EACCES/EPERM from the kernel, not a mock), symlinks,
FIFOs, races. What is NOT real: nginx/certbot/openssl (the same programmable fake as the unit tests).
"""

import errno
import json
import os
import pwd
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))
from apps.stores.tests.test_edge_agent import NOW, FakeRunner, agent_mod  # noqa: E402  (stdlib-only module)

APP_USER = os.environ.get("RASTISI_TEST_APP_USER", "nobody")
OTHER_USER = os.environ.get("RASTISI_TEST_OTHER_USER", "daemon")
INSTALL = REPO / "deploy" / "domains" / "install.sh"


def _users_ok():
    try:
        return os.geteuid() == 0 and pwd.getpwnam(APP_USER).pw_uid != pwd.getpwnam(OTHER_USER).pw_uid and pwd.getpwnam(APP_USER).pw_uid != 0
    except KeyError:
        return False


class _Child:
    def __init__(self, pid, fd):
        self.pid, self.fd = pid, fd

    def finished(self):
        done, _ = os.waitpid(self.pid, os.WNOHANG)
        return bool(done)

    def result(self):
        data = b""
        while True:
            chunk = os.read(self.fd, 65536)
            if not chunk:
                break
            data += chunk
        os.close(self.fd)
        try:
            os.waitpid(self.pid, 0)
        except ChildProcessError:
            pass
        return json.loads(data or b"{}")


def start_as(user, fn):
    """Run ``fn`` in a forked process that has really dropped to ``user`` (no supplementary groups). Syscalls only: no imports."""
    pw = pwd.getpwnam(user)
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:
        try:
            os.close(r)
            os.setgroups([])
            os.setgid(pw.pw_gid)
            os.setuid(pw.pw_uid)
            try:
                out = {"ok": fn()}
            except OSError as exc:
                out = {"errno": errno.errorcode.get(exc.errno, str(exc.errno))}
            except BaseException as exc:  # noqa: BLE001
                out = {"exc": repr(exc)}
            os.write(w, json.dumps(out).encode())
        finally:
            os._exit(0)
    os.close(w)
    return _Child(pid, r)


def as_user(user, fn):
    return start_as(user, fn).result()


DENIED = {"errno": "EACCES"}


@unittest.skipUnless(_users_ok(), "needs root and two distinct unprivileged local users (RASTISI_TEST_APP_USER / RASTISI_TEST_OTHER_USER)")
class UnixIdentityTests(unittest.TestCase):
    def setUp(self):
        signal.signal(signal.SIGALRM, lambda *_: (_ for _ in ()).throw(TimeoutError("agent hung (blocked on a hostile spool entry?)")))
        signal.alarm(90)
        self.addCleanup(signal.alarm, 0)
        self.base = tempfile.mkdtemp(prefix="edge-unix-")
        os.chmod(self.base, 0o755)
        self.addCleanup(lambda: shutil.rmtree(self.base, ignore_errors=True))
        self.R = f"{self.base}/root"
        os.makedirs(f"{self.R}/etc/nginx/rastisi-domains.d")
        # a manually provisioned domain (the ThermCo pattern) that exists BEFORE the installer ever runs
        self.manual = Path(self.R, "etc/nginx/rastisi-domains.d/manual.example.conf")
        self.manual.write_text("server { listen 80; server_name manual.example; }\n")
        self.src = f"{self.base}/src"
        shutil.copytree(REPO / "deploy" / "domains", self.src, ignore=shutil.ignore_patterns("__pycache__", "tests"))
        os.chmod(self.R, 0o755)
        self.app = pwd.getpwnam(APP_USER)
        self.other = pwd.getpwnam(OTHER_USER)
        self.install()
        self.spool = f"{self.R}/var/lib/rastisi-edge/spool"
        self.cfg_path = f"{self.R}/etc/rastisi-edge/agent.json"
        self.cfg = agent_mod.Config.load(self.cfg_path)
        self.cfg.served_check_timeout = 0
        self.runner = FakeRunner(self.cfg)
        self.agent = agent_mod.Agent(self.cfg, self.runner, clock=lambda: NOW)
        self.agent.verify_challenge_route = lambda host: None
        self.agent.served_fingerprint = lambda host, port=None: self.runner.served.get(host)

    # --- helpers ---------------------------------------------------------------------------------------------------------
    def install(self, *extra, check=False):
        argv = ["bash", f"{self.src}/install.sh", "--root", self.R, "--app-user", APP_USER]
        if check:
            argv.append("--check")
        else:
            argv += ["--acme-email", "ops@example.com", "--acme-server", "https://acme-staging.invalid/directory"]
        proc = subprocess.run(argv + list(extra), capture_output=True, text=True, timeout=60)
        return proc

    def tree_fingerprint(self):
        out = {}
        for path in sorted(Path(self.R).rglob("*")):
            st = path.lstat()
            data = path.read_bytes() if path.is_file() and not path.is_symlink() else b""
            out[str(path)] = (st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode), hash(data))
        return out

    def submit_as_app(self, op, kind="provision", host="shop.example.org", generation=0, raw=None):
        pending = f"{self.spool}/pending/{op}.json"
        now = NOW
        body = raw if raw is not None else json.dumps({"v": 1, "op_id": op, "kind": kind, "hostname": host, "generation": generation,
                                                       "issued_at": now, "expires_at": now + 600}).encode()

        def fn():
            fd = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640)
            os.write(fd, body)
            os.close(fd)
            return True

        return as_user(APP_USER, fn)

    def result(self, op):
        return json.loads(Path(self.spool, "results", f"{op}.json").read_text())

    # --- installer ---------------------------------------------------------------------------------------------------------
    def test_install_creates_the_documented_layout_and_check_passes(self):
        meta = lambda p: (os.stat(p).st_uid, os.stat(p).st_gid, stat.S_IMODE(os.stat(p).st_mode))  # noqa: E731
        s = self.spool
        self.assertEqual(meta(f"{s}/pending"), (self.app.pw_uid, 0, 0o750))
        self.assertEqual(meta(f"{s}/cancel"), (self.app.pw_uid, 0, 0o750))
        self.assertEqual(meta(f"{s}/fence"), (self.app.pw_uid, 0, 0o750))
        self.assertEqual(meta(f"{s}/processing"), (0, 0, 0o700))
        self.assertEqual(meta(f"{s}/results"), (0, self.app.pw_gid, 0o750))
        self.assertEqual(meta(s), (0, 0, 0o755))
        self.assertEqual(meta(f"{self.R}/opt/rastisi-edge/rastisi_domain_agent.py"), (0, 0, 0o644))
        self.assertEqual(meta(self.cfg_path), (0, 0, 0o644))
        check = self.install(check=True)
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
        self.assertIn(f"/rastisi-edge/agent.json", Path(self.cfg_path).as_posix())
        cfg = json.loads(Path(self.cfg_path).read_text())
        self.assertEqual((cfg["allowed_job_uids"], cfg["agent_uid"], cfg["results_group"]), ([self.app.pw_uid], 0, pwd_group(self.app.pw_gid)))

    def test_install_is_idempotent_and_never_overwrites_operator_config_or_manual_domains(self):
        cfg = json.loads(Path(self.cfg_path).read_text())
        cfg["max_domains"] = 7  # operator edit
        Path(self.cfg_path).write_text(json.dumps(cfg))
        before_manual = self.manual.read_bytes()
        before_cfg = Path(self.cfg_path).read_bytes()
        before = self.tree_fingerprint()
        again = self.install()
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertIn("unchanged", again.stdout)
        self.assertEqual(self.tree_fingerprint(), before)
        self.assertEqual(Path(self.cfg_path).read_bytes(), before_cfg)
        self.assertEqual(self.manual.read_bytes(), before_manual)

    def test_check_reports_each_kind_of_drift_and_the_repair_run_fixes_it(self):
        results = f"{self.spool}/results"
        code = f"{self.R}/opt/rastisi-edge/rastisi_domain_agent.py"
        for label, damage, undo in (
            ("results group-writable", lambda: os.chmod(results, 0o770), None),
            ("agent code owned by the application", lambda: os.chown(code, self.app.pw_uid, 0), None),
            ("processing opened up", lambda: os.chmod(f"{self.spool}/processing", 0o755), None),
        ):
            with self.subTest(label):
                damage()
                bad = self.install(check=True)
                self.assertEqual(bad.returncode, 1, label)
                self.assertIn("PROBLEM", bad.stdout)
                fixed = self.install()
                self.assertEqual(fixed.returncode, 0, fixed.stdout + fixed.stderr)
                self.assertEqual(self.install(check=True).returncode, 0)
        cfg = json.loads(Path(self.cfg_path).read_text())
        cfg["allowed_job_uids"] = [0]
        Path(self.cfg_path).write_text(json.dumps(cfg))
        self.assertEqual(self.install(check=True).returncode, 1)  # the config is operator-owned: reported, never silently rewritten

    def test_upgrade_replaces_only_the_code_and_rollback_restores_it(self):
        agent = Path(self.R, "opt/rastisi-edge/rastisi_domain_agent.py")
        old = agent.read_bytes()
        cfg_before = Path(self.cfg_path).read_bytes()
        Path(self.src, "rastisi_domain_agent.py").write_bytes(old + b"\n# upgraded build\n")
        up = self.install()
        self.assertEqual(up.returncode, 0, up.stdout + up.stderr)
        self.assertEqual(agent.read_bytes(), old + b"\n# upgraded build\n")
        self.assertEqual(Path(str(agent) + ".prev").read_bytes(), old)
        self.assertEqual(Path(self.cfg_path).read_bytes(), cfg_before)
        self.assertTrue(self.manual.exists())
        rb = subprocess.run(["bash", f"{self.src}/install.sh", "--root", self.R, "--rollback"], capture_output=True, text=True, timeout=60)
        self.assertEqual(rb.returncode, 0, rb.stdout + rb.stderr)
        self.assertEqual(agent.read_bytes(), old)

    def test_a_broken_agent_source_is_refused_before_anything_is_replaced(self):
        agent = Path(self.R, "opt/rastisi-edge/rastisi_domain_agent.py")
        old = agent.read_bytes()
        Path(self.src, "rastisi_domain_agent.py").write_text("def broken(:\n")
        bad = self.install()
        self.assertNotEqual(bad.returncode, 0)
        self.assertEqual(agent.read_bytes(), old)

    def test_installer_refuses_root_as_application_user_and_a_missing_user(self):
        root_try = subprocess.run(["bash", f"{self.src}/install.sh", "--root", self.R, "--app-user", "root", "--acme-email", "a@b.c"],
                                  capture_output=True, text=True, timeout=60)
        self.assertEqual(root_try.returncode, 2)
        gone = subprocess.run(["bash", f"{self.src}/install.sh", "--root", self.R, "--app-user", "no-such-user-xyz", "--check"],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(gone.returncode, 2)

    # --- the trust boundary, with real identities ------------------------------------------------------------------------
    def test_the_application_can_submit_and_read_but_the_other_user_can_do_neither(self):
        op = str(uuid.uuid4())
        self.assertEqual(self.submit_as_app(op), {"ok": True})
        report = self.agent.run_once()
        self.assertEqual(report["processed"], 1)
        read_result = lambda: json.loads(Path(f"{self.spool}/results/{op}.json").read_text())["status"]  # noqa: E731
        self.assertEqual(as_user(APP_USER, read_result), {"ok": "succeeded"})
        beat = as_user(APP_USER, lambda: json.loads(Path(f"{self.spool}/results/heartbeat.json").read_text())["nginx_ok"])
        self.assertEqual(beat, {"ok": True})
        self.assertEqual(as_user(OTHER_USER, read_result), DENIED)
        self.assertEqual(as_user(OTHER_USER, lambda: os.listdir(f"{self.spool}/results")), DENIED)
        self.assertEqual(self.submit_as_other(str(uuid.uuid4())), DENIED)

    def submit_as_other(self, op):
        def fn():
            os.close(os.open(f"{self.spool}/pending/{op}.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640))
            return True

        return as_user(OTHER_USER, fn)

    def test_the_application_cannot_forge_a_result_or_the_heartbeat_or_tamper_with_them(self):
        op = str(uuid.uuid4())
        self.submit_as_app(op)
        self.agent.run_once()
        forged = json.dumps({"op_id": op, "status": "succeeded"}).encode()
        results = f"{self.spool}/results"

        def write(path):
            def fn():
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
                os.write(fd, forged)
                os.close(fd)
            return fn

        for label, fn in (
            ("new result", write(f"{results}/{uuid.uuid4()}.json")),
            ("overwrite result", write(f"{results}/{op}.json")),
            ("overwrite heartbeat", write(f"{results}/heartbeat.json")),
            ("delete result", lambda: os.unlink(f"{results}/{op}.json")),
            ("delete heartbeat", lambda: os.unlink(f"{results}/heartbeat.json")),
            ("rename result", lambda: os.rename(f"{results}/{op}.json", f"{results}/x.json")),
            ("symlink in results", lambda: os.symlink("/etc/passwd", f"{results}/{uuid.uuid4()}.json")),
            ("chmod results", lambda: os.chmod(results, 0o777)),
            ("chown results", lambda: os.chown(results, self.app.pw_uid, -1)),
            ("swap results directory", lambda: os.rename(results, f"{self.spool}/results.old")),
            ("create a sibling directory in the spool", lambda: os.mkdir(f"{self.spool}/results2")),
            ("write into processing", write(f"{self.spool}/processing/{uuid.uuid4()}.json")),
            ("list processing", lambda: os.listdir(f"{self.spool}/processing")),
        ):
            with self.subTest(label):
                out = as_user(APP_USER, fn)
                self.assertIn(out.get("errno"), ("EACCES", "EPERM"), f"{label}: {out}")
        # nothing changed
        self.assertEqual(self.result(op)["status"], "succeeded")
        self.assertEqual(sorted(os.listdir(results)), sorted([f"{op}.json", "heartbeat.json"]))

    def test_the_application_cannot_modify_code_config_state_or_nginx_includes(self):
        targets = [
            f"{self.R}/opt/rastisi-edge/rastisi_domain_agent.py", self.cfg_path, f"{self.R}/etc/systemd/system/rastisi-domain-agent.service",
            f"{self.R}/etc/letsencrypt/renewal-hooks/deploy/rastisi-reload.sh",
        ]
        for path in targets:
            with self.subTest(path):
                out = as_user(APP_USER, lambda p=path: os.close(os.open(p, os.O_WRONLY | os.O_APPEND)))
                self.assertIn(out.get("errno"), ("EACCES", "EPERM"), out)
        for directory in (f"{self.R}/opt/rastisi-edge", f"{self.R}/etc/rastisi-edge", f"{self.R}/etc/nginx/rastisi-domains.d", f"{self.spool}/.."):
            with self.subTest(directory):
                out = as_user(APP_USER, lambda d=directory: os.close(os.open(f"{d}/planted", os.O_WRONLY | os.O_CREAT | os.O_EXCL)))
                self.assertIn(out.get("errno"), ("EACCES", "EPERM"), out)
        self.assertEqual(as_user(APP_USER, lambda: os.listdir(f"{self.R}/var/lib/rastisi-edge/state")), DENIED)

    def test_the_application_cannot_read_private_keys_after_a_real_provision(self):
        op = str(uuid.uuid4())
        self.submit_as_app(op)
        self.agent.run_once()
        le = Path(self.cfg.letsencrypt_dir)
        for sub in ("live", "archive"):  # certbot creates these 0700 root; the fake does not, so mirror the real mode
            if (le / sub).exists():
                os.chmod(le / sub, 0o700)
        key = le / "live" / "shop.example.org" / "privkey.pem"
        self.assertTrue(key.exists())
        for user in (APP_USER, OTHER_USER):
            self.assertEqual(as_user(user, lambda: Path(key).read_bytes()), DENIED)
        # the installer must not have opened /etc/letsencrypt itself to the application's group
        st = os.stat(le)
        self.assertEqual(st.st_mode & 0o022, 0)
        self.assertNotEqual(st.st_gid, self.app.pw_gid)

    def test_hostile_pending_entries_neither_hang_nor_leak_nor_execute(self):
        secret = Path(self.base, "secret.txt")
        marker = f"TOPSECRET-{uuid.uuid4()}"
        secret.write_text(marker)
        os.chmod(secret, 0o600)
        pending = f"{self.spool}/pending"
        names = {k: str(uuid.uuid4()) for k in ("symlink", "fifo", "dir", "oversize", "inject", "path", "wrongname", "expired", "badjson")}

        def plant():
            os.symlink(str(secret), f"{pending}/{names['symlink']}.json")
            os.mkfifo(f"{pending}/{names['fifo']}.json", 0o640)
            os.mkdir(f"{pending}/{names['dir']}.json")
            return True

        self.assertEqual(as_user(APP_USER, plant), {"ok": True})
        self.submit_as_app(names["oversize"], raw=b'{"v":1,"pad":"' + b"A" * 50000 + b'"}')
        for key, host in (("inject", "x.example.org; touch /tmp/pwned"), ("path", "../../etc/passwd")):
            self.submit_as_app(names[key], host=host)
        self.submit_as_app(names["wrongname"], raw=json.dumps({"v": 1, "op_id": str(uuid.uuid4()), "kind": "provision", "hostname": "a.example.org",
                                                                "generation": 0, "issued_at": NOW, "expires_at": NOW + 600}).encode())
        self.submit_as_app(names["expired"], raw=json.dumps({"v": 1, "op_id": names["expired"], "kind": "provision", "hostname": "a.example.org",
                                                              "generation": 0, "issued_at": NOW - 5000, "expires_at": NOW - 4000}).encode())
        self.submit_as_app(names["badjson"], raw=b"{not json")
        report = self.agent.run_once()  # must return (SIGALRM would fail the test if the FIFO blocked the root agent)
        self.assertEqual(report["processed"], len(names))
        self.assertFalse(os.path.exists("/tmp/pwned"))
        self.assertEqual([c for c in self.runner.calls if os.path.basename(c[0]) == "certbot"], [])
        blob = b"".join(p.read_bytes() for p in Path(self.spool, "results").iterdir())
        self.assertNotIn(marker.encode(), blob)
        for key, name in names.items():
            self.assertEqual(self.result(name)["status"], "failed", key)
            self.assertIn(self.result(name)["category"], ("invalid_job", "expired_job"), key)
        self.assertEqual(self.result(names["expired"])["category"], "expired_job")
        self.assertEqual(os.listdir(f"{self.R}/etc/nginx/rastisi-domains.d"), ["manual.example.conf"])

    def test_results_never_contain_secrets_from_the_agent_environment_or_certificate_store(self):
        marker = f"ENVSECRET-{uuid.uuid4()}"
        os.environ["RASTISI_TEST_SECRET"] = marker
        self.addCleanup(os.environ.pop, "RASTISI_TEST_SECRET", None)
        self.runner.certbot_mode = "fail"
        op = str(uuid.uuid4())
        self.submit_as_app(op)
        self.agent.run_once()
        blob = b"".join(p.read_bytes() for p in Path(self.spool, "results").iterdir())
        self.assertNotIn(marker.encode(), blob)
        self.assertNotIn(b"PRIVATE KEY", blob)

    def test_a_race_against_the_agent_with_symlink_and_file_swapping_cannot_make_it_follow_a_link(self):
        secret = Path(self.base, "race-secret.txt")
        marker = f"RACESECRET-{uuid.uuid4()}"
        secret.write_text(marker)
        os.chmod(secret, 0o600)
        pending = f"{self.spool}/pending"
        names = [str(uuid.uuid4()) for _ in range(6)]

        def churn():
            end = time.time() + 2.0
            body = b"x"
            n = 0
            while time.time() < end:
                for name in names:
                    path = f"{pending}/{name}.json"
                    for action in (lambda: os.symlink(str(secret), path), lambda: os.unlink(path),
                                   lambda: os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640)), lambda: os.unlink(path)):
                        try:
                            action()
                        except OSError:
                            pass
                    n += 1
            return n

        child = start_as(APP_USER, churn)
        runs = 0
        while not child.finished():
            self.agent.run_once()
            runs += 1
        out = child.result()
        self.agent.run_once()
        self.assertGreater(out.get("ok", 0), 0, out)
        self.assertGreater(runs, 0)
        blob = b"".join(p.read_bytes() for p in Path(self.spool, "results").iterdir())
        self.assertNotIn(marker.encode(), blob)
        for path in Path(self.spool, "results").glob("*.json"):
            if path.name != "heartbeat.json":
                self.assertEqual(json.loads(path.read_text())["status"], "failed")  # nothing racing was ever a valid, executed job

    def test_the_agent_refuses_to_run_when_the_boundary_is_broken_by_an_operator_mistake(self):
        self.submit_as_app(str(uuid.uuid4()))
        for label, damage, repair in (
            ("results owned by the application", lambda: os.chown(f"{self.spool}/results", self.app.pw_uid, -1), lambda: os.chown(f"{self.spool}/results", 0, -1)),
            ("spool root owned by the application", lambda: os.chown(self.spool, self.app.pw_uid, -1), lambda: os.chown(self.spool, 0, -1)),
            ("results replaced by a symlink", lambda: (os.rename(f"{self.spool}/results", f"{self.spool}/r.real"), os.symlink(f"{self.spool}/r.real", f"{self.spool}/results")),
             lambda: (os.unlink(f"{self.spool}/results"), os.rename(f"{self.spool}/r.real", f"{self.spool}/results"))),
        ):
            with self.subTest(label):
                damage()
                try:
                    with self.assertRaises(agent_mod.AgentError) as ctx:
                        self.agent.run_once()
                    self.assertEqual(ctx.exception.category, "insecure_spool")
                    self.assertEqual(len(os.listdir(f"{self.spool}/pending")), 1)
                finally:
                    repair()
        self.assertEqual(self.agent.run_once()["processed"], 1)

    def test_cancel_and_fence_markers_written_by_the_application_are_honoured_and_cannot_be_forged_by_others(self):
        cancel_op, stale_op = str(uuid.uuid4()), str(uuid.uuid4())
        self.submit_as_app(cancel_op)
        self.submit_as_app(stale_op, host="stale.example.org", generation=1)

        def control():
            os.close(os.open(f"{self.spool}/cancel/{cancel_op}", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640))
            fd = os.open(f"{self.spool}/fence/stale.example.org", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640)
            os.write(fd, b"5")
            os.close(fd)
            return True

        self.assertEqual(as_user(APP_USER, control), {"ok": True})
        self.assertEqual(as_user(OTHER_USER, lambda: os.close(os.open(f"{self.spool}/cancel/x", os.O_WRONLY | os.O_CREAT))), DENIED)
        self.agent.run_once()
        self.assertEqual(self.result(cancel_op)["category"], "cancelled")
        self.assertEqual(self.result(stale_op)["category"], "stale_job")
        self.assertEqual([c for c in self.runner.calls if os.path.basename(c[0]) == "certbot"], [])


def pwd_group(gid):
    import grp

    return grp.getgrgid(gid).gr_name


if __name__ == "__main__":
    unittest.main()
