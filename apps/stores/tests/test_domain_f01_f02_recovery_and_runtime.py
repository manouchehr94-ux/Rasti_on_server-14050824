"""F01 (DNS recovery lifecycle) and F02 (production-capable provider runtime boundary) regression tests.

Covers all 16 required F01 scenarios (including PostgreSQL concurrent worker execution) and all F02
fail-closed runtime provider registration, request-bound credential resolution, expiry/revocation,
least-privilege, and Cloudflare local-fake end-to-end checks.
"""

from __future__ import annotations

from apps.stores.services.cloudflare_adapter import CloudflareAdapter

import io
import json
import tempfile
import threading
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.db import connection, connections
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from apps.stores.models import (
    DomainActivationGrant,
    DomainAssistRequest,
    DomainInfrastructure,
    Store,
    StoreDomain,
    StoreMembership,
)
from apps.stores.services import cloudflare_adapter as cf
from apps.stores.services import domain_assist_service as assist
from apps.stores.services import domain_center_service as center
from apps.stores.services import domain_provider_connection as conn
from apps.stores.services import domain_verification_service as dvs
from apps.stores.services.dns_provider_adapters import AdapterError, DnsRecord, SupportLevel

User = get_user_model()
V = StoreDomain.VerificationStatus


def _valid_cf_verification(today: date | None = None, *, adapter_version: str = "1.0") -> dict:
    ref = today or date.today()
    return {
        "provider": "cloudflare",
        "verified_on": (ref - timedelta(days=1)).isoformat(),
        "valid_until": (ref + timedelta(days=90)).isoformat(),
        "adapter_version": adapter_version,
        "zone": "cf-test-zone.example",
        "reviewer": "independent-qa",
        "evidence_reference": "docs/domains/CLOUDFLARE_VERIFICATION_PROCEDURE.md#test-run",
        "all_passed": True,
        "revoke_access_ok": True,
        "status": "passed",
        "leftovers": [],
        "dry_run": False,
        "checks_passed": sorted(conn.REQUIRED_VERIFICATION_CHECKS),
    }


class _FakeCloudflareTransport:
    """In-memory Cloudflare REST API v4 fake for deterministic F01/F02 tests (never hits real internet)."""

    def __init__(self, zone: str = "shop-test.ir", initial_records: list[dict] | None = None):
        self.zone = zone
        self.zone_id = "a" * 32
        self.records: list[dict] = list(initial_records or [])
        self._next_id = 1
        self.fail_post_after_apply = False
        self.fail_post_before_apply = False
        self.duplicate_list = False
        self.contradictory_id_name = False
        self.requests: list[tuple[str, str]] = []

    def _rec_id(self) -> str:
        rid = f"{self._next_id:032x}"
        self._next_id += 1
        return rid

    def request(self, method: str, path: str, headers: dict, body: bytes | None):
        self.requests.append((method, path))
        if method == "GET" and path.startswith("/client/v4/zones?"):
            if f"name={self.zone}" in path:
                payload = {"success": True, "result": [{"id": self.zone_id, "name": self.zone}]}
            else:
                payload = {"success": True, "result": []}
            return 200, {}, json.dumps(payload).encode()

        if method == "GET" and f"/zones/{self.zone_id}/dns_records" in path and "?" in path:
            recs = list(self.records)
            if self.duplicate_list and recs:
                recs = recs + [dict(recs[0])]
            if self.contradictory_id_name and recs:
                bad = dict(recs[0])
                bad["name"] = "wrong-host." + self.zone
                recs = [bad]
            payload = {
                "success": True,
                "result": recs,
                "result_info": {"page": 1, "per_page": 100, "total_pages": 1, "count": len(recs), "total_count": len(recs)},
            }
            return 200, {}, json.dumps(payload).encode()

        if method == "POST" and path.endswith(f"/zones/{self.zone_id}/dns_records"):
            if self.fail_post_before_apply:
                raise AdapterError("outage", "simulated network timeout before provider mutation")
            data = json.loads((body or b"{}").decode())
            rec = {
                "id": self._rec_id(),
                "type": data["type"],
                "name": data["name"],
                "content": data["content"],
                "ttl": data.get("ttl", 300),
                "proxied": data.get("proxied", False),
                "comment": data.get("comment"),
            }
            self.records.append(rec)
            if self.fail_post_after_apply:
                raise AdapterError("outage", "simulated connection reset after provider commit")
            return 200, {}, json.dumps({"success": True, "result": rec}).encode()

        return 404, {}, json.dumps({"success": False, "errors": [{"code": 404, "message": "not found"}]}).encode()


