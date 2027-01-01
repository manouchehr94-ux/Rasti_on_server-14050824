#!/usr/bin/python3
"""Root-only, read-only host verifier candidate for the existing offline engine.

Requires a real, root-owned run inventory and external witness files. Missing
or changed observations refuse verification. Not an installer or an approval
writer. No production execution has been authorized by this source.
"""
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import sys
import time

# The installed privileged invocation uses -I. Add only this script's
# directory, after checking the entire ancestry is root-owned and non-writable.
if __name__ == "__main__" and os.geteuid() == 0:
    here = Path(__file__).absolute().parent
    if here != Path("/usr/local/lib/rastisi/offline_controls"):
        sys.exit("refused verifier location")
    for entry in (here, *here.parents):
        st = entry.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022:
            sys.exit("refused verifier ancestry")
    sys.path.insert(0, str(here))
import nginx_generation as generation

ROOT = Path("/etc/rastisi/offline-fence")
BASE = Path("/srv/rastisi")
LIB = Path("/usr/local/lib/rastisi")
DB = "rastisi_rc_20261111"
WEB = "rastisi-rc-20261111.service"
WORKERS = ("rastisi-inbox-delivery.service", "rastisi-ops-worker.service")
GATE = LIB / "offline_service_gate.py"
SITES = ("rastisi.conf", "thermco-acme.conf")
MEDIA = (BASE / "shared/media", BASE / "shared/private_media")
SECTIONS = ("ingress", "payment", "media", "scheduler")
HEX64 = re.compile(r"[0-9a-f]{64}")
RUN = re.compile(r"[0-9]{8}T[0-9]{6}Z-(?:[0-9a-f]{8}|[0-9a-f]{32})")
SHA = re.compile(r"[0-9a-f]{40}")
RELEASE = re.compile(r"[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}")
HOST = re.compile(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?")
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def trusted(path, directory=False):
    for entry in (path, *path.parents):
        s = entry.lstat()
        wanted = stat.S_ISDIR if entry != path or directory else stat.S_ISREG
        require(wanted(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o022,
                "untrusted evidence file or ancestry")
    return path


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def read(path):
    raw = trusted(path).read_bytes()
    require(len(raw) <= 1024 * 1024, "oversized evidence")
    return raw


def validate_inventory(inv, run):
    require(inv["schema"] == 1 and inv["run_id"] == run and RUN.fullmatch(run),
            "invalid maintenance generation")
    require(inv["base_dir"] == str(BASE) and inv["database"] == DB
            and inv["service"] == WEB, "incorrect host scope")
    require(SHA.fullmatch(inv["source"]) and SHA.fullmatch(inv["target"])
            and inv["source"] != inv["target"]
            and RELEASE.fullmatch(inv["release"])
            and inv["release"].endswith("-" + inv["target"][:12]), "invalid release binding")
    require(set(inv["nginx_sites"]) == set(SITES)
            and all(HEX64.fullmatch(v) for v in inv["nginx_sites"].values())
            and HEX64.fullmatch(inv["nginx_effective_sha256"])
            and HEX64.fullmatch(inv["gate_sha256"]), "invalid host control digests")
    hosts = inv["public_hosts"]
    require(isinstance(hosts, list) and 1 <= len(hosts) <= 32
            and len(set(hosts)) == len(hosts)
            and {"rastisi.ir", "www.rastisi.ir", "platformadmins.rastisi.ir", "thermco.ir"} <= set(hosts)
            and all(HOST.fullmatch(h) for h in hosts), "incomplete host inventory")
    require(set(inv["external_evidence"]) == set(SECTIONS), "external evidence missing")


class Observer:
    def __init__(self, budget=24):
        self.deadline = time.monotonic() + budget

    def invoke(self, *args, limit=5, expected=(0,)):
        remaining = self.deadline - time.monotonic()
        require(remaining > 0, "verifier deadline")
        proc = subprocess.run(args, capture_output=True, timeout=min(remaining, limit), env=ENV)
        require(proc.returncode in expected, "host observation failed")
        return proc

    def sql(self, query):
        return json.loads(self.invoke("/usr/sbin/runuser", "-u", "postgres", "--",
             "/usr/bin/psql", "-XAtq", "-v", "ON_ERROR_STOP=1",
             "-h", "/var/run/postgresql", "-d", DB, "-c", query).stdout)

    def witness(self, inv, section):
        spec = inv["external_evidence"][section]
        require(type(spec["expires_epoch"]) is int and time.time() < spec["expires_epoch"],
                "external witness expired")
        raw = read(ROOT / "evidence" / (section + ".json"))
        require(digest(raw) == spec["sha256"], "external witness changed")
        obj = json.loads(raw)
        require(obj["run_id"] == inv["run_id"] and obj["section"] == section
                and isinstance(obj["references"], list) and bool(obj["references"]),
                "missing scoped external evidence")
        for ref in obj["references"]:
            name = ref["file"]
            require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,100}", name),
                    "unsafe witness filename")
            raw = read(ROOT / "evidence/sources" / name)
            require(bool(raw) and digest(raw) == ref["sha256"], "witness source differs")
        return obj

    def edge(self, inv):
        witness = self.witness(inv, "ingress")
        require(witness["public_hosts"] == inv["public_hosts"]
                and witness.get("alternate_ingress_reviewed") is True
                and witness.get("no_external_loopback_proxy") is True,
                "external topology review absent")
        for name, expected in inv["nginx_sites"].items():
            live = (Path("/etc/nginx/sites-enabled") / name).resolve(strict=True)
            require(live == Path("/etc/nginx/sites-available") / name
                    or live == Path("/etc/nginx/sites-enabled") / name,
                    "unexpected site configuration location")
            require(digest(read(live)) == expected, "live Nginx candidate differs")
        config = self.invoke("/usr/sbin/nginx", "-T").stdout
        require(digest(config) == inv["nginx_effective_sha256"], "effective Nginx config differs")
        before = (tuple(inv["old_master"]), tuple(tuple(x) for x in inv["old_workers"]))
        now = generation.snapshot(generation.master_pid())
        require(generation.drained(before, now), "old Nginx worker generation remains")
        for pid, started in before[1]:
            try:
                require(generation.identity(pid) != (pid, started), "prior worker remains")
            except FileNotFoundError:
                pass

        def probe(pair):
            host, local = pair
            args = ["/usr/bin/curl", "--noproxy", "*", "--silent", "--show-error",
                    "--head", "--max-time", "3"]
            if local:
                args += ["--interface", "127.0.0.2", "--resolve", host + ":443:127.0.0.1"]
            output = self.invoke(*args, "https://" + host + "/", limit=4).stdout
            require(fenced_response(output, inv["run_id"]), "edge did not return this run's fence")
        pairs = [(host, local) for host in inv["public_hosts"] for local in (True, False)]
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(pairs), 16)) as pool:
            list(pool.map(probe, pairs))

    def services(self, inv, phase):
        require(digest(read(GATE)) == inv["gate_sha256"], "service gate code changed")
        props = ("Id", "ActiveState", "MainPID", "ControlGroup", "TriggeredBy",
                 "NeedDaemonReload", "ExecCondition", "SuccessExitStatus", "KillMode")
        for name in (WEB, *WORKERS):
            raw = self.invoke("/usr/bin/systemctl", "show", name,
                              *(f"--property={p}" for p in props)).stdout.decode()
            item = dict(line.split("=", 1) for line in raw.splitlines())
            require(set(item) == set(props) and item["Id"] == name
                    and item["NeedDaemonReload"] == "no" and not item["TriggeredBy"]
                    and not item["SuccessExitStatus"] and item["KillMode"] == "control-group",
                    "unexpected unit controls")
            require(f"argv[]=/usr/bin/python3 -I {GATE} {name} ;" in item["ExecCondition"],
                    "service start gate not loaded")
            is_web_target = name == WEB and phase == "before-reopen"
            path = Path("/sys/fs/cgroup/system.slice") / name
            if is_web_target:
                require(item["ActiveState"] == "active" and int(item["MainPID"]) > 0
                        and item["ControlGroup"] == "/system.slice/" + name,
                        "new web service not active")
                expected = BASE / "releases" / inv["release"] / "app"
                require(Path("/proc") .joinpath(item["MainPID"], "cwd").resolve(strict=True) == expected,
                        "running web cwd differs from approved target")
            else:
                require(item["ActiveState"] == "inactive" and item["MainPID"] == "0",
                        "service not stopped")
                require(not item["ControlGroup"] or item["ControlGroup"] == "/system.slice/" + name,
                        "unexpected unit cgroup")
                if path.exists():
                    pfiles = list(path.rglob("cgroup.procs"))
                    require(bool(pfiles) and all(not p.read_text().strip() for p in pfiles),
                            "surviving service process")

    def database(self, phase):
        predicate = "TRUE" if phase == "before-migration" else "usename<>current_database()"
        data = self.sql("""SELECT json_build_object(
            'roles',(SELECT array_agg(rolname ORDER BY rolname) FROM pg_roles
                WHERE rolcanlogin AND has_database_privilege(oid,current_database(),'CONNECT')),
            'prepared',(SELECT count(*) FROM pg_prepared_xacts WHERE database=current_database()),
            'sessions',(SELECT count(*) FROM pg_stat_activity WHERE datname=current_database()
                AND pid<>pg_backend_pid() AND (%s)));""" % predicate)
        require(data == {"roles": ["postgres", DB], "prepared": 0, "sessions": 0},
                "database admission or idle-session fence differs")
        if phase == "before-migration":
            require(not self.invoke("/usr/bin/ss", "-H", "-ltn", "sport", "=", ":18082").stdout.strip(),
                    "upstream listener remains")

    def payment_state(self):
        # Conservative initial campaign policy: other tables must be empty; do not silently
        # exempt historical records in future campaigns without reviewed status semantics.
        # A digest covers the entire attempt, invoice and successful siblings.
        # Only the digest and eligibility are returned; no session/token values.
        return self.sql("""SELECT json_build_object(
        'orders',(SELECT count(*) FROM orders_paymentattempt),
        'reconciliation',(SELECT count(*) FROM orders_paymentreconciliation),
        'webhook',(SELECT count(*) FROM billing_billingwebhookevent),
        'sms_unresolved',(SELECT count(*) FROM sms_smspackagepaymentattempt WHERE
            status IN ('created','pending','unknown') OR (status='failed' AND failure_code='gateway_declined')),
        'pending',(SELECT COALESCE(json_agg(json_build_object('id',a.id,'provider',a.provider,
                'status',a.status,'has_payment_id',COALESCE(a.provider_payment_id,'')<>'',
                'has_session',COALESCE(a.provider_session_id,'')<>'',
                'historical_eligible',COALESCE(
                    a.created_at < statement_timestamp() - interval '7 days'
                    AND i.status='paid' AND i.paid_at IS NOT NULL AND i.amount_due=0
                    AND i.amount_paid=i.grand_total AND i.grand_total>0
                    AND a.amount=i.grand_total AND a.currency=i.currency AND a.store_id=i.store_id
                    AND EXISTS(SELECT 1 FROM billing_subscriptionpaymentattempt s
                        WHERE s.invoice_id=i.id AND s.id<>a.id AND s.store_id=a.store_id
                        AND s.status='succeeded' AND s.amount=a.amount AND s.currency=a.currency), false),
                'snapshot_sha256', encode(sha256(convert_to(jsonb_build_object(
                    'attempt',to_jsonb(a), 'invoice',to_jsonb(i),
                    'successful_siblings',(SELECT jsonb_agg(to_jsonb(s) ORDER BY s.id)
                       FROM billing_subscriptionpaymentattempt s WHERE s.invoice_id=i.id AND s.status='succeeded')
                    )::text,'UTF8')),'hex')) ORDER BY a.id),'[]')
            FROM billing_subscriptionpaymentattempt a
            JOIN billing_subscriptioninvoice i ON i.id=a.invoice_id
            WHERE a.status IN ('created','pending','unknown','requires_action')
               OR (a.status='failed' AND a.failure_code='gateway_declined')));""")

    def payments(self, inv, preflight=False):
        proof = self.witness(inv, "payment")
        require(proof.get("callbacks_reviewed") is True and (preflight or proof.get("new_checkout_prevented") is True)
                and proof.get("sms_payments_reviewed") is True, "payment topology review incomplete")
        if proof.get("historical_carry_forward") or inv.get("historical_payment_policy"):
            require(bool(proof.get("historical_carry_forward")), "historical payment entries absent")
            require(historical_scope_ok(inv, proof), "historical payment carry-forward not independently reviewed")
            if inv.get("historical_payment_policy") == REVIEW_CONTENT_POLICY:
                require(review_content_export_ok(inv), "reviewed content application export differs")
        state = self.payment_state()
        require(payment_snapshot_ok(state, proof), "unresolved or changed payment snapshot")
        return proof.get("historical_carry_forward", [])

    def media(self, inv, phase):
        proof = self.witness(inv, "media")
        require(proof.get("other_media_writers_reviewed") is True, "media topology review absent")
        uid = pwd.getpwnam("rastisi").pw_uid
        ops_uid = pwd.getpwnam("rastisi-ops").pw_uid
        for p in MEDIA:
            s = p.lstat()
            require(p.resolve(strict=True) == p and stat.S_ISDIR(s.st_mode)
                    and s.st_uid == uid and s.st_mode & 0o200 and not s.st_mode & 0o022,
                    "media root permissions differ")
            require(proof["root_device_inode"][str(p)] == [s.st_dev, s.st_ino], "media inode differs")
        for pid in Path("/proc").iterdir():
            require(time.monotonic() < self.deadline, "media check exceeded deadline")
            if not pid.name.isdigit():
                continue
            try:
                is_web = phase == "before-reopen" and any(
                    line.split(":")[-1] == "/system.slice/" + WEB
                    for line in (pid / "cgroup").read_text().splitlines())
                require(pid.stat().st_uid not in (uid, ops_uid) or is_web,
                        "unexpected program user process")
                for fd in (pid / "fd").iterdir():
                    try:
                        target = os.readlink(fd)
                        if any(target == str(p) or target.startswith(str(p) + "/") for p in MEDIA):
                            flags = re.search(r"^flags:\s+([0-7]+)", (pid / "fdinfo" / fd.name).read_text(), re.M)
                            require(flags is not None, "media fd flags missing")
                            require(not (int(flags[1], 8) & os.O_ACCMODE) or is_web, "unexpected media writer")
                    except FileNotFoundError:
                        continue
            except (FileNotFoundError, ProcessLookupError):
                continue

    def scheduler(self, inv):
        proof = self.witness(inv, "scheduler")
        require(proof.get("external_schedulers_reviewed") is True, "scheduler review absent")
        pattern = re.compile(r"/srv/rastisi(?:/|\s|$)|(?<![\w-])rastisi(?:-deploy|-ops)?(?=\s|$)|\brastisi_rc_20261111\b|\b18082\b")
        paths = [Path("/etc/crontab"), *Path("/etc/cron.d").glob("*")]
        for period in ("hourly", "daily", "weekly", "monthly"):
            paths.extend(Path("/etc/cron." + period).glob("*"))
        def clean(text):
            return not any(pattern.search(line) for line in text.splitlines() if not line.lstrip().startswith("#"))
        for path in paths:
            if path.is_file():
                require(clean(path.read_text(errors="replace")), "scoped system scheduler found")
        for name in ("root", "rastisi", "rastisi-deploy", "rastisi-ops"):
            p = self.invoke("/usr/bin/crontab", "-u", name, "-l", expected=(0, 1))
            require((p.returncode == 0 or b"no crontab" in p.stderr.lower())
                    and clean(p.stdout.decode()), "scoped user scheduler found")
        timers = self.invoke("/usr/bin/systemctl", "list-timers", "--all", "--no-legend", "--no-pager").stdout.decode()
        require(not any(re.search(r"\brastisi[-.]", line) for line in timers.splitlines()),
                "scoped timer remains")


