#!/usr/bin/python3
"""Concrete host hooks for the staged Lelefi REVIEW campaign."""
import base64
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import pwd
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time

import laptop_receipt
import offline_release
import rastisi_common as C
from review_diagnostics import reason
from review_campaign import BASE, CONFIG, POLICY, RELEASE, RUN, SOURCE, TARGET, require, trusted, verify_canonical

DB = "rastisi_rc_20261111"
WEB = "rastisi-rc-20261111.service"
WORKER = "rastisi-inbox-delivery.service"
LIB = Path("/usr/local/lib/rastisi")
ENV_FILE = Path("/etc/rastisi/rc-20261111.env")
INVENTORY = Path("/etc/rastisi/lelefi-fence/inventory.json")
CANDIDATE_DIR = Path("/root/lelefi-tooling-7f67d087/origin-" + RUN)
VHOST = Path("/etc/nginx/sites-available/rastisi.conf")
ORIGINAL = "fe1381dc03841472424ef4ab97334aebd71475b5b53600136eb60d6fea88b902"
CANDIDATE = "a1a45b1a1e4043d3b6ea7d27400dff2b1559391f5e4c88e3543d798d8f202f12"
REC = BASE / "state/laptop-backup.json"
ARTIFACT_CI = "https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/46897560667"
MIGRATIONS = {"catalog.0045_product_subtitle","catalog.0046_stock_alert_requests",
              "content.0028_store_contact_messages","storefront_builder.0023_resource_page_composition"}
ROLE_NAMES = {"PUBLIC", "rasti_user", "rastisi_v6_app"}


def utc():
    return datetime.now(timezone.utc).replace(microsecond=0)


def stamp(now):
    return now.strftime("%Y-%m-%dT%H:%M:%SZ")


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def read(path):
    trusted(path)
    return path.read_bytes()


def write(path, raw, *, replace=False):
    require(not path.is_symlink() and (replace or not path.exists()), "Unexpected state file")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        name = f.name
        os.fchmod(f.fileno(), stat.S_IMODE(path.stat().st_mode) if replace else 0o600)
        if replace:
            target = path.stat()
            os.fchown(f.fileno(), target.st_uid, target.st_gid)
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    try:
        if replace:
            os.replace(name, path)
        else:
            os.link(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def save(name, value):
    write(POLICY / name, json.dumps(value, sort_keys=True).encode())


def load(name):
    return json.loads(read(POLICY / name))


def cmd(*args, timeout=30, stdin=None):
    return subprocess.run(args, check=True, timeout=timeout, text=True, input=stdin,
                          capture_output=True, env={"PATH":"/usr/sbin:/usr/bin:/sbin:/bin","LC_ALL":"C"}).stdout


def sql(query):
    return cmd("/usr/sbin/runuser","-u","postgres","--","/usr/bin/psql",
               "-XAtq","-v","ON_ERROR_STOP=1","-h","/var/run/postgresql","-d",DB,stdin=query)


def verify_fence(phase):
    cfg = C.Config()
    offline_release.check_fence(cfg, {"run_id": RUN, "inventory_sha256": digest(read(INVENTORY))}, phase)


def candidate_checks():
    require(Path("/etc/nginx/sites-enabled/rastisi.conf").resolve(strict=True) == VHOST,
            "Unexpected dedicated Nginx site")
    require(digest(read(VHOST)) == ORIGINAL and digest(read(CANDIDATE_DIR / "rastisi.original.conf")) == ORIGINAL
            and digest(read(CANDIDATE_DIR / "rastisi.maintenance.conf")) == CANDIDATE,
            "Vhost or reviewed candidate differs")
    inv = json.loads(read(INVENTORY))
    require(inv["run_id"] == RUN and inv["database"] == DB and inv["base_dir"] == str(BASE)
            and inv["target"] == TARGET, "Wrong fence inventory")
    for section in ("ingress","payment","media","scheduler"):
        entry = inv["external_evidence"][section]
        raw = read(INVENTORY.parent / "evidence" / (section+".json"))
        require(entry["expires_epoch"] > time.time() + 1800 and digest(raw) == entry["sha256"],
                "Missing, expired, or changed reviewed evidence")
        obj = json.loads(raw)
        require(obj["run_id"] == RUN and obj["section"] == section and bool(obj["references"]),
                "Missing scoped witness")
        for ref in obj["references"]:
            name = ref["file"]
            require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,100}", name), "Unsafe witness filename")
            raw = read(INVENTORY.parent / "evidence/sources" / name)
            require(bool(raw) and digest(raw) == ref["sha256"], "Witness missing or changed")


