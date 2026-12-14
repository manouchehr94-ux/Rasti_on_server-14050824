"""Shared helpers for the Operations Center production bootstrap (standard library only, Python 3.9+).

Nothing here prints or returns secret values. Configuration is edited TEXTUALLY so existing lines, comments, ordering and values
are never rewritten, only appended to.
"""

from __future__ import annotations

import configparser
import grp
import hashlib
import os
import pwd
import re
import stat
import tempfile
from pathlib import Path

SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
SECTION_RE = re.compile(r"^\s*\[([^\]]+)\]\s*$")
KEY_RE = re.compile(r"^([A-Za-z0-9_.\-]+)\s*[=:]\s*(.*?)\s*$")
_URL_PW = re.compile(r"(?i)\b([a-z][a-z0-9+.\-]*://[^/\s:@]*):([^@\s/]+)@")
_KV_SECRET = re.compile(r"(?i)\b((?:[A-Z0-9_]*(?:SECRET|PASSWORD|PASSWD|TOKEN|API_?KEY|PRIVATE_?KEY|CREDENTIAL)[A-Z0-9_]*)\s*[=:]\s*)(\S+)")


class ConfError(Exception):
    """The configuration cannot be edited safely (duplicate keys, continuation lines, no such section ...)."""


def redact(text: str) -> str:
    text = _URL_PW.sub(r"\1:***@", str(text))
    return _KV_SECRET.sub(r"\1***", text)


