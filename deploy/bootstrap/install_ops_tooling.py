#!/usr/bin/env python3
"""Transactional installer for the Operations Center tooling (standard library only, Python 3.9+, Linux).

    install_ops_tooling.py --source DIR --manifest FILE --expect-manifest-sha256 HEX            # dry run (default): verifies, plans, changes nothing
    install_ops_tooling.py --source DIR --manifest FILE --expect-manifest-sha256 HEX --apply    # installs, as root
    install_ops_tooling.py --rollback TRANSACTION_DIR                                           # undoes a (possibly crashed) install
    install_ops_tooling.py --status                                                             # last transaction, if any

What it installs (everything that exists on the host after the bootstrap, nothing else):
  1. the release tooling directory /usr/local/lib/rastisi  (swapped atomically with a verified sibling; the old tree is kept)
  2. the backup script  /usr/local/lib/rastisi-backup/rastisi_backup.py   (previous copy kept)
  3. the backup systemd units (NOT enabled) and the Operations worker unit (NOT enabled, NOT started)
  4. /etc/rastisi/backup-v5.conf upgraded in place (existing values untouched; previous copy kept)
  5. the sudoers rule for the gate bridge (validated with visudo -c before it is installed)
  6. /etc/rastisi/ops-center.env (created only if absent; a runner token is generated, never printed) and the web drop-in
  7. /var/lib/rastisi-ops and /var/lib/rastisi-backup-v5/tmp

Why this is a transaction and not a list of copies
  * Phase 1 (read-only): every source file is hashed against the REVIEWED manifest, whose own hash you pass on the command line
    (compute it independently, e.g. in CI). Anything missing, extra or different stops the run before anything on the host moves.
  * Phase 2 (staging, still harmless): all new content is built beside its destination and verified there.
  * Phase 3 (commit): steps run in a fixed order. Each step journals its intent (fsync) BEFORE it acts and keeps what it needs for an
    exact undo. If ANY step fails, the completed steps are undone in reverse order. The tooling directory exchange is the LAST
    step, so a failure can never leave new tooling beside old units or an old backup script.
  * A crash (power loss, SIGKILL) leaves the journal; ``--rollback`` replays the undo of every step that was started.
  * The deploy lock is held exclusively for the whole commit phase and its device:inode is compared before and after.
  * No timer is enabled and nothing is started or restarted. Only ``systemctl daemon-reload`` is run.
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import pwd
import grp
import re
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bootstrap_common as K  # noqa: E402

APP_USER = "rastisi"
DEPLOY_USER = "rastisi-deploy"
WORKER_USER = "rastisi-ops"
OWNER_SIGNER_USER = "rastisi-owner-signer"
RELEASE_SERVICE = "rastisi-rc-20261111.service"
TXN_ROOT = "/var/lib/rastisi-bootstrap"
SMOKE_GLOB = "smoke.d/*.py"

BACKUP_UNITS = (
    "rastisi-backup.service", "rastisi-backup.timer", "rastisi-backup-monitor.service", "rastisi-backup-monitor.timer",
    "rastisi-backup-verify.service", "rastisi-backup-verify.timer", "rastisi-restore-drill.service", "rastisi-restore-drill.timer",
)
OPS_UNIT = "rastisi-ops-worker.service"
OWNER_SIGNER_UNIT = "rastisi-owner-signer.service"
OPS_CLI_PATH = "/usr/local/bin/rastisi-ops"
OPS_CLI_WRAPPER = (
    "#!/bin/sh\n"
    "# Installed by deploy/bootstrap/install_ops_tooling.py (root-only SSH approval CLI).\n"
    "exec /usr/bin/python3 /usr/local/lib/rastisi/rastisi_ops_cli.py \"$@\"\n"
)


class InstallError(Exception):
    pass


class Crash(BaseException):
    """Raised by tests to model a process that dies without running any cleanup."""


# ============================================================================================================== inventory
def read_manifest(path: Path) -> dict[str, str]:
    entries: dict[str, str] = {}
    for number, raw in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not raw.strip() or raw.startswith("#"):
            continue
        match = re.fullmatch(r"([0-9a-f]{64})\s+\*?(\S.*)", raw)
        if not match or ".." in match.group(2).split("/") or match.group(2).startswith("/"):
            raise InstallError("manifest line %d is not '<sha256>  <relative path>'" % number)
        if match.group(2) in entries:
            raise InstallError("manifest lists %s twice" % match.group(2))
        entries[match.group(2)] = match.group(1)
    return entries


def expected_inventory(source: Path) -> list[str]:
    """Every file the installer will ever read from the source tree. The manifest must cover exactly these."""
    rel = source / "deploy" / "release"
    names = [line.strip() for line in (rel / "tooling-files.txt").read_text(encoding="utf-8").splitlines() if line.strip()]
    files = ["deploy/release/" + n for n in names]
    files += ["deploy/release/tooling-files.txt"]
    files += sorted("deploy/release/" + str(p.relative_to(rel)) for p in rel.glob(SMOKE_GLOB))
    files += ["deploy/backup/rastisi_backup.py"]
    files += ["deploy/backup/examples/" + u for u in BACKUP_UNITS]
    files += ["deploy/backup/examples/backup-v5.conf.example"]
    files += ["deploy/bootstrap/upgrade_backup_conf.py", "deploy/bootstrap/bootstrap_common.py"]
    files += ["deploy/bootstrap/examples/" + n for n in ("rastisi-ops-worker.service", OWNER_SIGNER_UNIT, "sudoers-rastisi-ops-bridge", "ops-center.env.example", "owner-signer.env.example", "web-dropin-ops-center.conf")]
    return sorted(set(files))


def build_manifest(source: Path) -> str:
    lines = ["%s  %s" % (K.sha256_file(source / rel), rel) for rel in expected_inventory(source)]
    return "\n".join(lines) + "\n"


def verify_source(source: Path, manifest_path: Path, expect_manifest_sha256: str) -> dict[str, str]:
    actual = K.sha256_file(manifest_path)
    if not re.fullmatch(r"[0-9a-f]{64}", expect_manifest_sha256 or "") or actual != expect_manifest_sha256:
        raise InstallError("manifest hash %s does not match the independently supplied value" % actual[:16])
    manifest = read_manifest(manifest_path)
    inventory = expected_inventory(source)
    missing = sorted(set(inventory) - set(manifest))
    extra = sorted(set(manifest) - set(inventory))
    if missing or extra:
        raise InstallError("manifest and inventory differ (not in manifest: %s; not needed: %s)" % (missing[:5], extra[:5]))
    for rel in inventory:
        path = source / rel
        if path.is_symlink() or not path.is_file():
            raise InstallError("%s is not a regular file in the source tree" % rel)
        if K.sha256_file(path) != manifest[rel]:
            raise InstallError("%s does not match the reviewed manifest" % rel)
    return manifest


def write_manifest_cli(source: Path, out: Path) -> str:
    text = build_manifest(source)
    out.write_text(text, encoding="utf-8")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ============================================================================================================== host model
class Host:
    """Everything environment-specific, so the tests can run the real installer inside a temporary tree."""

    def __init__(self, root: str = "", *, real: bool = True, app_user: str = APP_USER, deploy_user: str = DEPLOY_USER):
        self.root = root.rstrip("/")
        self.real = real                      # False: skip chown/root checks/systemctl/visudo-as-root (unit tests)
        self.app_user = app_user
        self.deploy_user = deploy_user
        self.commands: list[list[str]] = []

    def check_worker_account(self):
        if not self.real:
            return
        if (self.app_user, self.deploy_user) != (APP_USER, DEPLOY_USER):
            raise InstallError("production bootstrap requires the established app and deploy account names")
        try:
            worker = pwd.getpwnam(WORKER_USER)
            app = pwd.getpwnam(self.app_user)
            deploy = pwd.getpwnam(self.deploy_user)
            worker_group = grp.getgrnam(WORKER_USER)
            signer = pwd.getpwnam(OWNER_SIGNER_USER)
            signer_group = grp.getgrnam(OWNER_SIGNER_USER)
        except KeyError:
            raise InstallError("provision the dedicated rastisi-ops and rastisi-owner-signer accounts before applying") from None
        if worker.pw_uid in (0, app.pw_uid, deploy.pw_uid) or worker.pw_gid != worker_group.gr_gid or worker.pw_gid in (0, app.pw_gid, deploy.pw_gid):
            raise InstallError("worker must have a distinct uid and private primary group")
        if worker.pw_shell not in ("/usr/sbin/nologin", "/sbin/nologin", "/bin/false"):
            raise InstallError("worker must have a non-login shell")
        worker_groups = set(os.getgrouplist(WORKER_USER, worker.pw_gid))
        if worker_groups != {worker.pw_gid, app.pw_gid}:
            raise InstallError("worker must belong only to its own group and the application read group")
        if worker_group.gr_gid in os.getgrouplist(self.app_user, app.pw_gid):
            raise InstallError("web account must not belong to the worker private group")
        if (
            signer.pw_uid in (0, app.pw_uid, deploy.pw_uid, worker.pw_uid)
            or signer.pw_gid != signer_group.gr_gid
            or signer.pw_gid in (0, app.pw_gid, deploy.pw_gid, worker.pw_gid)
        ):
            raise InstallError("owner signer must have a distinct uid and private primary group")
        if signer.pw_shell not in ("/usr/sbin/nologin", "/sbin/nologin", "/bin/false"):
            raise InstallError("owner signer must have a non-login shell")
        signer_groups = set(os.getgrouplist(OWNER_SIGNER_USER, signer.pw_gid))
        if signer_groups != {signer.pw_gid}:
            raise InstallError("owner signer account must have no persistent supplementary groups")
        if signer_group.gr_gid in (
            set(os.getgrouplist(self.app_user, app.pw_gid))
            | worker_groups
            | set(os.getgrouplist(self.deploy_user, deploy.pw_gid))
        ):
            raise InstallError("owner signer private group must not be shared with web, worker or deploy accounts")
        proc = subprocess.run(["/usr/bin/python3", "-I", "-c", "import cryptography"], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=15)
        if proc.returncode != 0:
            raise InstallError("/usr/bin/python3 lacks python3-cryptography required by rastisi-owner-signer")

    def p(self, path: str) -> Path:
        return Path(self.root + path)

    def ids(self, user: str) -> tuple[int | None, int | None]:
        if not self.real:
            return None, None
        entry = pwd.getpwnam(user)
        return entry.pw_uid, entry.pw_gid

    def gid(self, group: str) -> int | None:
        return grp.getgrnam(group).gr_gid if self.real else None

    def chown(self, path, uid, gid):
        if self.real:
            os.chown(str(path), -1 if uid is None else uid, -1 if gid is None else gid)

    def run(self, argv: list[str], *, check: bool = True) -> subprocess.CompletedProcess:
        self.commands.append(list(argv))
        proc = subprocess.run(argv, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=120)
        if check and proc.returncode != 0:
            raise InstallError("%s failed: %s" % (Path(argv[0]).name, K.redact((proc.stderr or proc.stdout).strip())[:300]))
        return proc


# ============================================================================================================== journal
class Journal:
    def __init__(self, directory: Path):
        self.dir = directory
        self.path = directory / "journal.jsonl"
        self.backups = directory / "prev"
        directory.mkdir(parents=True, exist_ok=True)
        self.backups.mkdir(exist_ok=True)

    def record(self, event: str, **data):
        entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "event": event, **data}
        with open(str(self.path), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")
            fh.flush()
            os.fsync(fh.fileno())

    def events(self) -> list[dict]:
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines() if line.strip()]


# ============================================================================================================== steps
class Step:
    """One reversible change. ``undo`` must be safe to call after a partial ``apply`` and safe to call twice."""

    name = "step"

    def __init__(self, host: Host, journal: Journal, ctx: dict):
        self.h, self.j, self.ctx = host, journal, ctx

    def plan(self) -> str:
        return self.name

    def apply(self):
        raise NotImplementedError

    def undo(self):
        raise NotImplementedError

    # helpers -------------------------------------------------------------------------------------------------------
    def keep(self, path: Path) -> str | None:
        """Copy an existing file into the transaction directory (mode/owner/bytes) and return the stored name."""
        if not path.exists() and not path.is_symlink():
            return None
        stored = "%s__%s" % (self.name, str(path).strip("/").replace("/", "__"))
        target = self.j.backups / stored
        if not target.exists():
            shutil.copy2(str(path), str(target))
            info = path.stat()
            (self.j.backups / (stored + ".meta")).write_text(json.dumps({"uid": info.st_uid, "gid": info.st_gid, "mode": stat.S_IMODE(info.st_mode)}), encoding="utf-8")
        return stored

    def restore(self, path: Path, stored: str | None):
        if stored is None:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            return
        meta = json.loads((self.j.backups / (stored + ".meta")).read_text(encoding="utf-8"))
        K.atomic_write(path, (self.j.backups / stored).read_bytes(), mode=meta["mode"],
                       uid=meta["uid"] if self.h.real else None, gid=meta["gid"] if self.h.real else None)

    def make_parents(self, directory: Path):
        """mkdir -p that journals every directory it actually creates, so a rollback removes exactly those (and only if empty)."""
        missing = []
        probe = directory
        while not probe.exists() and probe != probe.parent:
            missing.append(probe)
            probe = probe.parent
        for path in reversed(missing):
            self.j.record("dir-created", path=str(path))
            path.mkdir()

    def install_file(self, src: Path, dst: Path, *, mode: int, owner: str = "root", group: str = "root"):
        """Atomic replace of one file with the final mode/owner already applied."""
        self.make_parents(dst.parent)
        uid = gid = None
        if self.h.real:
            uid = pwd.getpwnam(owner).pw_uid
            gid = grp.getgrnam(group).gr_gid
        K.atomic_write(dst, src.read_bytes() if isinstance(src, Path) else src, mode=mode, uid=uid, gid=gid)


class FaultPoint:
    """Test hook: ``RASTISI_BOOTSTRAP_FAULT=<step>:<before|after>`` raises exactly there. Inert unless the env var is set."""

    @staticmethod
    def hit(step: str, when: str):
        spec = os.environ.get("RASTISI_BOOTSTRAP_FAULT", "")
        if spec == "%s:%s" % (step, when):
            raise InstallError("injected fault at %s %s" % (step, when))
        if spec == "%s:%s:crash" % (step, when):
            raise Crash()


class StageTooling(Step):
    """Build the complete new tooling tree NEXT TO the installed one, verify it, and leave it there. No swap yet."""

    name = "stage-tooling"

    def sibling(self) -> Path:
        return self.h.p("/usr/local/lib/rastisi-tools-%s" % self.ctx["sha12"])

    def plan(self):
        return "stage verified tooling tree %s (version %s)" % (self.sibling().name, self.ctx["candidate_version"])

    def apply(self):
        sib = self.sibling()
        if sib.exists():
            raise InstallError("%s already exists; inspect it, then remove it by hand (the installer never deletes unknown directories)" % sib)
        self.j.record("staged-dir", path=str(sib))
        sib.mkdir(mode=0o755)
        (sib / "smoke.d").mkdir(mode=0o755)
        src = self.ctx["source"] / "deploy" / "release"
        names = [n.strip() for n in (src / "tooling-files.txt").read_text(encoding="utf-8").splitlines() if n.strip()]
        for name in names:
            mode = 0o755 if name in ("run_current_job.sh", "verify-offline-fence") else 0o644
            self.install_file(src / name, sib / name, mode=mode)
        self.install_file(src / "tooling-files.txt", sib / "tooling-files.txt", mode=0o644)
        for smoke in sorted(src.glob(SMOKE_GLOB)):
            self.install_file(smoke, sib / "smoke.d" / smoke.name, mode=0o644)
        self.verify(sib)
        self.ctx["staged_tooling"] = sib

    def verify(self, sib: Path):
        manifest = self.ctx["manifest"]
        names = [n.strip() for n in (self.ctx["source"] / "deploy/release/tooling-files.txt").read_text(encoding="utf-8").splitlines() if n.strip()]
        expected = {n: manifest["deploy/release/" + n] for n in names}
        expected["tooling-files.txt"] = manifest["deploy/release/tooling-files.txt"]
        for rel, digest in manifest.items():
            if rel.startswith("deploy/release/smoke.d/"):
                expected["smoke.d/" + rel.rsplit("/", 1)[1]] = digest
        found = {}
        for path in sib.rglob("*"):
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode) or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
                raise InstallError("unsafe entry in the staged tooling: %s" % path.name)
            if info.st_mode & 0o022:
                raise InstallError("group/world-writable entry in the staged tooling: %s" % path.name)
            if self.h.real and info.st_uid != 0:
                raise InstallError("staged tooling entry not owned by root: %s" % path.name)
            if path.is_file():
                found[str(path.relative_to(sib))] = K.sha256_file(path)
        if found != expected:
            raise InstallError("staged tooling differs from the manifest (missing %s, unexpected %s)" % (sorted(set(expected) - set(found))[:3], sorted(set(found) - set(expected))[:3]))
        if (sib / "TOOLING_VERSION").read_text(encoding="utf-8").strip() != self.ctx["candidate_version"]:
            raise InstallError("staged TOOLING_VERSION differs from the candidate version")
        job = sib / "run_current_job.sh"
        if stat.S_IMODE(job.stat().st_mode) != 0o755:
            raise InstallError("run_current_job.sh must be mode 0755")

    def undo(self):
        sib = self.sibling()
        # Only ever remove a directory THIS transaction created and recorded; never anything else.
        recorded = [e for e in self.j.events() if e["event"] == "staged-dir" and e["path"] == str(sib)]
        if recorded and sib.exists() and self.ctx.get("tooling_exchanged") is not True:
            shutil.rmtree(str(sib))


class BackupScript(Step):
    name = "backup-script"

    def dst(self) -> Path:
        return self.h.p("/usr/local/lib/rastisi-backup/rastisi_backup.py")

    def plan(self):
        return "install rastisi_backup.py (previous copy kept in the transaction directory)"

    def apply(self):
        dst = self.dst()
        stored = self.keep(dst)
        self.j.record("backup-script", stored=stored)
        src = self.ctx["source"] / "deploy/backup/rastisi_backup.py"
        compile(src.read_text(encoding="utf-8"), str(src), "exec")           # syntax check before it can become live
        self.install_file(src, dst, mode=0o644)
        self.ctx["touched"].append(str(dst))

    def undo(self):
        events = [e for e in self.j.events() if e["event"] == "backup-script"]
        if events:
            self.restore(self.dst(), events[-1]["stored"])


class SystemdUnits(Step):
    """Backup units + worker + owner signer units. Installed as one journalled set, never enabled."""

    name = "systemd-units"

    def units(self) -> dict[str, Path]:
        src = self.ctx["source"]
        mapping = {u: src / "deploy/backup/examples" / u for u in BACKUP_UNITS}
        mapping[OPS_UNIT] = src / "deploy/bootstrap/examples" / OPS_UNIT
        mapping[OWNER_SIGNER_UNIT] = src / "deploy/bootstrap/examples" / OWNER_SIGNER_UNIT
        return mapping

    def plan(self):
        return "install %d unit files into /etc/systemd/system (none enabled, none started)" % len(self.units())

    def apply(self):
        target = self.h.p("/etc/systemd/system")
        self.make_parents(target)
        records = {}
        for unit in self.units():
            records[unit] = self.keep(target / unit)
        self.j.record("units", stored=records)
        for unit, src in self.units().items():
            if unit == OPS_UNIT:
                FaultPoint.hit("systemd-units", "mid")
            self.install_file(src, target / unit, mode=0o644)
            self.ctx["touched"].append(str(target / unit))
        self.ctx["daemon_reload_needed"] = True

    def undo(self):
        events = [e for e in self.j.events() if e["event"] == "units"]
        if not events:
            return
        target = self.h.p("/etc/systemd/system")
        for unit, stored in events[-1]["stored"].items():
            self.restore(target / unit, stored)
        self.ctx["daemon_reload_needed"] = True


class BackupConf(Step):
    name = "backup-conf"

    def dst(self) -> Path:
        return self.h.p("/etc/rastisi/backup-v5.conf")

    def plan(self):
        return "upgrade backup-v5.conf (adds missing keys only; existing values untouched)"

    def apply(self):
        sys.path.insert(0, str(self.ctx["source"] / "deploy/bootstrap"))
        import importlib

        upgrade = importlib.import_module("upgrade_backup_conf")
        dst = self.dst()
        text = dst.read_text(encoding="utf-8")
        result = upgrade.plan(text, app_user=self.h.app_user, root=self.h.root)
        stored = self.keep(dst)
        self.j.record("backup-conf", stored=stored, added=result["report"]["added_keys"], files=result["report"]["config_files_added"])
        if result["changed"]:
            info = dst.stat()
            K.atomic_write(dst, result["text"].encode("utf-8"), mode=stat.S_IMODE(info.st_mode),
                           uid=info.st_uid if self.h.real else None, gid=info.st_gid if self.h.real else None)
        self.ctx["conf_report"] = result["report"]

    def undo(self):
        events = [e for e in self.j.events() if e["event"] == "backup-conf"]
        if events:
            self.restore(self.dst(), events[-1]["stored"])


class Directories(Step):
    name = "directories"

    def wanted(self):
        return [("/var/lib/rastisi-ops", 0o2750, WORKER_USER), ("/var/lib/rastisi-ops/artifacts", 0o2750, WORKER_USER),
                ("/var/lib/rastisi-ops/portable-quarantine", 0o2770, self.h.app_user),
                ("/var/lib/rastisi-ops/portable-trusted", 0o2750, WORKER_USER),
                ("/var/lib/rastisi-owner-signer", 0o700, OWNER_SIGNER_USER),
                ("/var/lib/rastisi-backup-v5/tmp", 0o700, self.h.app_user)]

    def plan(self):
        return "create " + ", ".join(p for p, _, _ in self.wanted())

    def apply(self):
        for path, mode, owner in self.wanted():
            real = self.h.p(path)
            uid, gid = self.h.ids(owner)
            if owner == WORKER_USER:
                gid = self.h.gid(self.h.app_user)
            if real.is_symlink():
                raise InstallError("refusing symlink directory %s" % real)
            if real.exists():
                info = real.stat()
                if not real.is_dir():
                    raise InstallError("existing service path is not a directory: %s" % real)
                if self.h.real and (owner in (WORKER_USER, OWNER_SIGNER_USER) or path.endswith("/portable-quarantine")) and (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (uid, gid, mode):
                    raise InstallError("existing isolated service directory has unexpected ownership or mode: %s" % real)
                continue
            self.make_parents(real.parent)
            self.j.record("dir-created", path=str(real))
            real.mkdir(mode=mode)
            self.h.chown(real, uid, gid)
            os.chmod(str(real), mode)

    def undo(self):
        pass                                                  # created directories are removed once, deepest first, by undo_all


class OpsFiles(Step):
    """Ops Center env files, owner signer relying-party config, web drop-in and sudoers bridge rule."""

    name = "ops-files"

    def paths(self):
        return {"env": self.h.p("/etc/rastisi/ops-center.env"),
                "worker_env": self.h.p("/etc/rastisi/ops-worker.env"),
                "owner_signer_env": self.h.p("/etc/rastisi/owner-signer.env"),
                "dropin": self.h.p("/etc/systemd/system/%s.d/20-ops-center.conf" % RELEASE_SERVICE),
                "sudoers": self.h.p("/etc/sudoers.d/rastisi-ops-bridge"),
                "ops_cli": self.h.p(OPS_CLI_PATH)}

    def plan(self):
        return "write ops-center.env, private worker env, owner-signer.env, web drop-in and visudo-validated bridge sudoers"

    def apply(self):
        ex = self.ctx["source"] / "deploy/bootstrap/examples"
        p = self.paths()
        stored = {name: self.keep(path) for name, path in p.items()}
        self.j.record("ops-files", stored=stored)
        # sudoers FIRST validated from a temp file; a broken sudoers file locks everyone out of sudo
        text = (ex / "sudoers-rastisi-ops-bridge").read_text(encoding="utf-8").replace("@APP_USER@", self.h.app_user).replace("@DEPLOY_USER@", self.h.deploy_user)
        tmp = self.j.dir / "sudoers.check"
        tmp.write_text(text, encoding="utf-8")
        tmp.chmod(0o440)
        visudo = shutil.which("visudo")
        if visudo:
            proc = subprocess.run([visudo, "-cf", str(tmp)], capture_output=True, text=True)
            if proc.returncode != 0:
                raise InstallError("generated sudoers file is invalid: %s" % proc.stdout.strip()[:160])
        elif self.h.real:
            raise InstallError("visudo not found; refusing to install a sudoers file unvalidated")
        self.install_file(text.encode("utf-8"), p["sudoers"], mode=0o440)
        # drop-in for the web service (read at the next restart that the release itself performs)
        self.install_file(ex / "web-dropin-ops-center.conf", p["dropin"], mode=0o644)
        # env file: never overwritten; secrets generated locally and never printed
        if not p["env"].exists():
            body = (ex / "ops-center.env.example").read_bytes()
            self.install_file(body, p["env"], mode=0o640, owner="root", group=self.h.app_user)
            self.ctx["env_created"] = True
        if p["env"].is_symlink() or re.search(r"(?m)^\s*RASTISI_OPS_RUNNER_TOKEN\s*=", p["env"].read_text(encoding="utf-8")):
            raise InstallError("shared web env must not contain the runner credential; rotate it into a private worker env")
        if p["worker_env"].is_symlink():
            raise InstallError("worker env must not be a symlink")
        if not p["worker_env"].exists():
            token = hashlib.sha256(os.urandom(64)).hexdigest()
            self.install_file(("RASTISI_OPS_RUNNER_TOKEN=%s\n" % token).encode(), p["worker_env"], mode=0o600)
        elif self.h.real:
            info = p["worker_env"].stat()
            if not stat.S_ISREG(info.st_mode) or (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (0, 0, 0o600):
                raise InstallError("existing worker env must be a root-owned 0600 regular file")
        if p["owner_signer_env"].is_symlink():
            raise InstallError("owner signer env must not be a symlink")
        if not p["owner_signer_env"].exists():
            self.install_file(ex / "owner-signer.env.example", p["owner_signer_env"], mode=0o640, owner="root", group=self.h.app_user)
        elif self.h.real:
            info = p["owner_signer_env"].stat()
            if not stat.S_ISREG(info.st_mode) or (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (0, grp.getgrnam(self.h.app_user).gr_gid, 0o640):
                raise InstallError("existing owner signer env must be root-owned, application-group-readable and mode 0640")
        if p["ops_cli"].is_symlink():
            raise InstallError("refusing symlink at %s" % p["ops_cli"])
        self.install_file(OPS_CLI_WRAPPER.encode("utf-8"), p["ops_cli"], mode=0o755)
        self.ctx["touched"].append(str(p["ops_cli"]))
        self.ctx["daemon_reload_needed"] = True

    def undo(self):
        events = [e for e in self.j.events() if e["event"] == "ops-files"]
        if not events:
            return
        event = events[-1]
        p = self.paths()
        for name in ("ops_cli", "sudoers", "dropin", "owner_signer_env", "worker_env", "env"):
            self.restore(p[name], event["stored"][name])
        self.ctx["daemon_reload_needed"] = True


class DaemonReload(Step):
    name = "daemon-reload"

    def plan(self):
        return "systemctl daemon-reload (no enable, no start, no restart)"

    def apply(self):
        self.j.record("daemon-reload")
        if self.h.real:
            self.h.run(["systemctl", "daemon-reload"])

    def undo(self):
        pass                                                  # the final reload happens in the caller, after the files are back


class ExchangeTooling(Step):
    """THE commit point of the tooling: one atomic renameat2(RENAME_EXCHANGE) between the installed tree and the staged sibling."""

    name = "exchange-tooling"

    def installed(self) -> Path:
        return self.h.p("/usr/local/lib/rastisi")

    def plan(self):
        return "atomically exchange /usr/local/lib/rastisi with the staged sibling (old tree stays at %s)" % self.ctx["staged_name"]

    @staticmethod
    def exchange(a: Path, b: Path):
        libc = ctypes.CDLL(None, use_errno=True)
        fn = libc.renameat2
        fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        fn.restype = ctypes.c_int
        if fn(-100, os.fsencode(str(a)), -100, os.fsencode(str(b)), 2):
            raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()))
        K.fsync_dir(a.parent)

    def apply(self):
        installed, staged = self.installed(), self.ctx["staged_tooling"]
        if installed.is_symlink() or not installed.is_dir():
            raise InstallError("/usr/local/lib/rastisi must be a physical directory (not a symlink); the exchange needs it")
        if os.stat(str(installed)).st_dev != os.stat(str(staged)).st_dev:
            raise InstallError("the staged tooling is on another filesystem")
        if not (staged / "rastisi_gate.py").is_file():
            raise InstallError("the staged tooling has no gate")
        self.j.record("exchange-begin", installed=str(installed), staged=str(staged))
        self.exchange(installed, staged)
        self.ctx["tooling_exchanged"] = True
        self.j.record("exchange-done")

    def undo(self):
        events = [e for e in self.j.events() if e["event"] in ("exchange-begin", "exchange-done")]
        if not events:
            return
        begin = [e for e in events if e["event"] == "exchange-begin"][-1]
        installed, staged = Path(begin["installed"]), Path(begin["staged"])
        done = any(e["event"] == "exchange-done" for e in events)
        new_version = self.ctx["candidate_version"]
        try:
            now = (installed / "TOOLING_VERSION").read_text(encoding="utf-8").strip()
        except OSError:
            now = ""
        # The exchange is atomic: either `installed` already holds the NEW tree (undo = exchange back) or it never happened.
        if now == new_version and (done or True):
            self.exchange(installed, staged)
            self.j.record("exchange-undone")
            self.ctx["tooling_exchanged"] = False


STEPS = (StageTooling, BackupScript, BackupConf, Directories, OpsFiles, SystemdUnits, DaemonReload, ExchangeTooling)


# ============================================================================================================== transaction
def open_lock(host: Host, deploy_lock: str):
    import fcntl

    path = host.p(deploy_lock)
    fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode):
        os.close(fd)
        raise InstallError("the deployment lock is not a regular file")
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        raise InstallError("a deployment holds the lock (exit 75): nothing was changed") from None
    return fd, (info.st_dev, info.st_ino)


def run_transaction(host: Host, source: Path, manifest_path: Path, expect_manifest: str, *, apply: bool, deploy_lock: str = "/srv/rastisi/state/deploy.lock",
                    txn_id: str | None = None, out=print) -> dict:
    manifest = verify_source(source, manifest_path, expect_manifest)
    candidate_version = (source / "deploy/release/TOOLING_VERSION").read_text(encoding="utf-8").strip()
    installed_version_file = host.p("/usr/local/lib/rastisi/TOOLING_VERSION")
    installed_version = installed_version_file.read_text(encoding="utf-8").strip() if installed_version_file.is_file() else ""
    sha12 = expect_manifest[:12]
    txn_id = txn_id or time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + sha12
    txn_dir = host.p(TXN_ROOT) / txn_id
    ctx = {"source": source, "manifest": manifest, "candidate_version": candidate_version, "sha12": sha12, "touched": [], "daemon_reload_needed": False}
    ctx["staged_name"] = "rastisi-tools-%s" % sha12
    summary: dict = {"transaction": str(txn_dir), "installed_version": installed_version, "candidate_version": candidate_version, "applied": False, "steps": []}

    if installed_version == candidate_version and (host.p("/usr/local/lib/rastisi") / "rastisi_gate_local.py").is_file():
        same = all(
            (host.p("/usr/local/lib/rastisi") / n).is_file() and K.sha256_file(host.p("/usr/local/lib/rastisi") / n) == manifest["deploy/release/" + n]
            for n in [x.strip() for x in (source / "deploy/release/tooling-files.txt").read_text(encoding="utf-8").splitlines() if x.strip()]
        )
        if same:
            summary["noop"] = True
            out("tooling %s is already installed and identical to the manifest: nothing to do" % candidate_version)
            return summary

    if not apply:
        steps = [cls(host, Journal.__new__(Journal), ctx) for cls in STEPS]       # plan() needs no journal
        for step in steps:
            summary["steps"].append(step.plan())
            out("PLAN  " + step.plan())
        out("dry run: the source matches the reviewed manifest; nothing on the host was changed")
        return summary

    if host.real and os.geteuid() != 0:
        raise InstallError("run as root")
    host.check_worker_account()
    pre_enabled: set[str] = set()
    if host.real:
        for unit in BACKUP_UNITS + (OPS_UNIT, OWNER_SIGNER_UNIT):
            proc = subprocess.run(["systemctl", "is-enabled", unit], capture_output=True, text=True)
            if proc.stdout.strip() == "enabled":
                pre_enabled.add(unit)
    ctx["pre_enabled_units"] = pre_enabled
    fd, lock_identity = open_lock(host, deploy_lock)
    journal = Journal(txn_dir)
    journal.record("begin", manifest=expect_manifest, installed_version=installed_version, candidate_version=candidate_version, lock=list(lock_identity))
    done: list = []
    try:
        for cls in STEPS:
            step = cls(host, journal, ctx)
            journal.record("step-begin", step=step.name)
            FaultPoint.hit(step.name, "before")
            done.append(step)                                 # registered BEFORE apply: a half-applied step is undone too
            step.apply()
            FaultPoint.hit(step.name, "after")
            journal.record("step-done", step=step.name)
            summary["steps"].append(step.plan())
            out("DONE  " + step.plan())
        after = os.fstat(fd)
        if (after.st_dev, after.st_ino) != lock_identity:
            raise InstallError("the deployment lock inode changed during the installation")
        verify_installed(host, source, manifest, ctx)
        journal.record("committed")
        summary["applied"] = True
    except Crash:
        journal.record("crash-simulated")
        os.close(fd)
        raise
    except BaseException as exc:
        journal.record("failed", error=type(exc).__name__, detail=K.redact(str(exc))[:300])
        out("FAILED %s: %s -- undoing %d step(s)" % (type(exc).__name__, K.redact(str(exc))[:200], len(done)))
        undo_all(host, done, journal, ctx, out)
        os.close(fd)
        raise
    os.close(fd)
    return summary


def undo_all(host: Host, done: list, journal: Journal, ctx: dict, out=print):
    errors = []
    for step in reversed(done):
        try:
            step.undo()
            journal.record("step-undone", step=step.name)
            out("UNDONE " + step.name)
        except Exception as exc:  # noqa: BLE001 - keep undoing the rest; report at the end
            errors.append("%s: %s" % (step.name, type(exc).__name__))
            journal.record("undo-error", step=step.name, error=type(exc).__name__)
    for event in reversed([e for e in journal.events() if e["event"] == "dir-created"]):
        try:
            Path(event["path"]).rmdir()                      # only directories this transaction created, only if now empty
        except OSError:
            pass
    if ctx.get("daemon_reload_needed") and host.real:
        host.run(["systemctl", "daemon-reload"], check=False)
    journal.record("rolled-back", errors=errors)
    if errors:
        out("UNDO INCOMPLETE: %s -- inspect %s" % (", ".join(errors), journal.dir))


def verify_installed(host: Host, source: Path, manifest: dict, ctx: dict):
    lib = host.p("/usr/local/lib/rastisi")
    if (lib / "TOOLING_VERSION").read_text(encoding="utf-8").strip() != ctx["candidate_version"]:
        raise InstallError("installed TOOLING_VERSION is not the candidate version after the exchange")
    for name in [n.strip() for n in (source / "deploy/release/tooling-files.txt").read_text(encoding="utf-8").splitlines() if n.strip()]:
        if K.sha256_file(lib / name) != manifest["deploy/release/" + name]:
            raise InstallError("installed %s differs from the manifest" % name)
    if K.sha256_file(host.p("/usr/local/lib/rastisi-backup/rastisi_backup.py")) != manifest["deploy/backup/rastisi_backup.py"]:
        raise InstallError("installed rastisi_backup.py differs from the manifest")
    for unit in BACKUP_UNITS:
        if K.sha256_file(host.p("/etc/systemd/system/" + unit)) != manifest["deploy/backup/examples/" + unit]:
            raise InstallError("installed %s differs from the manifest" % unit)
    if K.sha256_file(host.p("/etc/systemd/system/" + OPS_UNIT)) != manifest["deploy/bootstrap/examples/" + OPS_UNIT]:
        raise InstallError("installed worker unit differs from the manifest")
    if K.sha256_file(host.p("/etc/systemd/system/" + OWNER_SIGNER_UNIT)) != manifest["deploy/bootstrap/examples/" + OWNER_SIGNER_UNIT]:
        raise InstallError("installed owner signer unit differs from the manifest")
    cli = host.p(OPS_CLI_PATH)
    if cli.is_symlink() or not cli.is_file() or cli.read_text(encoding="utf-8") != OPS_CLI_WRAPPER or stat.S_IMODE(cli.stat().st_mode) != 0o755:
        raise InstallError("installed rastisi-ops CLI wrapper is missing or tampered")
    if host.real:
        pre_enabled = set(ctx.get("pre_enabled_units") or ())
        for unit in BACKUP_UNITS + (OPS_UNIT, OWNER_SIGNER_UNIT):
            if unit in pre_enabled:
                continue
            proc = subprocess.run(["systemctl", "is-enabled", unit], capture_output=True, text=True)
            if proc.stdout.strip() == "enabled":
                raise InstallError("%s is enabled; the installer must never enable anything" % unit)


def rollback_directory(host: Host, txn_dir: Path, source: Path, manifest_path: Path, expect_manifest: str, out=print):
    """Replay the undo of a (possibly crashed) transaction from its journal."""
    journal = Journal(txn_dir)
    events = journal.events()
    if not events or events[0]["event"] != "begin":
        raise InstallError("no transaction journal in %s" % txn_dir)
    if any(e["event"] == "rolled-back" for e in events):
        out("transaction %s was already rolled back" % txn_dir.name)
        return
    manifest = verify_source(source, manifest_path, expect_manifest)
    ctx = {"source": source, "manifest": manifest, "candidate_version": events[0]["candidate_version"], "sha12": expect_manifest[:12], "touched": [],
           "daemon_reload_needed": True, "staged_name": "rastisi-tools-%s" % expect_manifest[:12]}
    started = [e["step"] for e in events if e["event"] == "step-begin"]
    names = {cls.name: cls for cls in STEPS}
    done = [names[n](host, journal, ctx) for n in started if n in names]
    ctx["staged_tooling"] = host.p("/usr/local/lib/rastisi-tools-%s" % expect_manifest[:12])
    undo_all(host, done, journal, ctx, out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--source", help="clean checkout (or git-archive extraction) of the exact reviewed commit")
    ap.add_argument("--manifest", help="sha256 manifest of every file the installer reads")
    ap.add_argument("--expect-manifest-sha256", help="hash of that manifest, obtained independently of this host")
    ap.add_argument("--make-manifest", metavar="OUT", help="write the manifest for --source and print its sha256 (run it where the commit was verified)")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--rollback", metavar="TXN_DIR")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--root", default="", help="install into a directory tree instead of /, no chown/systemctl (tests)")
    ap.add_argument("--app-user", default=APP_USER)
    ap.add_argument("--deploy-user", default=DEPLOY_USER)
    args = ap.parse_args(argv)
    host = Host(args.root, real=not args.root, app_user=args.app_user, deploy_user=args.deploy_user)
    try:
        if args.make_manifest:
            print(write_manifest_cli(Path(args.source), Path(args.make_manifest)))
            return 0
        if args.status:
            base = host.p(TXN_ROOT)
            dirs = sorted(base.iterdir()) if base.is_dir() else []
            if not dirs:
                print("no transactions recorded")
                return 0
            last = dirs[-1]
            events = Journal(last).events()
            print("%s: %s" % (last.name, events[-1]["event"] if events else "empty"))
            return 0
        if not (args.source and args.manifest and args.expect_manifest_sha256):
            ap.error("--source, --manifest and --expect-manifest-sha256 are required")
        if args.rollback:
            rollback_directory(host, Path(args.rollback), Path(args.source), Path(args.manifest), args.expect_manifest_sha256)
            return 0
        run_transaction(host, Path(args.source), Path(args.manifest), args.expect_manifest_sha256, apply=args.apply)
        return 0
    except InstallError as exc:
        print("REFUSED: %s" % K.redact(str(exc)), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
