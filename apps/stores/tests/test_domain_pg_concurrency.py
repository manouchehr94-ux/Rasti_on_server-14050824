"""PostgreSQL-only evidence for Phase 1/2 concurrency and cross-process revocation (P1-R04, P1-R06, P1-R07).

Real threads with real transactions, and real separate worker PROCESSES that stay warm across a revocation.
Skipped (explicitly) on SQLite; executed in the ``security_pg`` CI tier (PostgreSQL 16).
"""

import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote

from django.contrib.auth import get_user_model
from django.db import IntegrityError, connection, connections, transaction
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from apps.stores.models import DomainOperation, DomainInfrastructure, Store, StoreDomain
from apps.stores.services import domain_provisioning_service as prov
from apps.stores.services import host_admission
from apps.stores.models import DomainActivationGrant
from apps.stores.services.domain_verification_service import DomainVerificationError, activate_custom_domain, request_custom_domain

V = StoreDomain.VerificationStatus
ROOT = Path(__file__).resolve().parents[3]

WORKER = r'''
import json, os, sys
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "shop_core.settings")
import django
django.setup()
from django.conf import settings
settings.RASTISI_DYNAMIC_HOST_ADMISSION_ENABLED = True
settings.ALLOWED_HOSTS = ["testserver"]
from django.core.exceptions import DisallowedHost
from django.http import HttpResponse
from django.test import RequestFactory
from apps.stores.middleware import DynamicHostAdmissionMiddleware

chain = DynamicHostAdmissionMiddleware(lambda r: HttpResponse(r.host_admission.store.slug))
print(json.dumps({"ready": os.getpid()}), flush=True)
for line in sys.stdin:
    host = line.strip()
    if not host:
        continue
    try:
        response = chain(RequestFactory().get("/", HTTP_HOST=host))
        out = {"host": host, "status": response.status_code, "body": response.content.decode()[:80]}
    except DisallowedHost:
        out = {"host": host, "status": 400, "body": ""}
    out["pid"] = os.getpid()
    print(json.dumps(out), flush=True)
'''


def _db_url():
    d = connection.settings_dict
    return "postgresql://%s:%s@%s:%s/%s" % (quote(d["USER"], safe=""), quote(d["PASSWORD"], safe=""), d["HOST"] or "127.0.0.1", d["PORT"] or "5432", d["NAME"])


def _custom(store, hostname, *, primary=False, ready=True, **extra):
    now = timezone.now()
    fields = dict(
        store=store, hostname=hostname, is_primary=primary, domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN,
        verification_status=V.VERIFIED, verified_at=now,
    )
    if ready:
        fields.update(
            routing_status=StoreDomain.RoutingStatus.CONNECTED, routing_checked_at=now,
            tls_status=StoreDomain.TlsStatus.READY, tls_checked_at=now, tls_certificate_expires_at=now + timedelta(days=30),
        )
    fields.update(extra)
    return StoreDomain.objects.create(**fields)


from .ownership_race import race as _run_threads


