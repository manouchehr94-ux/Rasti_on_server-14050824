"""Recovery after a database restore: a SYNTHETIC rehearsal with the real services and the real agent code (fake nginx/certbot runner).

The scenario every test shares: a domain is provisioned (this is the moment of the "backup"), then the edge moves on (it is removed, provisioned
again and removed again, so its fence is far ahead), and finally the database is "restored" to the backup moment while the edge keeps its
newer state. See ``docs/domains/RECOVERY_CONTRACT.md`` for the contract and for what only an integrated run with PR #50 can verify.
"""

import io
import json
import os
import uuid
from datetime import timedelta
from pathlib import Path
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError

from apps.core.models import AuditLogEntry
from apps.stores.models import DomainInfrastructure, DomainOperation, StoreDomain
from apps.stores.services import domain_provisioning_service as svc
from apps.stores.services import domain_recovery_service as recovery
from apps.stores.services import edge_spool
from apps.stores.tests.test_domain_provisioning import T0, EdgeHarness, Infra, Op

HOST = "shop.example.com"
RESTORED_COLUMNS = ("state", "edge_generation", "config_sha256", "certificate_fingerprint_sha256", "certificate_not_after",
                    "served_certificate_verified_at", "last_error_category", "renewal_failures")


def quiet_agent():
    return mock.patch.object(edge_spool, "agent_health", return_value=edge_spool.AgentHealth(True, False, 900, True, 1, "heartbeat is stale"))


def running_agent():
    return mock.patch.object(edge_spool, "agent_health", return_value=edge_spool.AgentHealth(True, True, 5, True, 1, ""))


class RestoredDatabase(EdgeHarness):
    """``self.domain_row`` provisioned at the backup moment; afterwards the edge moves on; then the database is restored to the backup."""

    def setUp(self):
        super().setUp()
        self.domain_row = self.domain(HOST)

    def infra(self):
        return DomainInfrastructure.objects.get(domain=self.domain_row)

    def run_edge(self, kind, hours):
        with self.captureOnCommitCallbacks(execute=True):       # the fence of a removal is published once the decision committed
            operation, _ = svc.request_operation(domain=self.domain_row, kind=kind, now=T0 + timedelta(hours=hours))
        self.tick(T0 + timedelta(hours=hours))
        operation.refresh_from_db()
        self.assertEqual(operation.status, Op.Status.SUCCEEDED, f"{kind}: {operation.error_category} {operation.error_message}")
        return operation

    def edge_moves_on_then_the_database_is_restored(self):
        first = self.run_edge(Op.Kind.PROVISION, 0)                                  # generation 1: the moment of the backup
        backup = {key: DomainInfrastructure.objects.values().get(domain=self.domain_row)[key] for key in RESTORED_COLUMNS}
        self.run_edge(Op.Kind.REMOVE, 1)                                             # generation 2
        self.run_edge(Op.Kind.PROVISION, 2)                                          # generation 3
        self.run_edge(Op.Kind.REMOVE, 3)                                             # generation 4: the edge's fence is now 4
        self.assertEqual(edge_spool.read_fences()[HOST], 4)
        self.assertFalse(Path(self.cfg.conf_path(HOST)).exists())
        # --- the restore: the database goes back to the backup moment; the edge does not
        DomainOperation.objects.exclude(pk=first.pk).delete()
        DomainInfrastructure.objects.filter(domain=self.domain_row).update(**backup)
        self.assertEqual((self.infra().state, self.infra().edge_generation), (Infra.CERTIFICATE_READY, 1))
        return first

    def publish_old_timeline_job(self, kind, generation, host=HOST):
        job = edge_spool.build_job(op_id=uuid.uuid4(), kind=kind, hostname=host, generation=generation, now=self.agent.clock())
        edge_spool.submit_job(job)
        return job


