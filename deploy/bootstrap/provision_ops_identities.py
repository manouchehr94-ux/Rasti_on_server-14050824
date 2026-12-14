#!/usr/bin/env python3
"""Idempotent, fail-closed Linux identity provisioning for RastiSi Operations Center.

Provisions ONLY the two dedicated non-login system accounts required by the Operations Center:
  1. rastisi-ops           (private primary group rastisi-ops, supplementary group rastisi)
  2. rastisi-owner-signer  (private primary group rastisi-owner-signer, ZERO persistent supplementary groups)

Safety guarantees:
  * Dry-run by default: inspects existing identities, prints the exact plan, changes nothing.
  * --apply requires root (euid == 0) and executes only the missing account/group creations.
  * Never alters existing unrelated accounts (rastisi, rastisi-deploy, root, etc.).
  * Refuses (exit 2) if either target account or group already exists with unexpected UID, GID,
    login shell, supplementary groups, or cross-group membership.
  * Fully idempotent: if both accounts already exist and satisfy the exact isolation contract,
    reports compliant and exits 0 without executing any mutating command.
"""

from __future__ import annotations

import argparse
import grp
import json
import os
import pwd
import shutil
import subprocess
import sys
from dataclasses import dataclass
from typing import Iterable

APP_USER = "rastisi"
DEPLOY_USER = "rastisi-deploy"
WORKER_USER = "rastisi-ops"
OWNER_SIGNER_USER = "rastisi-owner-signer"
NOLOGIN_SHELLS = ("/usr/sbin/nologin", "/sbin/nologin", "/bin/false")
PREFERRED_NOLOGIN = "/usr/sbin/nologin"


class ProvisionError(Exception):
    pass


@dataclass(frozen=True)
class UserEntry:
    name: str
    uid: int
    gid: int
    shell: str
    home: str


@dataclass(frozen=True)
class GroupEntry:
    name: str
    gid: int
    members: tuple[str, ...]


class SystemBackend:
    """Thin OS adapter so unit tests can exercise all logic without mutating the host."""

    def euid(self) -> int:
        return os.geteuid()

    def get_user(self, name: str) -> UserEntry | None:
        try:
            u = pwd.getpwnam(name)
        except KeyError:
            return None
        return UserEntry(name=u.pw_name, uid=u.pw_uid, gid=u.pw_gid, shell=u.pw_shell, home=u.pw_dir)

    def get_group(self, name: str) -> GroupEntry | None:
        try:
            g = grp.getgrnam(name)
        except KeyError:
            return None
        return GroupEntry(name=g.gr_name, gid=g.gr_gid, members=tuple(g.gr_mem))

    def get_user_gids(self, name: str, primary_gid: int) -> set[int]:
        return set(os.getgrouplist(name, primary_gid))

    def find_nologin_shell(self) -> str:
        for candidate in NOLOGIN_SHELLS:
            if os.path.exists(candidate):
                return candidate
        return PREFERRED_NOLOGIN

    def which(self, binary: str) -> str | None:
        return shutil.which(binary)

    def run(self, argv: list[str]) -> subprocess.CompletedProcess:
        return subprocess.run(argv, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30)


def _validate_existing_worker(
    worker: UserEntry,
    worker_group: GroupEntry | None,
    app: UserEntry,
    deploy: UserEntry,
    backend: SystemBackend,
) -> list[str]:
    problems: list[str] = []
    if worker_group is None:
        problems.append("rastisi-ops user exists without private group rastisi-ops")
        return problems
    if worker.uid in (0, app.uid, deploy.uid):
        problems.append("rastisi-ops has non-distinct UID %d" % worker.uid)
    if worker.gid != worker_group.gid or worker.gid in (0, app.gid, deploy.gid):
        problems.append("rastisi-ops primary GID %d does not match private group rastisi-ops (%d)" % (worker.gid, worker_group.gid))
    if worker.shell not in NOLOGIN_SHELLS:
        problems.append("rastisi-ops has unexpected shell %r (non-login shell required)" % worker.shell)
    worker_gids = backend.get_user_gids(WORKER_USER, worker.gid)
    expected_gids = {worker.gid, app.gid}
    if worker_gids != expected_gids:
        problems.append("rastisi-ops supplementary groups %s do not match exact required set %s" % (sorted(worker_gids), sorted(expected_gids)))
    app_gids = backend.get_user_gids(APP_USER, app.gid)
    if worker_group.gid in app_gids:
        problems.append("web account %s must not belong to private group %s" % (APP_USER, WORKER_USER))
    return problems


