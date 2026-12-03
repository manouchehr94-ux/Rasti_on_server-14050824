#!/usr/bin/python3
"""Root-side one-shot orchestration of the already staged Lelefi release."""
import configparser
import fcntl
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

from review_diagnostics import reason

BASE = Path("/srv/rastisi")
CONFIG = Path("/etc/rastisi/deploy.conf")
POLICY = Path("/etc/rastisi/review-lelefi")
JOURNAL = Path("/var/lib/rastisi-review-lelefi/result.json")
RELEASE = "20261202T200658Z-174fc61665cd"
RUN = "20261203T044511Z-bc5ebc7d"
TARGET = "174fc61665cd441d15bead71a391a6da5e5cb0c5"
SOURCE = "df0d550979b200f5d83e05917a4b7c68593835e9"
TOOL = "/usr/local/lib/rastisi/rastisi_release.py"
PHASES = ("fence", "backup", "restore", "approve", "activate", "accept", "reopen")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def trusted(path, executable=False):
    for node in (path, *path.parents):
        st = node.lstat()
        type_ok = stat.S_ISREG(st.st_mode) if node == path else stat.S_ISDIR(st.st_mode)
        require(type_ok and st.st_uid == 0 and not st.st_mode & 0o022, "Untrusted host policy")
    require(not executable or os.access(path, os.X_OK), "Host policy hook is not executable")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def publish(phase, **detail):
    data = dict(release=RELEASE, phase=phase, **detail)
    with tempfile.NamedTemporaryFile(dir=JOURNAL.parent, delete=False, mode="w") as stream:
        temp = Path(stream.name)
        os.fchmod(stream.fileno(), 0o644)
        json.dump(data, stream)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, JOURNAL)


def check_scope():
    trusted(CONFIG)
    parser = configparser.ConfigParser(interpolation=None)
    with CONFIG.open() as stream:
        parser.read_file(stream)
    cfg = parser["rastisi"]
    require((cfg["base_dir"], cfg["service"], cfg["backup_database"], cfg["port"]) ==
            (str(BASE), "rastisi-rc-20261111.service", "rastisi_rc_20261111", "18082"), "Wrong deployment scope")
    candidate = BASE / "releases" / RELEASE
    require(candidate.resolve(strict=True) == candidate, "Unexpected staged path")
    meta = read(candidate / "release.json")
    require(meta.get("sha") == TARGET and meta.get("from_sha") == SOURCE
            and meta.get("tree_sha") == "fa3b41d686e0c4b25755315487231d546421553e"
            and meta.get("artifact_sha256") == "7a611ce7d843d7f88df4100af8acef9dc7dcae3f58fb1e4de59913a6a57761ae"
            and meta.get("lock_sha256") == "433d5a5e0c081f7ce6aad34d598aaf82c173b651d99aa7712e62b9f96921a2e2",
            "Wrong staged identity")
    status = release_status()
    active = status.get("active") or {}
    require(active.get("sha") == SOURCE and status.get("current_sha") == SOURCE
            and status.get("current") == active.get("current")
            and not any(status.get(k) for k in ("busy", "incident", "in_progress")), "Unsafe starting state")


def command(args, timeout):
    return subprocess.run(args, check=True, timeout=timeout, text=True, capture_output=True,
                          env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}).stdout


def release_status():
    return json.loads(command(["/usr/sbin/runuser", "-u", "rastisi-deploy", "--",
                               "/usr/bin/python3", TOOL, "status"], 30))


def hook(name):
    path = POLICY / name
    trusted(path, executable=True)
    command([str(path), RUN, RELEASE], 1800)


def verify_canonical():
    status = release_status()
    active = status.get("active") or {}
    require(status.get("current") == RELEASE and status.get("current_sha") == TARGET
            and active.get("current") == RELEASE and active.get("sha") == TARGET
            and not any(status.get(key) for key in ("incident","in_progress")), "Activation is not canonical")
    result = read(BASE / "state/runs" / RUN / "result.json")
    require(result.get("run_id") == RUN and result.get("result") == "activated-under-maintenance"
            and type(result.get("exit_code")) is int and result["exit_code"] == 0,
            "Official activation receipt missing")


