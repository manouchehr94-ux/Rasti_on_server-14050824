#!/usr/bin/env python3
"""Real service fixture for REVIEW. Uses exact source trees, never a deployment artifact."""
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tarfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import build_opener, ProxyHandler, Request

import real_app_selftest as prior
import review_campaign as campaign
from laptop_backup import checked_manifest

OLD = campaign.SOURCE
NEW = campaign.TARGET
EXPECTED = {
    ("catalog","0045_product_subtitle"),("catalog","0046_stock_alert_requests"),
    ("content","0028_store_contact_messages"),("storefront_builder","0023_resource_page_composition"),
}
HOST = prior.HOST
TIMEOUT = 90


def run(*args, **kwargs):
    return subprocess.run(args, check=True, timeout=kwargs.pop("timeout", TIMEOUT), **kwargs)


def output(*args, **kwargs):
    return subprocess.check_output(args, timeout=kwargs.pop("timeout", TIMEOUT), **kwargs)


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        return sock.getsockname()[1]


def wait_http(port, expected):
    end=time.monotonic()+35
    opener=build_opener(ProxyHandler({}))
    while time.monotonic()<end:
        try:
            with opener.open(Request(f"http://127.0.0.1:{port}/login/",headers={"Host":HOST}),timeout=2) as res:
                code=res.status
        except HTTPError as exc:
            code=exc.code
        except (URLError, TimeoutError):
            code=0
        if code==expected:
            return
        time.sleep(0.25)
    raise AssertionError(f"Expected HTTP {expected}; observed {code}")


def export(sha, path):
    path.mkdir()
    raw=output("git","archive",sha,cwd=prior.REPO,timeout=60)
    with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
        archive.extractall(path,filter="data")