@unittest.skipUnless(connection.vendor == "postgresql", "needs PostgreSQL row locks / real concurrency")
class ConcurrentDomainOperationsTests(TransactionTestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="pg-owner", password="x-Strong-pass-1")
        self.stores = [Store.objects.create(name=f"PG {i}", slug=f"pg-store-{i}", status=Store.Status.ACTIVE) for i in range(4)]
        from apps.stores.models import StoreMembership

        for i, store in enumerate(self.stores):
            StoreMembership.objects.create(store=store, user=self.user, role=StoreMembership.Role.OWNER,
                                           status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now())
            StoreDomain.objects.create(
                store=store,
                hostname=f"pg-trial-{i}.rastisi.ir",
                is_primary=True,
                domain_type=StoreDomain.DomainType.GENERATED_TRIAL,
                verification_status=StoreDomain.VerificationStatus.VERIFIED,
                verified_at=timezone.now(),
            )

    def identity(self, d):
        DomainInfrastructure.objects.create(domain=d, dns_last_summary={"identity_check": {
            "ok": True, "store_id": d.store_id, "hostname": d.hostname, "edge_generation": 0,
            "checked_at": timezone.now().isoformat(), "cert_fingerprint": "ab"*32,
        }})

    def auth(self, store, domain):
        return DomainActivationGrant.objects.create(
            store=store, domain=domain, hostname=domain.hostname, actor=self.user, reference="otp_step_up", expires_at=timezone.now() + timedelta(minutes=10),
        )

    def test_only_one_store_wins_a_concurrent_claim_of_the_same_hostname(self):
        results = _run_threads([
            (lambda s=s: request_custom_domain(store=s, hostname="Race.Example.com.", actor=self.user)) for s in self.stores
        ])
        winners = [r for r in results if isinstance(r, StoreDomain)]
        losers = [r for r in results if isinstance(r, DomainVerificationError)]
        self.assertEqual((len(winners), len(losers)), (1, 3), results)
        self.assertEqual(StoreDomain.objects.filter(hostname="race.example.com").count(), 1)

    def test_concurrent_activation_of_two_domains_never_yields_two_primaries(self):
        store = self.stores[0]
        a, b = _custom(store, "a.example.com"), _custom(store, "b.example.com")
        for d in (a, b):
            self.identity(d)
        results = _run_threads([
            (lambda d=d: activate_custom_domain(store=store, domain=d, actor=self.user, grant=self.auth(store, d))) for d in (a, b)
        ])
        self.assertTrue(all(isinstance(r, (StoreDomain, DomainVerificationError)) for r in results), results)
        self.assertGreaterEqual(sum(isinstance(r, StoreDomain) for r in results), 1)
        self.assertEqual(StoreDomain.objects.filter(store=store, is_primary=True).count(), 1)
        self.assertEqual(StoreDomain.objects.filter(store=store, is_primary=True, retired_at__isnull=False).count(), 0)

    def test_activation_racing_retirement_never_produces_a_retired_primary_or_a_partial_state(self):
        outcomes = set()
        for round_no in range(12):
            store = self.stores[round_no % 4]
            StoreDomain.objects.filter(store=store, is_primary=True).update(is_primary=False)
            domain = _custom(store, f"race{round_no}.example.com")
            self.identity(domain)

            def retire(domain=domain):
                time.sleep(0.001 * (round_no % 4))
                return StoreDomain.objects.filter(pk=domain.pk).update(retired_at=timezone.now())

            results = _run_threads([
                lambda domain=domain, store=store: activate_custom_domain(
                    store=store, domain=domain, actor=self.user, grant=self.auth(store, domain)),
                retire,
            ])
            for r in results:
                self.assertIsInstance(r, (StoreDomain, int, DomainVerificationError, IntegrityError), r)
            final = StoreDomain.objects.get(pk=domain.pk)
            self.assertFalse(final.is_primary and final.retired_at is not None)
            outcomes.add((final.is_primary, final.retired_at is not None))
        self.assertTrue(outcomes <= {(True, False), (False, True), (False, False)}, outcomes)

    def test_concurrent_operation_requests_collapse_onto_one_operation(self):
        tmp = tempfile.mkdtemp(prefix="pg-spool-")
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        os.makedirs(f"{tmp}/pending")
        with override_settings(RASTISI_EDGE_SPOOL_DIR=tmp, RASTISI_CUSTOM_DOMAIN_A_TARGETS=("203.0.113.10",)):
            domain = _custom(self.stores[0], "prov.example.com")
            results = _run_threads([
                (lambda: prov.request_operation(domain=domain, kind=DomainOperation.Kind.PROVISION)) for _ in range(6)
            ])
            self.assertTrue(all(isinstance(r, tuple) for r in results), results)
            self.assertEqual({r[0].pk for r in results}, {results[0][0].pk})
            self.assertEqual(sum(1 for r in results if r[1]), 1)
            self.assertEqual(DomainOperation.objects.filter(domain=domain).count(), 1)

            dispatched = _run_threads([(lambda: prov.dispatch_due()) for _ in range(4)])
            self.assertTrue(all(isinstance(r, list) for r in dispatched), dispatched)
            self.assertEqual(sum(len(r) for r in dispatched), 1)
            self.assertEqual(os.listdir(f"{tmp}/pending").__len__(), 1)
            self.assertEqual(DomainOperation.objects.get(domain=domain).attempt, 1)