def position(path):
    with path.open("x") as f:
        f.write(RUN+"\n")
        f.flush()
        os.fsync(f.fileno())
    fd=os.open(path.parent,os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def sequence():
    for phase in PHASES:
        publish(phase)
        if phase == "activate":
            position(POLICY / "migration-intent")
            command(["/usr/sbin/runuser", "-u", "rastisi-deploy", "--",
                     "/usr/bin/python3", TOOL, "offline-activate", "--run-id", RUN], 3600)
            verify_canonical()
        else:
            if phase == "reopen":
                verify_canonical()
            hook(phase)
    verify_canonical()
    (POLICY / "armed").unlink()
    publish("reopened")


def recover_once(diagnostic):
    if any(os.path.lexists(POLICY / name) for name in ("migration-intent","recovery-intent")):
        publish("failed", diagnostic=diagnostic)
        return
    position(POLICY / "recovery-intent")
    try:
        hook("recover")
    except Exception as recovery_error:
        publish("failed", diagnostic=diagnostic,recovery_diagnostic=reason(recovery_error,"recover"))
    else:
        publish("recovered", diagnostic=diagnostic)


def stop_post():
    """Invoked by systemd after the campaign control group has stopped."""
    require(os.geteuid()==0,"Recovery callback requires the fixed systemd service")
    with (POLICY/".campaign.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if not (POLICY/"armed").is_file() or not (POLICY/"started").is_file():
            return
        if any(os.path.lexists(POLICY/name) for name in ("migration-intent","recovery-intent")):
            return
        status=read(JOURNAL) if JOURNAL.exists() else {}
        require(status.get("phase") not in ("reopened","recovered"),"Terminal campaign with armed marker")
        recover_once("REVIEW_ERROR campaign coordinator_interrupted")


def main():
    require(os.geteuid() == 0, "Coordinator must be started by the dedicated systemd unit")
    require(len(sys.argv) == 1, "No arguments are accepted")
    trusted(POLICY / "preflight", executable=True)
    with (POLICY / ".campaign.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        marker = POLICY / "started"
        # No destructive retry after failure or an interrupted process.
        require(not marker.exists(), "Campaign already started. Inspect the journal.")
        try:
            for name in ("preflight", "recover", *(x for x in PHASES if x != "activate")):
                trusted(POLICY / name, executable=True)
            check_scope()
            hook("preflight")
        except Exception as exc:
            publish("refused", diagnostic=reason(exc,"preflight"))
            raise
        # Serialize transition to armed with classic activate and rollback.
        fd = os.open(BASE / "state/deploy.lock", os.O_RDONLY | os.O_NOFOLLOW)
        try:
            require(stat.S_ISREG(os.fstat(fd).st_mode), "Invalid deploy lock")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            require(read(BASE / "state/active.json").get("sha") == SOURCE
                    and read(BASE / "current/release.json").get("sha") == SOURCE
                    and not (BASE / "state/in_progress.json").exists()
                    and not (BASE / "state/INCIDENT").exists(), "Starting state changed")
            for path in (marker, POLICY / "armed"):
                with path.open("x") as stream:
                    stream.write(RUN + "\n")
                    stream.flush()
                    os.fsync(stream.fileno())
            dirfd = os.open(POLICY, os.O_DIRECTORY)
            try:
                os.fsync(dirfd)
            finally:
                os.close(dirfd)
        finally:
            os.close(fd)
        try:
            sequence()
        except Exception as exc:
            recover_once(reason(exc,"campaign"))
            raise


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["--systemd-stop-post"]:
            stop_post()
        else:
            main()
    except Exception as exc:
        # Never put private hook output, credentials or backup identifiers in CI logs.
        print("Review campaign stopped: " + type(exc).__name__, file=sys.stderr)
        sys.exit(1)
