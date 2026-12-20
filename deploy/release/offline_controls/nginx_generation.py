"""Read-only process generation check for an explicitly authorized Nginx reload.

Never reloads, stops, or signals Nginx. Controller must hold the release
lock, verify config hashes, and preserve the returned before snapshot.
"""
from pathlib import Path
import subprocess
import time

PROC = Path("/proc")


def identity(pid):
    raw = (PROC / str(pid) / "stat").read_text()
    end = raw.rfind(")")
    if end < 0:
        raise ValueError("unreadable process stat")
    fields = raw[end + 2:].split()
    if len(fields) <= 19:
        raise ValueError("truncated process stat")
    return (pid, int(fields[19])) # kernel start time; does not trust PID alone


def snapshot(master_pid):
    master = identity(master_pid)
    raw = (PROC / str(master_pid) / "task" / str(master_pid) / "children").read_text()
    workers = []
    for pid in map(int, raw.split()):
        try:
            first = identity(pid)
            title = (PROC / str(pid) / "cmdline").read_bytes().split(b"\0", 1)[0]
            if identity(pid) != first:
                raise ValueError("child identity changed")
        except FileNotFoundError:
            continue
        if title.startswith(b"nginx: worker process"):
            workers.append((first, b"shutting down" in title))
    if identity(master_pid) != master:
        raise ValueError("Nginx master changed during observation")
    return master, tuple(workers)


def master_pid():
    result = subprocess.run(
        ["/usr/bin/systemctl", "show", "nginx.service", "-p", "MainPID", "--value"],
        text=True, capture_output=True, check=True, timeout=5,
        env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}
    )
    pid = int(result.stdout.strip())
    if pid <= 1:
        raise ValueError("invalid Nginx master")
    return pid


def capture():
    master, workers = snapshot(master_pid())
    if not workers or any(shutting for _, shutting in workers):
        raise ValueError("Nginx generation not stable at baseline")
    return master, tuple(item for item, _ in workers)


def drained(before, after):
    master, old = before
    current_master, workers = after
    if current_master != master:
        raise ValueError("Nginx master changed, reload cannot be verified")
    if not old or not workers:
        return False
    current = {item for item, _ in workers}
    return not (set(old) & current) and not any(shutting for _, shutting in workers)


def wait_drained(before, timeout=90, interval=0.25):
    """Check all *original* worker identities are gone and new generation ready.

    Failure or timeout is not authorization to kill an old worker. Controller
    must keep maintenance closed or abort before migration.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        after = snapshot(master_pid())
        if drained(before, after):
            # Also check each old PID did not survive outside master children.
            for old_pid, start in before[1]:
                try:
                    if identity(old_pid) == (old_pid, start):
                        break
                except FileNotFoundError:
                    pass
            else:
                return
        time.sleep(interval)
    raise TimeoutError("old Nginx workers not proven drained")
