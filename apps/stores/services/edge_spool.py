"""Application side of the edge-agent spool (see ``deploy/domains/rastisi_domain_agent.py``).

The web application never executes privileged commands. It only writes small, schema-fixed JSON job files into
``<spool>/pending`` and later reads result files from ``<spool>/results``. The privileged agent validates every job again
against its own schema, so a bug or compromise here can request only the four fixed operations for syntactically valid,
non-reserved hostnames.

Trust boundary (created and permissioned by ``deploy/domains/install.sh``, never by the application):

* REQUEST side, written by the application (user ``rastisi``), read by the agent:
  ``pending/`` job files, ``cancel/<op_id>`` cancellation markers, ``fence/<hostname>`` minimum valid generation.
  These can only ever ask for fewer or equal side effects: cancel and fence void work, they cannot create it.
* RESULT side, written ONLY by the agent (root), read by the application through a group:
  ``results/<op_id>.json`` and ``results/heartbeat.json``. The application has no write permission here, so it can neither forge a
  successful result nor fake agent health, and it cannot delete either: the agent garbage-collects old results itself
  (``result_retention_seconds``), and the application remembers what it has consumed in the database. ``processing/`` is agent-private.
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


def build_job(*, op_id, kind: str, hostname: str, generation: int = 0, now: float | None = None) -> dict:
    now = int(time.time() if now is None else now)
    return {
        "v": 1, "op_id": str(op_id), "kind": kind, "hostname": hostname, "generation": int(generation),
        "issued_at": now, "expires_at": now + job_ttl_seconds(),
    }


def _atomic_small_write(directory: str, name: str, text: str) -> None:
    tmp = os.path.join(directory, f".{name}.{uuid.uuid4().hex[:8]}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640)
    with os.fdopen(fd, "w", encoding="ascii") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, os.path.join(directory, name))


def write_fence(hostname: str, generation: int) -> None:
    """Void every job for ``hostname`` whose generation is older than ``generation`` (monotonic: never lowers an existing fence)."""
    directory = os.path.join(spool_dir(), "fence")
    if not os.path.isdir(directory):
        raise EdgeUnavailable("spool/fence directory is missing")
    try:
        existing = int(open(os.path.join(directory, hostname), encoding="ascii").read(21).strip() or 0)
    except (OSError, ValueError):
        existing = 0
    if generation > existing:
        try:
            _atomic_small_write(directory, hostname, str(int(generation)))
        except OSError as exc:
            raise EdgeUnavailable(f"cannot write fence: {exc.strerror}") from exc


def read_fences() -> dict[str, int]:
    """Every published fence as ``{hostname: minimum valid generation}`` (read-only; the application owns this directory).

    Used by the recovery command: after a database restore the fences on disk are the only record of how far the edge's decisions
    went, and they never go backwards."""
    directory = os.path.join(spool_dir(), "fence")
    if not os.path.isdir(directory):
        raise EdgeUnavailable("spool/fence directory is missing")
    fences: dict[str, int] = {}
    for name in sorted(os.listdir(directory)):
        if name.startswith(".") or name.endswith(".tmp"):
            continue
        try:
            with open(os.path.join(directory, name), encoding="ascii") as handle:
                fences[name] = int(handle.read(21).strip() or 0)
        except (OSError, ValueError):
            continue
    return fences


def read_pending_jobs() -> list[dict]:
    """The job files waiting for the agent, parsed (read-only): ``op_id``, ``kind``, ``hostname``, ``generation``. Unreadable files are skipped."""
    directory = os.path.join(spool_dir(), "pending")
    if not os.path.isdir(directory):
        raise EdgeUnavailable("spool/pending directory is missing")
    jobs = []
    for name in sorted(os.listdir(directory)):
        if not name.endswith(".json") or name.startswith("."):
            continue
        try:
            with open(os.path.join(directory, name), "rb") as handle:
                job = json.loads(handle.read(4096).decode("utf-8"))
            jobs.append({"op_id": str(job["op_id"]), "kind": str(job["kind"]), "hostname": str(job["hostname"]), "generation": int(job["generation"])})
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return jobs


def write_cancel(op_id) -> None:
    if not _UUID.match(str(op_id)):
        return
    directory = os.path.join(spool_dir(), "cancel")
    if not os.path.isdir(directory):
        raise EdgeUnavailable("spool/cancel directory is missing")
    try:
        _atomic_small_write(directory, str(op_id), "")
    except OSError as exc:
        raise EdgeUnavailable(f"cannot write cancellation: {exc.strerror}") from exc


def withdraw_pending(op_id) -> bool:
    """Remove a job the agent has not claimed yet. True when it was still pending (so it can never run)."""
    if not _UUID.match(str(op_id)):
        return False
    try:
        os.unlink(os.path.join(spool_dir(), "pending", f"{op_id}.json"))
        return True
    except OSError:
        return False


def list_results() -> list[tuple[str, float]]:
    """(op_id, mtime) of every result file currently in the agent's results directory."""
    directory = os.path.join(spool_dir(), "results")
    out = []
    try:
        for name in os.listdir(directory):
            if name.endswith(".json") and _UUID.match(name[:-5]):
                out.append((name[:-5], os.stat(os.path.join(directory, name)).st_mtime))
    except OSError:
        return []
    return out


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
    path = os.path.join(spool_dir(), "results", f"{op_id}.json")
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
    path = os.path.join(spool_dir(), "results", "heartbeat.json")
    try:
        with open(path, "rb") as handle:
            beat = json.loads(handle.read(4096).decode("utf-8"))
        age = int(now - int(beat["ts"]))
    except (OSError, ValueError, KeyError, TypeError):
        return AgentHealth(True, False, None, None, None, "no readable heartbeat")
    alive = 0 <= age <= HEARTBEAT_MAX_AGE_SECONDS
    return AgentHealth(True, alive, age, bool(beat.get("nginx_ok")), beat.get("managed_domains"), "" if alive else "heartbeat is stale")