class TheProblemTests(RestoredDatabase):
    def test_without_recovery_the_edge_refuses_every_new_job_of_the_restored_database(self):
        self.edge_moves_on_then_the_database_is_restored()
        operation, _ = svc.request_operation(domain=self.domain_row, kind=Op.Kind.PROVISION, now=T0 + timedelta(hours=5))
        self.assertEqual(operation.generation, 2, "the restored database counts from its own, older history")
        attempt_id = operation.operation_id
        self.tick(T0 + timedelta(hours=5))
        operation.refresh_from_db()
        refused = edge_spool.read_result(attempt_id)
        self.assertEqual((refused["status"], refused["category"]), ("failed", "stale_job"), "the fence is ahead of the restored database's generation")
        self.assertNotEqual(operation.status, Op.Status.SUCCEEDED, "the domain is stuck")
        self.assertFalse(Path(self.cfg.conf_path(HOST)).exists())

    def test_without_recovery_a_job_of_the_old_timeline_still_runs(self):
        self.run_edge(Op.Kind.PROVISION, 0)
        self.assertTrue(Path(self.cfg.conf_path(HOST)).exists())
        self.publish_old_timeline_job("remove", 5)         # published just before the crash; its fence never reached the disk
        self.agent.run_once()
        self.assertFalse(Path(self.cfg.conf_path(HOST)).exists(), "the live domain was taken off the air by a job the database never knew")


class PlanTests(RestoredDatabase):
    def test_the_report_names_exactly_what_is_behind_and_changes_nothing(self):
        self.edge_moves_on_then_the_database_is_restored()
        before = (self.infra().edge_generation, edge_spool.read_fences())
        with quiet_agent():
            report = recovery.plan()
        row = next(r for r in report["hosts"] if r["hostname"] == HOST)
        self.assertEqual((row["db_generation"], row["fence"], row["behind"], row["new_generation"]), (1, 4, True, 5))
        self.assertEqual(report["behind"], [HOST])
        self.assertEqual((self.infra().edge_generation, edge_spool.read_fences()), before)

    def test_a_healthy_installation_reports_nothing_behind(self):
        self.run_edge(Op.Kind.PROVISION, 0)
        with quiet_agent():
            report = recovery.plan()
        row = next(r for r in report["hosts"] if r["hostname"] == HOST)
        self.assertEqual((row["behind"], row["pending_jobs"], row["needs_attention"]), (False, 0, False))
        self.assertEqual(report["behind"], [])

    def test_the_command_prints_a_report_by_default(self):
        self.edge_moves_on_then_the_database_is_restored()
        out = io.StringIO()
        with quiet_agent():
            call_command("recover_domain_infrastructure", "--json", stdout=out)
        data = json.loads(out.getvalue())
        self.assertEqual((data["applied"], data["behind"]), (False, [HOST]))
        self.assertEqual(self.infra().edge_generation, 1, "no --apply, no change")