@unittest.skipUnless(connection.vendor == "postgresql", "needs PostgreSQL row locks / real concurrency")
class CrossProcessRevocationTests(TransactionTestCase):
    """Two warm, independent OS processes (stand-ins for Gunicorn workers) must see every revocation on the very next request."""

    def start_worker(self):
        env = dict(os.environ, DATABASE_URL=_db_url(), PYTHONUNBUFFERED="1")
        proc = subprocess.Popen([sys.executable, "-c", WORKER], cwd=ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(self._stop, proc)
        ready = proc.stdout.readline()
        if not ready:
            self.fail("worker failed to start: " + proc.stderr.read()[-2000:])
        self.assertIn("ready", json.loads(ready))
        return proc

    @staticmethod
    def _stop(proc):
        try:
            proc.stdin.close()
            proc.wait(timeout=15)
        except Exception:  # noqa: BLE001
            proc.kill()

    @staticmethod
    def ask(proc, host):
        proc.stdin.write(host + "\n")
        proc.stdin.flush()
        return json.loads(proc.stdout.readline())

    def test_suspension_retirement_reassignment_and_deletion_reach_warm_workers_immediately(self):
        a = Store.objects.create(name="Rev A", slug="rev-a", status=Store.Status.ACTIVE)
        b = Store.objects.create(name="Rev B", slug="rev-b", status=Store.Status.ACTIVE)
        domain = _custom(a, "rev.example.com", primary=True)
        w1, w2 = self.start_worker(), self.start_worker()
        self.assertNotEqual(self.ask(w1, "rev.example.com")["pid"], self.ask(w2, "rev.example.com")["pid"])

        def everywhere(expected_status, expected_body=None):
            for worker in (w1, w2):
                got = self.ask(worker, "rev.example.com")
                self.assertEqual(got["status"], expected_status, got)
                if expected_body is not None:
                    self.assertEqual(got["body"], expected_body, got)

        everywhere(200, "rev-a")
        Store.objects.filter(pk=a.pk).update(status=Store.Status.SUSPENDED)
        everywhere(400)
        Store.objects.filter(pk=a.pk).update(status=Store.Status.ACTIVE)
        everywhere(200, "rev-a")
        StoreDomain.objects.filter(pk=domain.pk).update(store=b)  # reassigned (signal-less write)
        everywhere(200, "rev-b")
        StoreDomain.objects.filter(pk=domain.pk).update(store=a)
        StoreDomain.objects.filter(pk=domain.pk).update(is_primary=False)
        everywhere(503)  # verified but no longer activated: neutral pre-activation response
        StoreDomain.objects.filter(pk=domain.pk).update(retired_at=timezone.now())
        everywhere(400)
        StoreDomain.objects.filter(pk=domain.pk).update(retired_at=None, is_primary=True)
        everywhere(200, "rev-a")
        domain.delete()
        everywhere(400)

    def test_unknown_host_and_new_domain_without_restart(self):
        a = Store.objects.create(name="New A", slug="new-a", status=Store.Status.ACTIVE)
        worker = self.start_worker()
        self.assertEqual(self.ask(worker, "later.example.com")["status"], 400)
        _custom(a, "later.example.com", primary=True)  # onboarded while the worker is running
        got = self.ask(worker, "later.example.com")
        self.assertEqual((got["status"], got["body"]), (200, "new-a"))


@unittest.skipUnless(connection.vendor == "postgresql", "needs PostgreSQL row locks / real concurrency")
class AdmissionCostMeasurementTests(TransactionTestCase):
    """Measure before optimising (P1-R04): admission cost with 1,000 domains on PostgreSQL. Numbers are printed for the CI log."""

    def test_lookup_cost_with_a_thousand_domains(self):
        stores = [Store.objects.create(name=f"M{i}", slug=f"meas-{i}", status=Store.Status.ACTIVE) for i in range(10)]
        now = timezone.now()
        StoreDomain.objects.bulk_create([
            StoreDomain(
                store=stores[i % 10], hostname=f"m{i}.example.com", domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN,
                verification_status=V.VERIFIED, verified_at=now, is_primary=(i < 10),
            ) for i in range(1000)
        ])
        samples = []
        for i in range(0, 1000, 5):
            started = time.perf_counter()
            decision = host_admission.evaluate(f"m{i}.example.com", statically_allowed=False)
            samples.append((time.perf_counter() - started) * 1000)
            self.assertIn(decision.outcome, (host_admission.FULL, host_admission.PRE_ACTIVATION))
        miss = []
        for i in range(100):
            started = time.perf_counter()
            self.assertEqual(host_admission.evaluate(f"nobody{i}.example.com", statically_allowed=False).outcome, host_admission.REJECT)
            miss.append((time.perf_counter() - started) * 1000)
        samples.sort()
        p95 = samples[int(len(samples) * 0.95)]
        print(f"\nADMISSION_COST domains=1000 hit_mean_ms={statistics.mean(samples):.3f} hit_p95_ms={p95:.3f} miss_mean_ms={statistics.mean(miss):.3f}")
        self.assertLess(p95, 50.0)
        with self.assertNumQueries(1):
            host_admission.evaluate("m3.example.com", statically_allowed=False)
        with self.assertNumQueries(0):
            host_admission.evaluate("rastisi.ir", statically_allowed=True)  # platform hosts never touch the database


@unittest.skipUnless(connection.vendor == "postgresql", "needs PostgreSQL row locks / real concurrency")
class AssistedWriteVersusCancellationTests(TransactionTestCase):
    """Cancellation is durably pending during I/O and terminal only after completion."""

    def setUp(self):
        from django.core.management import call_command

        from apps.stores.models import DomainAssistRequest, DomainInfrastructure
        from apps.stores.services import domain_assist_service as assist

        from django.core.management.sql import emit_post_migrate_signal

        # an earlier TransactionTestCase flushes the permission rows; recreate them exactly as ``migrate`` does
        emit_post_migrate_signal(0, False, "default")
        call_command("setup_domain_center_roles", stdout=open(os.devnull, "w"))
        User = get_user_model()
        self.customer = User.objects.create_user(username="pg-assist-customer", password="x-Strong-pass-1", is_staff=True)
        self.specialist = User.objects.create_user(username="pg-assist-specialist", password="x-Strong-pass-1", is_staff=True)
        from django.contrib.auth.models import Group

        self.specialist.groups.add(Group.objects.get(name="domain_support_specialist"))
        store = Store.objects.create(name="PG Assist", slug="pg-assist-store", status=Store.Status.ACTIVE)
        self.domain = StoreDomain.objects.create(
            store=store, hostname="pg-assist.example.com", domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN, verification_status=V.PENDING,
            verification_requested_at=timezone.now(), verification_token="0123456789abcdef0123456789abcdef")
        DomainInfrastructure.objects.create(domain=self.domain, dns_last_summary={"zone": "example.com"})
        with override_settings(RASTISI_CUSTOM_DOMAIN_A_TARGETS=("203.0.113.10",), RASTISI_CUSTOM_DOMAIN_CNAME_TARGET=""):
            self.req = assist.request_assist(domain=self.domain, actor=self.customer, method=DomainAssistRequest.Method.SCOPED_API, consent=True)
        self.req = assist.start(self.req, self.specialist)
        self.assist = assist

    @override_settings(RASTISI_CUSTOM_DOMAIN_A_TARGETS=("203.0.113.10",), RASTISI_CUSTOM_DOMAIN_CNAME_TARGET="")
    def test_provider_completion_vs_reclaim(self):
        from apps.stores.services import domain_verification_service as verification
        from apps.stores.services.dns_provider_adapters import DnsRecord
        from apps.stores.models import DomainAssistRequest

        other = Store.objects.create(name="Other", slug="other", status="active")
        domain = verification.request_custom_domain(store=self.domain.store, actor=self.customer, hostname="other.example.com")
        from apps.stores.models import StoreMembership
        StoreMembership.objects.create(store=other, user=self.customer, role="owner", status="active", accepted_at=timezone.now())
        challenge = verification.build_takeover_challenge(store=other, actor=self.customer, hostname=domain.hostname)
        DomainInfrastructure.objects.create(domain=domain, dns_last_summary={"zone": "example.com"})
        req = self.assist.request_assist(domain=domain, actor=self.customer, method=DomainAssistRequest.Method.SCOPED_API, consent=True)
        req = self.assist.start(req, self.specialist)
        barrier = threading.Barrier(2)

        def writer():
            rec = DnsRecord("A", domain.hostname, "203.0.113.10")
            with self.assist.guarded_write(req, self.specialist, "create", rec, zone="example.com") as written:
                self.assertFalse(connection.in_atomic_block)
                barrier.wait(timeout=10)
                written["record_id"] = "b" * 32

        def reclaim():
            barrier.wait(timeout=10)
            verification.claim_unverified_domain_with_proof(store=other, actor=self.customer, hostname=domain.hostname,
                token=challenge.token, challenge_id=challenge.challenge_id)

        results = _run_threads([writer, reclaim])
        self.assertIsNone(results[0])
        self.assertIsInstance(results[1], verification.DomainVerificationError)
        req.refresh_from_db()
        entry = req.completion_evidence["journal"][-1]
        self.assertEqual(entry["status"], "committed")
        self.assertEqual(entry["ownership_period_id"], domain.ownership_period.pk)
        self.assertEqual(StoreDomain.objects.get(hostname=domain.hostname).pk, domain.pk)

    def test_the_cancellation_waits_for_the_write_in_progress_and_nothing_starts_after_it(self):
        from apps.stores.services.dns_provider_adapters import DnsRecord

        inside, release = threading.Event(), threading.Event()
        pending = threading.Event()

        def writer():
            try:
                with override_settings(RASTISI_CUSTOM_DOMAIN_A_TARGETS=("203.0.113.10",), RASTISI_CUSTOM_DOMAIN_CNAME_TARGET=""):
                    with self.assist.guarded_write(self.req, self.specialist, "create", DnsRecord("A", "pg-assist.example.com", "203.0.113.10"), zone="example.com") as written:
                        inside.set()
                        release.wait(timeout=30)
                        written["record_id"] = "a" * 32
                        self.assertTrue(release.is_set())
                return "written"
            finally:
                connections.close_all()

        def canceller():
            try:
                assert inside.wait(timeout=30)
                result = self.assist.cancel(self.req, self.customer)
                self.assertIn("cancellation_pending", result.completion_evidence)
                self.assertNotEqual(result.status, "cancelled")
                pending.set()
                return "cancelled"
            finally:
                connections.close_all()

        results = []
        threads = [threading.Thread(target=lambda: results.append(writer())), threading.Thread(target=lambda: results.append(canceller()))]
        [t.start() for t in threads]
        assert inside.wait(timeout=30)
        self.assertTrue(pending.wait(timeout=15))
        self.req.refresh_from_db()
        self.assertNotEqual(self.req.status, "cancelled")
        self.assertEqual(self.req.completion_evidence["journal"][-1]["status"], "in_flight")
        with self.assertRaises(self.assist.ScopeViolation):
            with self.assist.guarded_write(self.req, self.specialist, "create", DnsRecord(
                    "A", self.domain.hostname, "203.0.113.10"), zone="example.com"):
                self.fail("pending cancellation must block new external I/O")
        release.set()
        [t.join(timeout=60) for t in threads]
        self.assertEqual(sorted(results), ["cancelled", "written"])
        self.assertTrue(pending.is_set())
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, "cancelled")
        self.assertEqual([w["operation"] for w in self.req.completion_evidence["writes"]], ["create"])
        with self.assertRaises(self.assist.ScopeViolation):
            with self.assist.guarded_write(self.req, self.specialist, "create", DnsRecord("A", "pg-assist.example.com", "203.0.113.10"), zone="example.com"):
                pass


