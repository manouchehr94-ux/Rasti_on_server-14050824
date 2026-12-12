#!/usr/bin/env python3
"""A stand-in for ``ssh`` that talks to the release gate on THIS machine (standard library only).

remote_client.py runs ``$RASTISI_SSH <one command string>`` for every gate request. In production the Operations Center worker
sets RASTISI_SSH to ``python3 local_gate_ssh.py``; this script forwards the single command string, followed by whatever arrives on
stdin, to the root-owned bridge ``rastisi_gate_local.py`` through the one sudo rule that allows it. Exit status 255 means "could not
reach the gate" (the same code ssh uses), so remote_client retries instead of treating it as a verdict.
"""

import os
import shutil
import subprocess
import sys

DEPLOY_USER = "rastisi-deploy"
BRIDGE = "/usr/local/lib/rastisi/rastisi_gate_local.py"
PYTHON = "/usr/bin/python3"
MAX_COMMAND = 4096


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        sys.stderr.write("usage: local_gate_ssh.py '<gate command>'\n")
        return 255
    command = argv[0]
    if not command or len(command) > MAX_COMMAND or any(ord(c) < 0x20 or ord(c) == 0x7F for c in command) or not command.isascii():
        sys.stderr.write("refusing a command line with control or non-ASCII characters\n")
        return 255
    sudo = os.environ.get("RASTISI_GATE_SUDO") or shutil.which("sudo") or "/usr/bin/sudo"
    user = os.environ.get("RASTISI_GATE_DEPLOY_USER") or DEPLOY_USER
    bridge = os.environ.get("RASTISI_GATE_BRIDGE") or BRIDGE
    cmd = [sudo, "-n", "-u", user, os.environ.get("RASTISI_GATE_PYTHON") or PYTHON, "-I", bridge]
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    except OSError as exc:
        sys.stderr.write("cannot start the sudo bridge: %s\n" % type(exc).__name__)
        return 255
    try:
        proc.stdin.write(command.encode("ascii") + b"\n")
        while True:
            block = sys.stdin.buffer.read(1 << 20)
            if not block:
                break
            proc.stdin.write(block)
    except BrokenPipeError:
        pass                                       # the gate answered without reading more (e.g. a refusal)
    finally:
        try:
            proc.stdin.close()
        except BrokenPipeError:
            pass
    return proc.wait()


if __name__ == "__main__":
    sys.exit(main())