@override_settings(
    RASTISI_CUSTOM_DOMAIN_A_TARGETS=["198.51.100.10"],
    RASTISI_CUSTOM_DOMAIN_AAAA_TARGETS=[],
    RASTISI_CUSTOM_DOMAIN_CNAME_TARGET="",
    RASTISI_DNS_PROVIDER_RUNTIME={},
)
class F01RecoveryLifecycleTests(TestCase):
    """Covers F01 scenarios 1–12 and 14–16 on isolated DB."""

    def setUp(self):
        self.owner = User.objects.create_user(username="f01_owner", password="pw")
        self.other_owner = User.objects.create_user(username="f01_other_owner", password="pw")
        self.specialist = User.objects.create_user(username="f01_spec", password="pw", is_staff=True)
        self.supervisor = User.objects.create_user(username="f01_sup", password="pw", is_staff=True, is_superuser=True)
        call_command("setup_domain_center_roles"); self.specialist.groups.add(Group.objects.get(name="domain_support_specialist"))

        self.store = Store.objects.create(name="F01 Store", slug="f01-store", status=Store.Status.ACTIVE)
        StoreMembership.objects.create(store=self.store, user=self.owner, role=StoreMembership.Role.OWNER, status="active", accepted_at=timezone.now())
        self.other_store = Store.objects.create(name="F01 Other", slug="f01-other", status=Store.Status.ACTIVE)
        StoreMembership.objects.create(store=self.other_store, user=self.other_owner, role=StoreMembership.Role.OWNER, status="active", accepted_at=timezone.now())

        self.platform_domain = StoreDomain.objects.create(
            store=self.store, hostname="f01-store.rastisi.ir", domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN,
            is_primary=True, verification_status=V.VERIFIED, verified_at=timezone.now(),
        )
        self.domain = dvs.request_custom_domain(store=self.store, hostname="shop-test.ir", actor=self.owner)
        dvs.begin_dns_verification(domain=self.domain, actor=self.owner)
        self.domain.refresh_from_db()
        DomainInfrastructure.objects.update_or_create(
            domain=self.domain,
            defaults={"dns_last_summary": {"zone": "shop-test.ir"}},
        )
        self.req = assist.request_assist(
            domain=self.domain, actor=self.owner, method=DomainAssistRequest.Method.SCOPED_API, consent=True,
        )
        assist.assign(self.req, self.supervisor, self.specialist)
        assist.start(self.req, self.specialist)
        self.req.refresh_from_db()

        self.transport = _FakeCloudflareTransport(zone="shop-test.ir")
        self.cred_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.cred_dir.cleanup)
        self.addCleanup(self._cleanup_runtime)
        self._write_cred(self.req, scope="scoped_write")
        res = conn.configure_runtime_providers(
            {
                "cloudflare": {
                    "enabled": True,
                    "verification": _valid_cf_verification(),
                    "credential_dir": self.cred_dir.name,
                    "transport_factory": lambda: self.transport,
                }
            },
            reset=True,
        )
        self.assertTrue(res["cloudflare"]["enabled"])

    def _cleanup_runtime(self):
        conn.configure_runtime_providers({}, reset=True)

    def _write_cred(self, req, *, scope="scoped_write", expires_delta=timedelta(hours=2), revoked=False,
                    account_wide=False, zone=None, store_id=None, domain_id=None):
        import os as _os
        _os.chmod(self.cred_dir.name, 0o700)
        now = timezone.now()
        perms = ["zone:dns:read"] if scope == "read_only" else ["zone:dns:read", "zone:dns:edit"]
        payload = {
            "request_id": str(req.request_id),
            "store_id": store_id if store_id is not None else req.store_id,
            "domain_id": domain_id if domain_id is not None else req.domain_id,
            "provider": "cloudflare",
            "approved_zone": zone if zone is not None else req.approved_zone,
            "scope": scope,
            "account_wide": account_wide,
            "revoked": revoked,
            "issued_by": "rastisi-test-issuer",
            "issued_at": (now - timedelta(minutes=2)).isoformat(),
            "scope_verified_via": "provider_api_verify",
            "scope_verified_at": (now - timedelta(minutes=1)).isoformat(),
            "scope_verified_by": "cloudflare-token-verify-test",
            "token_permissions": perms,
            "expires_at": (now + expires_delta).isoformat(),
            "token": "cf_test_scoped_token_1234567890abcdef",
        }
        p = Path(self.cred_dir.name, f"{req.request_id}.json")
        p.write_text(json.dumps(payload), encoding="utf-8")
        _os.chmod(p, 0o600)

    def _record_a(self) -> DnsRecord:
        return DnsRecord("A", "shop-test.ir", "198.51.100.10", ttl=300, proxied=False)

    def _simulate_worker_crash_in_flight(self, *, lease_expired: bool = True) -> dict:
        """Persist an in_flight journal entry as if the worker process died mid-HTTP before Phase 3."""
        rec = self._record_a()
        started = timezone.now() - timedelta(seconds=assist.IN_FLIGHT_LEASE_SECONDS + 30 if lease_expired else 10)
        try:
            with assist.guarded_write(
                self.req, self.specialist, "create", rec, zone="shop-test.ir", now=started, journal_provider="cloudflare",
            ):
                # Simulate hard crash (SIGKILL): bypass Phase 3 by mutating nothing further via BaseException?
                # No: guarded_write catches BaseException, so we snapshot the DB row right here and restore it!
                self.req.refresh_from_db()
                crashed_ev = json.loads(json.dumps(self.req.completion_evidence))
                raise RuntimeError("abort_after_snapshot")
        except RuntimeError:
            pass
        # Restore exact pre-Phase-3 in_flight state (exact SIGKILL equivalence)
        DomainAssistRequest.objects.filter(pk=self.req.pk).update(completion_evidence=crashed_ev)
        self.req.refresh_from_db()
        return self.req.completion_evidence["journal"][-1]

    # 1, 4, 5: Worker crash during provider mutation + lease expiry + automatic scheduled recovery
    def test_01_worker_crash_lease_expiry_and_scheduled_process_domain_edge_recovery(self):
        entry = self._simulate_worker_crash_in_flight(lease_expired=True)
        self.assertEqual(entry["status"], "in_flight")
        self.assertTrue(assist.has_unresolved_writes_for_domain(self.domain))

        out = io.StringIO()
        call_command("process_domain_edge", stdout=out)
        report = json.loads(out.getvalue())
        self.assertEqual(report["assist_abandoned_swept"], 1)

        self.req.refresh_from_db()
        j = self.req.completion_evidence["journal"][-1]
        self.assertEqual(j["status"], "ambiguous")
        self.assertEqual(j["abandoned_reason"], "lease_expired")
        self.assertTrue(j.get("marked_ambiguous_at"))

        # Subsequent tick is idempotent and does not re-sweep
        out2 = io.StringIO()
        call_command("process_domain_edge", stdout=out2)
        self.assertEqual(json.loads(out2.getvalue())["assist_abandoned_swept"], 0)

    # 2: Provider success with lost response -> ambiguous -> readback proves committed
    def test_02_provider_success_with_lost_response_reconciles_committed(self):
        self.transport.fail_post_after_apply = True
        rec = self._record_a()
        adapter = conn._resolve_adapter(self.req, "cloudflare")
        adapter.write_guard = conn.guard_for(self.req, self.specialist, "shop-test.ir", journal_provider="cloudflare")
        with self.assertRaises(AdapterError):
            adapter.create_record("shop-test.ir", rec)

        self.req.refresh_from_db()
        entry = self.req.completion_evidence["journal"][-1]
        self.assertEqual(entry["status"], "ambiguous")
        self.assertEqual(len(self.transport.records), 1)

        # Provider mutation must NOT be blindly repeated while ambiguous
        with self.assertRaises(AdapterError):
            adapter.create_record("shop-test.ir", rec)

        # Authoritative readback resolves as committed and binds the provider record ID
        resolved = conn.reconcile_from_provider(
            self.req, self.specialist, entry["idempotency_key"],
            resolution="committed", note="verified live A record",
        )
        self.assertEqual(resolved["status"], "committed")
        self.assertEqual(resolved["provider_record_id"], self.transport.records[0]["id"])
        self.assertFalse(assist.has_unresolved_writes_for_domain(self.domain))

    # 3: Provider timeout before mutation -> ambiguous -> readback proves absent (failed)
    def test_03_provider_timeout_before_mutation_reconciles_failed(self):
        self.transport.fail_post_before_apply = True
        rec = self._record_a()
        adapter = conn._resolve_adapter(self.req, "cloudflare")
        adapter.write_guard = conn.guard_for(self.req, self.specialist, "shop-test.ir", journal_provider="cloudflare")
        with self.assertRaises(AdapterError):
            adapter.create_record("shop-test.ir", rec)

        self.req.refresh_from_db()
        entry = self.req.completion_evidence["journal"][-1]
        self.assertEqual(entry["status"], "ambiguous")
        self.assertEqual(len(self.transport.records), 0)

        resolved = conn.reconcile_from_provider(
            self.req, self.specialist, entry["idempotency_key"],
            resolution="failed", note="confirmed record absent in zone",
        )
        self.assertEqual(resolved["status"], "failed")
        self.assertFalse(assist.has_unresolved_writes_for_domain(self.domain))

    # 6: Cancellation during an in-flight write is finalized cleanly when lease expires or worker fails
    def test_04_cancellation_during_in_flight_finalized_on_sweep(self):
        self._simulate_worker_crash_in_flight(lease_expired=True)
        assist.cancel(self.req, self.owner, by_customer=True)
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, DomainAssistRequest.Status.IN_PROGRESS)
        self.assertIn("cancellation_pending", self.req.completion_evidence)

        # Scheduled worker sweeps expired lease AND finalizes pending cancellation
        swept = assist.sweep_abandoned_in_flight()
        self.assertEqual(swept, 1)
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, DomainAssistRequest.Status.CANCELLED)
        self.assertEqual(self.req.completion_evidence["journal"][-1]["status"], "ambiguous")

    # 7, 8, 9, 15, 16: Expired request with ambiguous op -> reject without grant -> fresh read-only consent ->
    # never reactivates writes -> authoritative reconciliation -> eventual activation succeeds!
    def test_05_expired_request_historical_recovery_and_eventual_activation(self):
        self.transport.fail_post_after_apply = True
        rec = self._record_a()
        adapter = conn._resolve_adapter(self.req, "cloudflare")
        adapter.write_guard = conn.guard_for(self.req, self.specialist, "shop-test.ir", journal_provider="cloudflare")
        with self.assertRaises(AdapterError):
            adapter.create_record("shop-test.ir", rec)

        # Expire the request via expire_due
        DomainAssistRequest.objects.filter(pk=self.req.pk).update(expires_at=timezone.now() - timedelta(minutes=5))
        expired_count = assist.expire_due()
        self.assertEqual(expired_count, 1)
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, DomainAssistRequest.Status.EXPIRED)
        entry = self.req.completion_evidence["journal"][-1]
        key = entry["idempotency_key"]

        # 9: Rejected without fresh read-only consent
        with self.assertRaises(conn.ProviderUnavailable):
            conn.reconcile_from_provider(self.req, self.specialist, key, resolution="committed", note="no grant")

        # Manual operator attestation NEVER unblocks activation
        assist.attest_journal_entry(self.req, self.specialist, key, "manual note only")
        self.assertTrue(assist.has_unresolved_writes_for_domain(self.domain))

        # 8: Owner issues fresh read-only consent (non-owner rejected!)
        with self.assertRaises(assist.AssistError):
            assist.authorize_historical_reconciliation(self.req, self.specialist, key)
        grant = assist.authorize_historical_reconciliation(self.req, self.owner, key, ttl_minutes=30)
        self.assertEqual(grant["mode"], "read_only_reconciliation")
        self.assertEqual(grant["historical_request_id"], self.req.pk)
        self.assertEqual(grant["attempt_id"], entry["attempt_id"])
        self.assertEqual(grant["approved_zone"], "shop-test.ir")

        # 15: Historical write authorization is NEVER reactivated by recovery grant!
        self.req.refresh_from_db()
        self.assertEqual(self.req.status, DomainAssistRequest.Status.EXPIRED)
        with self.assertRaises(assist.ScopeViolation):
            with assist.guarded_write(self.req, self.specialist, "create", rec, zone="shop-test.ir", journal_provider="cloudflare"):
                pass

        # Read-only credential is sufficient for historical reconciliation!
        self._write_cred(self.req, scope="read_only")

        # Expired grant is rejected!
        future = timezone.now() + timedelta(minutes=45)
        with self.assertRaises(conn.ProviderUnavailable):
            conn.reconcile_from_provider(self.req, self.specialist, key, resolution="committed", note="expired grant", now=future)

        # Valid read-only recovery succeeds!
        resolved = conn.reconcile_from_provider(
            self.req, self.specialist, key,
            resolution="committed", note="reconciled with owner read-only grant",
            recovery_grant_id=grant["grant_id"],
        )
        self.assertEqual(resolved["status"], "committed")
        self.assertEqual(resolved["reconciled_via_recovery_grant"], grant["grant_id"])
        self.assertFalse(assist.has_unresolved_writes_for_domain(self.domain))

        # 16: Eventual legitimate activation now succeeds!
        now = timezone.now()
        StoreDomain.objects.filter(pk=self.domain.pk).update(
            verification_status=V.VERIFIED, verified_at=now,
            routing_status=StoreDomain.RoutingStatus.CONNECTED, routing_checked_at=now,
            tls_status=StoreDomain.TlsStatus.READY, tls_checked_at=now,
            tls_certificate_expires_at=now + timedelta(days=60),
        )
        DomainInfrastructure.objects.update_or_create(
            domain=self.domain,
            defaults={
                "store": self.store,
                "state": DomainInfrastructure.State.CERTIFICATE_READY,
                "health_state": "healthy",
                "edge_generation": 1,
                "certificate_not_after": now + timedelta(days=60),
                "certificate_fingerprint_sha256": "f" * 64,
                "dns_last_summary": {
                    "identity_check": {
                        "ok": True,
                        "store_id": self.store.pk,
                        "hostname": self.domain.hostname,
                        "edge_generation": 1,
                        "cert_fingerprint": "f" * 64,
                        "checked_at": now.isoformat(),
                    },
                },
            },
        )
        self.domain.refresh_from_db()
        grant_act = DomainActivationGrant.objects.create(
            store=self.store, domain=self.domain, period=self.domain.ownership_period,
            hostname=self.domain.hostname, actor=self.owner,
            reference=dvs.GRANT_REFERENCE_OTP,
            expires_at=now + timedelta(minutes=10),
        )
        activated = dvs.activate_custom_domain(store=self.store, domain=self.domain, actor=self.owner, grant=grant_act)
        self.assertTrue(activated.is_primary)

    # 10: Independent provider record modification rejected + safe escalation keeps activation blocked
    def test_06_independent_modification_rejected_and_safe_escalation(self):
        self.transport.fail_post_after_apply = True
        rec = self._record_a()
        adapter = conn._resolve_adapter(self.req, "cloudflare")
        adapter.write_guard = conn.guard_for(self.req, self.specialist, "shop-test.ir", journal_provider="cloudflare")
        with self.assertRaises(AdapterError):
            adapter.create_record("shop-test.ir", rec)

        # Independent edit changes TTL or value in provider
        self.transport.records[0]["ttl"] = 120
        self.req.refresh_from_db()
        key = self.req.completion_evidence["journal"][-1]["idempotency_key"]

        with self.assertRaises(assist.AssistError):
            conn.reconcile_from_provider(self.req, self.specialist, key, resolution="committed", note="ttl drifted")

        esc = assist.escalate_unresolved_operation(self.req, self.specialist, key, "independent TTL change detected")
        self.assertEqual(esc["status"], "escalated")
        self.assertTrue(assist.has_unresolved_writes_for_domain(self.domain))

    # 11: Duplicate or contradictory provider responses rejected
    def test_07_duplicate_and_contradictory_provider_responses_rejected(self):
        self.transport.fail_post_after_apply = True
        rec = self._record_a()
        adapter = conn._resolve_adapter(self.req, "cloudflare")
        adapter.write_guard = conn.guard_for(self.req, self.specialist, "shop-test.ir", journal_provider="cloudflare")
        with self.assertRaises(AdapterError):
            adapter.create_record("shop-test.ir", rec)

        self.req.refresh_from_db()
        key = self.req.completion_evidence["journal"][-1]["idempotency_key"]

        self.transport.duplicate_list = True
        with self.assertRaises(conn.ProviderUnavailable):
            conn.reconcile_from_provider(self.req, self.specialist, key, resolution="committed", note="dup")

        self.transport.duplicate_list = False
        self.transport.contradictory_id_name = True
        # Attach known provider_record_id to test contradictory id/name
        ev = dict(self.req.completion_evidence)
        ev["journal"][-1]["provider_record_id"] = self.transport.records[0]["id"]
        DomainAssistRequest.objects.filter(pk=self.req.pk).update(completion_evidence=ev)
        self.req.refresh_from_db()
        with self.assertRaises(conn.ProviderUnavailable):
            conn.reconcile_from_provider(self.req, self.specialist, key, resolution="committed", note="contradictory")

    # 12: Late worker result (both success and exception) cannot overwrite newer swept state
    def test_08_late_worker_result_cannot_overwrite_swept_state(self):
        rec = self._record_a()
        past = timezone.now() - timedelta(seconds=assist.IN_FLIGHT_LEASE_SECONDS + 30)
        with assist.guarded_write(self.req, self.specialist, "create", rec, zone="shop-test.ir", now=past, journal_provider="cloudflare") as written:
            # While this worker is stuck in Phase 2, the sweeper runs and transitions it to ambiguous!
            self.assertEqual(assist.sweep_abandoned_in_flight(self.req), 1)
            written["record_id"] = "late-id-123"
        self.req.refresh_from_db()
        entry = self.req.completion_evidence["journal"][-1]
        self.assertEqual(entry["status"], "ambiguous")
        self.assertEqual(entry["abandoned_reason"], "lease_expired")
        self.assertEqual(entry["provider_record_id"], "")  # late result did NOT overwrite

    # 14: Cross-tenant and cross-zone rejection
    def test_09_cross_tenant_and_cross_zone_rejected(self):
        self._simulate_worker_crash_in_flight(lease_expired=True)
        assist.sweep_abandoned_in_flight(self.req)
        self.req.refresh_from_db()
        key = self.req.completion_evidence["journal"][-1]["idempotency_key"]

        # Other store's owner cannot authorize recovery
        with self.assertRaises(assist.AssistError):
            assist.authorize_historical_reconciliation(self.req, self.other_owner, key)

        # Credential bound to another store or another zone is rejected
        self._write_cred(self.req, store_id=self.other_store.pk)
        with self.assertRaises(conn.ProviderUnavailable):
            conn._resolve_adapter(self.req, "cloudflare", read_only=True)

        self._write_cred(self.req, zone="other-zone.ir")
        with self.assertRaises(conn.ProviderUnavailable):
            conn._resolve_adapter(self.req, "cloudflare", read_only=True)


