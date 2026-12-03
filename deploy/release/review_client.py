"""Observe the single authorized staged REVIEW campaign over the deploy gate."""
import json
import os
import shlex
import subprocess
import time

RELEASE = "20261202T200658Z-174fc61665cd"


def ssh(verb):
    command = shlex.split(os.environ["RASTISI_SSH"])
    return subprocess.run(command + [verb], capture_output=True, text=True, timeout=20)


def status():
    result = ssh("review-lelefi-status")
    if result.returncode:
        raise RuntimeError("Cannot read the REVIEW campaign status.")
    record = json.loads(result.stdout)
    if record.get("release") != RELEASE:
        raise RuntimeError("Unexpected staged release.")
    return record["phase"]


def run():
    initial = status()
    if initial == "not-started":
        try:
            request = ssh("review-lelefi-start")
        except subprocess.TimeoutExpired:
            request = None
        if request is not None and request.returncode and status() == "not-started":
            raise RuntimeError("The fixed host campaign was not started. Check its installation.")
        if request is None or request.returncode:
            # Never send another start after an ambiguous acknowledgement.
            print("Start was not acknowledged; observing the host journal.", flush=True)
    previous = None
    deadline = time.monotonic() + 80 * 60
    start_deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        try:
            phase = status()
        except (ValueError, RuntimeError, subprocess.TimeoutExpired):
            time.sleep(10)
            continue
        if phase == "not-started" and time.monotonic() > start_deadline:
            raise RuntimeError("Host produced no start receipt. Inspect the service without retrying.")
        if phase != previous:
            print(phase, flush=True)
            previous = phase
        if phase == "reopened":
            return 0
        if phase in ("failed", "refused"):
            return 1
        time.sleep(10)
    raise RuntimeError("Observation deadline exceeded. Inspect the host journal before recovery.")


if __name__ == "__main__":
    raise SystemExit(run())
