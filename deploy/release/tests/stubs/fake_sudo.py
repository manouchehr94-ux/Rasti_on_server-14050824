#!/usr/bin/env python3
"""Test double for sudo that models the single sudoers rule of the Operations Center bridge.

    rastisi ALL=(rastisi-deploy) NOPASSWD: /usr/bin/python3 /usr/local/lib/rastisi/rastisi_gate_local.py

It accepts exactly ``-n -u <user> <python> <bridge>`` and NOTHING else (sudoers matches the exact argument list), logs the argv it
was given, sets SUDO_USER like sudo does and runs the command. Everything else answers like sudo does when the rule does not match.
"""
import json
import os
import sys

argv = sys.argv[1:]
log = os.environ.get("FAKE_SUDO_LOG")
if log:
    with open(log, "a") as fh:
        fh.write(json.dumps(argv) + "\n")
allowed_bridge = os.environ["FAKE_SUDO_BRIDGE"]
if len(argv) != 6 or argv[:2] != ["-n", "-u"] or argv[4] != "-I" or os.path.realpath(argv[5]) != os.path.realpath(allowed_bridge):
    sys.stderr.write("sudo: a password is required\n")
    sys.exit(1)
env = dict(os.environ, SUDO_USER=os.environ["FAKE_SUDO_CALLER"], RASTISI_GATE_LOCAL_TEST="1")
for key in ("FAKE_SUDO_LOG", "FAKE_SUDO_BRIDGE", "FAKE_SUDO_CALLER"):
    env.pop(key, None)
os.execve(argv[3], [argv[3], "-I", argv[5]], env)