def fenced_response(raw, run):
    lines = raw.decode("iso-8859-1").splitlines()
    markers = [line.split(":", 1)[1].strip() for line in lines if line.lower().startswith("x-rastisi-fence:")]
    return bool(lines and re.match(r"HTTP/\S+ 503(?: |$)", lines[0]) and markers == [run])


# Second scope: this exact previously reviewed Q9+popup application export.
# Never generalize to arbitrary REVIEW migrations, sources or application code.
# The digest is calculated from the canonical JSON map of ALL app/ production
# paths and SHA256s in the reviewed combined main export plus V22 tooling-version test
# assertion (the build exports that test module), not migration names alone.
REVIEW_CONTENT_POLICY = "carry-forward-paid-invoice-combined-review-v2"
REVIEW_CONTENT_SOURCE = "ddd030bc05768da246ddaa1ca3e67663817a719c"
REVIEW_CONTENT_APP_SHA256 = "97b656ab734ee34f4efdb21e5b41fbaccfa9ebd8c673327a329cba692ebf9138"
REVIEW_CONTENT_LOCK_SHA256 = "fbf219a7b9b5e91b3bbc81b74c04f7b666ad2fc5f0318015fe5d7efee5301104"
REVIEW_CONTENT_PLAN = (
    "storefront_builder.0031_live_hero_slide_content_set",
    "content.0029_live_hero_slide_content_set",
    "content.0030_backfill_live_hero_slide_content_sets",
    "content.0031_storefront_popup_campaign",
)


