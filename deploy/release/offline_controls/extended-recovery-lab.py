import json
from pathlib import Path
import shutil
import subprocess as s
import sys
import tempfile

root, pg, run_number = sys.argv[1:]
assert pg == "rastisi-lab-" + run_number and run_number.isdigit()
assert not Path("/etc/rastisi/deploy.conf").exists()
sys.path.insert(0, root)
import maintenance_controller as m

run = "20261220T000000Z-12345678"
source, target = "a"*40, "b"*40
old, new = "20261220T000000Z-"+source[:12], "20261220T010000Z-"+target[:12]
unit = f"rastisi-lab-gate-{run_number}.service"
unitfile = Path("/run/systemd/system") / unit

def system(*args):
    return s.run(["systemctl", *args], check=True)

def active():
    return s.run(["systemctl", "is-active", "--quiet", unit]).returncode == 0

def sql(query):
    return s.check_output(["docker","exec",pg,"psql","-XAt","-v","ON_ERROR_STOP=1",
                           "-U","postgres","-d","rastisi_rc_20261111","-c",query], text=True)

def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))

with tempfile.TemporaryDirectory(prefix="rastisi-gate-lab-", dir="/run") as tmp:
    d = Path(tmp)
    base, policy = d/"base", d/"policy"
    m.BASE = base
    journal = policy/"runs"/run
    save(base/"releases"/old/"release.json", {"sha":source})
    save(base/"state/active.json", {"sha":source,"current":old})
    (base/"current").symlink_to(base/"releases"/old)
    save(policy/"closed.json", {"run_id":run,"release":new,"target":target})
    sql("CREATE TABLE django_migrations (id int, app text, name text, applied timestamptz)")
    sql("INSERT INTO django_migrations VALUES (1,'lab','initial',now())")
    # Real migration fingerprint with only database transport redirected into synthetic container.
    m.observe.Observer.sql = lambda self, query: json.loads(sql(query))
    c = object.__new__(m.Controller)
    c.run, c.journal, c.inv = run, journal, {"source":source}
    save(journal/"baseline.json", {"run_id":run,"source_release":old,
                                  "migration_sha256":c.migration_fingerprint()})
    assert c.abort_proof()["sha"] == source
    shutil.copyfile(Path(root).parent/"offline_service_gate.py", d/"offline_service_gate.py")
    (d/"gate.py").write_text(
        "import sys\nfrom pathlib import Path\n"
        f"sys.path.insert(0, {str(d)!r})\nimport offline_service_gate as g\n"
        f"g.BASE=Path({str(base)!r})\ng.DIRECTORY=Path({str(policy)!r})\n"
        f"g.WORKERS={{{unit!r}}}\nsys.exit(0 if g.allowed({unit!r}) else 1)\n")
    try:
        assert not unitfile.exists()
        unitfile.write_text(f"[Service]\nType=exec\nExecCondition=/usr/bin/python3 -I {d}/gate.py\nExecStart=/bin/sleep infinity\n")
        system("daemon-reload")
        system("start", unit)
        assert not active(), "closed marker failed to block worker"
        save(journal/"resume.json", {"run_id":run,"release":old,"sha":source,"kind":"abort"})
        system("start", unit)
        assert active(), "exact abort permit did not allow worker"
        system("stop", unit)
        (base/"state/INCIDENT").touch()
        system("start", unit)
        assert not active(), "incident did not block worker"
        (base/"state/INCIDENT").unlink()
        sql("INSERT INTO django_migrations VALUES (2,'lab','changed',now())")
        try:
            c.abort_proof()
        except ValueError as exc:
            assert "migration history changed" in str(exc)
        else:
            raise AssertionError("abort accepted changed migration history")
        print("ABORT_PROOF_AND_SYSTEMD_GATE_OK")
    finally:
        s.run(["systemctl","stop",unit], check=False)
        unitfile.unlink(missing_ok=True)
        system("daemon-reload")
