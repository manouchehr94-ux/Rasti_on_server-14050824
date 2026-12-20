"""Review primitive: durable root marker under the *existing* deployment lock.

No live host commands, no approval creation, no reopen implementation.
The eventual controller must validate the inventory, installed guards and
active/staged identity while holding this same lock before writing a marker.
"""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import tempfile


def identity(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("not a regular lock")
    return (info.st_dev, info.st_ino)


@contextmanager
def existing_lock(path, expected):
    path = Path(path)
    if identity(path) != tuple(expected):
        raise ValueError("deployment lock inode changed")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or (info.st_dev, info.st_ino) != tuple(expected):
            raise ValueError("deployment lock file changed")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if identity(path) != tuple(expected):
            raise ValueError("deployment lock replaced")
        yield fd
        if identity(path) != tuple(expected):
            raise ValueError("deployment lock replaced during operation")
    finally:
        os.close(fd)


def trusted_root_directory(directory):
    if os.geteuid() != 0:
        raise PermissionError("root operator required")
    for path in (directory, *directory.parents):
        info = path.lstat()
        if info.st_uid != 0 or info.st_mode & 0o022 or not stat.S_ISDIR(info.st_mode):
            raise ValueError("untrusted maintenance policy directory")


def marker_payload(run, release, target):
    if not (re.fullmatch(r"[0-9]{8}T[0-9]{6}Z-(?:[0-9a-f]{8}|[0-9a-f]{32})", run)
            and re.fullmatch(r"[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}", release)
            and re.fullmatch(r"[0-9a-f]{40}", target)
            and release.endswith("-" + target[:12])):
        raise ValueError("invalid run/release/target binding")
    return {"run_id": run, "release": release, "target": target}


def publish_marker(directory, *, run, release, target, lock_path, lock_identity, preconditions):
    """Call only from an approved controller; preconditions must verify live
    installed guard configuration and exact source/target under lock.
    This primitive intentionally cannot clear a marker.
    """
    with existing_lock(lock_path, lock_identity):
        return publish_marker_locked(directory, run=run, release=release,
                    target=target, preconditions=preconditions)


def publish_marker_locked(directory, *, run, release, target, preconditions):
    """Caller must hold verified deploy.lock continuously through publication
    and the ensuing transition. No lock is acquired or released here."""
    directory = Path(directory)
    trusted_root_directory(directory)
    payload = marker_payload(run, release, target)
    marker = directory / "closed.json"
    if preconditions(payload) is not True:
        raise ValueError("maintenance preconditions not proven")
    fd, scratch = tempfile.mkstemp(prefix=".closed-", dir=directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), 0o644)
            stream.write((json.dumps(payload, sort_keys=True) + "\n").encode())
            stream.flush()
            os.fsync(stream.fileno())
        os.link(scratch, marker)
        dirfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(dirfd)
        finally:
            os.close(dirfd)
    finally:
        os.unlink(scratch)
    return payload


@contextmanager
def controller_lock(directory):
    """Host-wide, separate from deploy.lock. Lock the root policy directory's
    inode; never create, unlink or replace a lock file."""
    directory = Path(directory)
    trusted_root_directory(directory)
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        st = os.fstat(fd)
        expected = (st.st_dev, st.st_ino)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        current = directory.lstat()
        if (current.st_dev, current.st_ino) != expected:
            raise ValueError("controller policy directory changed")
        yield
        current = directory.lstat()
        if (current.st_dev, current.st_ino) != expected:
            raise ValueError("controller policy directory changed")
    finally:
        os.close(fd)
