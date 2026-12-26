"""Recovery contract between a DATABASE RESTORE and the edge that kept running.

The problem. A restored database is older than the edge. The edge (Nginx files, certificates, the agent's state and the spool) holds
decisions the restored database has never heard of: operations that finished, domains that were removed, jobs that were published just before
the crash. PR #50's backup sets protect the database, the media tree and encrypted configuration; they do not contain the edge. Two things can
then go wrong, and both are about **generation fencing**:

1. **Refusal.** The fence on disk (``spool/fence/<host>``, the minimum valid generation of a host) only ever goes up. The restored database's
   ``edge_generation`` is lower. Every new job it issues is older than the fence and is refused by the agent (``stale_job``): the domain can
   no longer be provisioned, renewed or removed, and certificate renewal stops without any visible cause.
2. **Replay.** A job file the old timeline published (for example a ``remove``) is still waiting in ``spool/pending``. The restored database has
   no record of it, yet the agent would run it and take a live domain off the air.

The contract (nothing here is automatic, because a restore is a rare, deliberate, human-supervised event):

* The operator stops the edge agent first. ``apply`` refuses while the agent's heartbeat is fresh, and while the normal ``process_domain_edge``
  cycle holds its lock.
* For every host the database knows, and for every host that only the spool knows, the new generation is
  ``max(database generation, fence on disk, generation of every pending job for the host) + 1``. The database is raised to it and the fence is
  published at it: every job of the old timeline is now older than the fence and is refused, every new job is valid.
* Every operation still PENDING or SUBMITTED in the restored database is cancelled (its job withdrawn or a cancellation marker written). It
  belongs to a timeline that no longer exists; an operator re-requests what is still wanted.
* Nothing is activated, removed or issued by this step, and no edge file is touched. What the edge actually serves is re-learned afterwards by the
  existing, read-only ``inspect`` operation (the Domain Center's *reconcile* action) and by the health monitor.
* A host only the spool knows (a domain registered after the backup) is fenced and reported, never provisioned.

What this does NOT do, and what remains for the integrated verification (``docs/domains/RECOVERY_CONTRACT.md``): restore the edge itself
(``/etc/letsencrypt``, ``/var/lib/rastisi-edge``, ``/etc/nginx/rastisi-domains.d``), which PR #50's sets do not carry; re-issue certificates
the edge lost; and recreate the owner's confirmations (OTP activation) that happened after the backup.
"""

import logging

from . import domain_history as history
from django.db import transaction
from django.utils import timezone

from apps.core.job_lock import single_instance
from apps.core.services.audit_service import record_audit_event
from apps.stores.models import DomainInfrastructure, DomainOperation, StoreDomain
from apps.stores.services import domain_provisioning_service as provisioning
from apps.stores.services import edge_spool

logger = logging.getLogger(__name__)
Op = DomainOperation
Infra = DomainInfrastructure.State

#: states that mean "an edge operation was in progress": after a restore they need a human (or the monitor) to ask again
TRANSIENT_STATES = (Infra.CONFIG_PENDING, Infra.REMOVING, Infra.FAILED)


class RecoveryError(Exception):
    """Recovery cannot be applied safely right now. The message says why and what to do."""


def plan() -> dict:
    """Read-only: what ``apply`` would do. Safe to run at any time, also on a healthy installation (every host then shows ``behind: False``)."""
    if not edge_spool.is_configured():
        raise RecoveryError("RASTISI_EDGE_SPOOL_DIR is not configured: there is no edge to reconcile")
    fences = edge_spool.read_fences()
    pending = edge_spool.read_pending_jobs()
    infra_rows = {
        row.domain.hostname: row
        for row in DomainInfrastructure.objects.select_related("domain", "domain__store").filter(domain__domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN, domain__released_at__isnull=True)
    }
    hosts = sorted(set(infra_rows) | set(fences) | {job["hostname"] for job in pending})
    rows = []
    for host in hosts:
        infra = infra_rows.get(host)
        jobs = [job for job in pending if job["hostname"] == host]
        db_generation = infra.edge_generation if infra is not None else None
        fence = fences.get(host, 0)
        highest_job = max((job["generation"] for job in jobs), default=0)
        active = Op.objects.filter(domain_id=infra.domain_id, hostname=host, status__in=Op.ACTIVE_STATUSES).count() if infra is not None else 0
        rows.append({
            "hostname": host, "known_to_database": infra is not None, "state": infra.state if infra is not None else "",
            "db_generation": db_generation, "fence": fence, "pending_jobs": len(jobs), "highest_pending_job_generation": highest_job,
            "active_operations": active,
            # the database is older than a decision the edge already holds, or a job it cannot account for is waiting
            "behind": (infra is not None and fence > db_generation) or (infra is not None and highest_job > db_generation) or infra is None,
            "new_generation": max(db_generation or 0, fence, highest_job) + 1,
            "needs_attention": infra is not None and (infra.state in TRANSIENT_STATES or active > 0),
        })
    health = edge_spool.agent_health()
    return {
        "agent_alive": bool(health.alive), "hosts": rows,
        "unknown_to_database": [row["hostname"] for row in rows if not row["known_to_database"]],
        "behind": [row["hostname"] for row in rows if row["behind"]],
    }


def apply(*, now=None) -> dict:
    """Fence and re-generation every host, cancel every in-flight operation, audit it. Refuses unless the edge is quiet."""
    now = now or timezone.now()
    first = plan()
    if first["agent_alive"]:
        raise RecoveryError("the edge agent is running (fresh heartbeat). Stop its timer and service, wait three minutes, and run this again.")
    with single_instance("process_domain_edge") as acquired:
        if not acquired:
            raise RecoveryError("the edge cycle (process_domain_edge) is running. Try again in a minute; do not run both.")
        report = plan()                       # re-read under the lock: the first read was only to refuse early
        cancelled = fenced = 0
        for row in report["hosts"]:
            host, new_generation = row["hostname"], row["new_generation"]
            infra = DomainInfrastructure.objects.select_related("domain", "domain__store").filter(domain__hostname=host, domain__released_at__isnull=True).first()
            if infra is not None:
                for pk in list(Op.objects.filter(domain_id=infra.domain_id, hostname=host, status__in=Op.ACTIVE_STATUSES).values_list("pk", flat=True)):
                    if provisioning.cancel_operation(Op.objects.get(pk=pk), reason="recovery", now=now):
                        cancelled += 1
                with transaction.atomic():
                    history.lock_host(host)
                    StoreDomain.objects.select_for_update().get(pk=infra.domain_id)
                    locked = DomainInfrastructure.objects.select_for_update().get(pk=infra.pk)
                    locked.edge_generation = max(locked.edge_generation, new_generation)
                    locked.save(update_fields=["edge_generation", "updated_at"])
                record_audit_event(
                    store=infra.domain.store, actor=None, action_code="store.custom_domain_recovery_fenced", object_type="StoreDomain",
                    object_id=infra.domain.pk, object_label=host,
                    before={"db_generation": row["db_generation"], "fence": row["fence"]}, after={"generation": new_generation, "cancelled_operations": row["active_operations"]},
                )
            edge_spool.write_fence(host, new_generation)
            fenced += 1
            logger.warning("recovery: %s fenced at generation %s (database was %s, fence was %s)", host, new_generation, row["db_generation"], row["fence"])
    return {"fenced_hosts": fenced, "cancelled_operations": cancelled, "unknown_to_database": report["unknown_to_database"],
            "needs_attention": [row["hostname"] for row in report["hosts"] if row["needs_attention"]]}