@override_settings(
    RASTISI_CUSTOM_DOMAIN_A_TARGETS=["198.51.100.10"],
    RASTISI_CUSTOM_DOMAIN_AAAA_TARGETS=[],
    RASTISI_CUSTOM_DOMAIN_CNAME_TARGET="",
)
class F02RuntimeProviderBoundaryTests(TestCase):
    """Verifies fail-closed runtime provider configuration, version matching, credential security & revocation."""

    def setUp(self):
        self.addCleanup(lambda: conn.configure_runtime_providers({}, reset=True))
        self.owner = User.objects.create_user(username="f02_owner", password="pw")
        self.store = Store.objects.create(name="F02 Store", slug="f02-store", status=Store.Status.ACTIVE)
        StoreMembership.objects.create(store=self.store, user=self.owner, role=StoreMembership.Role.OWNER, status="active", accepted_at=timezone.now())
        self.domain = dvs.request_custom_domain(store=self.store, hostname="f02-shop.ir", actor=self.owner)
        DomainInfrastructure.objects.update_or_create(domain=self.domain, defaults={"dns_last_summary": {"zone": "f02-shop.ir"}})
        self.req = assist.request_assist(domain=self.domain, actor=self.owner, method=DomainAssistRequest.Method.SCOPED_API, consent=True)

    def test_fail_closed_defaults_and_rejects_unverified_or_global_tokens(self):
        conn.configure_runtime_providers({}, reset=True)
        self.assertFalse(conn.automation_available("cloudflare"))
        self.assertEqual(conn.REQUEST_ADAPTERS, {})

        with tempfile.TemporaryDirectory() as tmp:
            # Global/account-wide token in config is forbidden
            res = conn.configure_runtime_providers(
                {"cloudflare": {"enabled": True, "token": "global_secret_token_1234567890", "verification": _valid_cf_verification()}},
                reset=True,
            )
            self.assertFalse(res["cloudflare"]["enabled"])
            self.assertEqual(res["cloudflare"]["reason"], "global_credential_forbidden")
            self.assertFalse(conn.automation_available("cloudflare"))

            # Stale adapter version rejected
            res2 = conn.configure_runtime_providers(
                {"cloudflare": {"enabled": True, "credential_dir": tmp, "verification": _valid_cf_verification(adapter_version="0.9")}},
                reset=True,
            )
            self.assertFalse(res2["cloudflare"]["enabled"])
            self.assertFalse(conn.automation_available("cloudflare"))

            # Dry-run verification rejected
            dry = _valid_cf_verification()
            dry["dry_run"] = True
            res3 = conn.configure_runtime_providers(
                {"cloudflare": {"enabled": True, "credential_dir": tmp, "verification": dry}},
                reset=True,
            )
            self.assertFalse(res3["cloudflare"]["enabled"])

    def test_scoped_credential_store_expiry_revocation_permissions_and_verified_scope(self):
        import os as _os
        import stat as _stat

        with tempfile.TemporaryDirectory() as tmp:
            _os.chmod(tmp, 0o700)
            store = conn.ScopedCredentialStore(tmp, allowed_issuers=["rastisi-issuer-v1"])
            secret_tok = "cf_scoped_secret_9876543210abcdef"
            path = Path(tmp, f"{self.req.request_id}.json")
            now = timezone.now()
            base = {
                "request_id": str(self.req.request_id),
                "store_id": self.req.store_id,
                "domain_id": self.req.domain_id,
                "provider": "cloudflare",
                "approved_zone": "f02-shop.ir",
                "scope": "read_only",
                "account_wide": False,
                "revoked": False,
                "issued_by": "rastisi-issuer-v1",
                "issued_at": (now - timedelta(minutes=2)).isoformat(),
                "scope_verified_via": "provider_api_verify",
                "scope_verified_at": (now - timedelta(minutes=1)).isoformat(),
                "scope_verified_by": "cloudflare-token-verify-v1",
                "token_permissions": ["zone:dns:read"],
                "expires_at": (now + timedelta(minutes=30)).isoformat(),
                "token": secret_tok,
            }

            def _write(data, mode=0o600):
                path.write_text(json.dumps(data), encoding="utf-8")
                _os.chmod(path, mode)

            # Non-private directory or file permissions are rejected
            _write(base, mode=0o644)
            with self.assertRaises(conn.ProviderUnavailable):
                store.resolve_token(self.req, "cloudflare", read_only=True)
            _write(base, mode=0o600)
            _os.chmod(tmp, 0o755)
            with self.assertRaises(conn.ProviderUnavailable):
                store.resolve_token(self.req, "cloudflare", read_only=True)
            _os.chmod(tmp, 0o700)

            # Read-only credential works for read_only=True, refused for write
            self.assertEqual(store.resolve_token(self.req, "cloudflare", read_only=True), secret_tok)
            with self.assertRaises(conn.ProviderUnavailable):
                store.resolve_token(self.req, "cloudflare", read_only=False)

            # Self-declared account_wide=False WITHOUT provider_api_verify is rejected
            _write({**base, "scope_verified_via": "self_declared"})
            with self.assertRaises(conn.ProviderUnavailable):
                store.resolve_token(self.req, "cloudflare", read_only=True)

            # Wildcard or account-level permissions rejected
            _write({**base, "token_permissions": ["account:dns:read"]})
            with self.assertRaises(conn.ProviderUnavailable):
                store.resolve_token(self.req, "cloudflare", read_only=True)

            # Unauthorized issuer rejected
            _write({**base, "issued_by": "untrusted-caller"})
            with self.assertRaises(conn.ProviderUnavailable):
                store.resolve_token(self.req, "cloudflare", read_only=True)

            # Excessive TTL (> 72h) rejected
            _write({**base, "expires_at": (now + timedelta(days=5)).isoformat()})
            with self.assertRaises(conn.ProviderUnavailable):
                store.resolve_token(self.req, "cloudflare", read_only=True)

            # Live scope_verifier failure rejected
            _write(base)
            failing_store = conn.ScopedCredentialStore(tmp, allowed_issuers=["rastisi-issuer-v1"], scope_verifier=lambda *_a, **_k: False)
            with self.assertRaises(conn.ProviderUnavailable):
                failing_store.resolve_token(self.req, "cloudflare", read_only=True)

            # Account-wide flag rejected
            _write({**base, "account_wide": True})
            with self.assertRaises(conn.ProviderUnavailable):
                store.resolve_token(self.req, "cloudflare", read_only=True)

            # Expired credential rejected
            _write({**base, "expires_at": (now - timedelta(minutes=1)).isoformat()})
            with self.assertRaises(conn.ProviderUnavailable):
                store.resolve_token(self.req, "cloudflare", read_only=True)

            # Revocation atomically scrubs token from disk with 0600 permissions and blocks future resolution
            _write(base)
            self.assertTrue(store.revoke(self.req.request_id))
            self.assertEqual(_stat.S_IMODE(_os.lstat(path).st_mode) & 0o077, 0)
            self.assertNotIn(secret_tok, path.read_text(encoding="utf-8"))
            with self.assertRaises(conn.ProviderUnavailable):
                store.resolve_token(self.req, "cloudflare", read_only=True)

    @override_settings(RASTISI_DOMAIN_PROVIDER_RUNTIME={"cloudflare": {"enabled": False}})
    def test_runtime_settings_name_matches_documentation_and_stays_fail_closed(self):
        res = conn.configure_runtime_providers_from_settings()
        self.assertEqual(res.get("cloudflare"), {"enabled": False, "reason": "disabled_by_config"})
        self.assertFalse(conn.automation_available("cloudflare"))