@unittest.skipUnless(connection.vendor == "postgresql", "needs PostgreSQL row locks / real concurrency")
class GlobalLockOrderPgBarrierTests(TransactionTestCase):
    """R03: barrier-synchronized PostgreSQL concurrency tests proving zero deadlocks under global lock order:
    StoreDomain -> DomainInfrastructure -> DomainOperation -> DomainAssistRequest."""

    def setUp(self):
        spool = self.enterContext(tempfile.TemporaryDirectory())
        Path(spool, "pending").mkdir()
        Path(spool, "fence").mkdir()
        self.enterContext(override_settings(RASTISI_EDGE_SPOOL_DIR=spool,
            RASTISI_CUSTOM_DOMAIN_A_TARGETS=("203.0.113.10",), RASTISI_CUSTOM_DOMAIN_CNAME_TARGET=""))

    def _make_verified_domain(self, slug: str, hostname: str):
        store = Store.objects.create(name=f"PG {slug}", slug=slug, status=Store.Status.ACTIVE)
        domain = _custom(store, hostname, primary=False)
        StoreDomain.objects.create(
            store=store, hostname=f"{slug}.rastisi.ir",
            domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN,
            verification_status=V.VERIFIED, verified_at=timezone.now(), is_primary=True,
        )
        DomainInfrastructure.objects.get_or_create(domain=domain)
        return store, domain

    def test_01_disconnect_vs_dispatch_no_deadlock(self):
        from apps.stores.services import domain_center_service as center
        from apps.stores.services import domain_provisioning_service as prov

        _, domain = self._make_verified_domain("pg-r03-1", "pg-r03-1.example.com")
        prov.request_operation(domain=domain, kind=DomainOperation.Kind.PROVISION)
        barrier = threading.Barrier(2)

        def run_disconnect():
            barrier.wait(timeout=10)
            return center._disconnect_domain_core(domain, None, audit_source="test")

        def run_dispatch():
            barrier.wait(timeout=10)
            return prov.dispatch_due()

        results = _run_threads([run_disconnect, run_dispatch])
        self.assertFalse(any(isinstance(r, Exception) for r in results), results)

    def test_02_restore_vs_monitoring_no_deadlock(self):
        from apps.stores.services import domain_center_service as center
        from apps.stores.services import domain_monitor_service as monitor

        _, domain = self._make_verified_domain("pg-r03-2", "pg-r03-2.example.com")
        DomainInfrastructure.objects.filter(domain=domain).update(
            state=DomainInfrastructure.State.CERTIFICATE_READY,
            suspended_at=timezone.now(),
            suspension_reason="operator",
        )
        barrier = threading.Barrier(2)

        def run_restore():
            barrier.wait(timeout=10)
            with patch("apps.stores.services.domain_center_service.require", return_value=None):
                return center.restore(domain, None)

        def run_start_mon():
            barrier.wait(timeout=10)
            return monitor.start_monitoring(domain)

        results = _run_threads([run_restore, run_start_mon])
        self.assertFalse(any(isinstance(r, Exception) for r in results), results)

    def test_03_request_operation_vs_dispatch_no_deadlock(self):
        from apps.stores.services import domain_provisioning_service as prov

        _, domain = self._make_verified_domain("pg-r03-3", "pg-r03-3.example.com")
        barrier = threading.Barrier(2)

        def run_req():
            barrier.wait(timeout=10)
            return prov.request_operation(domain=domain, kind=DomainOperation.Kind.PROVISION)

        def run_disp():
            barrier.wait(timeout=10)
            return prov.dispatch_due()

        results = _run_threads([run_req, run_disp])
        self.assertFalse(any(isinstance(r, Exception) for r in results), results)

    def test_04_assist_write_vs_cancel_pending_state(self):
        from django.contrib.auth import get_user_model
        from apps.stores.models import DomainAssistRequest
        from apps.stores.services import dns_provider_adapters as dpa
        from apps.stores.services import domain_assist_service as assist

        User = get_user_model()
        support = User.objects.create_user(username="pg_r03_sup", password="x", is_staff=True, is_superuser=True)
        store, domain = self._make_verified_domain("pg-r03-4", "pg-r03-4.example.com")
        DomainInfrastructure.objects.filter(domain=domain).update(dns_last_summary={"zone": "example.com"})
        req = DomainAssistRequest.objects.create(
            store=store, domain=domain, hostname=domain.hostname,
            consented_at=timezone.now(), method=DomainAssistRequest.Method.SCOPED_API,
            status=DomainAssistRequest.Status.IN_PROGRESS,
            assigned_to=support, approved_zone="example.com",
            scope=[{"type": "A", "name": domain.hostname}],
            expires_at=timezone.now() + timezone.timedelta(hours=24),
        )
        entered = threading.Event()
        release = threading.Event()
        rec = dpa.DnsRecord("A", domain.hostname, "203.0.113.10")

        def run_write():
            with assist.guarded_write(req, support, "create", rec, zone="example.com", plan_hash="pg-r03") as written:
                entered.set()
                release.wait(timeout=10)
                written["record_id"] = "r-pg-1"

        def run_cancel():
            entered.wait(timeout=10)
            res = assist.cancel(req, support, by_customer=True)
            release.set()
            return res

        results = _run_threads([run_write, run_cancel])
        self.assertFalse(any(isinstance(r, Exception) for r in results), results)
        req.refresh_from_db()
        self.assertEqual(req.status, DomainAssistRequest.Status.CANCELLED)

    def test_05_concurrent_cleanup_and_reconnect_no_deadlock(self):
        from apps.stores.services import domain_center_service as center

        store, domain = self._make_verified_domain("pg-r03-5", "pg-r03-5.example.com")
        DomainInfrastructure.objects.filter(domain=domain).update(
            state=DomainInfrastructure.State.CERTIFICATE_READY,
            edge_generation=5,
            suspended_at=timezone.now(),
            suspension_reason="disconnected",
            dns_last_summary={"zone": "example.com", "pending_edge_cleanup": {"edge_generation": 5, "status": "pending_enqueue"}},
        )
        barrier = threading.Barrier(2)

        def run_cleanup():
            barrier.wait(timeout=10)
            return center.process_pending_edge_cleanups()

        def run_reconnect():
            barrier.wait(timeout=10)
            try:
                with patch.object(center, "require"):
                    return center.reconnect(domain, None)
            except center.ActionError as exc:
                return type(exc).__name__

        results = _run_threads([run_cleanup, run_reconnect])
        self.assertFalse(any(isinstance(r, BaseException) for r in results), results)
        self.assertEqual(results[1], "ActionError")