class ApplyTests(RestoredDatabase):
    def test_it_is_refused_while_the_agent_is_running(self):
        self.edge_moves_on_then_the_database_is_restored()
        with running_agent(), self.assertRaises(recovery.RecoveryError):
            recovery.apply()
        with running_agent(), self.assertRaises(CommandError):
            call_command("recover_domain_infrastructure", "--apply", stdout=io.StringIO())
        self.assertEqual((self.infra().edge_generation, edge_spool.read_fences()[HOST]), (1, 4), "nothing changed")

    def test_after_recovery_the_domain_can_be_provisioned_again_and_the_fence_and_the_database_agree(self):
        self.edge_moves_on_then_the_database_is_restored()
        with quiet_agent():
            result = recovery.apply()
        self.assertEqual((result["fenced_hosts"], result["cancelled_operations"]), (1, 0))
        self.assertEqual((self.infra().edge_generation, edge_spool.read_fences()[HOST]), (5, 5))
        operation = self.run_edge(Op.Kind.PROVISION, 6)
        self.assertEqual(operation.generation, 6)
        self.assertEqual(self.infra().state, Infra.CERTIFICATE_READY)
        self.assertTrue(Path(self.cfg.conf_path(HOST)).exists(), "the edge serves the domain again")

    def test_a_job_of_the_old_timeline_is_refused_and_the_live_domain_stays_up(self):
        self.run_edge(Op.Kind.PROVISION, 0)
        self.run_edge(Op.Kind.REMOVE, 1)
        self.run_edge(Op.Kind.PROVISION, 2)                  # the edge now serves the domain (generation 3, fence 2)
        DomainOperation.objects.all().delete()
        DomainInfrastructure.objects.filter(domain=self.domain_row).update(edge_generation=1, state=Infra.CERTIFICATE_READY)   # restored: older
        job = self.publish_old_timeline_job("remove", 4)    # the old timeline's remove, published but never run
        with quiet_agent():
            recovery.apply()
        self.assertEqual(self.infra().edge_generation, 5, "above the fence (2), the pending job (4) and the database (1)")
        self.agent.run_once()
        self.assertTrue(Path(self.cfg.conf_path(HOST)).exists(), "the remove of the old timeline was refused")
        result = edge_spool.read_result(job["op_id"])
        self.assertEqual((result["status"], result["category"]), ("failed", "stale_job"))

    def test_operations_in_flight_in_the_restored_database_are_cancelled_not_replayed(self):
        self.run_edge(Op.Kind.PROVISION, 0)
        submitted, _ = svc.request_operation(domain=self.domain_row, kind=Op.Kind.RENEW, now=T0 + timedelta(hours=1))
        svc.dispatch_due(now=T0 + timedelta(hours=1))
        submitted.refresh_from_db()
        self.assertEqual(submitted.status, Op.Status.SUBMITTED)
        self.assertEqual(len(os.listdir(f"{self.tmp}/spool/pending")), 1)
        with quiet_agent():
            result = recovery.apply()
        submitted.refresh_from_db()
        self.assertEqual((submitted.status, submitted.error_category), (Op.Status.CANCELLED, "recovery"))
        self.assertEqual(result["cancelled_operations"], 1)
        self.assertEqual(os.listdir(f"{self.tmp}/spool/pending"), [], "its job was withdrawn")
        calls_before = self.runner.count("certbot")
        self.agent.run_once()
        self.assertEqual(self.runner.count("certbot"), calls_before, "nothing ran")

    def test_a_host_only_the_spool_knows_is_fenced_and_reported_and_never_provisioned(self):
        self.publish_old_timeline_job("provision", 3, host="ghost.example.org")        # a domain registered after the backup
        with quiet_agent():
            report = recovery.plan()
            result = recovery.apply()
        self.assertEqual(report["unknown_to_database"], ["ghost.example.org"])
        self.assertEqual(result["unknown_to_database"], ["ghost.example.org"])
        self.assertEqual(edge_spool.read_fences()["ghost.example.org"], 4)
        self.agent.run_once()
        self.assertFalse(Path(self.cfg.conf_path("ghost.example.org")).exists(), "no configuration and no certificate for a name nobody owns any more")
        self.assertEqual(self.runner.count("certbot"), 0)

    def test_it_is_audited_and_a_second_run_never_lowers_anything(self):
        self.edge_moves_on_then_the_database_is_restored()
        with quiet_agent():
            recovery.apply()
            after_first = (self.infra().edge_generation, edge_spool.read_fences()[HOST])
            recovery.apply()
        after_second = (self.infra().edge_generation, edge_spool.read_fences()[HOST])
        self.assertEqual(after_first[0], after_first[1])
        self.assertEqual(after_second[0], after_second[1], "the database and the fence always agree")
        self.assertGreater(after_second[0], after_first[0], "a second run only ever raises")
        self.assertEqual(AuditLogEntry.objects.filter(action_code="store.custom_domain_recovery_fenced", object_label=HOST).count(), 2)

    def test_it_never_activates_issues_or_touches_the_edge(self):
        self.run_edge(Op.Kind.PROVISION, 0)
        conf = Path(self.cfg.conf_path(HOST)).read_bytes()
        calls = list(self.runner.calls)
        with quiet_agent():
            recovery.apply()
        self.assertEqual(Path(self.cfg.conf_path(HOST)).read_bytes(), conf)
        self.assertEqual(self.runner.calls, calls, "no nginx, certbot or openssl call was made")
        self.assertFalse(StoreDomain.objects.get(pk=self.domain_row.pk).is_primary)
