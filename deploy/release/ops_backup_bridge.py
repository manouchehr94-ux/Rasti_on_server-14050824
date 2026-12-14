#!/usr/bin/env python3
"""Fixed, root-owned bridge from the isolated worker to the existing backup user.

The caller cannot choose a binary, configuration path, environment, or retention apply.
It passes a bounded JSON array on stdin. Restic remains owned by the existing backup
account; neither its password nor a writable repository is granted to the worker.
"""
import configparser
import json
import os
import pwd
import re
import sys

WORKER = "rastisi-ops"
APP = "rastisi"
PYTHON = "/usr/bin/python3"
BACKUP = "/usr/local/lib/rastisi-backup/rastisi_backup.py"
SET_ID = re.compile(r"^\d{8}T\d{6}Z-[0-9a-f]{12}$")
MAX_INPUT = 1024


def validate_request(value):
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        raise ValueError("expected a list of operation arguments")
    if value in (["run", "--with-restore-drill"], ["verify"], ["restore-drill"], ["retention"]):
        return value
    if len(value) == 3 and value[0] in ("verify", "restore-drill") and value[1] == "--set-id" and SET_ID.fullmatch(value[2]):
        return value
    if len(value) == 2 and value[0] in ("pin", "unpin") and SET_ID.fullmatch(value[1]):
        return value
    raise ValueError("backup operation is not allowed")


def validate_backup_policy(path):
    parser = configparser.ConfigParser(interpolation=None)
    with open(path, encoding="utf-8") as fh:
        parser.read_file(fh)
    conf = parser["backup"]
    if conf.get("retention_mode", "plan-only").strip().lower() not in ("plan-only", "disabled"):
        raise ValueError("destructive retention is not allowed through the worker")
    if conf.get("require_independent_scratch", "").lower() not in ("yes", "true", "1"):
        raise ValueError("independent scratch must be required")


def main():
    if len(sys.argv) != 1:
        return 4
    try:
        worker = pwd.getpwnam(WORKER)
        app = pwd.getpwnam(APP)
        if (os.environ.get("SUDO_USER") != WORKER or int(os.environ.get("SUDO_UID", "-1")) != worker.pw_uid
                or os.geteuid() != app.pw_uid or worker.pw_uid in (0, app.pw_uid) or app.pw_uid == 0):
            return 4
        raw = sys.stdin.buffer.read(MAX_INPUT + 1)
        if len(raw) > MAX_INPUT:
            return 4
        args = validate_request(json.loads(raw))
        validate_backup_policy("/etc/rastisi/backup-v5.conf")
    except (OSError, ValueError, KeyError, configparser.Error):
        sys.stderr.write("backup bridge request refused\n")
        return 4
    env = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
           "HOME": app.pw_dir, "LANG": "C.UTF-8", "RASTISI_BACKUP_CONF": "/etc/rastisi/backup-v5.conf",
           "PYTHONDONTWRITEBYTECODE": "1"}
    os.execve(PYTHON, [PYTHON, "-I", BACKUP] + args, env)
    return 4


if __name__ == "__main__":
    sys.exit(main())