def reviewed_content_manifest_ok(inv, manifest):
    """Pure authorization predicate for the pinned combined export."""
    if not isinstance(manifest, dict) or manifest.get("schema") != 1:
        return False
    if any(manifest.get(key) != inv.get(inv_key) for key, inv_key in (
        ("sha", "target"), ("from_sha", "source"),
        ("tree_sha", "tree_sha"), ("lock_sha256", "lock_sha256"),
    )):
        return False
    report = manifest.get("migration_report")
    files = manifest.get("files")
    if (not isinstance(report, dict) or report.get("level") != "REVIEW"
            or not isinstance(files, dict) or not files):
        return False
    app = {k: v for k, v in files.items() if isinstance(k, str) and k.startswith("app/")}
    if not app or any(not isinstance(v, str) or not HEX64.fullmatch(v) for v in app.values()):
        return False
    return digest(json.dumps(app, sort_keys=True, separators=(",", ":")).encode()) == REVIEW_CONTENT_APP_SHA256


def review_content_export_ok(inv):
    """Recheck exact staged/current bytes at preflight and every payment fence.

    Never execute code from the application export. The existing trusted
    engine's manifest verifier also rejects omitted/extra files and symlinks.
    """
    release = BASE / "releases" / inv["release"]
    if release.resolve(strict=True) != release or not release.is_dir():
        return False
    manifest_path = release / "release-manifest.json"
    meta_path = release / "release.json"
    if any(p.is_symlink() or not p.is_file() or p.stat().st_size > 2 * 1024 * 1024
           for p in (manifest_path, meta_path)):
        return False
    raw = manifest_path.read_bytes()
    if digest(raw) != inv.get("manifest_sha256"):
        return False
    manifest = json.loads(raw)
    meta = json.loads(meta_path.read_bytes())
    if not reviewed_content_manifest_ok(inv, manifest) or not isinstance(meta, dict):
        return False
    if any(meta.get(k) != v for k, v in {
        "sha": inv["target"], "from_sha": inv["source"], "tree_sha": inv["tree_sha"],
        "lock_sha256": inv["lock_sha256"], "artifact_sha256": inv["artifact_sha256"],
        "manifest_sha256": inv["manifest_sha256"],
    }.items()):
        return False
    trusted(LIB, directory=True)
    trusted(LIB / "rastisi_release.py")
    sys.path.insert(0, str(LIB))
    import rastisi_release as release_engine
    return not release_engine.verify_active_release_manifest(
        release, meta, expected_manifest_sha256=inv["manifest_sha256"])


