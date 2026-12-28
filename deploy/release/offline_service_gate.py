"""Review-only start guard. Not a fence verifier or installer.

Root-owned maintenance marker is the authority for blocking starts.
Only the reviewed web target may start during the engine's exact offline
switch/verify phase; workers remain blocked until explicit reopen.
"""
import json
from pathlib import Path
import re
import stat
import sys

BASE = Path("/srv/rastisi")
DIRECTORY = Path("/etc/rastisi/offline-fence")
WEB = "rastisi-rc-20261111.service"
WORKERS = {"rastisi-inbox-delivery.service", "rastisi-ops-worker.service"}
RUN_RE = re.compile(r"[0-9]{8}T[0-9]{6}Z-(?:[0-9a-f]{8}|[0-9a-f]{32})")
RELEASE_RE = re.compile(r"[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}")
SHA_RE = re.compile(r"[0-9a-f]{40}")


def trusted_root(path, directory=False):
    for entry in (path, *path.parents):
        st = entry.lstat()
        wanted = stat.S_ISDIR if entry != path or directory else stat.S_ISREG
        if not wanted(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022:
            raise ValueError("untrusted maintenance policy")


CONTROL_MAX_BYTES = 16 * 1024
RELEASE_MAX_BYTES = 1024 * 1024


def read_json(path, max_bytes=CONTROL_MAX_BYTES):
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("not a regular file")
    with path.open("rb") as stream:
        raw = stream.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise ValueError("oversized control record")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("invalid control record")
    return value


def present(path):
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


def preflight(run, release, target, source_release, source):
    """Read-only check executed with each actual service identity before closure.
    Never returns a start permit, never writes phase/marker records.
    """
    try:
        if not (RUN_RE.fullmatch(run) and RELEASE_RE.fullmatch(release)
                and SHA_RE.fullmatch(target) and release.endswith("-" + target[:12])
                and RELEASE_RE.fullmatch(source_release) and SHA_RE.fullmatch(source)
                and source_release.endswith("-" + source[:12]) and source != target):
            return False
        trusted_root(DIRECTORY, directory=True)
        journal = DIRECTORY / "runs" / run
        trusted_root(journal, directory=True)
        if any(present(path) for path in (
            DIRECTORY / "closed.json", journal / "resume.json",
            BASE / "state/INCIDENT", BASE / "state/in_progress.json",
        )):
            return False
        active = read_json(BASE / "state/active.json")
        current = BASE / "current"
        old = BASE / "releases" / source_release
        new = BASE / "releases" / release
        return (active.get("current") == source_release and active.get("sha") == source
                and current.is_symlink() and current.resolve(strict=True) == old
                and read_json(old / "release.json", RELEASE_MAX_BYTES).get("sha") == source
                and read_json(new / "release.json", RELEASE_MAX_BYTES).get("sha") == target)
    except (OSError, RuntimeError, TypeError, KeyError, ValueError):
        return False


def allowed(unit):
    if unit != WEB and unit not in WORKERS:
        return False
    try:
        trusted_root(DIRECTORY, directory=True)
        marker = DIRECTORY / "closed.json"
        if not present(marker):
            return True
        trusted_root(marker)
        policy = read_json(marker)
        run, release, target = (policy[k] for k in ("run_id", "release", "target"))
        if not (RUN_RE.fullmatch(run) and RELEASE_RE.fullmatch(release)
                and SHA_RE.fullmatch(target) and release.endswith("-" + target[:12])):
            return False
        # The existing release engine writes these records, under deploy.lock.
        # An INCIDENT must prevent a new start even if the symlink has changed.
        if present(BASE / "state/INCIDENT"):
            return False
        # A separate, root-owned, run-bound resume permit allows service
        # starts only after the controller proves pre-migration abort or
        # canonical successful activation. Normal jobs remain fenced.
        permit_path = DIRECTORY / "runs" / run / "resume.json"
        if present(permit_path):
            trusted_root(permit_path)
            permit = read_json(permit_path)
            if set(permit) != {"run_id", "release", "sha", "kind"} or permit["run_id"] != run:
                return False
            if permit["kind"] not in ("abort", "reopen"):
                return False
            chosen, sha = permit["release"], permit["sha"]
            if not RELEASE_RE.fullmatch(chosen) or not SHA_RE.fullmatch(sha) or not chosen.endswith("-" + sha[:12]):
                return False
            if (permit["kind"] == "reopen" and (chosen != release or sha != target)
                or permit["kind"] == "abort" and (chosen == release or sha == target)):
                return False
            if present(BASE / "state/in_progress.json"):
                return False
            active = read_json(BASE / "state/active.json")
            current = BASE / "current"
            expected = BASE / "releases" / chosen
            return (active.get("current") == chosen and active.get("sha") == sha
                    and (permit["kind"] != "reopen" or active.get("run_id") == run)
                    and current.is_symlink() and current.resolve(strict=True) == expected
                    and read_json(expected / "release.json", RELEASE_MAX_BYTES).get("sha") == sha)
        if unit != WEB:
            return False
        phase = read_json(BASE / "state/in_progress.json")
        if (phase.get("run_id"), phase.get("release")) != (run, release):
            return False
        if phase.get("phase") not in {"offline-switch", "offline-verify"}:
            return False
        current = BASE / "current"
        expected = BASE / "releases" / release
        if not current.is_symlink() or current.resolve(strict=True) != expected:
            return False
        return read_json(expected / "release.json", RELEASE_MAX_BYTES).get("sha") == target
    except (OSError, RuntimeError, TypeError, KeyError, ValueError):
        return False


if __name__ == "__main__":
    if len(sys.argv) == 7 and sys.argv[1] == "--preflight":
        sys.exit(0 if preflight(*sys.argv[2:]) else 1)
    sys.exit(0 if len(sys.argv) == 2 and allowed(sys.argv[1]) else 1)
