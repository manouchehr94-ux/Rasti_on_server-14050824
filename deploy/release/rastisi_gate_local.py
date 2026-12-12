#!/usr/bin/env python3
"""Privileged half of the local bridge between the Operations Center worker and the release gate (standard library only).

Installed root-owned in /usr/local/lib/rastisi. It is the ONLY thing the sudoers file lets the application user run as the
deploy user:

    rastisi ALL=(rastisi-deploy) NOPASSWD: /usr/bin/python3 /usr/local/lib/rastisi/rastisi_gate_local.py

(sudoers matches a command that is listed with arguments only with exactly those arguments, and this program refuses any argument
itself). It reads ONE command line from standard input and runs the
unchanged forced-command gate (rastisi_gate.py) with that line as ``SSH_ORIGINAL_COMMAND``, exactly as sshd does for the GitHub
deploy key. Everything after the first line is passed through on stdin (artifact chunks). The gate's verb allowlist is therefore
the whole attack surface: no shell, no paths from the caller, and ``--skip-backup-check-ack`` stays unreachable.

It refuses to run as root, refuses any caller other than the configured application user, and discards the caller's
environment (a different RASTISI_DEPLOY_CONF, PYTHONPATH or LD_PRELOAD must never reach the gate).
"""

import os
import pwd
import shlex
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
GATE = HERE / "rastisi_gate.py"
MAX_LINE = 4096
WORKER_USER = "rastisi-ops"
DEPLOY_USER = "rastisi-deploy"
LOCAL_VERBS = frozenset({"version", "status", "stage", "upload-offset", "upload-chunk", "stage-upload", "activate", "rollback", "follow", "result"})
CLEAN_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


def read_command_line(fd=0):
    """Read bytes up to the first newline WITHOUT buffering past it (the rest belongs to the gate)."""
    data = bytearray()
    while len(data) <= MAX_LINE:
        byte = os.read(fd, 1)
        if not byte:
            break
        if byte == b"\n":
            break
        data += byte
    else:
        raise ValueError("command line too long")
    text = bytes(data).decode("ascii")          # non-ASCII is never a valid verb
    if not text or any(ord(c) < 0x20 or ord(c) == 0x7F for c in text):
        raise ValueError("empty or control characters in command line")
    return text


def under_sudo():
    """sudo always sets SUDO_UID. When it is set, the test hook below is disabled, whatever the caller exported."""
    return bool(os.environ.get("SUDO_UID"))


def test_mode():
    return not under_sudo() and os.environ.get("RASTISI_GATE_LOCAL_TEST") == "1"


def allowed_caller(worker_user):
    caller = os.environ.get("SUDO_USER", "")
    if not caller or caller != worker_user:
        return False
    if test_mode():
        return True
    try:
        return (int(os.environ.get("SUDO_UID", "-1")) == pwd.getpwnam(worker_user).pw_uid
                and os.geteuid() == pwd.getpwnam(DEPLOY_USER).pw_uid)
    except (ValueError, KeyError):
        return False


def allowed_local_command(command):
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    if not words or words[0] not in LOCAL_VERBS:
        return False
    return not any(word.startswith(("unsafe-ack=", "destructive-ack=")) for word in words[1:])


def app_user_from_config():
    sys.path.insert(0, str(HERE))
    import rastisi_common as C  # noqa: E402

    return C.Config().get("app_user", "")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv:
        sys.stderr.write("no arguments are accepted\n")
        return 4
    if os.geteuid() == 0 and not test_mode():
        sys.stderr.write("refusing to run as root; the sudoers rule must target the deploy user\n")
        return 4
    try:
        if not test_mode():
            os.environ.pop("RASTISI_DEPLOY_CONF", None)
        app_user = app_user_from_config()
        worker_user = app_user if test_mode() else WORKER_USER
    except Exception as exc:  # noqa: BLE001 - the config error text is not secret
        sys.stderr.write("configuration error: %s\n" % exc)
        return 4
    if not allowed_caller(worker_user):
        sys.stderr.write("caller is not the dedicated operations worker\n")
        return 4
    try:
        command = read_command_line()
    except (ValueError, UnicodeDecodeError) as exc:
        sys.stderr.write("invalid command line: %s\n" % exc)
        return 4
    if not allowed_local_command(command):
        sys.stderr.write("local worker command is not allowed\n")
        return 4
    env = {
        "PATH": CLEAN_PATH,
        "LANG": "C.UTF-8",
        "SSH_ORIGINAL_COMMAND": command,
        "RASTISI_ACTOR": "ops-center:%s" % os.environ.get("SUDO_USER", "")[:32],
        "HOME": "/nonexistent",
    }
    if test_mode():
        # Only the unit tests (never under sudo, see under_sudo) may carry a few variables through to the gate.
        for key in ("RASTISI_DEPLOY_CONF", "RASTISI_ALLOW_ROOT_FOR_TESTS", "PYTHONDONTWRITEBYTECODE"):
            if os.environ.get(key):
                env[key] = os.environ[key]
    python = sys.executable or "/usr/bin/python3"
    os.execve(python, [python, "-I", str(GATE)], env)
    return 4                                       # pragma: no cover - execve does not return


if __name__ == "__main__":
    sys.exit(main())