def historical_scope_ok(inv, proof):
    """Two distinct, narrowly reviewed historical-payment scopes.

    App labels alone are NOT evidence of schema isolation. Independent review
    of the exact migrations, callback recovery and residual risk is required.
    """
    plan = inv.get("migrations")
    ref = proof.get("recovery_plan_ref")
    refs = proof.get("references", [])
    legacy_scope = (inv.get("migration_level") == "DESTRUCTIVE"
                    and inv.get("historical_payment_policy") == "carry-forward-paid-invoice-v1"
                    and isinstance(plan, list) and bool(plan)
                    and all(isinstance(p, str) and re.fullmatch(r"(cart|stores)\.[a-z0-9_]+", p) for p in plan))
    content_scope = (inv.get("migration_level") == "REVIEW"
                     and inv.get("historical_payment_policy") == REVIEW_CONTENT_POLICY
                     and inv.get("source") == REVIEW_CONTENT_SOURCE
                     and plan == list(REVIEW_CONTENT_PLAN)
                     and inv.get("lock_sha256") == REVIEW_CONTENT_LOCK_SHA256
                     and isinstance(inv.get("manifest_sha256"), str)
                     and HEX64.fullmatch(inv["manifest_sha256"]) is not None)
    return ((legacy_scope or content_scope)
            and proof.get("historical_finance_schema_reviewed") is True
            and proof.get("historical_callback_recovery_reviewed") is True
            and proof.get("historical_unresolved_risk_accepted") is True
            and isinstance(ref, str) and bool(ref)
            and isinstance(refs, list)
            and any(isinstance(r, dict) and r.get("file") == ref for r in refs))


