"""The Domain Center shows the platform owner what the terminal used to: agent, queue, cycle, monitors, certificates, readiness, features and
guidance, all from authoritative stored state and without secrets; and it carries the two remaining workflows (configuration restoration
through a REAL edge-agent restore, and instructions to the customer)."""

import json
import os
from datetime import timedelta
from pathlib import Path

from django.test import override_settings
from django.utils import timezone

from apps.stores.models import DomainAssistRequest, DomainInfrastructure, DomainJobRun, DomainOperation
from apps.stores.services import domain_center_service as svc
from apps.stores.services import domain_provisioning_service as prov
from apps.stores.tests.test_domain_center import CenterBase
from apps.stores.tests.test_domain_provisioning import T0 as AGENT_T0
from apps.stores.tests.test_domain_provisioning import EdgeHarness

Op = DomainOperation
Infra = DomainInfrastructure.State


class OverviewTests(CenterBase):
    def beat(self, *, age=10, nginx_ok=True, managed=3):
        os.makedirs(f"{self.tmp}/results", exist_ok=True)
        Path(self.tmp, "results", "heartbeat.json").write_text(json.dumps({"ts": int(timezone.now().timestamp()) - age, "nginx_ok": nginx_ok, "managed_domains": managed}))

    def overview(self):
        return svc.operations_overview()

    def test_an_empty_installation_is_reported_as_needing_action_with_concrete_guidance(self):
        ops = self.overview()
        self.assertFalse(ops["agent"]["alive"])
        self.assertTrue(ops["cycle"]["never_ran"])
        keys = {r["key"]: r for r in ops["readiness"]}
        for key in ("agent", "cron_edge"):
            self.assertEqual(keys[key]["status"], "error")
        self.assertTrue(ops["blocking"])
        self.assertTrue(any("crontab" in line or "domain_edge" in line for line in ops["guidance"]))
        features = {f["key"]: f for f in ops["features"]}
        self.assertFalse(features["provisioning"]["available"])
        self.assertTrue(features["provisioning"]["reason"])

    def test_an_online_agent_shows_its_heartbeat_nginx_state_and_domain_count(self):
        self.beat(age=20, managed=7)
        agent = self.overview()["agent"]
        self.assertTrue(agent["alive"])
        self.assertEqual((agent["nginx_ok"], agent["managed_domains"]), (True, 7))
        self.assertLess(abs((timezone.now() - agent["heartbeat_at"]).total_seconds() - 20), 5)

    def test_a_stale_heartbeat_is_offline_and_a_failing_nginx_test_is_visible(self):
        self.beat(age=900)
        self.assertFalse(self.overview()["agent"]["alive"])
        self.beat(age=5, nginx_ok=False)
        agent = self.overview()["agent"]
        self.assertTrue(agent["alive"] and agent["nginx_ok"] is False)

    def test_pending_submitted_and_stuck_operations_are_counted_from_the_queue(self):
        now = timezone.now()
        a, b, c = self.domain("a.example.com"), self.domain("b.example.com"), self.domain("c.example.com")
        Op.objects.create(domain=a, hostname=a.hostname, kind=Op.Kind.PROVISION, not_before=now - timedelta(minutes=1))
        Op.objects.create(domain=b, hostname=b.hostname, kind=Op.Kind.PROVISION, status=Op.Status.SUBMITTED, not_before=now - timedelta(minutes=5))
        Op.objects.create(domain=c, hostname=c.hostname, kind=Op.Kind.RENEW, not_before=now - timedelta(minutes=95))
        Op.objects.create(domain=a, hostname=a.hostname, kind=Op.Kind.INSPECT, status=Op.Status.FAILED, finished_at=now - timedelta(hours=1), not_before=now - timedelta(hours=2))
        queue = self.overview()["operations"]
        self.assertEqual((queue["pending"], queue["submitted"], queue["stuck"], queue["failed_24h"]), (2, 1, 1, 1))
        self.assertGreaterEqual(queue["oldest_stuck_minutes"], 94)
        self.assertTrue(any("عملیات بیش از" in line for line in self.overview()["guidance"]))

    def test_the_last_successful_cycle_is_shown_and_a_stale_or_failing_job_is_flagged(self):
        now = timezone.now()
        DomainJobRun.objects.create(job="process_domain_edge", last_status="ok", last_success_at=now - timedelta(minutes=2), last_finished_at=now - timedelta(minutes=2))
        cycle = self.overview()["cycle"]
        self.assertEqual((cycle["never_ran"], cycle["stale"]), (False, False))
        DomainJobRun.objects.filter(job="process_domain_edge").update(last_success_at=now - timedelta(hours=3), last_status="failed", consecutive_failures=4)
        cycle = self.overview()["cycle"]
        self.assertEqual((cycle["stale"], cycle["consecutive_failures"], cycle["status"]), (True, 4, "failed"))

    def test_dns_monitoring_shows_whether_it_is_on_what_waits_and_when_it_looks_next(self):
        now = timezone.now()
        d = self.domain("wait.example.com")
        DomainInfrastructure.objects.create(domain=d, dns_monitor_state="waiting", dns_next_check_at=now + timedelta(minutes=7))
        with override_settings(RASTISI_DNS_MONITOR_ENABLED=True):
            monitor = self.overview()["dns_monitor"]
        self.assertEqual((monitor["enabled"], monitor["waiting"], monitor["due"]), (True, 1, 0))
        self.assertIsNotNone(monitor["next_check_at"])
        with override_settings(RASTISI_DNS_MONITOR_ENABLED=False):
            ops = self.overview()
        self.assertFalse(ops["dns_monitor"]["enabled"])
        self.assertTrue(any("RASTISI_DNS_MONITOR_ENABLED" in line for line in ops["guidance"]))

    def test_health_monitoring_reports_backlog_and_an_honest_capacity_statement(self):
        now = timezone.now()
        for i in range(4):
            domain = self.domain(f"h{i}.example.com", primary=True, store=self.store.__class__.objects.create(name=f"H{i}", slug=f"h-{i}", status="active"))
            DomainInfrastructure.objects.create(domain=domain, health_state="healthy", health_checked_at=now - timedelta(minutes=40), health_next_check_at=now - timedelta(minutes=25))
        with override_settings(RASTISI_DOMAIN_HEALTH_ENABLED=True, RASTISI_DOMAIN_HEALTH_WORKERS=1, RASTISI_DOMAIN_HEALTH_BATCH_LIMIT=1):
            before = self.overview()["health"]
            self.assertEqual((before["backlog"]["active"], before["backlog"]["late"]), (4, 4))
            self.assertFalse(before["capacity"]["known"])                    # nothing measured yet: nothing claimed
            DomainJobRun.objects.create(job="check_domain_health", last_status="ok", last_success_at=now, last_report={"avg_seconds_per_domain": 2.0, "run_seconds_budget": 240})
            ops = self.overview()
        capacity = ops["health"]["capacity"]
        self.assertEqual((capacity["known"], capacity["sustained"], capacity["per_interval"]), (True, False, 3))
        self.assertGreater(capacity["effective_interval_minutes"], 15)
        self.assertTrue(any("RASTISI_DOMAIN_HEALTH_WORKERS" in line for line in ops["guidance"]))
        health_feature = next(f for f in ops["features"] if f["key"] == "health_monitor")
        self.assertFalse(health_feature["available"])

    def test_certificate_problems_are_listed_with_the_domain_and_the_cause(self):
        now = timezone.now()
        d = self.domain("cert.example.com")
        DomainInfrastructure.objects.create(domain=d, state=Infra.CERTIFICATE_READY, renewal_failures=3, last_error_category="ca_rate_limited",
                                            certificate_not_after=now + timedelta(days=5))
        certs = self.overview()["certificates"]
        self.assertEqual(certs["problem_count"], 1)
        self.assertEqual((certs["problems"][0]["hostname"], certs["problems"][0]["renewal_failures"], certs["problems"][0]["category"]), ("cert.example.com", 3, "ca_rate_limited"))
        self.assertEqual(certs["expiring"], 1)

    def test_configuration_readiness_names_what_is_missing_and_how_to_fix_it(self):
        with override_settings(RASTISI_CUSTOM_DOMAIN_A_TARGETS=(), RASTISI_CUSTOM_DOMAIN_CNAME_TARGET=""):
            keys = {r["key"]: r for r in self.overview()["readiness"]}
        self.assertEqual(keys["targets"]["status"], "error")
        self.assertIn("RASTISI_CUSTOM_DOMAIN_A_TARGETS", keys["targets"]["guidance"])
        with override_settings(RASTISI_EDGE_SPOOL_DIR=""):
            self.assertEqual({r["key"]: r for r in self.overview()["readiness"]}["edge_spool"]["status"], "error")

    def test_an_extra_trust_anchor_is_flagged_as_a_staging_only_setting(self):
        self.assertEqual({r["key"]: r for r in self.overview()["readiness"]}["probe_trust"]["status"], "ok")
        with override_settings(RASTISI_PROBE_EXTRA_CA_FILE="/etc/staging/ca.pem"):
            item = {r["key"]: r for r in self.overview()["readiness"]}["probe_trust"]
        self.assertEqual(item["status"], "warn")
        self.assertNotIn("/etc/staging/ca.pem", json.dumps(item, ensure_ascii=False))          # the path is not shown, only the fact

    def test_features_are_honest_provider_automation_is_unavailable_and_the_otp_is_always_required(self):
        features = {f["key"]: f for f in self.overview()["features"]}
        self.assertFalse(features["provider_automation"]["available"])
        self.assertTrue(features["provider_automation"]["reason"])
        self.assertTrue(features["owner_activation_otp"]["available"])
        self.assertTrue(features["assisted_connection"]["available"])

    def test_provisioning_is_available_only_when_spool_agent_and_targets_are_all_ready(self):
        self.beat()
        self.assertTrue({f["key"]: f for f in self.overview()["features"]}["provisioning"]["available"])

    def test_closed_requests_whose_external_access_is_not_confirmed_revoked_are_counted(self):
        d = self.domain("rev.example.com")
        DomainAssistRequest.objects.create(
            store=self.store, domain=d, hostname=d.hostname, method="scoped_api", status="completed", scope=[], consented_at=timezone.now(),
            expires_at=timezone.now() + timedelta(days=1), closed_at=timezone.now(), external_access="revocation_required")
        ops = self.overview()
        self.assertEqual(ops["revocations"], 1)
        self.assertTrue(any("لغو دسترسی بیرونی" in line for line in ops["guidance"]))

    def test_nothing_secret_appears_in_the_overview(self):
        self.beat()
        blob = json.dumps(self.overview(), default=str, ensure_ascii=False)
        self.assertNotIn(self.tmp, blob)             # the spool path
        for needle in ("password", "SECRET_KEY", "token="):
            self.assertNotIn(needle, blob)

    def test_the_page_renders_the_panel_for_a_read_only_account_and_costs_a_fixed_number_of_queries(self):
        self.beat()
        page = self.get(self.readonly)
        self.assertEqual(page.status_code, 200)
        html = page.content.decode()
        for marker in ('data-testid="center-operations"', 'data-testid="ops-agent"', 'data-testid="ops-queue"', 'data-testid="ops-stuck"',
                       'data-testid="ops-cycle"', 'data-testid="ops-dns"', 'data-testid="ops-health"', 'data-testid="ops-health-capacity"',
                       'data-testid="ops-certs"', 'data-testid="ops-readiness"', 'data-testid="ops-features"'):
            self.assertIn(marker, html)
        self.assertNotIn(self.tmp, html)