@unittest.skipUnless(connection.vendor == "postgresql", "PostgreSQL-only concurrency test (F01 #13)")
@override_settings(
    RASTISI_CUSTOM_DOMAIN_A_TARGETS=["198.51.100.10"],
    RASTISI_CUSTOM_DOMAIN_AAAA_TARGETS=[],
    RASTISI_CUSTOM_DOMAIN_CNAME_TARGET="",
)
class F01PostgresConcurrencyTests(TransactionTestCase):
    """F01 #13: Real PostgreSQL concurrent worker sweep & recovery locking."""

    def test_concurrent_workers_sweep_abandoned_in_flight_once_safely(self):
        owner = User.objects.create_user(username="f01_pg_owner", password="pw")
        spec = User.objects.create_user(username="f01_pg_spec", password="pw", is_staff=True)
        sup = User.objects.create_user(username="f01_pg_sup", password="pw", is_staff=True, is_superuser=True)
        call_command("setup_domain_center_roles"); spec.groups.add(Group.objects.get(name="domain_support_specialist"))
        store = Store.objects.create(name="PG Store", slug="f01-pg-store", status=Store.Status.ACTIVE)
        StoreMembership.objects.create(store=store, user=owner, role=StoreMembership.Role.OWNER, status="active", accepted_at=timezone.now())
        domain = dvs.request_custom_domain(store=store, hostname="pg-race.ir", actor=owner)
        DomainInfrastructure.objects.update_or_create(domain=domain, defaults={"dns_last_summary": {"zone": "pg-race.ir"}})
        req = assist.request_assist(domain=domain, actor=owner, method=DomainAssistRequest.Method.SCOPED_API, consent=True)
        assist.assign(req, sup, spec)
        assist.start(req, spec)
        req.refresh_from_db()

        past = timezone.now() - timedelta(seconds=assist.IN_FLIGHT_LEASE_SECONDS + 60)
        ev = dict(req.completion_evidence or {})
        ev["journal"] = [{
            "store_id": store.pk, "domain_id": domain.pk, "hostname": domain.hostname,
            "idempotency_key": "pg-race-key-0001", "operation": "create", "type": "A", "name": "pg-race.ir",
            "zone": "pg-race.ir", "status": "in_flight", "attempt_id": "pg-attempt-0001", "provider": "cloudflare",
            "started_at": past.isoformat(), "lease_expires_at": (past + timedelta(seconds=300)).isoformat(),
        }]
        DomainAssistRequest.objects.filter(pk=req.pk).update(completion_evidence=ev)

        barrier = threading.Barrier(4)
        results = []
        errors = []

        def worker():
            try:
                barrier.wait(timeout=10)
                results.append(assist.sweep_abandoned_in_flight())
            except BaseException as exc:
                errors.append(exc)
            finally:
                connections.close_all()

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=20)

        self.assertEqual(errors, [])
        self.assertEqual(sum(results), 1)
        req.refresh_from_db()
        self.assertEqual(req.completion_evidence["journal"][0]["status"], "ambiguous")

    def test_concurrent_workers_sweep_over_100_rows_fairly_without_starvation(self):
        from django.core.cache import cache

        cache.delete(assist.SWEEP_CURSOR_CACHE_KEY)
        owner = User.objects.create_user(username="f01_pg_owner2", password="pw")
        store = Store.objects.create(name="PG Store 2", slug="f01-pg-store-2", status=Store.Status.ACTIVE)
        StoreMembership.objects.create(store=store, user=owner, role=StoreMembership.Role.OWNER, status="active", accepted_at=timezone.now())
        domain = dvs.request_custom_domain(store=store, hostname="pg-fair.ir", actor=owner)
        now = timezone.now()
        past = now - timedelta(seconds=assist.IN_FLIGHT_LEASE_SECONDS + 90)

        # 105 non-eligible historical rows with fresh in_flight lease (should not starve later rows)
        DomainAssistRequest.objects.bulk_create([
            DomainAssistRequest(
                store=store, domain=domain, period=domain.ownership_period, hostname=domain.hostname,
                requested_by=owner, method=DomainAssistRequest.Method.SCOPED_API,
                status=DomainAssistRequest.Status.EXPIRED, approved_zone="pg-fair.ir",
                consented_at=now, expires_at=now - timedelta(minutes=5),
                completion_evidence={"journal": [{
                    "idempotency_key": f"pg-fresh-{i}", "status": "in_flight",
                    "started_at": now.isoformat(), "lease_expires_at": (now + timedelta(seconds=300)).isoformat(),
                }]},
            )
            for i in range(105)
        ])

        # 6 eligible expired in_flight rows past the first 100
        targets = []
        for i in range(6):
            r = DomainAssistRequest.objects.create(
                store=store, domain=domain, period=domain.ownership_period, hostname=domain.hostname,
                requested_by=owner, method=DomainAssistRequest.Method.SCOPED_API,
                status=DomainAssistRequest.Status.EXPIRED, approved_zone="pg-fair.ir",
                consented_at=past, expires_at=past + timedelta(minutes=10),
                completion_evidence={"journal": [{
                    "store_id": store.pk, "domain_id": domain.pk, "hostname": domain.hostname,
                    "idempotency_key": f"pg-exp-{i}", "operation": "create", "type": "A", "name": "pg-fair.ir",
                    "zone": "pg-fair.ir", "status": "in_flight", "attempt_id": f"pg-att-{i}", "provider": "cloudflare",
                    "started_at": past.isoformat(), "lease_expires_at": (past + timedelta(seconds=300)).isoformat(),
                }]},
            )
            targets.append(r)

        barrier = threading.Barrier(4)
        totals = []
        errors = []

        def worker():
            try:
                barrier.wait(timeout=10)
                local_count = 0
                for _ in range(4):
                    local_count += assist.sweep_abandoned_in_flight(limit=2)
                totals.append(local_count)
            except BaseException as exc:
                errors.append(exc)
            finally:
                connections.close_all()

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=25)

        self.assertEqual(errors, [])
        self.assertEqual(sum(totals), 6)
        for r in targets:
            r.refresh_from_db()
            self.assertEqual(r.completion_evidence["journal"][0]["status"], "ambiguous")