def payment_snapshot_ok(state, proof):
    if any(type(state.get(k)) is not int or state[k] != 0
           for k in ("orders", "reconciliation", "webhook", "sms_unresolved")):
        return False
    rows = state.get("pending")
    reviewed = proof.get("reviewed_unpaid")
    historical = proof.get("historical_carry_forward", [])
    if not isinstance(rows, list) or not isinstance(reviewed, list) or not isinstance(historical, list):
        return False
    mapping = {}
    for entry in reviewed:
        if not isinstance(entry, dict):
            return False
        key = entry.get("id")
        if type(key) is not int or key in mapping or entry.get("provider") != "zibal" or entry.get("outcome") not in {"expired-unpaid", "confirmed-unpaid"}:
            return False
        mapping[key] = None
    for entry in historical:
        if not isinstance(entry, dict):
            return False
        key = entry.get("id")
        digest_ = entry.get("snapshot_sha256")
        if (type(key) is not int or key in mapping or entry.get("provider") != "zibal"
                or set(entry) != {"id", "provider", "disposition", "snapshot_sha256"}
                or entry.get("disposition") != "unresolved-historical-carry-forward"
                or not isinstance(digest_, str) or not HEX64.fullmatch(digest_)):
            return False
        mapping[key] = digest_
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            return False
        key = row.get("id")
        if type(key) is not int or key in seen or key not in mapping or row.get("status") != "pending" or row.get("provider") != "zibal" or row.get("has_payment_id") is not False or row.get("has_session") is not True:
            return False
        if mapping[key] is not None and (row.get("historical_eligible") is not True
                                         or row.get("snapshot_sha256") != mapping[key]):
            return False
        seen.add(key)
    return seen == set(mapping)