def _validate_existing_signer(
    signer: UserEntry,
    signer_group: GroupEntry | None,
    app: UserEntry,
    deploy: UserEntry,
    worker: UserEntry | None,
    backend: SystemBackend,
) -> list[str]:
    problems: list[str] = []
    if signer_group is None:
        problems.append("rastisi-owner-signer user exists without private group rastisi-owner-signer")
        return problems
    forbidden_uids = {0, app.uid, deploy.uid}
    forbidden_gids = {0, app.gid, deploy.gid}
    if worker is not None:
        forbidden_uids.add(worker.uid)
        forbidden_gids.add(worker.gid)
    if signer.uid in forbidden_uids:
        problems.append("rastisi-owner-signer has non-distinct UID %d" % signer.uid)
    if signer.gid != signer_group.gid or signer.gid in forbidden_gids:
        problems.append("rastisi-owner-signer primary GID %d does not match private group rastisi-owner-signer (%d)" % (signer.gid, signer_group.gid))
    if signer.shell not in NOLOGIN_SHELLS:
        problems.append("rastisi-owner-signer has unexpected shell %r (non-login shell required)" % signer.shell)
    signer_gids = backend.get_user_gids(OWNER_SIGNER_USER, signer.gid)
    if signer_gids != {signer.gid}:
        problems.append("rastisi-owner-signer must have ZERO persistent supplementary groups (found gids %s)" % sorted(signer_gids))
    shared_with = set(backend.get_user_gids(APP_USER, app.gid)) | set(backend.get_user_gids(DEPLOY_USER, deploy.gid))
    if worker is not None:
        shared_with |= set(backend.get_user_gids(WORKER_USER, worker.gid))
    if signer_group.gid in shared_with:
        problems.append("rastisi-owner-signer private group must not be shared with web, worker, or deploy accounts")
    return problems


def _validate_orphan_group(group: GroupEntry, forbidden_gids: Iterable[int], label: str) -> list[str]:
    problems: list[str] = []
    if group.gid in set(forbidden_gids):
        problems.append("pre-existing group %s has colliding GID %d" % (label, group.gid))
    if group.members:
        problems.append("pre-existing group %s already has unexpected members: %s" % (label, ", ".join(group.members)))
    return problems