class Runtime:
    def __init__(self, base):
        self.base=base
        self.root=base.root
        self.env=dict(os.environ,**prior.C.parse_env_file(str(base.env_file)),
                      DJANGO_SETTINGS_MODULE="shop_core.settings",PYTHONDONTWRITEBYTECODE="1")
        self.old=self.root/"old-tree"
        self.new=self.root/"new-tree"
        self.logs=(self.root/"runtime.log").open("wb")
        base.addClassCleanup(self.logs.close)
        self.web=None
        self.worker=None
        self.edge=None
        self.edge_port=free_port()
        self.web_port=free_port()
        self.dump=self.root/"backup.dump"
        self.pg_container="lelefi-review-"+self.root.name.split("-")[-1]
        self.record=self.root/"review-state"
        self.record.mkdir()
        self.armed=self.record/"armed"
        self.key=self.root/"witness-key"
        self.receipt=self.root/"witness.json"
        self.config=self.root/"nginx.conf"
        self.events=[]
        self.refusal=None

    def stop(self, p):
        if p is not None and p.poll() is None:
            p.terminate()
            try: p.wait(8)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait(5)

    def serve(self, path):
        self.web=subprocess.Popen([sys.executable,"-m","gunicorn","--bind",f"127.0.0.1:{self.web_port}",
             "shop_core.wsgi:application"],cwd=path,env=self.env,stdout=self.logs,stderr=self.logs)
        wait_http(self.web_port,200)
        # A real independent writer verifies database reachability; the test uses only its canary table.
        code="""import os,time,psycopg
with psycopg.connect(os.environ['DATABASE_URL'],autocommit=True) as db:
    while True:
        db.execute('INSERT INTO rehearsal_review_writer DEFAULT VALUES')
        time.sleep(.2)
"""
        self.worker=subprocess.Popen([sys.executable,"-c",code],env=self.env,stdout=self.logs,stderr=self.logs)
        end=time.monotonic()+5
        while time.monotonic()<end and not self.psql("SELECT EXISTS (SELECT FROM rehearsal_review_writer)")=="t":
            time.sleep(.1)
        if self.worker.poll() is not None or self.psql("SELECT EXISTS (SELECT FROM rehearsal_review_writer)")!="t":
            raise RuntimeError("Independent database writer did not start")

    def nginx(self, fenced):
        config=f"""pid {self.root}/nginx.pid;
error_log {self.root}/nginx-error.log;
events {{}}
http {{ access_log off;
  client_body_temp_path {self.root}/client_body;
  proxy_temp_path {self.root}/proxy_temp;
  fastcgi_temp_path {self.root}/fastcgi_temp;
  uwsgi_temp_path {self.root}/uwsgi_temp;
  scgi_temp_path {self.root}/scgi_temp;
  server {{ listen 127.0.0.1:{self.edge_port}; server_name {HOST};
  location / {{ {'return 503;' if fenced else f'proxy_set_header Host {HOST}; proxy_pass http://127.0.0.1:{self.web_port};'} }}
  }}
}}
"""
        fence_requested_at = time.monotonic() if fenced else None
        self.config.write_text(config)
        run("nginx","-t","-p",str(self.root),"-c",str(self.config),capture_output=True)
        if self.edge is None:
            self.edge=subprocess.Popen(["nginx","-p",str(self.root),"-c",str(self.config),"-g","daemon off;"],
                                       stdout=self.logs,stderr=self.logs)
        else:
            run("nginx","-p",str(self.root),"-c",str(self.config),"-s","reload",capture_output=True)
        wait_http(self.edge_port,503 if fenced else 200)
        if fenced:
            self.maintenance_started_at = fence_requested_at

    def manage(self,path,*args):
        return run(sys.executable,"manage.py",*args,cwd=path,env=self.env,
                   stdout=self.logs,stderr=self.logs,timeout=300)

    def psql(self, query):
        return output(str(Path(prior.PG_BIN)/"psql"),"-XAtq","-v","ON_ERROR_STOP=1","-c",query,
                      env=self.base.pg_env,text=True).strip()

    def migrations(self):
        return {tuple(line.split("|")) for line in self.psql("SELECT app,name FROM django_migrations").splitlines()}

    def prepare(self):
        export(OLD,self.old)
        export(NEW,self.new)
        self.manage(self.old,"migrate","--noinput")
        (self.base.media/"public-canary.txt").write_text("public rehearsal data")
        (self.root/"private/private-canary.txt").write_text("private rehearsal data")
        self.initial=self.migrations()
        if len(self.initial)!=267:
            raise AssertionError(f"Unexpected exact source migration count {len(self.initial)}")
        self.psql("CREATE TABLE rehearsal_review_writer (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY)")
        self.serve(self.old)
        self.nginx(False)

    def sign(self, raw):
        src=self.receipt
        src.write_bytes(raw)
        run("ssh-keygen","-Y","sign","-f",str(self.key),"-n","rastisi-backup",str(src),capture_output=True)
        sig=Path(str(src)+".sig")
        run("ssh-keygen","-Y","verify","-f",str(self.root/"allowed-signers"),"-I","fixture",
            "-n","rastisi-backup","-s",str(sig),input=raw,capture_output=True)
        invalid=subprocess.run(["ssh-keygen","-Y","verify","-f",str(self.root/"allowed-signers"),"-I","fixture",
            "-n","rastisi-backup","-s",str(sig)],input=raw+b"x",capture_output=True,timeout=10)
        if invalid.returncode==0:
            raise AssertionError("Tampered signature was accepted")
        sig.unlink()

    def readiness(self):
        run("docker","run","--rm","--network","none","--pull","never","postgres:16","pg_restore","--version",
            capture_output=True,timeout=45)
        run("ssh-keygen","-q","-t","ed25519","-N","","-f",str(self.key))
        (self.root/"allowed-signers").write_text("fixture "+(self.root/"witness-key.pub").read_text())
        self.sign(b'{"kind":"rehearsal-laptop-ready"}')
        wait_http(self.edge_port,200)

    def fence(self):
        self.nginx(True)
        self.stop(self.worker)
        self.stop(self.web)
        before=self.psql("SELECT count(*) FROM rehearsal_review_writer")
        time.sleep(.35)
        assert before==self.psql("SELECT count(*) FROM rehearsal_review_writer")
        assert self.psql("SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() AND pid<>pg_backend_pid()")=="0"

    def backup(self):
        run(str(Path(prior.PG_BIN)/"pg_dump"),"-Fc","-f",str(self.dump),env=self.base.pg_env,timeout=120)
        media=self.root/"media-backup.tar.gz"
        with tarfile.open(media,"w:gz") as archive:
            archive.add(self.base.media,arcname="media")
            archive.add(self.root/"private",arcname="private_media")
        self.media_hashes=checked_manifest(media)
        assert set(self.media_hashes)=={"media/public-canary.txt","private_media/private-canary.txt"}
        self.sign(json.dumps({"dump_sha256":hashlib.sha256(self.dump.read_bytes()).hexdigest(),
                              "media_sha256":hashlib.sha256(media.read_bytes()).hexdigest()}).encode())

    def restore(self):
        media=self.root/"media-backup.tar.gz"
        restored=self.root/"restored-media"
        restored.mkdir()
        with tarfile.open(media,"r:gz") as archive:
            archive.extractall(restored,filter="data")
        for path, digest in self.media_hashes.items():
            assert hashlib.sha256((restored/path).read_bytes()).hexdigest()==digest
        run("docker","run","-d","--pull","never","--network","none","--name",self.pg_container,
            "-e","POSTGRES_HOST_AUTH_METHOD=trust","postgres:16",capture_output=True,timeout=60)
        try:
            for _ in range(35):
                result=subprocess.run(["docker","exec",self.pg_container,"pg_isready","-U","postgres","-h","127.0.0.1"],
                                      capture_output=True,timeout=5)
                if result.returncode==0:break
                time.sleep(1)
            else: raise RuntimeError("Docker restore database did not start")
            run("docker","cp",str(self.dump),self.pg_container+":/tmp/release.dump",timeout=60)
            run("docker","exec",self.pg_container,"pg_restore","-U","postgres","--no-owner","--no-privileges",
                "--exit-on-error","-d","postgres","/tmp/release.dump",capture_output=True,timeout=180)
            got=output("docker","exec",self.pg_container,"psql","-XAt","-U","postgres","-d","postgres","-c",
                       "select count(*) from django_migrations",text=True).strip()
            assert got==str(len(self.initial))
        finally:
            run("docker","rm","-fv",self.pg_container,capture_output=True)

    def activate(self):
        assert self.armed.exists() and (self.record/"migration-intent").exists()
        self.manage(self.new,"migrate","--noinput")
        assert self.migrations()-self.initial==EXPECTED
        self.env["RASTISI_ENABLE_CRAFT_TEMPLATE"]="1"
        self.serve(self.new)

    def accept(self):
        wait_http(self.web_port,200)
        wait_http(self.edge_port,503)
        assert self.migrations()-self.initial==EXPECTED

    def reopen(self):
        self.nginx(False)
        return time.monotonic() - self.maintenance_started_at

    def recover(self):
        assert not (self.record/"migration-intent").exists() and self.migrations()==self.initial
        self.serve(self.old)
        self.nginx(False)

    def kill_coordinator_under_systemd(self, phase, after_intent=False):
        """Use real systemd and the production stop callback with disposable host operations."""
        state = self.root / ("kill-" + phase)
        state.mkdir(mode=0o700)
        helper = state / "coordinator.py"
        helper.write_text(
            "#!/usr/bin/python3\n"
            "import fcntl, signal, sys, time\n"
            "from pathlib import Path\n"
            f"sys.path.insert(0, {str(Path(campaign.__file__).parent)!r})\n"
            "import review_campaign as c\n"
            "c.POLICY = Path(__file__).parent\n"
            "c.JOURNAL = c.POLICY / 'result.json'\n"
            "def handshake(name):\n"
            "    (c.POLICY / (name + '.requested')).touch()\n"
            "    deadline = time.monotonic() + 55\n"
            "    while not (c.POLICY / (name + '.done')).is_file():\n"
            "        if time.monotonic() > deadline:\n"
            "            raise TimeoutError(name)\n"
            "        time.sleep(.05)\n"
            "c.hook = handshake\n"
            "if sys.argv[1:] == ['stop']:\n"
            "    c.stop_post()\n"
            "else:\n"
            "    with (c.POLICY / '.campaign.lock').open('a') as lock:\n"
            "        fcntl.flock(lock, fcntl.LOCK_EX)\n"
            "        c.position(c.POLICY / 'started')\n"
            "        c.position(c.POLICY / 'armed')\n"
            f"        c.publish({phase!r})\n"
            + ("        c.position(c.POLICY / 'migration-intent')\n" if after_intent else "")
            + "        (c.POLICY / 'ready').touch()\n"
            "        signal.pause()\n"
        )
        helper.chmod(0o700)
        unit = f"rastisi-review-fixture-{state.parent.name}-{phase}.service"

        def wait_until(predicate):
            deadline = time.monotonic() + 40
            while not predicate():
                if time.monotonic() >= deadline:
                    raise RuntimeError(f"systemd interruption checkpoint timed out: {phase}")
                time.sleep(.1)

        try:
            run("sudo", "-n", "systemd-run", "--quiet", "--unit", unit,
                "--property=TimeoutStopSec=65s", f"--property=ExecStopPost={helper} stop",
                str(helper))
            wait_until(lambda: (state / "ready").exists())
            wait_http(self.edge_port, 503)
            run("sudo", "-n", "systemctl", "kill", "--signal=SIGKILL", "--kill-whom=main", unit)
            if not after_intent:
                wait_until(lambda: (state / "recover.requested").exists())
                self.recover()
                (state / "recover.done").touch()
                wait_until(lambda: json.loads((state / "result.json").read_text())["phase"] == "recovered")
                wait_http(self.edge_port, 200)
                print(f"PASS systemd SIGKILL {phase}: old application HTTP 200 on unchanged schema", flush=True)
            else:
                wait_until(lambda: output("systemctl", "show", "-p", "ActiveState", "--value",
                                          unit, text=True).strip() == "failed")
                assert not (state / "recover.requested").exists()
                wait_http(self.edge_port, 503)
                print(f"PASS systemd SIGKILL {phase}: no recovery after migration intent", flush=True)
            assert output("systemctl", "show", "-p", "ExecMainStatus", "--value", unit,
                          text=True).strip() == "9"
        finally:
            subprocess.run(["sudo", "-n", "systemctl", "stop", unit], timeout=70, check=False)

    def cleanup(self):
        for p in (self.edge,self.worker,self.web):
            self.stop(p)