@unittest.skipUnless(connection.vendor == "postgresql", "Requires PostgreSQL (SQLSTATE and database triggers)")
class OwnershipSqlTests(TransactionTestCase):
    def test_postgres_raw_writes_preserve_identity_and_history(self):
        shop = Store.objects.create(name="sql", slug="sql", admin_subdomain="sql", status="active")
        domain = request_custom_domain(store=shop, hostname="sql.example.com", actor=None)
        period = domain.ownership_period
        with connection.cursor() as cursor:
            for stmt, value in [
                ("INSERT INTO stores_domainregistry(created_at,updated_at,hostname,generation,edge_floor) "
                 "VALUES(now(),now(),%s,0,0)", "SQL.example.com."),
                ("UPDATE stores_domainregistry SET generation=generation+1 WHERE hostname=%s", domain.hostname),
                ("UPDATE stores_domainregistry SET generation=0 WHERE hostname=%s", domain.hostname),
                ("DELETE FROM stores_domainregistry WHERE hostname=%s", domain.hostname),
                ("UPDATE stores_storedomain SET released_at=now() WHERE id=%s", domain.pk),
                ("UPDATE stores_domainownershipperiod SET verified_at=now() WHERE id=%s", period.pk),
                ("UPDATE stores_domainownershipevent SET actor_id=999 WHERE period_id=%s", period.pk),
                ("DELETE FROM stores_domainownershipevent WHERE period_id=%s", period.pk),
            ]:
                with self.subTest(sql=stmt), self.assertRaises(IntegrityError) as error, transaction.atomic():
                    cursor.execute(stmt, [value])
                self.assertEqual(error.exception.__cause__.diag.sqlstate, "23514")
        self.assertTrue(period.events.exists())