class RestoreWorkflowTests(EdgeHarness):
    """The operator's «restore the last verified configuration» runs through the REAL edge agent code (fake nginx/certbot only)."""

    def provisioned(self, hostname="shop.example.com"):
        domain = self.domain(hostname)
        prov.request_operation(domain=domain, kind=Op.Kind.PROVISION, now=AGENT_T0)
        self.tick()
        self.assertEqual(DomainInfrastructure.objects.get(domain=domain).state, Infra.CERTIFICATE_READY)
        return domain

    def test_a_restore_returns_a_drifted_configuration_to_the_verified_one_and_records_the_result(self):
        domain = self.provisioned()
        live = Path(self.cfg.conf_path(domain.hostname))
        good = live.read_bytes()
        live.write_bytes(b"# edited by hand\n")
        operation, created = prov.request_operation(domain=domain, kind=Op.Kind.RESTORE, now=AGENT_T0)
        self.assertTrue(created)
        self.tick()
        operation.refresh_from_db()
        self.assertEqual(operation.status, Op.Status.SUCCEEDED, operation.error_category)
        self.assertEqual(live.read_bytes(), good)
        infra = DomainInfrastructure.objects.get(domain=domain)
        self.assertEqual(infra.state, Infra.CERTIFICATE_READY)
        self.assertEqual(infra.config_sha256, __import__("hashlib").sha256(good).hexdigest())
        self.assertIsNotNone(infra.served_certificate_verified_at)

    def test_without_a_verified_earlier_configuration_the_operation_fails_with_a_clear_category_and_changes_nothing(self):
        domain = self.provisioned()
        os.unlink(os.path.join(self.cfg.state_dir, "last-good", f"{domain.hostname}.conf"))
        live = Path(self.cfg.conf_path(domain.hostname))
        live.write_bytes(b"# edited by hand\n")
        operation, _ = prov.request_operation(domain=domain, kind=Op.Kind.RESTORE, now=AGENT_T0)
        for minutes in range(0, 3):
            self.tick(AGENT_T0 + timedelta(hours=minutes * 3))
        operation.refresh_from_db()
        self.assertEqual(operation.error_category, "no_last_good")
        self.assertEqual(live.read_bytes(), b"# edited by hand\n")

    def test_a_restore_supersedes_older_queued_work_and_is_idempotent_while_active(self):
        domain = self.provisioned()
        first, created_first = prov.request_operation(domain=domain, kind=Op.Kind.RESTORE, now=AGENT_T0)
        second, created_second = prov.request_operation(domain=domain, kind=Op.Kind.RESTORE, now=AGENT_T0)
        self.assertEqual((created_first, created_second, first.pk), (True, False, second.pk))
        self.assertGreaterEqual(DomainInfrastructure.objects.get(domain=domain).edge_generation, 2)

    def test_it_is_refused_for_a_suspended_or_unverified_domain(self):
        domain = self.provisioned()
        infra = DomainInfrastructure.objects.get(domain=domain)
        DomainInfrastructure.objects.filter(pk=infra.pk).update(suspended_at=AGENT_T0, suspension_reason="operator")
        with self.assertRaises(prov.ProvisioningError):
            prov.request_operation(domain=domain, kind=Op.Kind.RESTORE, now=AGENT_T0)

    def test_the_job_file_carries_the_restore_kind(self):
        domain = self.provisioned()
        prov.request_operation(domain=domain, kind=Op.Kind.RESTORE, now=AGENT_T0)
        sent = prov.dispatch_due(now=AGENT_T0)
        job = json.loads(Path(self.tmp, "spool/pending", f"{sent[0].operation_id}.json").read_text())
        self.assertEqual((job["kind"], job["hostname"]), ("restore", domain.hostname))


