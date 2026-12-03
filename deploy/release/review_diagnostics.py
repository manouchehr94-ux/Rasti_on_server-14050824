"""Public diagnostic tokens. Never publish arbitrary subprocess output."""
import re
import subprocess

TOKEN = re.compile(r"REVIEW_ERROR [a-z][a-z0-9_]{0,40} [a-z][a-z0-9_]{0,40}")
PHASES = {"preflight", "fence", "backup", "restore", "approve", "activate", "accept", "reopen", "recover"}


def reason(exc, component):
    if isinstance(exc, subprocess.CalledProcessError):
        for line in (exc.stderr or "").splitlines():
            if isinstance(line, bytes):
                line = line.decode("ascii", "ignore")
            if TOKEN.fullmatch(line):
                return line
        return f"REVIEW_ERROR {component} exit_{abs(exc.returncode)}"
    if isinstance(exc, subprocess.TimeoutExpired):
        return f"REVIEW_ERROR {component} timeout"
    return f"REVIEW_ERROR {component} {type(exc).__name__.lower()}"


def public(record):
    value = record.get("diagnostic", "")
    return value if isinstance(value, str) and TOKEN.fullmatch(value) else None