@override_settings(
    ALLOWED_HOSTS=["platformadmins.rastisi.localhost", "testserver", ".rastisi.localhost"],
    RASTISI_CUSTOM_DOMAIN_A_TARGETS=["198.51.100.10"],
    RASTISI_CUSTOM_DOMAIN_AAAA_TARGETS=[],
    RASTISI_CUSTOM_DOMAIN_CNAME_TARGET="",
)
class PR51ClosureRegressionTests(TestCase):
    """Targeted regression tests for PR #51 final closure findings #1, #2, and #3."""

    def setUp(self):
        self.owner = User.objects.create_user(username="cl_owner", password="pw")
        self.other_staff = User.objects.create_user(username="cl_staff", password="pw")
        self.specialist = User.objects.create_user(username="cl_spec", password="pw", is_staff=True)
        self.supervisor = User.objects.create_user(username="cl_sup", password="pw", is_staff=True, is_superuser=True)
        call_command("setup_domain_center_roles")
        self.specialist.groups.add(Group.objects.get(name="domain_support_specialist"))

        from apps.core.models import ShopSettings
        self.store = Store.objects.create(name="Closure Store", slug="closure-store", status=Store.Status.ACTIVE)
        ShopSettings.provision_for(self.store)
        StoreMembership.objects.create(store=self.store, user=self.owner, role=StoreMembership.Role.OWNER, status="active", accepted_at=timezone.now())
        StoreMembership.objects.create(store=self.store, user=self.other_staff, role=StoreMembership.Role.ADMINISTRATOR, status="active", accepted_at=timezone.now())
        self.domain = dvs.request_custom_domain(store=self.store, hostname="closure-shop.ir", actor=self.owner)
        DomainInfrastructure.objects.update_or_create(domain=self.domain, defaults={"dns_last_summary": {"zone": "closure-shop.ir"}})

        self.transport = _FakeCloudflareTransport("closure-shop.ir")
        conn.register_adapter("cloudflare", CloudflareAdapter, _valid_cf_verification())
        factory = lambda req, read_only=False: CloudflareAdapter("cf_tok_closure_1234567890", transport=self.transport, write_guard=None)
        factory._supports_read_only = True
        conn.REQUEST_ADAPTERS["cloudflare"] = factory
        self.addCleanup(lambda: (conn.REQUEST_ADAPTERS.pop("cloudflare", None), conn.unregister_adapter("cloudflare")))

    # Finding #1: Starvation prevention (>100 requests), repeated ticks, deadlines, and prolonged downtime
    def test_01_sweeper_no_starvation_over_100_rows_repeated_ticks_deadline_and_prolonged_downtime(self):
        from django.core.cache import cache

        cache.delete(assist.SWEEP_CURSOR_CACHE_KEY)
        now = timezone.now()
        past_lease = now - timedelta(seconds=assist.IN_FLIGHT_LEASE_SECONDS + 120)
        old_downtime = now - timedelta(days=30)

        # Create 100 non-eligible rows (fresh in_flight leases) that previously starved row 101+
        bulk = []
        for idx in range(100):
            bulk.append(DomainAssistRequest(
                store=self.store, domain=self.domain, period=self.domain.ownership_period,
                hostname=self.domain.hostname, requested_by=self.owner,
                method=DomainAssistRequest.Method.SCOPED_API, status=DomainAssistRequest.Status.EXPIRED,
                approved_zone="closure-shop.ir", consented_at=now, expires_at=now - timedelta(minutes=5),
                completion_evidence={"journal": [{
                    "idempotency_key": f"fresh-{idx}", "status": "in_flight",
                    "started_at": now.isoformat(), "lease_expires_at": (now + timedelta(seconds=300)).isoformat(),
                }]},
            ))
        DomainAssistRequest.objects.bulk_create(bulk)

        # Row 101: active IN_PROGRESS expired in_flight; Rows 102-103: closed expired in_flight;
        # Row 104: 30-day-old closed request after prolonged worker downtime
        expired_reqs = []
        for idx, (st, start_dt) in enumerate([
            (DomainAssistRequest.Status.IN_PROGRESS, past_lease),
            (DomainAssistRequest.Status.EXPIRED, past_lease),
            (DomainAssistRequest.Status.CANCELLED, past_lease),
            (DomainAssistRequest.Status.EXPIRED, old_downtime),
        ], start=101):
            r = DomainAssistRequest.objects.create(
                store=self.store, domain=self.domain, period=self.domain.ownership_period,
                hostname=self.domain.hostname, requested_by=self.owner,
                method=DomainAssistRequest.Method.SCOPED_API, status=st,
                approved_zone="closure-shop.ir", consented_at=start_dt, expires_at=start_dt + timedelta(hours=1),
                completion_evidence={"journal": [{
                    "store_id": self.store.pk, "domain_id": self.domain.pk, "hostname": self.domain.hostname,
                    "idempotency_key": f"exp-{idx}", "operation": "create", "type": "A", "name": "closure-shop.ir",
                    "zone": "closure-shop.ir", "status": "in_flight", "attempt_id": f"att-{idx}", "provider": "cloudflare",
                    "started_at": start_dt.isoformat(), "lease_expires_at": (start_dt + timedelta(seconds=300)).isoformat(),
                }]},
            )
            if idx == 104:
                DomainAssistRequest.objects.filter(pk=r.pk).update(updated_at=old_downtime)
            expired_reqs.append(r)

        # Immediate expired deadline does 0 work safely
        self.assertEqual(assist.sweep_abandoned_in_flight(limit=2, deadline=0.0), 0)

        # Bounded ticks (limit=2) fairly recover all 4 rows across 2 ticks with zero starvation despite 100 preceding rows
        c1 = assist.sweep_abandoned_in_flight(limit=2)
        c2 = assist.sweep_abandoned_in_flight(limit=2)
        c3 = assist.sweep_abandoned_in_flight(limit=2)
        self.assertEqual(c1, 2)
        self.assertEqual(c2, 2)
        self.assertEqual(c3, 0)
        for r in expired_reqs:
            r.refresh_from_db()
            self.assertEqual(r.completion_evidence["journal"][0]["status"], "ambiguous")

    # Finding #2: Authorization expiry during provider I/O & lock wait rejected; observed_at recorded post-I/O
    def test_02_reconcile_rejects_grant_expiring_during_provider_io_and_lock_wait_and_never_enables_writes(self):
        from django.utils.dateparse import parse_datetime

        req = assist.request_assist(domain=self.domain, actor=self.owner, method=DomainAssistRequest.Method.SCOPED_API, consent=True)
        assist.assign(req, self.supervisor, self.specialist)
        assist.start(req, self.specialist)
        req.refresh_from_db()

        self.transport.fail_post_after_apply = True
        rec = DnsRecord(type="A", name="closure-shop.ir", value="198.51.100.10", ttl=300, proxied=False)
        adapter = conn._resolve_adapter(req, "cloudflare")
        adapter.write_guard = conn.guard_for(req, self.specialist, "closure-shop.ir", journal_provider="cloudflare")
        with self.assertRaises(AdapterError):
            adapter.create_record("closure-shop.ir", rec)

        # Expire request so historical recovery grant is required
        DomainAssistRequest.objects.filter(pk=req.pk).update(
            status=DomainAssistRequest.Status.EXPIRED,
            expires_at=timezone.now() - timedelta(hours=1),
        )
        req.refresh_from_db()
        key = req.completion_evidence["journal"][-1]["idempotency_key"]
        grant = assist.authorize_historical_reconciliation(req, self.owner, key)
        req.refresh_from_db()

        # 1. Simulate the recovery grant expiring WHILE provider I/O is in flight
        orig_transport = self.transport
        class _ExpiringTransport:
            def request(self, method, url, headers=None, body=None):
                status, resp_headers, data = orig_transport.request(method, url, headers, body)
                if method == "GET" and "/dns_records" in url:
                    r_db = DomainAssistRequest.objects.get(pk=req.pk)
                    ev = dict(r_db.completion_evidence)
                    att = ev["journal"][-1]["attempt_id"]
                    ev["recovery_grants"][att]["expires_at"] = (timezone.now() - timedelta(seconds=5)).isoformat()
                    DomainAssistRequest.objects.filter(pk=req.pk).update(completion_evidence=ev)
                return status, resp_headers, data

        old_factory = conn.REQUEST_ADAPTERS["cloudflare"]
        slow_factory = lambda r, read_only=False: CloudflareAdapter("cf_tok_closure_1234567890", transport=_ExpiringTransport(), write_guard=None)
        slow_factory._supports_read_only = True
        conn.REQUEST_ADAPTERS["cloudflare"] = slow_factory
        try:
            with self.assertRaises(assist.AssistError):
                conn.reconcile_from_provider(
                    req, self.specialist, key, resolution="committed", note="expired mid-IO",
                    recovery_grant_id=grant["grant_id"],
                )
        finally:
            conn.REQUEST_ADAPTERS["cloudflare"] = old_factory

        # Still unresolved and historical write authorization was NEVER reactivated
        req.refresh_from_db()
        self.assertEqual(req.status, DomainAssistRequest.Status.EXPIRED)
        self.assertEqual(req.completion_evidence["journal"][-1]["status"], "ambiguous")
        write_adapter = CloudflareAdapter("cf_tok_closure_1234567890", transport=self.transport,
                                          write_guard=conn.guard_for(req, self.specialist, "closure-shop.ir", journal_provider="cloudflare"))
        with self.assertRaises(AdapterError):
            write_adapter.create_record("closure-shop.ir", rec)

        # 2. Grant fresh consent, then verify lock-wait expiry (reconcile_journal_entry evaluates now AFTER acquiring locks)
        grant2 = assist.authorize_historical_reconciliation(req, self.owner, key)
        req.refresh_from_db()
        with self.assertRaises(assist.AssistError):
            # Passing a grant whose expiry elapses before the lock-time evaluation must fail
            ev_now = dict(req.completion_evidence)
            att = ev_now["journal"][-1]["attempt_id"]
            ev_now["recovery_grants"][att]["expires_at"] = (timezone.now() - timedelta(seconds=1)).isoformat()
            DomainAssistRequest.objects.filter(pk=req.pk).update(completion_evidence=ev_now)
            assist.reconcile_journal_entry(
                req, self.specialist, key, resolution="committed", note="expired at lock",
                readback_evidence={
                    "source": "provider_api_readback", "provider": "cloudflare", "zone": "closure-shop.ir",
                    "observed_at": timezone.now().isoformat(), "recovery_grant_id": grant2["grant_id"],
                    "records": [{"type": "A", "name": "closure-shop.ir", "value": "198.51.100.10", "ttl": 300}],
                },
            )

        # 3. Grant fresh consent and verify observed_at is captured AFTER provider I/O completes
        grant3 = assist.authorize_historical_reconciliation(req, self.owner, key)
        req.refresh_from_db()
        io_completed_at = {}
        class _TimestampTransport:
            def request(self, method, url, headers=None, body=None):
                res = orig_transport.request(method, url, headers, body)
                if method == "GET" and "/dns_records" in url:
                    io_completed_at["t"] = timezone.now()
                return res
        ts_factory = lambda r, read_only=False: CloudflareAdapter("cf_tok_closure_1234567890", transport=_TimestampTransport(), write_guard=None)
        ts_factory._supports_read_only = True
        conn.REQUEST_ADAPTERS["cloudflare"] = ts_factory
        try:
            conn.reconcile_from_provider(
                req, self.specialist, key, resolution="committed", note="fresh post-IO",
                recovery_grant_id=grant3["grant_id"],
            )
        finally:
            conn.REQUEST_ADAPTERS["cloudflare"] = old_factory
        req.refresh_from_db()
        obs_dt = parse_datetime(req.completion_evidence["journal"][-1]["readback_observed_at"])
        self.assertIsNotNone(obs_dt)
        self.assertGreaterEqual(obs_dt, io_completed_at["t"])

    # Finding #3: Real customer owner consent UI + operator readback & escalation UI workflow
    def test_03_customer_and_operator_recovery_ui_controls_and_permissions(self):
        from django.test import Client
        from django.urls import reverse

        req = assist.request_assist(domain=self.domain, actor=self.owner, method=DomainAssistRequest.Method.SCOPED_API, consent=True)
        assist.assign(req, self.supervisor, self.specialist)
        assist.start(req, self.specialist)
        req.refresh_from_db()

        self.transport.fail_post_after_apply = True
        rec = DnsRecord(type="A", name="closure-shop.ir", value="198.51.100.10", ttl=300, proxied=False)
        adapter = conn._resolve_adapter(req, "cloudflare")
        adapter.write_guard = conn.guard_for(req, self.specialist, "closure-shop.ir", journal_provider="cloudflare")
        with self.assertRaises(AdapterError):
            adapter.create_record("closure-shop.ir", rec)

        DomainAssistRequest.objects.filter(pk=req.pk).update(
            status=DomainAssistRequest.Status.EXPIRED,
            expires_at=timezone.now() - timedelta(hours=1),
        )
        req.refresh_from_db()
        key = req.completion_evidence["journal"][-1]["idempotency_key"]

        # 1. Operator detail page shows historical ambiguous item, consent-needed hint, and assist_escalate form
        op_client = Client()
        op_client.force_login(self.specialist)
        pa_host = "platformadmins.rastisi.localhost"
        detail_url = f"/domain-center/{self.domain.pk}/"
        resp_op1 = op_client.get(detail_url, HTTP_HOST=pa_host)
        self.assertEqual(resp_op1.status_code, 200)
        self.assertContains(resp_op1, 'data-testid="center-ambiguous-item"')
        self.assertContains(resp_op1, 'data-testid="center-recovery-consent-needed"')
        self.assertContains(resp_op1, 'data-testid="assist-escalate-form"')
        self.assertNotContains(resp_op1, 'data-testid="assist-provider-readback-submit"')

        # Operator escalates safely via POST
        resp_esc = op_client.post(detail_url, {
            "action": "assist_escalate", "request_id": str(req.pk), "key": key, "note": "needs owner read-only consent",
        }, HTTP_HOST=pa_host)
        self.assertEqual(resp_esc.status_code, 302)
        resp_op2 = op_client.get(detail_url, HTTP_HOST=pa_host)
        self.assertContains(resp_op2, 'data-testid="assist-escalated-badge"')

        # 2. Customer settings_domain page renders Persian recovery consent form for owner
        from django.conf import settings as dj_settings
        store_host = f"closure-store.{dj_settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
        self.store.admin_subdomain = "closure-store"
        self.store.save(update_fields=["admin_subdomain"])
        StoreDomain.objects.get_or_create(
            store=self.store, hostname=store_host,
            defaults={
                "is_primary": True, "domain_type": StoreDomain.DomainType.PLATFORM_SUBDOMAIN,
                "verification_status": StoreDomain.VerificationStatus.VERIFIED, "verified_at": timezone.now(),
            },
        )
        owner_client = Client(HTTP_HOST=store_host)
        owner_client.force_login(self.owner)
        domain_url = "/admin-portal/settings/?section=domain"
        with override_settings(ALLOWED_HOSTS=[pa_host, store_host, "testserver"]):
            resp_cust1 = owner_client.get(domain_url)
            self.assertEqual(resp_cust1.status_code, 200)
            self.assertContains(resp_cust1, 'data-testid="assist-recovery-box"')
            self.assertContains(resp_cust1, 'data-testid="assist-recovery-consent-form"')

            # Non-owner staff cannot grant recovery consent (forbidden)
            staff_client = Client(HTTP_HOST=store_host)
            staff_client.force_login(self.other_staff)
            consent_url = reverse("dashboard:settings-domain-assist-recovery-consent", kwargs={"domain_id": self.domain.pk})
            resp_forbid = staff_client.post(consent_url, {"request_id": str(req.pk), "key": key, "consent": "1"})
            self.assertEqual(resp_forbid.status_code, 403)

            # Owner grants fresh read-only consent via POST
            resp_grant = owner_client.post(consent_url, {"request_id": str(req.pk), "key": key, "consent": "1"})
            self.assertEqual(resp_grant.status_code, 302)
            resp_cust2 = owner_client.get(domain_url)
            self.assertContains(resp_cust2, 'data-testid="assist-recovery-grant-active"')

        # 3. Operator now sees active grant + hidden recovery_grant_id + provider readback button and resolves it!
        resp_op3 = op_client.get(detail_url, HTTP_HOST=pa_host)
        self.assertContains(resp_op3, 'data-testid="center-recovery-grant-active"')
        self.assertContains(resp_op3, 'data-testid="assist-provider-readback-submit"')
        req.refresh_from_db()
        att_id = req.completion_evidence["journal"][-1]["attempt_id"]
        grant_id = req.completion_evidence["recovery_grants"][att_id]["grant_id"]
        resp_resolve = op_client.post(detail_url, {
            "action": "assist_readback", "request_id": str(req.pk), "key": key,
            "mode": "provider", "resolution": "committed", "note": "verified via UI flow",
            "recovery_grant_id": grant_id,
        }, HTTP_HOST=pa_host)
        self.assertEqual(resp_resolve.status_code, 302)
        req.refresh_from_db()
        self.assertEqual(req.completion_evidence["journal"][-1]["status"], "committed")
        self.assertFalse(assist.has_unresolved_writes_for_domain(self.domain))