def plan_and_apply(backend: SystemBackend, *, apply: bool = False) -> dict:
    app = backend.get_user(APP_USER)
    deploy = backend.get_user(DEPLOY_USER)
    if app is None or deploy is None:
        missing = [name for name, entry in ((APP_USER, app), (DEPLOY_USER, deploy)) if entry is None]
        raise ProvisionError("established prerequisite accounts missing: %s" % ", ".join(missing))
    if app.uid == 0 or deploy.uid == 0 or app.uid == deploy.uid:
        raise ProvisionError("established accounts %s and %s have invalid or colliding UIDs" % (APP_USER, DEPLOY_USER))

    nologin = backend.find_nologin_shell()
    worker = backend.get_user(WORKER_USER)
    worker_group = backend.get_group(WORKER_USER)
    signer = backend.get_user(OWNER_SIGNER_USER)
    signer_group = backend.get_group(OWNER_SIGNER_USER)

    problems: list[str] = []
    actions: list[list[str]] = []
    status: dict[str, str] = {}

    # 1. Inspect rastisi-ops
    if worker is not None:
        problems.extend(_validate_existing_worker(worker, worker_group, app, deploy, backend))
        status[WORKER_USER] = "compliant" if not problems else "invalid"
    else:
        if worker_group is not None:
            problems.extend(_validate_orphan_group(worker_group, (0, app.gid, deploy.gid), WORKER_USER))
        else:
            actions.append(["groupadd", "--system", WORKER_USER])
        actions.append([
            "useradd", "--system",
            "--gid", WORKER_USER,
            "--groups", APP_USER,
            "--no-create-home",
            "--home-dir", "/nonexistent",
            "--shell", nologin,
            "--comment", "RastiSi Operations Center Worker",
            WORKER_USER,
        ])
        status[WORKER_USER] = "create"

    # 2. Inspect rastisi-owner-signer
    signer_problems_before = len(problems)
    if signer is not None:
        problems.extend(_validate_existing_signer(signer, signer_group, app, deploy, worker, backend))
        status[OWNER_SIGNER_USER] = "compliant" if len(problems) == signer_problems_before else "invalid"
    else:
        forbidden = [0, app.gid, deploy.gid] + ([worker_group.gid] if worker_group is not None else [])
        if signer_group is not None:
            problems.extend(_validate_orphan_group(signer_group, forbidden, OWNER_SIGNER_USER))
        else:
            actions.append(["groupadd", "--system", OWNER_SIGNER_USER])
        actions.append([
            "useradd", "--system",
            "--gid", OWNER_SIGNER_USER,
            "--no-create-home",
            "--home-dir", "/nonexistent",
            "--shell", nologin,
            "--comment", "RastiSi Owner Release Signer",
            OWNER_SIGNER_USER,
        ])
        status[OWNER_SIGNER_USER] = "create"

    if problems:
        raise ProvisionError("refusing due to unexpected existing identity state:\n  - " + "\n  - ".join(problems))

    executed: list[list[str]] = []
    if apply and actions:
        if backend.euid() != 0:
            raise ProvisionError("--apply must be run as root")
        for tool in ("groupadd", "useradd"):
            if any(cmd[0] == tool for cmd in actions) and not backend.which(tool):
                raise ProvisionError("required system tool %s not found in PATH" % tool)
        for cmd in actions:
            proc = backend.run(cmd)
            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout).strip()[:300]
                raise ProvisionError("%s failed (exit %d): %s" % (" ".join(cmd[:3]), proc.returncode, detail))
            executed.append(cmd)

        # Post-apply strict verification
        worker_after = backend.get_user(WORKER_USER)
        worker_group_after = backend.get_group(WORKER_USER)
        signer_after = backend.get_user(OWNER_SIGNER_USER)
        signer_group_after = backend.get_group(OWNER_SIGNER_USER)
        post_problems: list[str] = []
        if worker_after is None:
            post_problems.append("rastisi-ops still missing after apply")
        else:
            post_problems.extend(_validate_existing_worker(worker_after, worker_group_after, app, deploy, backend))
        if signer_after is None:
            post_problems.append("rastisi-owner-signer still missing after apply")
        else:
            post_problems.extend(_validate_existing_signer(signer_after, signer_group_after, app, deploy, worker_after, backend))
        if post_problems:
            raise ProvisionError("post-apply identity verification failed:\n  - " + "\n  - ".join(post_problems))
        status[WORKER_USER] = "compliant"
        status[OWNER_SIGNER_USER] = "compliant"

    return {
        "mode": "apply" if apply else "dry-run",
        "status": status,
        "planned_commands": actions,
        "executed_commands": executed,
        "compliant": (not actions) or (apply and len(executed) == len(actions)),
    }


def main(argv: list[str] | None = None, backend: SystemBackend | None = None) -> int:
    ap = argparse.ArgumentParser(description="Provision isolated rastisi-ops and rastisi-owner-signer Linux accounts (dry-run by default).")
    ap.add_argument("--apply", action="store_true", help="execute planned account/group creations (requires root)")
    ap.add_argument("--json", action="store_true", help="emit machine-readable JSON output")
    args = ap.parse_args(argv)
    sys_backend = backend or SystemBackend()
    try:
        result = plan_and_apply(sys_backend, apply=args.apply)
    except ProvisionError as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
        else:
            print("REFUSED: %s" % exc, file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({"ok": True, **result}, indent=2, sort_keys=True))
    else:
        print("Mode: %s" % result["mode"])
        for account, st in result["status"].items():
            print("  %s: %s" % (account, st))
        if result["planned_commands"]:
            prefix = "APPLIED" if args.apply else "DRY    "
            for cmd in result["planned_commands"]:
                print("  %s %s" % (prefix, " ".join(cmd)))
        else:
            print("  No changes required; both accounts are compliant.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
