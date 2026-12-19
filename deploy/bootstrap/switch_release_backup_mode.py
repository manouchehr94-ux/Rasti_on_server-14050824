#!/usr/bin/env python3
"""Switch the release engine's backup gate from the owner's laptop receipt to the verified Restic backup sets (standard library only).

    switch_release_backup_mode.py --check                 # read-only: shows what would change and whether the evidence allows it
    switch_release_backup_mode.py --apply --owner-approved-sha <active sha>   # applies, keeps a copy of the previous file
    switch_release_backup_mode.py --rollback BACKUP_FILE                       # restores the exact previous bytes

Why a separate, guarded tool
  The bootstrap release itself is activated with the owner's signed laptop receipt: the proven path of every earlier release.
  The Operations Center runs the same release engine, which reads /etc/rastisi/deploy.conf. For Operations-Center-managed releases
  the engine must require the verified backup set (a fresh, restored, source-bound release_evidence.json) instead. This changes
  existing production values on purpose, so it is explicit, evidence-checked and reversible. It is the point at which the laptop
  receipt stops being accepted: do it only after the Operations Center has been accepted.

Preconditions enforced (it refuses otherwise, no override flag exists):
  * the exact active source SHA (from state/active.json) is passed back by the owner, proving the host state was looked at;
  * release-eligible evidence exists for that SHA right now (backup_evidence.verify_release_evidence, 90-minute window,
    isolated restore required): the new gate has demonstrably been able to pass at least once;
  * no deployment is running (deploy lock free), no INCIDENT / in_progress.json.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import json
import os
import stat
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bootstrap_common as K  # noqa: E402

TARGET = {
    "backup_mode": "restic",
    "backup_record": "/var/lib/rastisi-backup-v5/state/last_backup.json",
    "backup_require_manifest": "true",
    "backup_require_restore": "true",
    "backup_max_age_minutes": "90",
}


class Refused(Exception):
    pass


def load_evidence(root: str):
    import importlib

    for lib in (root + "/usr/local/lib/rastisi", str(Path(__file__).resolve().parents[1] / "release")):
        if (Path(lib) / "backup_evidence.py").is_file() and (Path(lib) / "rastisi_common.py").is_file():
            sys.path.insert(0, lib)
            try:
                for name in ("backup_evidence", "rastisi_common"):
                    sys.modules.pop(name, None)
                return importlib.import_module("backup_evidence")
            finally:
                sys.path.remove(lib)
    raise Refused("backup_evidence.py is not available (install the release tooling first)")


@contextmanager
def deployment_lock(root: str):
    # The lock must cover both evidence validation and configuration writes.
    path = Path(root + "/srv/rastisi/state/deploy.lock")
    fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Refused("deployment lock is not a regular file")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Refused("a deployment or backup holds the lock") from None
        held, current = os.fstat(fd), path.stat()
        if (held.st_dev, held.st_ino) != (current.st_dev, current.st_ino):
            raise Refused("deployment lock inode changed")
        yield
    finally:
        os.close(fd)


def preconditions(root: str, expect_sha: str | None) -> dict:
    state = Path(root + "/srv/rastisi/state")
    active = json.loads((state / "active.json").read_text(encoding="utf-8"))
    sha = str(active.get("sha") or "")
    if not K.SHA40_RE.fullmatch(sha):
        raise Refused("state/active.json has no valid 40-hex sha")
    if expect_sha is not None and sha != expect_sha:
        raise Refused("the active sha is %s, not the value you passed (%s): the host moved or the wrong value was given" % (sha[:12], expect_sha[:12]))
    for marker in ("INCIDENT", "in_progress.json"):
        if (state / marker).exists():
            raise Refused("%s exists: resolve the earlier deployment first" % marker)
    evidence = load_evidence(root)
    backup_state = Path(root + "/var/lib/rastisi-backup-v5/state")
    ok, why, binding = evidence.verify_release_evidence(backup_state, from_sha=sha, max_age_minutes=90, require_restore=True)
    if not ok:
        raise Refused("no release-eligible evidence for the active sha right now: %s" % why)
    return {"active_sha": sha, "backup_set_id": (binding or {}).get("backup_set_id"), "evidence": why}


def plan(text: str) -> dict:
    new_text, report = K.set_keys(text, "rastisi", TARGET)
    K.validate_ini(new_text, "rastisi")
    return {"text": new_text, "changed": new_text != text, "report": report}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--conf", default="/etc/rastisi/deploy.conf")
    ap.add_argument("--root", default="", help="path prefix (tests)")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--rollback", metavar="BACKUP_FILE")
    ap.add_argument("--owner-approved-sha", help="the active source SHA, typed by the owner, required with --apply")
    args = ap.parse_args(argv)
    conf = Path(args.root + args.conf) if args.root and not args.conf.startswith(args.root) else Path(args.conf)
    try:
        with deployment_lock(args.root):
            return apply_or_check(args, conf)
    except (Refused, OSError, ValueError, K.ConfError) as exc:
        print("REFUSED: %s" % K.redact(str(exc)), file=sys.stderr)
        return 2


def apply_or_check(args, conf: Path) -> int:
    try:
        if args.rollback:
            info = conf.stat()
            K.atomic_write(conf, Path(args.rollback).read_bytes(), mode=stat.S_IMODE(info.st_mode),
                           uid=info.st_uid if os.geteuid() == 0 else None, gid=info.st_gid if os.geteuid() == 0 else None)
            print("restored %s from %s" % (conf, args.rollback))
            return 0
        if args.apply and not args.owner_approved_sha:
            raise Refused("--apply needs --owner-approved-sha <the active 40-character source sha>")
        facts = preconditions(args.root, args.owner_approved_sha if args.apply else None)
        result = plan(conf.read_text(encoding="utf-8"))
    except (Refused, OSError, ValueError, K.ConfError) as exc:
        print("REFUSED: %s" % K.redact(str(exc)), file=sys.stderr)
        return 2
    print("active sha %s; release-eligible evidence: set %s" % (facts["active_sha"][:12], facts["backup_set_id"]))
    if not result["changed"]:
        print("deploy.conf already uses the verified-backup gate; nothing to change")
        return 0
    for key, (old, new) in result["report"]["changed"].items():
        print("  ~ %s: %s -> %s" % (key, old, new))
    for key in result["report"]["added"]:
        print("  + %s = %s" % (key, TARGET[key]))
    if not args.apply:
        print("(check only: nothing was written)")
        return 0
    info = conf.stat()
    backup = conf.with_name("%s.bak-%s" % (conf.name, time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())))
    # Save the previous bytes privately and never overwrite an earlier rollback copy.
    fd = os.open(str(backup), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as out:
        out.write(conf.read_bytes())
        out.flush()
        os.fsync(out.fileno())
    K.atomic_write(conf, result["text"].encode("utf-8"), mode=stat.S_IMODE(info.st_mode),
                   uid=info.st_uid if os.geteuid() == 0 else None, gid=info.st_gid if os.geteuid() == 0 else None)
    print("applied. previous file kept as %s" % backup)
    return 0


if __name__ == "__main__":
    sys.exit(main())