def sha256_file(path) -> str:
    digest = hashlib.sha256()
    with open(str(path), "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


# --------------------------------------------------------------------------------------------------------------- permissions
def _user_info(user: str):
    entry = pwd.getpwnam(user)
    groups = {entry.pw_gid}
    for group in grp.getgrall():
        if user in group.gr_mem:
            groups.add(group.gr_gid)
    return entry.pw_uid, groups


def readable_by(path, user: str, *, want_write: bool = False) -> tuple[bool, str]:
    """Would ``user`` be able to read (optionally write) ``path``? Evaluated from owner, group and mode bits of the file and
    of every directory above it (search permission), without becoming that user. ACLs are not evaluated: a negative answer is
    authoritative for the plain mode bits only, so callers treat 'no' as a finding to look at, not as a proof."""
    try:
        uid, groups = _user_info(user)
    except KeyError:
        return False, "user %s does not exist" % user
    path = Path(path)
    parents = [p for p in reversed(path.parents)]
    for directory in parents:
        try:
            info = directory.stat()
        except OSError as exc:
            return False, "cannot stat %s (%s)" % (directory, type(exc).__name__)
        if not _allowed(info, uid, groups, 0o1):
            return False, "directory %s is not searchable by %s" % (directory, user)
    try:
        info = path.stat()
    except OSError as exc:
        return False, "cannot stat %s (%s)" % (path, type(exc).__name__)
    if not stat.S_ISREG(info.st_mode):
        return False, "%s is not a regular file" % path
    need = 0o4 | (0o2 if want_write else 0)
    if not _allowed(info, uid, groups, need):
        return False, "%s is not %s by %s (mode %s, uid %d, gid %d)" % (
            path, "writable" if want_write else "readable", user, oct(stat.S_IMODE(info.st_mode)), info.st_uid, info.st_gid)
    return True, "ok"


def _allowed(info, uid, groups, need: int) -> bool:
    if uid == 0:
        return True
    mode = stat.S_IMODE(info.st_mode)
    if info.st_uid == uid:
        return (mode >> 6) & need == need
    if info.st_gid in groups:
        return (mode >> 3) & need == need
    return mode & need == need


def describe(path) -> dict:
    """Owner, group, mode, size of a file or directory (no content)."""
    info = os.stat(str(path))
    try:
        owner = pwd.getpwuid(info.st_uid).pw_name
    except KeyError:
        owner = str(info.st_uid)
    try:
        group = grp.getgrgid(info.st_gid).gr_name
    except KeyError:
        group = str(info.st_gid)
    return {"owner": owner, "group": group, "mode": oct(stat.S_IMODE(info.st_mode)), "size": info.st_size, "inode": info.st_ino, "dev": info.st_dev}


# ------------------------------------------------------------------------------------------------------------- atomic writes
def fsync_dir(directory) -> None:
    fd = os.open(str(directory), os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write(path, data: bytes, *, mode: int, uid: int | None = None, gid: int | None = None) -> None:
    """Write ``data`` next to ``path`` with the final mode/owner already applied, fsync it, then rename it into place."""
    path = Path(path)
    fd, tmp = tempfile.mkstemp(prefix="." + path.name + ".", suffix=".new", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        if uid is not None or gid is not None:
            os.chown(tmp, -1 if uid is None else uid, -1 if gid is None else gid)
        os.replace(tmp, str(path))
        fsync_dir(path.parent)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# --------------------------------------------------------------------------------------------------------------- INI (textual)
def _section_bounds(lines: list[str], section: str) -> tuple[int, int]:
    start = None
    for number, line in enumerate(lines):
        match = SECTION_RE.match(line)
        if match:
            if start is not None:
                return start, number
            if match.group(1).strip() == section:
                start = number
    if start is None:
        raise ConfError("no [%s] section" % section)
    return start, len(lines)


def read_keys(text: str, section: str) -> dict[str, dict]:
    """key -> {"value": str, "line": int, "continued": bool}. Raises ConfError for a duplicate key (configparser would refuse it
    too, and a silent 'last one wins' would hide which value is real)."""
    lines = text.splitlines()
    start, end = _section_bounds(lines, section)
    keys: dict[str, dict] = {}
    for number in range(start + 1, end):
        raw = lines[number]
        if not raw.strip() or raw.lstrip().startswith(("#", ";")):
            continue
        if raw[0] in " \t" and keys:
            # continuation of the previous key
            last = list(keys)[-1]
            keys[last]["continued"] = True
            continue
        match = KEY_RE.match(raw)
        if not match:
            raise ConfError("line %d is not 'key = value'" % (number + 1))
        key = match.group(1).lower()
        if key in keys:
            raise ConfError("duplicate key '%s' (lines %d and %d)" % (key, keys[key]["line"] + 1, number + 1))
        keys[key] = {"value": match.group(2), "line": number, "continued": False}
    return keys


def parse_list(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def add_missing_keys(text: str, section: str, wanted: dict[str, str], *, note: str = "") -> tuple[str, dict]:
    """Add keys that are ABSENT or EMPTY. Existing non-empty keys are never changed, even when their value differs from the wish.

    An absent key is appended at the end of its section. An empty one (``key =``) is filled on its own line: appending a second
    line would create a duplicate key, which configparser refuses.

    Returns (new_text, report) where report has ``added``, ``same`` and ``kept_different`` (key -> (existing, wanted)).
    """
    keys = read_keys(text, section)
    report: dict = {"added": [], "same": [], "kept_different": {}}
    lines = text.splitlines()
    additions: list[str] = []
    for key, value in wanted.items():
        current = keys.get(key.lower())
        if current is None:
            additions.append("%s = %s" % (key, value))
            report["added"].append(key)
        elif current["value"] == "":
            if current["continued"]:
                raise ConfError("%s has continuation lines; edit it by hand" % key)
            name = lines[current["line"]].split("=", 1)[0].split(":", 1)[0].rstrip()
            lines[current["line"]] = "%s = %s" % (name, value)
            report["added"].append(key)
        elif current["value"] == value:
            report["same"].append(key)
        else:
            report["kept_different"][key] = (current["value"], value)
    if additions:
        start, end = _section_bounds(lines, section)
        insert_at = end
        while insert_at > start + 1 and not lines[insert_at - 1].strip():
            insert_at -= 1
        block = ([("# " + note)] if note else []) + additions
        lines = lines[:insert_at] + block + lines[insert_at:]
    if not report["added"]:
        return text, report
    return "\n".join(lines) + "\n", report


def set_keys(text: str, section: str, mapping: dict[str, str]) -> tuple[str, dict]:
    """Deliberately SET keys: replace the value of an existing key in place (keeping its position and any indentation), or append
    it. Only for the narrow, owner-approved changes of ``switch_release_backup_mode.py``; every other line stays byte-identical.

    Returns (new_text, {"changed": {key: (old, new)}, "added": [key], "unchanged": [key]}).
    """
    keys = read_keys(text, section)
    lines = text.splitlines()
    report: dict = {"changed": {}, "added": [], "unchanged": []}
    appended: list[str] = []
    for key, value in mapping.items():
        current = keys.get(key.lower())
        if current is None:
            appended.append("%s = %s" % (key, value))
            report["added"].append(key)
        elif current["value"] == value:
            report["unchanged"].append(key)
        else:
            if current["continued"]:
                raise ConfError("%s uses continuation lines; edit it by hand" % key)
            name = lines[current["line"]].split("=", 1)[0].split(":", 1)[0].rstrip()
            lines[current["line"]] = "%s = %s" % (name, value)
            report["changed"][key] = (current["value"], value)
    if appended:
        start, end = _section_bounds(lines, section)
        insert_at = end
        while insert_at > start + 1 and not lines[insert_at - 1].strip():
            insert_at -= 1
        lines = lines[:insert_at] + appended + lines[insert_at:]
    if not report["changed"] and not report["added"]:
        return text, report
    return "\n".join(lines) + "\n", report


def extend_list_key(text: str, section: str, key: str, extra: list[str]) -> tuple[str, list[str]]:
    """Append entries to a comma separated value, keeping the existing entries and their order. Returns (text, added)."""
    keys = read_keys(text, section)
    current = keys.get(key.lower())
    if current is None:
        raise ConfError("%s is not set" % key)
    if current["continued"]:
        raise ConfError("%s uses continuation lines; edit it by hand" % key)
    present = parse_list(current["value"])
    added = [item for item in extra if item not in present]
    if not added:
        return text, []
    lines = text.splitlines()
    original = lines[current["line"]]
    prefix = original[: original.index(current["value"])] if current["value"] else original.rstrip() + " "
    lines[current["line"]] = prefix + ", ".join(present + added)
    return "\n".join(lines) + "\n", added


def validate_ini(text: str, section: str) -> None:
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read_string(text)
    except configparser.Error as exc:
        raise ConfError("result is not a valid INI file: %s" % type(exc).__name__) from exc
    if not parser.has_section(section):
        raise ConfError("result has no [%s] section" % section)