def verify(run, expected, phase):
    require(os.geteuid() == 0 and RUN.fullmatch(run) and HEX64.fullmatch(expected)
            and phase in ("before-migration", "before-reopen"), "invalid verifier invocation")
    raw = read(ROOT / "inventory.json")
    require(digest(raw) == expected, "inventory hash mismatch")
    inv = json.loads(raw)
    validate_inventory(inv, run)
    marker = json.loads(read(ROOT / "closed.json"))
    require(marker == {"run_id": run, "release": inv["release"], "target": inv["target"]},
            "closed marker differs")
    state = BASE / "state"
    require(not (state / "INCIDENT").exists() and not (state / "INCIDENT").is_symlink(), "release incident exists")
    current = (BASE / "current").resolve(strict=True)
    require(current.parent == BASE / "releases", "current release path differs")
    meta = json.loads((current / "release.json").read_bytes())
    require(meta["sha"] == (inv["source"] if phase == "before-migration" else inv["target"]),
            "current commit differs")
    if phase == "before-reopen":
        require(current.name == inv["release"], "current release id differs")
    observer = Observer()
    observer.services(inv, phase)
    observer.database(phase)
    observer.edge(inv)
    observer.payments(inv)
    observer.scheduler(inv)
    observer.media(inv, phase)
    return {"run_id": run, "inventory_sha256": expected, "phase": phase,
            "edge_fenced": True, "other_writers_fenced": True}


if __name__ == "__main__":
    try:
        require(len(sys.argv) == 4, "expected run ID, digest, phase")
        print(json.dumps(verify(*sys.argv[1:])))
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        # Never disclose provider credentials or command stderr.
        print("Offline host verifier refused: " + type(exc).__name__, file=sys.stderr)
        sys.exit(1)