def main():
    if os.environ.get("GITHUB_ACTIONS")!="true" or prior.SKIP or urlparse(prior.ADMIN_URL).hostname not in ("127.0.0.1","localhost"):
        raise SystemExit("Only run in the disposable GitHub runner with its local PostgreSQL service")
    prior.RealApplicationRehearsal.setUpClass()
    base=prior.RealApplicationRehearsal(methodName="runTest")
    rt=Runtime(base)
    try:
        rt.prepare()
        rt.readiness()
        rt.fence()
        rt.kill_coordinator_under_systemd("backup")
        rt.fence()
        rt.kill_coordinator_under_systemd("activate", after_intent=True)
        rt.recover()
        rt.fence()
        rt.backup()
        rt.restore()
        rt.armed.touch()
        campaign.position(rt.record/"migration-intent")
        rt.activate()
        rt.accept()
        # Real post-Migration refusal leaves the public listener fenced.
        try:
            rt.recover()
        except AssertionError:
            wait_http(rt.edge_port,503)
        else:
            raise AssertionError("Post-Migration recovery was unexpectedly allowed")
        maintenance_seconds = rt.reopen()
        print(f"REVIEW_FIXTURE_MAINTENANCE_SECONDS={maintenance_seconds:.3f}", flush=True)
        print("PASS real networkless Docker restore/signature/four migrations/Web/Worker/Nginx reopen",flush=True)
    finally:
        rt.cleanup()
        prior.RealApplicationRehearsal.tearDownClass()


if __name__=="__main__":
    main()