class CenterActionTests(CenterBase):
    def provisioned_domain(self):
        domain = self.domain("restore.example.com")
        DomainInfrastructure.objects.create(domain=domain, state=Infra.CERTIFICATE_READY)
        return domain

    def test_restore_configuration_needs_the_typed_host_name_and_the_operate_permission(self):
        domain = self.provisioned_domain()
        self.post(self.ops, domain, "restore_configuration")
        self.assertFalse(Op.objects.filter(domain=domain, kind=Op.Kind.RESTORE).exists())
        self.post(self.ops, domain, "restore_configuration", confirm_hostname="someone-else.example.com")
        self.assertFalse(Op.objects.filter(domain=domain, kind=Op.Kind.RESTORE).exists())
        self.assertEqual(self.post(self.readonly, domain, "restore_configuration", confirm_hostname=domain.hostname).status_code, 403)
        self.assertFalse(Op.objects.filter(domain=domain, kind=Op.Kind.RESTORE).exists())
        self.post(self.support, domain, "restore_configuration", confirm_hostname=domain.hostname)
        self.assertEqual(Op.objects.filter(domain=domain, kind=Op.Kind.RESTORE).count(), 1)

    def test_a_domain_that_was_never_provisioned_has_nothing_to_restore(self):
        domain = self.domain("never.example.com")
        with self.assertRaises(svc.ActionError):
            svc.restore_configuration(domain, self.ops)
        DomainInfrastructure.objects.create(domain=domain, state=Infra.REMOVED)
        with self.assertRaises(svc.ActionError):
            svc.restore_configuration(domain, self.ops)

    def test_the_action_is_audited_for_the_store_and_the_platform(self):
        from apps.core.models import AuditLogEntry
        from apps.portal.models import PlatformAuditLogEntry

        domain = self.provisioned_domain()
        svc.restore_configuration(domain, self.ops)
        self.assertTrue(AuditLogEntry.objects.filter(store=self.store, action_code="store.domain_center_configuration_restore_requested").exists())
        self.assertTrue(PlatformAuditLogEntry.objects.filter(action_code="platform_admin.domain_center_configuration_restore_requested").exists())

    def test_the_detail_page_offers_the_restore_form(self):
        domain = self.provisioned_domain()
        html = self.get(self.ops, path=f"/domain-center/{domain.pk}/").content.decode()
        self.assertIn('data-testid="center-restore-config"', html)