def preflight():
    candidate_checks()
    cfg = C.Config()
    require(cfg.get("backup_mode") == "laptop", "Unexpected backup mode")
    require(not (INVENTORY.parent/"closed.json").exists(), "Existing maintenance marker")
    trusted(POLICY/"Install-HostControls.sh", executable=True)
    trusted(POLICY/"Restrict-LelefiDatabase.sql")
    trusted(Path(cfg.get("offline_fence_verifier", str(LIB/"verify-offline-fence"))), executable=True)
    trusted(Path(cfg.get("backup_allowed_signers", "/etc/rastisi/backup_allowed_signers")))
    trusted(ENV_FILE)
    require(not (Path(cfg.get("offline_approval_dir", "/etc/rastisi/offline-approvals"))/(RUN+".json")).exists(),
            "Existing run approval")
    require(all(cmd("/usr/bin/systemctl","is-active",u).strip()=="active" for u in (WEB,WORKER)),
            "Dedicated services were not initially active")
    await_laptop()
    cmd("/usr/sbin/nginx","-t")
    pre_migration_identity()
    checked_baseline_acl()
    require(pending_payments() == "0", "Payment snapshot is not clear before maintenance")


def reload_vhost():
    cmd("/usr/sbin/nginx", "-t")
    cmd("/usr/bin/systemctl", "reload", "nginx.service")


def switch_vhost(expected, original):
    require(digest(read(VHOST)) == expected, "Live vhost changed")
    old = read(VHOST)
    write(VHOST, original, replace=True)
    try:
        reload_vhost()
    except Exception:
        write(VHOST, old, replace=True)
        reload_vhost()
        raise


def pending_payments():
    # The owner cleared historical IDs 1 and 2. New unsettled activity fails closed.
    return sql("""SELECT (SELECT count(*) FROM orders_paymentattempt)
      + (SELECT count(*) FROM orders_paymentreconciliation)
      + (SELECT count(*) FROM billing_billingwebhookevent)
      + (SELECT count(*) FROM billing_subscriptionpaymentattempt
         WHERE id NOT IN (1,2) AND status <> 'succeeded');""").strip()


def acl():
    return json.loads(sql("""SELECT COALESCE(json_agg(json_build_object(
      'role', CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END,
      'grantor', pg_get_userbyid(a.grantor), 'grantable', a.is_grantable)
      ORDER BY a.grantee,a.grantor),'[]')
      FROM pg_database d, LATERAL aclexplode(COALESCE(d.datacl,acldefault('d',d.datdba))) a
      WHERE d.datname=current_database() AND a.privilege_type='CONNECT'
      AND (a.grantee=0 OR pg_get_userbyid(a.grantee) IN ('rasti_user','rastisi_v6_app'));"""))


def checked_baseline_acl():
    old_acl = acl()
    require(all(row["role"] in ROLE_NAMES and row["grantor"] == DB and row["grantable"] is False
                for row in old_acl), "Unexpected database ACL provenance")
    return old_acl


def fence():
    candidate_checks()
    save("baseline-connect.json", checked_baseline_acl())
    switch_vhost(ORIGINAL, read(CANDIDATE_DIR/"rastisi.maintenance.conf"))
    cmd(str(POLICY/"Install-HostControls.sh"),"--owner-approved","close",RUN,timeout=120)
    require(pending_payments() == "0", "Payment snapshot changed under maintenance")
    sql(read(POLICY/"Restrict-LelefiDatabase.sql").decode())
    verify_fence("before-migration")
    save("fenced.json", {"fenced_at":stamp(utc()), "inventory_sha256":digest(read(INVENTORY))})


def verify_signed(path, namespace):
    bundle = json.loads(read(path))
    raw = base64.b64decode(bundle["payload"], validate=True)
    require(len(raw)<65536, "Oversize signed witness")
    signers = Path(C.Config().get("backup_allowed_signers","/etc/rastisi/backup_allowed_signers"))
    trusted(signers)
    with tempfile.TemporaryDirectory() as tmp:
        sig = Path(tmp)/"witness.sig"
        sig.write_text(bundle["signature"],encoding="ascii")
        subprocess.run(["/usr/bin/ssh-keygen","-Y","verify","-f",str(signers),"-I","rastisi-laptop",
                        "-n",namespace,"-s",str(sig)],input=raw,check=True,capture_output=True,timeout=10)
    return json.loads(raw)


