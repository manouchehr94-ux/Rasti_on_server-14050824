"""Phase 2: durable provisioning pipeline, driven end to end through the REAL edge agent code.

The Django services write job files; the real ``rastisi_domain_agent.Agent`` (with a fake nginx/certbot/openssl runner)
processes them; the Django services collect the results. No certificate is issued and no Nginx is touched.
"""

import io
import json
import os
import re
import shutil
import tempfile
import uuid
from datetime import datetime, timedelta, timezone as dt_tz
from pathlib import Path
from unittest import mock

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.core.models import AuditLogEntry
from apps.stores.models import DomainInfrastructure, DomainOperation, Store, StoreDomain
from apps.stores.services import domain_provisioning_service as svc
from apps.stores.services import edge_spool
from apps.stores.tests.test_edge_agent import NOW, FakeRunner, agent_mod

V = StoreDomain.VerificationStatus
Op = DomainOperation
Infra = DomainInfrastructure.State
T0 = datetime.fromtimestamp(NOW, tz=dt_tz.utc)
TARGETS = {"RASTISI_CUSTOM_DOMAIN_A_TARGETS": ("203.0.113.10",), "RASTISI_CUSTOM_DOMAIN_CNAME_TARGET": ""}


class EdgeHarness(TestCase):
    """Spool + real agent with a fake runner. Subclasses get ``self.agent`` / ``self.runner``."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="edge-prov-")
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        t = self.tmp
        for sub in ("spool/pending", "spool/cancel", "spool/fence", "spool/processing", "spool/results"):
            os.makedirs(f"{t}/{sub}")
        cfg = agent_mod.Config({
            "spool_dir": f"{t}/spool", "state_dir": f"{t}/state", "nginx_conf_dir": f"{t}/nginx.d", "acme_webroot": f"{t}/acme",
            "letsencrypt_dir": f"{t}/le", "app_snippet": "/etc/nginx/snippets/rastisi-app.conf", "acme_email": "ops@example.com",
            "allowed_job_uids": [os.getuid()], "denied_suffixes": ["rastisi.ir"], "served_check_timeout_seconds": 0,
        })
        self.cfg = cfg
        self.runner = FakeRunner(cfg)
        self.agent = agent_mod.Agent(cfg, self.runner, clock=lambda: NOW)
        self.agent.ensure_dirs()
        self.agent.verify_challenge_route = lambda host: None
        self.agent.served_fingerprint = self._served
        override = override_settings(RASTISI_EDGE_SPOOL_DIR=f"{t}/spool", **TARGETS)
        override.enable()
        self.addCleanup(override.disable)
        self.store = Store.objects.create(name="Prov", slug="prov-store", status=Store.Status.ACTIVE)

    def _served(self, host, port=None):
        conf = Path(self.cfg.conf_path(host))
        if not conf.exists() or "listen 443 ssl" not in conf.read_text():
            return None
        cert = self.runner.certs.get(host)
        return cert["fingerprint"] if cert else None

    def domain(self, hostname="shop.example.com", *, store=None, routed=True, **kw):
        fields = dict(
            store=store or self.store, hostname=hostname, domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN,
            verification_status=V.VERIFIED, verified_at=timezone.now(),
            routing_status=StoreDomain.RoutingStatus.CONNECTED if routed else StoreDomain.RoutingStatus.UNCHECKED,
        )
        fields.update(kw)
        return StoreDomain.objects.create(**fields)

    def tick(self, now=T0):
        """One Django tick, one agent tick (agent clock = ``now``), then collect: what cron plus the agent timer do."""
        self.agent.clock = lambda: now.timestamp()
        sent = svc.dispatch_due(now=now)
        self.agent.run_once()
        got = svc.collect_results(now=now)
        return sent, got

    cycle = tick

    def pending_files(self):
        return sorted(os.listdir(f"{self.tmp}/spool/pending"))


class PreconditionTests(EdgeHarness):
    def test_each_unsafe_state_is_refused_with_a_stable_code(self):
        cases = [
            ("unverified", dict(verification_status=V.UNVERIFIED, verified_at=None), "ownership_not_verified"),
            ("dns", dict(routed=False), "dns_not_connected"),
            ("retired", dict(retired_at=timezone.now()), "retired"),
        ]
        for label, kw, code in cases:
            with self.subTest(label), self.assertRaises(svc.ProvisioningError) as ctx:
                svc.request_operation(domain=self.domain(f"{label}.example.com", **kw), kind=Op.Kind.PROVISION, now=T0)
            self.assertEqual(ctx.exception.code, code)
        self.assertEqual(Op.objects.count(), 0)

    def test_suspended_store_and_platform_namespace_and_missing_config(self):
        other = Store.objects.create(name="S", slug="susp", status=Store.Status.SUSPENDED)
        with self.assertRaises(svc.ProvisioningError) as ctx:
            svc.request_operation(domain=self.domain("susp.example.com", store=other), kind=Op.Kind.PROVISION, now=T0)
        self.assertEqual(ctx.exception.code, "store_not_active")
        trial = StoreDomain.objects.create(
            store=self.store, hostname="x.rastisi.ir", domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN,
            verification_status=V.VERIFIED, verified_at=timezone.now(),
        )
        with self.assertRaises(svc.ProvisioningError) as ctx:
            svc.request_operation(domain=trial, kind=Op.Kind.PROVISION, now=T0)
        self.assertEqual(ctx.exception.code, "not_custom_domain")
        domain = self.domain("cfg.example.com")
        with override_settings(RASTISI_CUSTOM_DOMAIN_A_TARGETS=(), RASTISI_CUSTOM_DOMAIN_CNAME_TARGET=""):
            with self.assertRaises(svc.ProvisioningError) as ctx:
                svc.request_operation(domain=domain, kind=Op.Kind.PROVISION, now=T0)
            self.assertEqual(ctx.exception.code, "platform_config")
        with override_settings(RASTISI_EDGE_SPOOL_DIR=""):
            with self.assertRaises(svc.ProvisioningError) as ctx:
                svc.request_operation(domain=domain, kind=Op.Kind.PROVISION, now=T0)
            self.assertEqual(ctx.exception.code, "platform_config")

    def test_invalid_platform_targets_are_a_platform_error_not_a_customer_one(self):
        domain = self.domain("cfg.example.com")
        with override_settings(RASTISI_CUSTOM_DOMAIN_A_TARGETS=("127.0.0.1",)):
            with self.assertRaises(svc.ProvisioningError) as ctx:
                svc.request_operation(domain=domain, kind=Op.Kind.PROVISION, now=T0)
        self.assertEqual(ctx.exception.code, "platform_config")
        self.assertIn("loopback", str(ctx.exception))


class IdempotencyTests(EdgeHarness):
    def test_duplicate_requests_collapse_onto_one_operation(self):
        domain = self.domain()
        first, created1 = svc.request_operation(domain=domain, kind=Op.Kind.PROVISION, now=T0)
        second, created2 = svc.request_operation(domain=domain, kind=Op.Kind.PROVISION, now=T0)
        self.assertEqual((created1, created2, first.pk), (True, False, second.pk))
        self.assertEqual(Op.objects.count(), 1)

    def test_database_refuses_a_second_active_operation_of_the_same_kind(self):
        domain = self.domain()
        Op.objects.create(domain=domain, hostname=domain.hostname, kind=Op.Kind.PROVISION)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Op.objects.create(domain=domain, hostname=domain.hostname, kind=Op.Kind.PROVISION)
        Op.objects.create(domain=domain, hostname=domain.hostname, kind=Op.Kind.RENEW)  # other kinds are independent
        Op.objects.filter(kind=Op.Kind.PROVISION).update(status=Op.Status.SUCCEEDED)
        Op.objects.create(domain=domain, hostname=domain.hostname, kind=Op.Kind.PROVISION)  # finished ones do not block a new one

    def test_the_infrastructure_transition_table_is_closed_and_enforced(self):
        states = {s.value for s in DomainInfrastructure.State}
        table = DomainInfrastructure.ALLOWED_TRANSITIONS
        self.assertEqual(set(table), states)
        for source, targets in table.items():
            self.assertLessEqual(targets, states, source)
            self.assertNotIn(source, targets)
        infra = DomainInfrastructure.objects.create(domain=self.domain())
        with self.assertRaises(ValidationError):
            infra.transition_to(Infra.HTTP_READY)  # cannot skip CONFIG_PENDING
        infra.transition_to(Infra.CONFIG_PENDING)
        infra.transition_to(Infra.FAILED)
        infra.transition_to(Infra.CONFIG_PENDING)  # a failed provision is retryable
        with self.assertRaises(ValidationError):
            infra.transition_to(Infra.REMOVED)  # must pass through REMOVING
        infra.refresh_from_db()
        self.assertEqual(infra.state, Infra.CONFIG_PENDING)


class FullPipelineTests(EdgeHarness):
    def test_provision_end_to_end_prepares_the_edge_without_activating_the_domain(self):
        domain = self.domain()
        operation, _ = svc.request_operation(domain=domain, kind=Op.Kind.PROVISION, now=T0)
        self.assertEqual(DomainInfrastructure.objects.get(domain=domain).state, Infra.CONFIG_PENDING)

        sent, _ = svc.dispatch_due(now=T0), None
        self.assertEqual(len(sent), 1)
        files = self.pending_files()
        self.assertEqual(files, [f"{sent[0].operation_id}.json"])
        job = json.loads(Path(self.tmp, "spool/pending", files[0]).read_text())
        self.assertEqual(set(job), {"v", "op_id", "kind", "hostname", "generation", "issued_at", "expires_at"})
        self.assertEqual(job["generation"], Op.objects.get(pk=operation.pk).generation)
        self.assertEqual((job["kind"], job["hostname"], job["issued_at"]), ("provision", "shop.example.com", NOW))
        self.assertEqual(Op.objects.get(pk=operation.pk).status, Op.Status.SUBMITTED)

        self.agent.run_once()
        self.assertEqual(svc.collect_results(now=T0), 1)

        operation.refresh_from_db()
        infra = DomainInfrastructure.objects.get(domain=domain)
        domain.refresh_from_db()
        self.assertEqual(operation.status, Op.Status.SUCCEEDED)
        self.assertEqual(infra.state, Infra.CERTIFICATE_READY)
        self.assertEqual(infra.certificate_not_after, T0 + timedelta(days=90))
        self.assertEqual(len(infra.certificate_fingerprint_sha256), 64)
        self.assertEqual(len(infra.config_sha256), 64)
        self.assertEqual(infra.served_certificate_verified_at, T0)
        self.assertEqual((domain.tls_status, domain.tls_certificate_expires_at), (StoreDomain.TlsStatus.READY, T0 + timedelta(days=90)))
        # provisioning prepares the edge; it must never make the domain the public address
        self.assertFalse(domain.is_primary)
        # the application cannot delete results (the directory is agent-write only): consumption is recorded in the database, and
        # a second pass over the same result file is a harmless no-op
        self.assertIn(f"{operation.operation_id}.json", os.listdir(f"{self.tmp}/spool/results"))
        self.assertEqual((svc.collect_results(now=T0), svc.sweep_results(now=T0)), (0, 0))
        self.assertTrue(edge_spool.agent_health(now=NOW + 5).alive)
        self.assertTrue(AuditLogEntry.objects.filter(store=self.store, action_code="store.custom_domain_edge_succeeded").exists())
        self.assertTrue(AuditLogEntry.objects.filter(store=self.store, action_code="store.custom_domain_edge_requested").exists())

    def test_two_stores_provision_independently_and_configs_do_not_mix(self):
        other_store = Store.objects.create(name="Other", slug="other-store", status=Store.Status.ACTIVE)
        a, b = self.domain("a.example.com"), self.domain("b.example.org", store=other_store)
        svc.request_operation(domain=a, kind=Op.Kind.PROVISION, now=T0)
        svc.request_operation(domain=b, kind=Op.Kind.PROVISION, now=T0)
        self.cycle()
        self.assertEqual(svc.collect_results(now=T0), 0)
        for domain in (a, b):
            self.assertEqual(DomainInfrastructure.objects.get(domain=domain).state, Infra.CERTIFICATE_READY)
        self.assertNotIn("b.example.org", Path(self.cfg.conf_path("a.example.com")).read_text())

    def test_second_provision_reuses_the_certificate(self):
        domain = self.domain()
        svc.request_operation(domain=domain, kind=Op.Kind.PROVISION, now=T0)
        self.cycle()
        before = self.runner.count("certbot")
        svc.request_operation(domain=domain, kind=Op.Kind.PROVISION, now=T0)
        self.cycle()
        self.assertEqual(self.runner.count("certbot"), before)
        self.assertEqual(DomainInfrastructure.objects.get(domain=domain).state, Infra.CERTIFICATE_READY)

    def test_dispatch_revalidates_current_state_and_cancels_instead_of_sending(self):
        domain = self.domain()
        operation, _ = svc.request_operation(domain=domain, kind=Op.Kind.PROVISION, now=T0)
        Store.objects.filter(pk=self.store.pk).update(status=Store.Status.SUSPENDED)
        self.assertEqual(svc.dispatch_due(now=T0), [])
        operation.refresh_from_db()
        self.assertEqual((operation.status, operation.error_category), (Op.Status.CANCELLED, "store_not_active"))
        self.assertEqual(self.pending_files(), [])
        self.assertEqual(DomainInfrastructure.objects.get(domain=domain).state, Infra.FAILED)

    def test_dispatch_cancels_when_the_domain_was_retired_after_the_request(self):
        domain = self.domain()
        operation, _ = svc.request_operation(domain=domain, kind=Op.Kind.PROVISION, now=T0)
        StoreDomain.objects.filter(pk=domain.pk).update(retired_at=timezone.now())
        svc.dispatch_due(now=T0)
        operation.refresh_from_db()
        self.assertEqual((operation.status, operation.error_category), (Op.Status.CANCELLED, "retired"))
        self.assertEqual(self.pending_files(), [])

    def test_edge_unavailable_defers_without_losing_the_operation(self):
        domain = self.domain()
        operation, _ = svc.request_operation(domain=domain, kind=Op.Kind.PROVISION, now=T0)
        with mock.patch.object(edge_spool, "submit_job", side_effect=edge_spool.EdgeUnavailable("disk full")):
            self.assertEqual(svc.dispatch_due(now=T0), [])
        operation.refresh_from_db()
        self.assertEqual((operation.status, operation.error_category), (Op.Status.PENDING, "edge_unavailable"))
        self.assertGreater(operation.not_before, T0)
        self.assertEqual(len(svc.dispatch_due(now=T0 + timedelta(hours=1))), 1)


class FailureAndRetryTests(EdgeHarness):
    def test_retryable_failure_backs_off_with_a_fresh_attempt_id_and_keeps_infra_pending(self):
        domain = self.domain()
        operation, _ = svc.request_operation(domain=domain, kind=Op.Kind.PROVISION, now=T0)
        first_id = operation.operation_id
        self.runner.certbot_mode = "ratelimit"
        self.cycle()
        operation.refresh_from_db()
        self.assertEqual(operation.status, Op.Status.PENDING)
        self.assertNotEqual(operation.operation_id, first_id)
        self.assertEqual((operation.attempt, operation.error_category), (1, "ca_rate_limited"))
        self.assertGreaterEqual(operation.not_before, T0 + timedelta(hours=1))  # retry_after from the CA classification
        self.assertEqual(DomainInfrastructure.objects.get(domain=domain).state, Infra.CONFIG_PENDING)
        self.assertEqual(svc.dispatch_due(now=T0 + timedelta(minutes=10)), [])  # not due yet
        self.runner.certbot_mode = "ok"
        self.tick(T0 + timedelta(hours=2))
        operation.refresh_from_db()
        self.assertEqual(operation.status, Op.Status.SUCCEEDED)
        self.assertEqual([a["category"] for a in operation.result["attempts"]], ["ca_rate_limited", ""])

    def test_attempts_are_bounded_and_the_final_failure_is_recorded(self):
        domain = self.domain()
        operation, _ = svc.request_operation(domain=domain, kind=Op.Kind.PROVISION, now=T0)
        Op.objects.filter(pk=operation.pk).update(max_attempts=2)
        self.runner.certbot_mode = "invalid"
        for hours in (0, 48):
            self.tick(T0 + timedelta(hours=hours))
        operation.refresh_from_db()
        infra = DomainInfrastructure.objects.get(domain=domain)
        self.assertEqual((operation.status, operation.error_category), (Op.Status.FAILED, "acme_validation_failed"))
        self.assertEqual((infra.state, infra.last_error_category), (Infra.FAILED, "acme_validation_failed"))
        self.assertEqual(len(operation.result["attempts"]), 2)
        # a failed state is retryable by an explicit new request
        again, created = svc.request_operation(domain=domain, kind=Op.Kind.PROVISION, now=T0 + timedelta(days=3))
        self.assertTrue(created)
        self.assertEqual(DomainInfrastructure.objects.get(domain=domain).state, Infra.CONFIG_PENDING)

    def test_non_retryable_failure_fails_at_once(self):
        domain = self.domain("legacy.example.com")
        self.runner.foreign["legacy.example.com"] = "/etc/nginx/sites-enabled/legacy.conf"
        operation, _ = svc.request_operation(domain=domain, kind=Op.Kind.PROVISION, now=T0)
        self.cycle()
        operation.refresh_from_db()
        self.assertEqual((operation.status, operation.error_category, operation.attempt), (Op.Status.FAILED, "manual_config_conflict", 1))
        self.assertEqual(self.runner.count("certbot"), 0)

    def test_duplicate_stale_and_forged_results_are_ignored(self):
        domain = self.domain()
        operation, _ = svc.request_operation(domain=domain, kind=Op.Kind.PROVISION, now=T0)
        svc.dispatch_due(now=T0)
        operation.refresh_from_db()
        forged = {"v": 1, "op_id": str(uuid.uuid4()), "status": "succeeded", "steps": ["x"], "certificate": {"not_after": NOW + 1}}
        svc.apply_result(operation, forged, now=T0)
        operation.refresh_from_db()
        self.assertEqual(operation.status, Op.Status.SUBMITTED)
        self.agent.run_once()
        svc.collect_results(now=T0)
        infra_before = DomainInfrastructure.objects.values().get(domain=domain)
        replay = {"v": 1, "op_id": str(operation.operation_id), "status": "failed", "category": "nginx_invalid"}
        svc.apply_result(operation, replay, now=T0)
        self.assertEqual(DomainInfrastructure.objects.values().get(domain=domain), infra_before)

    def test_expired_lease_requeues_then_expires_without_a_result(self):
        domain = self.domain()
        operation, _ = svc.request_operation(domain=domain, kind=Op.Kind.PROVISION, now=T0)
        Op.objects.filter(pk=operation.pk).update(max_attempts=2)
        for attempt in (1, 2):
            svc.dispatch_due(now=T0 + timedelta(days=attempt * 3))
            for name in os.listdir(f"{self.tmp}/spool/pending"):
                os.unlink(f"{self.tmp}/spool/pending/{name}")  # the agent never came back
            svc.expire_stale(now=T0 + timedelta(days=attempt * 3 + 1))
        operation.refresh_from_db()
        self.assertEqual((operation.status, operation.error_category), (Op.Status.EXPIRED, "agent_timeout"))

    def test_expire_stale_prefers_an_existing_result(self):
        domain = self.domain()
        svc.request_operation(domain=domain, kind=Op.Kind.PROVISION, now=T0)
        sent = svc.dispatch_due(now=T0)
        self.agent.run_once()
        self.assertEqual(svc.expire_stale(now=T0 + timedelta(days=1)), 0)
        self.assertEqual(svc.collect_results(now=T0 + timedelta(days=1)), 1)
        self.assertEqual(Op.objects.get(pk=sent[0].pk).status, Op.Status.SUCCEEDED)


class RenewalTests(EdgeHarness):
    def provisioned(self):
        domain = self.domain()
        svc.request_operation(domain=domain, kind=Op.Kind.PROVISION, now=T0)
        self.cycle()
        return domain

    def test_certificate_state_thresholds(self):
        infra = DomainInfrastructure(domain=self.domain(), certificate_not_after=None)
        self.assertEqual(svc.certificate_state(infra, T0), "none")
        for days, expected in ((90, "ok"), (31, "ok"), (30, "renew_due"), (15, "renew_due"), (14, "warning"), (8, "warning"),
                               (7, "critical"), (1, "critical"), (0, "expired"), (-3, "expired")):
            infra.certificate_not_after = T0 + timedelta(days=days)
            self.assertEqual(svc.certificate_state(infra, T0), expected, days)

    def test_renewal_is_queued_only_inside_the_window_and_only_once(self):
        domain = self.provisioned()
        self.assertEqual(svc.schedule_renewals(now=T0), 0)  # 90 days left
        later = T0 + timedelta(days=65)
        self.assertEqual(svc.schedule_renewals(now=later), 1)
        self.assertEqual(svc.schedule_renewals(now=later), 0)  # idempotent
        self.assertEqual(Op.objects.filter(domain=domain, kind=Op.Kind.RENEW, status=Op.Status.PENDING).count(), 1)

    def test_renewal_installs_and_verifies_the_new_certificate(self):
        domain = self.provisioned()
        old = DomainInfrastructure.objects.get(domain=domain).certificate_fingerprint_sha256
        self.runner.certbot_new_cert_each_time = True
        later = T0 + timedelta(days=65)
        svc.schedule_renewals(now=later)
        self.tick(later)
        infra = DomainInfrastructure.objects.get(domain=domain)
        self.assertNotEqual(infra.certificate_fingerprint_sha256, old)
        self.assertEqual(infra.served_certificate_verified_at, later)
        self.assertEqual(infra.renewal_failures, 0)
        self.assertEqual(Op.objects.get(domain=domain, kind=Op.Kind.RENEW).status, Op.Status.SUCCEEDED)

    def test_failed_renewal_keeps_the_live_certificate_and_records_the_failure(self):
        domain = self.provisioned()
        before = DomainInfrastructure.objects.values().get(domain=domain)
        self.runner.certbot_mode = "ratelimit"
        later = T0 + timedelta(days=65)
        svc.schedule_renewals(now=later)
        self.tick(later)
        infra = DomainInfrastructure.objects.get(domain=domain)
        self.assertEqual(infra.state, Infra.CERTIFICATE_READY)
        self.assertEqual(infra.certificate_fingerprint_sha256, before["certificate_fingerprint_sha256"])
        self.assertEqual(infra.certificate_not_after, T0 + timedelta(days=90))
        self.assertEqual((infra.renewal_failures, infra.last_error_category), (1, "ca_rate_limited"))
        self.assertGreater(infra.next_renewal_attempt_at, later)
        self.assertEqual(svc.schedule_renewals(now=later + timedelta(minutes=5)), 0)  # backed off, no hammering

    def test_adopted_manual_certificates_are_not_renewed_by_the_platform(self):
        domain = self.domain()
        DomainInfrastructure.objects.create(
            domain=domain, state=Infra.CERTIFICATE_READY, certificate_not_after=T0 + timedelta(days=3), adopted_at=timezone.now(),
        )
        self.assertEqual(svc.schedule_renewals(now=T0), 0)

    def test_remove_end_to_end(self):
        domain = self.provisioned()
        svc.request_operation(domain=domain, kind=Op.Kind.REMOVE, now=T0)
        self.assertEqual(DomainInfrastructure.objects.get(domain=domain).state, Infra.REMOVING)
        self.cycle()
        self.assertEqual(DomainInfrastructure.objects.get(domain=domain).state, Infra.REMOVED)
        self.assertFalse(Path(self.cfg.conf_path(domain.hostname)).exists())
        domain.refresh_from_db()
        self.assertEqual(domain.verification_status, V.VERIFIED)  # data and ownership untouched

    def test_inspect_adopts_nothing_and_records_a_manual_config(self):
        domain = self.domain("legacy.example.com")
        self.runner.foreign["legacy.example.com"] = "/etc/nginx/sites-enabled/legacy.conf"
        self.runner.certs["legacy.example.com"] = {"fingerprint": "ab" * 32, "not_before": NOW - 86400, "not_after": NOW + 20 * 86400}
        Path(self.cfg.live("legacy.example.com")).mkdir(parents=True)
        Path(self.cfg.live("legacy.example.com"), "fullchain.pem").write_text("x")
        svc.request_operation(domain=domain, kind=Op.Kind.INSPECT, now=T0)
        self.cycle()
        infra = DomainInfrastructure.objects.get(domain=domain)
        self.assertTrue(infra.manual_config_detected)
        self.assertEqual(infra.certificate_fingerprint_sha256, "ab" * 32)
        self.assertEqual(infra.state, Infra.NOT_PROVISIONED)
        self.assertEqual(self.runner.count("certbot"), 0)
        self.assertIsNone(infra.adopted_at)


class SpoolAndCommandTests(EdgeHarness):
    def test_submit_is_idempotent_and_never_leaves_agent_visible_temp_files(self):
        job = edge_spool.build_job(op_id=uuid.uuid4(), kind="inspect", hostname="shop.example.com", now=NOW)
        edge_spool.submit_job(job)
        edge_spool.submit_job(job)
        names = os.listdir(f"{self.tmp}/spool/pending")
        self.assertEqual(names, [f"{job['op_id']}.json"])

    def test_unconfigured_or_missing_spool_is_a_platform_error(self):
        job = edge_spool.build_job(op_id=uuid.uuid4(), kind="inspect", hostname="shop.example.com")
        with override_settings(RASTISI_EDGE_SPOOL_DIR=""), self.assertRaises(edge_spool.EdgeUnavailable):
            edge_spool.submit_job(job)
        shutil.rmtree(f"{self.tmp}/spool/pending")
        with self.assertRaises(edge_spool.EdgeUnavailable):
            edge_spool.submit_job(job)

    def test_malformed_results_become_a_failed_invalid_result_never_an_exception(self):
        op = str(uuid.uuid4())
        done = Path(self.tmp, "spool/results", f"{op}.json")
        for payload in (b"{not json", b"[]", json.dumps({"op_id": str(uuid.uuid4()), "status": "succeeded"}).encode(), b"x" * 20000,
                        json.dumps({"op_id": op, "status": "weird"}).encode()):
            done.write_bytes(payload)
            result = edge_spool.read_result(op)
            self.assertEqual((result["status"], result["category"]), ("failed", "invalid_result"))
        self.assertIsNone(edge_spool.read_result(str(uuid.uuid4())))
        self.assertIsNone(edge_spool.read_result("../../etc/passwd"))

    def test_agent_health_and_the_scheduler_command(self):
        self.assertFalse(edge_spool.agent_health().alive)
        out = io.StringIO()
        call_command("process_domain_edge", stdout=out)  # a stopped agent is a reported symptom, not a failing exit (the cron wrapper would alert every minute)
        self.assertFalse(json.loads(out.getvalue())["agent_alive"])
        self.agent.run_once()
        self.assertFalse(edge_spool.agent_health(now=NOW + 10_000).alive)  # stale
        health = edge_spool.agent_health(now=NOW + 5)
        self.assertTrue(health.alive)
        self.assertTrue(health.nginx_ok)
        with mock.patch.object(edge_spool, "agent_health", return_value=health):
            out = io.StringIO()
            call_command("process_domain_edge", stdout=out)
        self.assertIn('"agent_alive": true', out.getvalue())

    def test_scheduler_command_is_inert_without_a_spool(self):
        with override_settings(RASTISI_EDGE_SPOOL_DIR=""):
            out = io.StringIO()
            call_command("process_domain_edge", stdout=out)
        self.assertIn("not configured", out.getvalue())


class SourceBoundaryTests(TestCase):
    ROOT = Path(__file__).resolve().parents[3]

    def test_only_human_facing_modules_can_issue_activation_authorizations(self):
        allowed = {
            "apps/stores/services/domain_verification_service.py", "apps/portal/views.py", "apps/dashboard/views_domain.py",
            "apps/portal/services/domain_activation_flow.py", "apps/stores/models.py",
        }
        offenders = []
        for path in (self.ROOT / "apps").rglob("*.py"):
            rel = path.relative_to(self.ROOT).as_posix()
            if "/tests/" in rel or "/migrations/" in rel or rel.startswith("apps/stores/tests") or rel in allowed:
                continue
            if re.search(r"DomainActivationGrant|issue_activation_grant|activate_custom_domain\(", path.read_text(encoding="utf-8")):
                offenders.append(rel)
        self.assertEqual(offenders, [], "provisioning agents, monitors and tasks must never activate a domain")

    def test_provisioning_code_cannot_run_commands_or_activate(self):
        for name in ("domain_provisioning_service.py", "edge_spool.py", "host_admission.py", "netsafe.py"):
            source = (self.ROOT / "apps/stores/services" / name).read_text(encoding="utf-8")
            for forbidden in ("subprocess", "os.system", "shell=True", "activate_custom_domain", "DomainActivationGrant", "issue_activation_grant"):
                self.assertNotIn(forbidden, source, f"{name}: {forbidden}")
        self.assertNotIn("socket.create_connection(", (self.ROOT / "apps/stores/services/domain_verification_service.py").read_text(encoding="utf-8"))


class FencingAndPublicationTests(EdgeHarness):
    """REVIEW-04: generations, fences, cancellation, publication ordering and late results, driven through the real agent."""

    def fence_file(self, host="shop.example.com"):
        path = Path(self.tmp, "spool/fence", host)
        return int(path.read_text()) if path.exists() else None

    def test_every_edge_decision_bumps_the_generation_and_the_job_carries_it(self):
        domain = self.domain()
        first, _ = svc.request_operation(domain=domain, kind=Op.Kind.PROVISION, now=T0)
        self.assertEqual((first.generation, DomainInfrastructure.objects.get(domain=domain).edge_generation), (1, 1))
        job = json.loads(Path(self.tmp, "spool/pending", f"{svc.dispatch_due(now=T0)[0].operation_id}.json").read_text())
        self.assertEqual(job["generation"], 1)
        self.agent.run_once()
        svc.collect_results(now=T0)
        with self.captureOnCommitCallbacks(execute=True):
            removal, _ = svc.request_operation(domain=domain, kind=Op.Kind.REMOVE, now=T0)
        self.assertEqual(removal.generation, 2)
        self.assertEqual(self.fence_file(), 2)  # published only after the decision committed

    def test_a_job_that_survives_a_fence_is_refused_by_the_agent_and_never_applied(self):
        domain = self.domain()
        operation, _ = svc.request_operation(domain=domain, kind=Op.Kind.PROVISION, now=T0)
        svc.dispatch_due(now=T0)
        job_path = Path(self.tmp, "spool/pending", f"{operation.operation_id}.json")
        job = json.loads(job_path.read_text())
        with self.captureOnCommitCallbacks(execute=True):
            svc.fence_domain(domain, reason="suspended")
        self.assertEqual(self.pending_files(), [])  # an unclaimed job is withdrawn outright
        self.assertEqual(self.fence_file(), 2)
        edge_spool.submit_job(job)  # ... and even if a copy had already been claimed elsewhere, it is stale
        self.agent.run_once()
        result = edge_spool.read_result(operation.operation_id)
        self.assertEqual((result["status"], result["category"]), ("failed", "stale_job"))
        svc.collect_results(now=T0)
        operation.refresh_from_db()
        self.assertEqual((operation.status, operation.error_category), (Op.Status.CANCELLED, "suspended"))
        self.assertEqual(self.runner.count("certbot"), 0)
        self.assertFalse(Path(self.cfg.conf_path(domain.hostname)).exists())
        infra = DomainInfrastructure.objects.get(domain=domain)
        self.assertEqual(infra.certificate_fingerprint_sha256, "")

    def test_cancelling_a_pending_operation_means_it_is_never_published(self):
        domain = self.domain()
        operation, _ = svc.request_operation(domain=domain, kind=Op.Kind.PROVISION, now=T0)
        self.assertTrue(svc.cancel_operation(operation, reason="operator", now=T0))
        self.assertFalse(svc.cancel_operation(operation, now=T0))  # already finished: nothing to cancel
        self.assertEqual(svc.dispatch_due(now=T0), [])
        self.assertEqual(self.pending_files(), [])

    def test_cancelling_a_submitted_unclaimed_operation_withdraws_the_job_file(self):
        domain = self.domain()
        operation, _ = svc.request_operation(domain=domain, kind=Op.Kind.PROVISION, now=T0)
        svc.dispatch_due(now=T0)
        self.assertEqual(len(self.pending_files()), 1)
        self.assertTrue(svc.cancel_operation(operation, now=T0))
        self.assertEqual(self.pending_files(), [])
        self.assertEqual(os.listdir(f"{self.tmp}/spool/cancel"), [])  # nothing to stop: no marker needed

    def test_cancelling_an_operation_the_agent_already_claimed_stops_it_before_any_side_effect(self):
        domain = self.domain()
        operation, _ = svc.request_operation(domain=domain, kind=Op.Kind.PROVISION, now=T0)
        svc.dispatch_due(now=T0)
        name = f"{operation.operation_id}.json"
        os.rename(f"{self.tmp}/spool/pending/{name}", f"{self.tmp}/spool/processing/{name}")  # claimed by an agent cycle that died
        self.assertTrue(svc.cancel_operation(operation, now=T0))
        self.assertEqual(os.listdir(f"{self.tmp}/spool/cancel"), [str(operation.operation_id)])
        self.agent.run_once()  # resumes the claimed job: the marker stops it
        self.assertEqual(edge_spool.read_result(operation.operation_id)["category"], "cancelled")
        svc.collect_results(now=T0)
        self.assertEqual(Op.objects.get(pk=operation.pk).status, Op.Status.CANCELLED)  # a late result never resurrects it
        self.assertEqual(self.runner.count("certbot"), 0)
        self.assertFalse(Path(self.cfg.conf_path(domain.hostname)).exists())

    def test_the_job_file_is_published_only_after_the_database_commit_and_a_crash_in_between_is_recovered(self):
        domain = self.domain()
        operation, _ = svc.request_operation(domain=domain, kind=Op.Kind.PROVISION, now=T0)
        first_id = operation.operation_id
        with mock.patch.object(edge_spool, "submit_job", side_effect=RuntimeError("process died after the commit")):
            with self.assertRaises(RuntimeError):
                svc.dispatch_due(now=T0)
        operation.refresh_from_db()
        self.assertEqual(operation.status, Op.Status.SUBMITTED)  # the decision is durable ...
        self.assertEqual(self.pending_files(), [])               # ... but no job exists: the lease will expire
        self.assertEqual(svc.expire_stale(now=T0 + timedelta(days=1)), 1)
        operation.refresh_from_db()
        self.assertEqual(operation.status, Op.Status.PENDING)
        self.assertNotEqual(operation.operation_id, first_id)
        self.tick(T0 + timedelta(days=3))
        operation.refresh_from_db()
        self.assertEqual(operation.status, Op.Status.SUCCEEDED)
        self.assertFalse(Path(self.tmp, "spool/results", f"{first_id}.json").exists())

    def test_superseded_remove_cannot_overwrite_a_newer_edge_decision(self):
        domain = self.domain()
        op, _ = svc.request_operation(domain=domain, kind=Op.Kind.REMOVE, now=T0)
        svc.dispatch_due(now=T0)
        op.refresh_from_db()
        event = op.period.events.get(event_type="edge_dispatch")
        self.assertEqual(event.correlation_id, op.operation_id)
        self.assertEqual(event.evidence["domain_id"], domain.pk)
        self.assertEqual(event.evidence["ownership_generation"], op.period.generation)
        self.assertEqual(event.evidence["edge_generation"], op.generation)
        DomainInfrastructure.objects.filter(domain=domain).update(
            edge_generation=op.generation + 1, state=DomainInfrastructure.State.CERTIFICATE_READY)
        svc.apply_result(op, {"op_id": str(op.operation_id), "status": "succeeded"})
        op.refresh_from_db()
        self.assertEqual((op.status, op.error_category), (Op.Status.CANCELLED, "superseded"))
        self.assertEqual(DomainInfrastructure.objects.get(domain=domain).state, DomainInfrastructure.State.CERTIFICATE_READY)

    def test_a_rolled_back_decision_publishes_no_fence(self):
        domain = self.domain()
        svc.request_operation(domain=domain, kind=Op.Kind.PROVISION, now=T0)
        self.agent.run_once()
        try:
            with self.captureOnCommitCallbacks(execute=True), transaction.atomic():
                svc.request_operation(domain=domain, kind=Op.Kind.REMOVE, now=T0)
                raise RuntimeError("the surrounding transaction failed")
        except RuntimeError:
            pass
        self.assertIsNone(self.fence_file())  # nothing was decided, so nothing is fenced

    def test_a_success_of_an_outdated_operation_is_not_applied(self):
        domain = self.domain()
        operation, _ = svc.request_operation(domain=domain, kind=Op.Kind.PROVISION, now=T0)
        svc.dispatch_due(now=T0)
        self.agent.run_once()  # the agent succeeded ...
        DomainInfrastructure.objects.filter(domain=domain).update(edge_generation=operation.generation + 1)  # ... after a newer decision
        svc.collect_results(now=T0)
        operation.refresh_from_db()
        self.assertEqual((operation.status, operation.error_category), (Op.Status.CANCELLED, "superseded"))
        infra = DomainInfrastructure.objects.get(domain=domain)
        self.assertEqual((infra.certificate_fingerprint_sha256, infra.served_certificate_verified_at), ("", None))
        domain.refresh_from_db()
        self.assertNotEqual(domain.tls_status, StoreDomain.TlsStatus.READY)

    def test_a_late_success_for_a_retired_domain_queues_exactly_one_removal(self):
        domain = self.domain()
        svc.request_operation(domain=domain, kind=Op.Kind.PROVISION, now=T0)
        svc.dispatch_due(now=T0)
        self.agent.run_once()  # the edge now serves the domain
        self.assertTrue(Path(self.cfg.conf_path(domain.hostname)).exists())
        StoreDomain.objects.filter(pk=domain.pk).update(retired_at=timezone.now())
        with self.captureOnCommitCallbacks(execute=True):
            svc.fence_domain(domain, reason="retired")  # cancels the in-flight operation before its result was collected
        self.assertEqual(svc.collect_results(now=T0), 0)
        self.assertEqual(svc.sweep_results(now=T0), 1)  # the success arrived late: the edge must not keep serving it
        removals = Op.objects.filter(domain=domain, kind=Op.Kind.REMOVE)
        self.assertEqual((removals.count(), svc.sweep_results(now=T0)), (1, 0))  # idempotent: no second removal, no audit noise
        self.tick(T0)
        self.assertEqual(removals.get().status, Op.Status.SUCCEEDED)
        self.assertFalse(Path(self.cfg.conf_path(domain.hostname)).exists())
        self.assertEqual(svc.sweep_results(now=T0), 0)  # and once removed, the old result file triggers nothing again
        self.assertEqual(DomainInfrastructure.objects.get(domain=domain).state, Infra.REMOVED)

    def test_sweep_ignores_results_of_unknown_attempts_for_domains_that_are_still_wanted(self):
        domain = self.domain()
        stray = {"v": 1, "op_id": str(uuid.uuid4()), "kind": "provision", "hostname": domain.hostname, "status": "succeeded", "steps": []}
        Path(self.tmp, "spool/results", f"{stray['op_id']}.json").write_text(json.dumps(stray))
        self.assertEqual(svc.sweep_results(now=T0), 0)
        self.assertFalse(Op.objects.filter(kind=Op.Kind.REMOVE).exists())

    def test_the_heartbeat_reflects_the_agent_and_cannot_be_older_than_the_lease(self):
        self.agent.run_once()
        self.assertTrue(edge_spool.agent_health(now=NOW + 10).alive)
        self.assertFalse(edge_spool.agent_health(now=NOW + 3600).alive)
