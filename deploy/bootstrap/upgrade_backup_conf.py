#!/usr/bin/env python3
"""Idempotent, non-destructive upgrade of /etc/rastisi/backup-v5.conf (standard library only).

    upgrade_backup_conf.py                 # plan only: prints what WOULD change, writes nothing (default)
    upgrade_backup_conf.py --apply         # applies the plan atomically, keeps a timestamped copy of the previous file
    upgrade_backup_conf.py --rollback FILE # restores exactly the bytes of a previous copy

Rules (they are the contract this script is tested against):
  * It never replaces the file with an example. Keys already present are NEVER changed, even when their value differs from the
    wanted one: the difference is reported ("kept_different") and left for a human.
  * Only keys that are absent or empty are appended. Comments, ordering and every existing value stay byte-identical.
  * ``config_files`` keeps every existing entry in order; the files the release evidence needs are appended only when they exist
    and the application user can read them. A missing or unreadable file is reported and NOT added (the backup would fail closed).
  * Owner, group and mode of the file are preserved. Secrets are never read, printed or logged.
  * Running it again after a successful apply changes nothing and exits 0.
  * ``retention_mode`` is only ever added as ``plan-only``; an existing ``apply`` is reported, never touched.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bootstrap_common as K  # noqa: E402

DEFAULT_CONF = "/etc/rastisi/backup-v5.conf"
APP_USER = "rastisi"

WANTED = {
    "active_release_file": "/srv/rastisi/state/active.json",
    "deploy_lock_file": "/srv/rastisi/state/deploy.lock",
    "tmp_dir": "/var/lib/rastisi-backup-v5/tmp",
    "pg_bin_dir": "/usr/lib/postgresql/16/bin",
    "check_read_data_subset": "100%",
    "min_free_mb": "512",
    "min_free_percent": "15",
    "alert_free_percent": "25",
    "retention_mode": "plan-only",
    "keep_sets": "3",
    "run_restore_drill_on_run": "yes",
    "require_restore_for_release": "yes",
    "release_max_age_minutes": "90",
    "require_independent_scratch": "yes",
}

# Files whose content makes a restore reproducible and binds the evidence to the running release.
CONFIG_FILE_CANDIDATES = (
    "/etc/rastisi/rc-20261111.env",
    "/etc/rastisi/deploy.conf",
    "/etc/rastisi/backup-v5.conf",
    "/srv/rastisi/state/active.json",
    "/srv/rastisi/state/history.jsonl",
)


def plan(text: str, *, app_user: str, root: str = "") -> dict:
    """Pure function: current text -> {"text": new text, "report": {...}}."""
    problems: list[str] = []
    keys = K.read_keys(text, "backup")
    new_text, report = K.add_missing_keys(text, "backup", WANTED, note="added by upgrade_backup_conf.py: existing values are never changed")

    verdicts: dict[str, str] = {}
    candidates = []
    for path in CONFIG_FILE_CANDIDATES:
        real = root + path
        ok, why = K.readable_by(real, app_user) if os.path.exists(real) else (False, "does not exist")
        verdicts[path] = "ok" if ok else why
        if ok:
            candidates.append(path)
        else:
            problems.append("config_files: %s not added (%s)" % (path, why))
    added_files: list[str] = []
    if "config_files" in keys and keys["config_files"]["value"]:
        new_text, added_files = K.extend_list_key(new_text, "backup", "config_files", candidates)
    else:
        problems.append("config_files is not set; refusing to invent it")

    K.validate_ini(new_text, "backup")
    # the result must still carry every value the old file had
    old_keys = K.read_keys(text, "backup")
    now_keys = K.read_keys(new_text, "backup")
    for key, meta in old_keys.items():
        if key == "config_files" or meta["value"] == "":          # an empty value was never a decision; filling it is allowed
            continue
        if now_keys.get(key, {}).get("value") != meta["value"]:
            raise K.ConfError("internal error: existing value of %s would change" % key)
    if report["kept_different"].get("retention_mode") and report["kept_different"]["retention_mode"][0].lower() == "apply":
        problems.append("retention_mode is 'apply' (destructive pruning is ACTIVE); left unchanged for the owner to decide")
    return {
        "text": new_text,
        "changed": new_text != text,
        "report": {
            "added_keys": report["added"],
            "already_correct": report["same"],
            "kept_different": {k: {"existing": v[0], "wanted": v[1]} for k, v in report["kept_different"].items()},
            "config_files_added": added_files,
            "config_files_checks": verdicts,
            "problems": problems,
        },
    }


def apply(conf_path: Path, result: dict) -> Path | None:
    """Replace the file atomically. Returns the path of the backup copy (None if nothing changed)."""
    if not result["changed"]:
        return None
    info = conf_path.stat()
    backup = conf_path.with_name("%s.bak-%s" % (conf_path.name, time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())))
    n = 0
    while backup.exists():
        n += 1
        backup = conf_path.with_name("%s.bak-%s-%d" % (conf_path.name, time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()), n))
    shutil.copy2(str(conf_path), str(backup))
    os.chown(str(backup), info.st_uid, info.st_gid) if os.geteuid() == 0 else None
    K.atomic_write(conf_path, result["text"].encode("utf-8"), mode=info.st_mode & 0o7777,
                   uid=info.st_uid if os.geteuid() == 0 else None, gid=info.st_gid if os.geteuid() == 0 else None)
    return backup


def rollback(conf_path: Path, backup: Path) -> None:
    info = conf_path.stat()
    K.atomic_write(conf_path, backup.read_bytes(), mode=info.st_mode & 0o7777,
                   uid=info.st_uid if os.geteuid() == 0 else None, gid=info.st_gid if os.geteuid() == 0 else None)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--conf", default=DEFAULT_CONF)
    ap.add_argument("--app-user", default=APP_USER)
    ap.add_argument("--root", default="", help="path prefix for the readability checks of config_files (tests)")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--rollback", metavar="BACKUP_FILE")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    conf = Path(args.conf)
    if args.rollback:
        rollback(conf, Path(args.rollback))
        print("restored %s from %s" % (conf, args.rollback))
        return 0
    try:
        text = conf.read_text(encoding="utf-8")
        result = plan(text, app_user=args.app_user, root=args.root)
    except (OSError, K.ConfError) as exc:
        print("REFUSED: %s" % K.redact(str(exc)), file=sys.stderr)
        return 2
    report = result["report"]
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print("backup config: %s (%s)" % (conf, "would change" if result["changed"] else "already up to date"))
        for key in report["added_keys"]:
            print("  + %s = %s" % (key, WANTED[key]))
        for path in report["config_files_added"]:
            print("  + config_files += %s" % path)
        for key, pair in report["kept_different"].items():
            print("  = %s kept as %r (wanted %r): left for a human" % (key, pair["existing"], pair["wanted"]))
        for problem in report["problems"]:
            print("  ! %s" % problem)
    if not args.apply:
        if result["changed"]:
            print("(plan only: nothing was written; run with --apply)")
        return 0
    backup = apply(conf, result)
    if backup is None:
        print("nothing to change")
    else:
        print("applied. previous file kept as %s" % backup)
    return 0


if __name__ == "__main__":
    sys.exit(main())