def await_laptop():
    end=time.monotonic()+300
    path=POLICY/"laptop-ready.json"
    while not path.exists():
        require(time.monotonic()<end,"Laptop readiness did not arrive; site remains open")
        time.sleep(2)
    doc=verify_signed(path,"rastisi-backup")
    age=(utc()-datetime.strptime(doc["observed_at"],"%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)).total_seconds()
    require(doc["kind"]=="lelefi-laptop-ready-v1" and doc["run_id"]==RUN
            and doc["release"]==RELEASE and doc["inventory_sha256"]==digest(read(INVENTORY))
            and doc["docker_restore_tool"] is True and 0<=age<=300,
            "Laptop readiness is missing, stale or not bound to this run")


def backup():
    verify_fence("before-migration")
    # Laptop operates independently of Actions and publishes only signed metadata.
    deadline=time.monotonic()+1200
    while time.monotonic()<deadline:
        if (POLICY/"laptop-restore.json").exists():
            return
        time.sleep(3)
    raise RuntimeError("Private laptop backup did not report within the window")


def restore():
    evidence = verify_signed(POLICY/"laptop-restore.json","rastisi-backup")
    fenced=load("fenced.json")
    raw=REC.read_bytes()
    bundle=json.loads(raw)
    ok,_=laptop_receipt.verify(C.Config(),bundle,SOURCE,TARGET)
    require(ok,"Official signed backup receipt rejected")
    info=json.loads(base64.b64decode(bundle["payload"],validate=True))
    require(evidence["kind"]=="lelefi-isolated-restore-v1" and evidence["run_id"]==RUN
            and evidence["inventory_sha256"]==fenced["inventory_sha256"]
            and evidence["receipt_payload_sha256"]==digest(base64.b64decode(bundle["payload"]))
            and evidence["restored_migrations"]==267 and evidence["media_files"]==info["media_files"]
            and fenced["fenced_at"]<=evidence["backup_started_at"]<=info["finished_at"]
            <=evidence["restore_finished_at"]<=stamp(utc()),"Private restore does not match final backup")
    save("restore-verified.json", {"backup_record_sha256":digest(raw),
         "backup_started_at":evidence["backup_started_at"],
         "restore_drill_ref":"sha256:"+digest(read(POLICY/"laptop-restore.json"))})


def app(verb, *args):
    return cmd("/usr/sbin/runuser","-u","rastisi-deploy","--","/usr/bin/sudo","-n","-u","rastisi",
               "/usr/bin/python3",str(LIB/"rastisi_app_task.py"),verb,*args,timeout=120)


def approve():
    verify_fence("before-migration")
    proof=load("restore-verified.json")
    fenced=load("fenced.json")
    require(digest(REC.read_bytes())==proof["backup_record_sha256"]
            and digest(read(INVENTORY))==fenced["inventory_sha256"],"Reviewed inputs changed")
    env=read(ENV_FILE).decode()
    pattern=r"(?m)^[ \t]*(?:export[ \t]+)?RASTISI_ENABLE_CRAFT_TEMPLATE[ \t]*=.*$"
    found=re.findall(pattern,env)
    require(len(found)<=1,"Ambiguous feature flag")
    write(POLICY/"env-original.private",env.encode())
    new=re.sub(pattern,"RASTISI_ENABLE_CRAFT_TEMPLATE=1",env) if found else env.rstrip()+"\nRASTISI_ENABLE_CRAFT_TEMPLATE=1\n"
    write(ENV_FILE,new.encode(),replace=True)
    plan=json.loads(app("migrate-plan","--release",RELEASE))
    require(plan.get("ok") is True and isinstance(plan["plan"],list)
            and len(plan["plan"])==len(MIGRATIONS) and set(plan["plan"])==MIGRATIONS,"Unexpected live Migration plan")
    cfg=C.Config()
    directory=Path(cfg.get("offline_approval_dir","/etc/rastisi/offline-approvals"))
    require(directory.resolve(strict=True)==directory and all(p.stat().st_uid==0 and not p.stat().st_mode & 0o022
            for p in (directory,*directory.parents)),"Untrusted approval directory")
    meta=json.loads((BASE/"releases"/RELEASE/"release.json").read_bytes())
    payload={**fenced, **proof, "schema":1,"run_id":RUN,"release":RELEASE,"from_sha":SOURCE,"to_sha":TARGET,
             "tree_sha":meta["tree_sha"],"artifact_sha256":meta["artifact_sha256"],"lock_sha256":meta["lock_sha256"],
             "service":WEB,"backup_database":DB,"base_dir":str(BASE),"migrations":plan["plan"],
             "artifact_ci_ref":ARTIFACT_CI,"expires_at":stamp(utc()+timedelta(minutes=30))}
    path=directory/(RUN+".json")
    write(path,json.dumps(payload).encode())
    # The official tool validates root-owned approval bytes as rastisi-deploy.
    path.chmod(0o644)


def accept():
    verify_canonical()
    verify_fence("before-reopen")
    require(sql("SELECT count(*) FROM django_migrations;").strip()=="271","Unexpected activated Migration count")
    pid=cmd("/usr/bin/systemctl","show",WEB,"-p","MainPID","--value").strip()
    require(pid.isdecimal() and int(pid)>0,"Dedicated web process was not started")
    require(b"RASTISI_ENABLE_CRAFT_TEMPLATE=1" in (Path("/proc")/pid/"environ").read_bytes().split(b"\0"),
            "Feature flag missing from running web service")


def reopen():
    accept()
    # Restore direct CONNECT grants that this campaign revoked. Guard the grantor.
    names={row["role"] for row in load("baseline-connect.json")}
    require(names<=ROLE_NAMES and not acl(),"Dedicated database ACL changed")
    if names:
        grants=", ".join("PUBLIC" if role=="PUBLIC" else '"'+role+'"' for role in sorted(names))
        sql("BEGIN; SET LOCAL ROLE rastisi_rc_20261111; GRANT CONNECT ON DATABASE rastisi_rc_20261111 TO "+grants+"; COMMIT;")
    require(acl()==load("baseline-connect.json"),"Baseline CONNECT was not restored")
    marker=INVENTORY.parent/"closed.json"
    marker_bytes=read(marker)
    assert_marker=json.loads(marker_bytes)
    require(assert_marker=={"run_id":RUN,"target":TARGET},"Wrong maintenance generation")
    try:
        marker.unlink()
        cmd("/usr/bin/systemctl","start",WORKER)
        require(cmd("/usr/bin/systemctl","is-active",WORKER).strip()=="active","Dedicated worker did not start")
        switch_vhost(CANDIDATE,read(CANDIDATE_DIR/"rastisi.original.conf"))
        ingress=json.loads(read(INVENTORY.parent/"evidence/ingress.json"))
        hosts=ingress["public_hosts"]
        require(isinstance(hosts,list) and "rastisi.ir" in hosts and len(hosts)<=32,
                "Missing public acceptance hosts")
        try:
            for host in hosts:
                require(bool(re.fullmatch(r"[a-z0-9.-]+",host)),"Invalid public hostname")
                result=cmd("/usr/bin/curl","--noproxy","*","-fsS","-I","--max-time","8","https://"+host+"/",timeout=10)
                require(not re.search(r"(?im)^x-rastisi-fence:",result),"Fence still visible")
        except Exception:
            switch_vhost(ORIGINAL,read(CANDIDATE_DIR/"rastisi.maintenance.conf"))
            raise
    except Exception:
        if not os.path.lexists(marker):
            write(marker,marker_bytes)
            marker.chmod(0o644)
        cmd("/usr/bin/systemctl","stop",WORKER)
        raise


def pre_migration_identity():
    require(not any(os.path.lexists(p) for p in (POLICY/"migration-intent",
            BASE/"state/runs"/RUN, BASE/"state/INCIDENT", BASE/"state/in_progress.json")),
            "Activation was attempted or an incident exists")
    current=(BASE/"current").resolve(strict=True)
    active=json.loads((BASE/"state/active.json").read_bytes())
    require(current.parent==BASE/"releases" and active.get("current")==current.name
            and active.get("sha")==SOURCE and json.loads((current/"release.json").read_bytes()).get("sha")==SOURCE,
            "Old application identity cannot be proved")
    state=json.loads(sql("""SELECT json_build_object(
        'count',(SELECT count(*) FROM django_migrations),
        'target',(SELECT count(*) FROM django_migrations WHERE (app,name) IN
        (('catalog','0045_product_subtitle'),('catalog','0046_stock_alert_requests'),
        ('content','0028_store_contact_messages'),('storefront_builder','0023_resource_page_composition'))));"""))
    require(state=={"count":267,"target":0},"Old schema identity cannot be proved")
    return current.name


def recover():
    # The coordinator still owns the campaign lock. Serialize all restores with deploy.
    fd=os.open(BASE/"state/deploy.lock",os.O_RDONLY|os.O_NOFOLLOW)
    try:
        st=os.fstat(fd)
        require(stat.S_ISREG(st.st_mode) and st.st_uid==pwd.getpwnam("rastisi-deploy").pw_uid
                and not st.st_mode & 0o022,"Invalid deploy lock")
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        linked=(BASE/"state/deploy.lock").lstat()
        require((st.st_dev,st.st_ino)==(linked.st_dev,linked.st_ino),"Deploy lock changed")
        old=pre_migration_identity()
        require(read(POLICY/"armed").decode().strip()==RUN and read(POLICY/"started").decode().strip()==RUN,
                "Wrong campaign markers")
        before=digest(read(VHOST))
        require(before in (ORIGINAL,CANDIDATE) and digest(read(CANDIDATE_DIR/"rastisi.original.conf"))==ORIGINAL,
                "Unexpected dedicated vhost")
        baseline=POLICY/"baseline-connect.json"
        if os.path.lexists(baseline):
            initial=load("baseline-connect.json")
            require(all(row["role"] in ROLE_NAMES and row["grantor"]==DB and row["grantable"] is False
                        for row in initial),"Unexpected saved ACL")
            current=acl()
            require(current==initial or current==[],"CONNECT ACL drift")
            if not current and initial:
                roles={row["role"] for row in initial}
                grants=", ".join("PUBLIC" if role=="PUBLIC" else '"'+role+'"' for role in sorted(roles))
                sql("BEGIN; SET LOCAL ROLE rastisi_rc_20261111; GRANT CONNECT ON DATABASE rastisi_rc_20261111 TO "+grants+"; COMMIT;")
            require(acl()==initial,"Baseline CONNECT was not restored")
        else:
            require(before==ORIGINAL,"No baseline ACL under maintenance")
        env=POLICY/"env-original.private"
        if os.path.lexists(env):
            write(ENV_FILE,read(env),replace=True)
        marker=INVENTORY.parent/"closed.json"
        if os.path.lexists(marker):
            require(json.loads(read(marker))=={"run_id":RUN,"target":TARGET},"Fence belongs to another run")
            # Move the marker out of the gate without deleting incident evidence.
            moved=marker.with_name("closed.recovered-"+RUN+".json")
            require(not os.path.lexists(moved),"Recovery marker already exists")
            os.link(marker,moved)
            marker.unlink()
        for service in (WEB,WORKER):
            cmd("/usr/bin/systemctl","start",service,timeout=90)
            require(cmd("/usr/bin/systemctl","is-active",service).strip()=="active","Dedicated service did not recover")
        result=json.loads(app("healthcheck","--release",old,"--post","--expect-release",old))
        require(result.get("ok") is True,"Old application healthcheck did not pass")
        hosts=json.loads(read(INVENTORY.parent/"evidence/ingress.json"))["public_hosts"]
        require(isinstance(hosts,list) and "rastisi.ir" in hosts and len(hosts)<=32,
                "Missing reviewed hosts")
        for host in hosts:
            require(bool(re.fullmatch(r"[a-z0-9.-]+",host)), "Invalid reviewed hostname")
        pre_migration_identity()
        try:
            if before == CANDIDATE:
                switch_vhost(CANDIDATE, read(CANDIDATE_DIR/"rastisi.original.conf"))
            else:
                # The killed process may have replaced the file without reloading Nginx.
                reload_vhost()
            for host in hosts:
                for route, options in (
                    ("loopback", ("--resolve", f"{host}:443:127.0.0.1")),
                    ("public", ()),
                ):
                    result = cmd("/usr/bin/curl", "--noproxy", "*", "-sS", "--max-time", "8",
                                 *options, "-o", "/dev/null", "-w", "%{http_code}",
                                 "https://"+host+"/", timeout=10)
                    require(result == "200", f"Old application {route} acceptance failed")
        except Exception:
            if before == CANDIDATE and digest(read(VHOST)) == ORIGINAL:
                switch_vhost(ORIGINAL, read(CANDIDATE_DIR/"rastisi.maintenance.conf"))
            raise
        save("recovered.json",{"run_id":RUN,"sha":SOURCE,"finished_at":stamp(utc())})
    finally:
        os.close(fd)


HOOKS={fn.__name__:fn for fn in (preflight,fence,backup,restore,approve,accept,reopen,recover)}


if __name__=="__main__":
    try:
        require(os.geteuid()==0 and len(sys.argv)==4 and sys.argv[2:]==[RUN,RELEASE],"Wrong execution scope")
        HOOKS[sys.argv[1]]()
    except Exception as exc:
        print(reason(exc,sys.argv[1] if len(sys.argv)>1 and sys.argv[1] in HOOKS else "hook"),file=sys.stderr)
        sys.exit(1)
