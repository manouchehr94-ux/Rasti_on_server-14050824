"""Application side of the edge-agent spool (see ``deploy/domains/rastisi_domain_agent.py``).

The web application never executes privileged commands. It only writes small, schema-fixed JSON job files into
``<spool>/pending`` and later reads result files from ``<spool>/done``. The privileged agent validates every job again
against its own schema, so a bug or compromise here can request only the four fixed operations for syntactically valid,
non-reserved hostnames.

Directory contract (created and permissioned by the installer, not by the application):

* ``pending/``  application writes, agent reads and moves to ``processing/``
* ``done/``     agent writes, application reads and archives
* ``heartbeat.json`` agent writes after every cycle
"""

import json
import os
import re
import time
import uuid
from dataclasses import dataclass

from django.conf import settings

MAX_RESULT_BYTES = 16 * 1024
HEARTBEAT_MAX_AGE_SECONDS = 180
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


class EdgeUnavailable(Exception):
    """The platform's edge spool is not configured or not usable. A platform problem, never a customer one."""


def spool_dir() -> str:
    path = str(getattr(settings, "RASTISI_EDGE_SPOOL_DIR", "") or "").strip()
    if not path:
        raise EdgeUnavailable("RASTISI_EDGE_SPOOL_DIR is not configured")
    return path


def is_configured() -> bool:
    return bool(str(getattr(settings, "RASTISI_EDGE_SPOOL_DIR", "") or "").strip())


def job_ttl_seconds() -> int:
    return max(60, int(getattr(settings, "RASTISI_EDGE_JOB_TTL_SECONDS", 900)))


def build_job(*, op_id, kind: str, hostname: str, now: float | None = None) -> dict:
    now = int(time.time() if now is None else now)
    return {
        "v": 1, "op_id": str(op_id), "kind": kind, "hostname": hostname,
        "issued_at": now, "expires_at": now + job_ttl_seconds(),
    }


def submit_job(job: dict) -> None:
    """Atomically publish one job file. Idempotent for an op_id that is already pending."""
    root = spool_dir()
    pending = os.path.join(root, "pending")
    if not os.path.isdir(pending):
        raise EdgeUnavailable("spool/pending directory is missing")
    final = os.path.join(pending, f"{job['op_id']}.json")
    if os.path.exists(final):
        return
    # the temp file lives in the same directory (same filesystem => atomic rename) and does not match the agent's job-name pattern
    tmp = os.path.join(pending, f".{job['op_id']}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(job, handle, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, final)
    except OSError as exc:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise EdgeUnavailable(f"cannot write job: {exc.strerror}") from exc


def read_result(op_id) -> dict | None:
    """The agent's result for ``op_id`` or ``None`` while it is not finished. Never raises on a bad file."""
    if not _UUID.match(str(op_id)):
        return None
    path = os.path.join(spool_dir(), "done", f"{op_id}.json")
    try:
        with open(path, "rb") as handle:
            data = handle.read(MAX_RESULT_BYTES + 1)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise EdgeUnavailable(f"cannot read result: {exc.strerror}") from exc
    if len(data) > MAX_RESULT_BYTES:
        return {"v": 1, "op_id": str(op_id), "status": "failed", "category": "invalid_result", "message": "result too large"}
    try:
        result = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return {"v": 1, "op_id": str(op_id), "status": "failed", "category": "invalid_result", "message": "unreadable result"}
    if not isinstance(result, dict) or result.get("op_id") != str(op_id) or result.get("status") not in ("succeeded", "failed"):
        return {"v": 1, "op_id": str(op_id), "status": "failed", "category": "invalid_result", "message": "malformed result"}
    return result


def discard_result(op_id) -> None:
    if not _UUID.match(str(op_id)):
        return
    try:
        os.unlink(os.path.join(spool_dir(), "done", f"{op_id}.json"))
    except OSError:
        pass


@dataclass(frozen=True)
class AgentHealth:
    configured: bool
    alive: bool
    age_seconds: int | None
    nginx_ok: bool | None
    managed_domains: int | None
    reason: str


def agent_health(now: float | None = None) -> AgentHealth:
    now = time.time() if now is None else now
    if not is_configured():
        return AgentHealth(False, False, None, None, None, "spool not configured")
    path = os.path.join(spool_dir(), "heartbeat.json")
    try:
        with open(path, "rb") as handle:
            beat = json.loads(handle.read(4096).decode("utf-8"))
        age = int(now - int(beat["ts"]))
    except (OSError, ValueError, KeyError, TypeError):
        return AgentHealth(True, False, None, None, None, "no readable heartbeat")
    alive = 0 <= age <= HEARTBEAT_MAX_AGE_SECONDS
    return AgentHealth(True, alive, age, bool(beat.get("nginx_ok")), beat.get("managed_domains"), "" if alive else "heartbeat is stale")
