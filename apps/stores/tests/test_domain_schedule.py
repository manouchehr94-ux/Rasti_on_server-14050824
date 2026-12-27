"""The application side of the custom-domain edge: the cron schedule, the command contract and the health symptoms.

``process_domain_edge`` is what collects every agent result and dispatches every operation. These tests prove that it is scheduled (the
repository side of that; what a real server runs is not provable here), that overlapping runs skip, that ``--dry-run`` changes nothing, that
the optional work is bounded, that a stopped agent is a graded symptom instead of a failing exit, and that a stuck queue is visible."""

import io
import json
import re
import time
from datetime import timedelta
from pathlib import Path
from unittest import mock

from django.core.management import call_command, get_commands
from django.test import SimpleTestCase, override_settings
from django.utils import timezone

from apps.core.management.commands import check_background_jobs as health_check
from apps.stores.models import DomainInfrastructure, DomainJobRun, DomainOperation
from apps.stores.services import domain_health_service as health
from apps.stores.services import domain_monitor_service as monitor
from apps.stores.services import domain_provisioning_service as svc
from apps.stores.services import edge_spool
from apps.stores.tests.test_domain_provisioning import NOW, T0, EdgeHarness

ROOT = Path(__file__).resolve().parents[3]
CRONTAB = ROOT / "deploy" / "cron" / "rastisi.crontab"
Op = DomainOperation


def scheduled(command):
    lines = [l for l in CRONTAB.read_text(encoding="utf-8").splitlines()
             if l.strip() and not l.lstrip().startswith("#") and "$JOB" in l and not l.startswith(("JOB=", "RASTISI"))]
    return [l for l in lines if re.search(rf"\$JOB\s+\S+\s+{re.escape(command)}(\s|$)", l)]


class Held:
    """A ``single_instance`` context that reports «another run holds the lock»."""

    def __enter__(self):
        return False

    def __exit__(self, *exc):
        return False


class CrontabTests(SimpleTestCase):
    def test_the_edge_tick_is_scheduled_exactly_once_every_minute_and_bounded(self):
        self.assertIn("process_domain_edge", get_commands())
        lines = scheduled("process_domain_edge")
        self.assertEqual(len(lines), 1, lines)
        self.assertEqual(lines[0].split()[:5], ["*", "*", "*", "*", "*"])
        self.assertRegex(lines[0], r"process_domain_edge --max-seconds 45\s*$")
        self.assertLess(45, 60)  # a tick finishes inside its own minute, so ticks do not pile up

    def test_the_health_job_is_scheduled_exactly_once_every_five_minutes_and_bounded(self):
        self.assertIn("check_domain_health", get_commands())
        lines = scheduled("check_domain_health")
        self.assertEqual(len(lines), 1, lines)
        self.assertEqual(lines[0].split()[:5], ["*/5", "*", "*", "*", "*"])
        self.assertRegex(lines[0], r"check_domain_health --max-seconds 240\s*$")
        self.assertLess(240, 300)

    def test_the_two_jobs_use_distinct_valid_wrapper_names(self):
        names = {l.split("$JOB", 1)[1].split()[0] for l in scheduled("process_domain_edge") + scheduled("check_domain_health")}
        self.assertEqual(names, {"domain_edge", "domain_health"})
        for name in names:
            self.assertRegex(name, r"^[A-Za-z0-9_-]+$")  # run_job.sh rejects anything else

    def test_the_validation_script_dry_runs_both_jobs(self):
        text = (ROOT / "deploy" / "cron" / "validate_jobs.sh").read_text(encoding="utf-8")
        for command in ("process_domain_edge --dry-run", "check_domain_health --dry-run"):
            self.assertIn(command, text)

    def test_the_crontab_documents_what_happens_without_the_edge(self):
        text = CRONTAB.read_text(encoding="utf-8")
        self.assertIn("RASTISI_EDGE_SPOOL_DIR", text)
        self.assertIn("domain_edge_agent", text)


class EdgeCommandTests(EdgeHarness):
    def run_edge(self, *args):
        out = io.StringIO()
        call_command("process_domain_edge", *args, stdout=out)
        return out.getvalue()

    def test_an_overlapping_run_skips_without_working_and_exits_zero(self):
        with mock.patch("apps.core.job_lock.single_instance", return_value=Held()), mock.patch.object(svc, "run_cycle") as cycle:
            text = self.run_edge()
        self.assertIn("skipped: another process_domain_edge is still running", text)
        cycle.assert_not_called()

    def test_a_free_lock_runs_one_cycle_and_reports_it(self):
        report = json.loads(self.run_edge())
        for key in ("collected", "dispatched", "agent_alive", "elapsed_seconds", "assist_expired"):
            self.assertIn(key, report)
        self.assertFalse(report["dry_run"])

    def test_a_stopped_agent_is_reported_not_raised(self):
        # No heartbeat at all: exit status stays 0 (call_command would raise CommandError otherwise), the state is in the report.
        report = json.loads(self.run_edge())
        self.assertFalse(report["agent_alive"])
        self.assertTrue(report["agent_reason"])

    def test_dry_run_reports_the_queue_and_changes_nothing(self):
        now = timezone.now()  # the command reads the real clock (T0 of the harness is a fixed instant in the future)
        due = self.domain("due.example.com")
        Op.objects.create(domain=due, hostname=due.hostname, kind=Op.Kind.PROVISION, not_before=now - timedelta(minutes=1))
        later = self.domain("later.example.com")
        Op.objects.create(domain=later, hostname=later.hostname, kind=Op.Kind.PROVISION, not_before=now + timedelta(hours=1))
        before = list(Op.objects.order_by("pk").values())
        spool_before = sorted(p.name for p in Path(self.tmp, "spool").rglob("*"))
        with mock.patch.object(svc, "run_cycle") as cycle, \
                mock.patch("apps.stores.services.domain_assist_service.expire_due") as expire, \
                mock.patch("apps.stores.services.dns_client.DnsPythonClient") as client, \
                override_settings(RASTISI_DNS_MONITOR_ENABLED=True):
            report = json.loads(self.run_edge("--dry-run"))
        cycle.assert_not_called()
        expire.assert_not_called()
        client.assert_not_called()  # no resolver is even constructed, so no DNS query can happen
        self.assertTrue(report["dry_run"])
        self.assertEqual(report["operations_pending"], 2)
        self.assertEqual(report["operations_dispatchable"], 1)
        self.assertEqual(report["dns_monitor_due"], 0)
        self.assertEqual(list(Op.objects.order_by("pk").values()), before)
        self.assertEqual(sorted(p.name for p in Path(self.tmp, "spool").rglob("*")), spool_before)

    def test_dry_run_with_a_live_agent_reports_it_alive(self):
        self.agent.run_once()
        with mock.patch.object(edge_spool, "agent_health", return_value=edge_spool.agent_health(now=NOW + 5)):
            self.assertTrue(json.loads(self.run_edge("--dry-run"))["agent_alive"])

    def test_the_dns_monitor_gets_the_deadline_derived_from_max_seconds(self):
        with override_settings(RASTISI_DNS_MONITOR_ENABLED=True), \
                mock.patch("apps.stores.services.dns_client.DnsPythonClient"), \
                mock.patch.object(monitor, "run_due", return_value={"checked": 0}) as run_due:
            before = time.monotonic()
            self.run_edge("--max-seconds", "30")
        deadline = run_due.call_args.kwargs["deadline"]
        self.assertGreaterEqual(deadline, before + 30)
        self.assertLess(deadline, time.monotonic() + 30 + 1)

    def test_the_monitor_is_not_run_when_its_flag_is_off(self):
        with override_settings(RASTISI_DNS_MONITOR_ENABLED=False), mock.patch.object(monitor, "run_due") as run_due:
            report = json.loads(self.run_edge())
        run_due.assert_not_called()
        self.assertNotIn("dns_monitor", report)

    def test_health_probes_are_not_part_of_the_edge_tick(self):
        with override_settings(RASTISI_DOMAIN_HEALTH_ENABLED=True), mock.patch.object(health, "run_due") as run_due:
            report = json.loads(self.run_edge())
        run_due.assert_not_called()
        self.assertNotIn("domain_health", report)


class DeadlineTests(EdgeHarness):
    def test_the_health_run_starts_no_new_check_after_its_deadline_and_leaves_the_domain_due(self):
        domain = self.domain("slow.example.com", is_primary=True)
        counts = health.run_due(None, now=T0, deadline=time.monotonic() - 1)
        self.assertEqual(counts["checked"], 0)
        self.assertTrue(counts["deadline_reached"])
        self.assertEqual(health.due_count(now=T0), 1)
        self.assertFalse(DomainInfrastructure.objects.filter(domain=domain, health_checked_at__isnull=False).exists())

    def test_a_deadline_in_the_future_changes_nothing(self):
        self.domain("fast.example.com", is_primary=True)
        fake = mock.MagicMock()
        with mock.patch.object(health, "observe", return_value=health.Observation(health.HEALTHY)):
            counts = health.run_due(fake, now=T0, deadline=time.monotonic() + 60)
        self.assertNotIn("deadline_reached", counts)
        self.assertEqual((counts["checked"], counts["healthy"]), (1, 1))

    def test_the_dns_monitor_stops_at_its_deadline_and_the_domain_stays_due(self):
        domain = self.domain("waiting.example.com")
        DomainInfrastructure.objects.create(domain=domain, dns_monitor_state=monitor.WAITING, dns_next_check_at=T0 - timedelta(minutes=1))
        client = mock.MagicMock()
        counts = monitor.run_due(client, now=T0, deadline=time.monotonic() - 1)
        self.assertEqual((counts["checked"], counts["errors"]), (0, 0))
        self.assertTrue(counts["deadline_reached"])
        client.query.assert_not_called()
        self.assertEqual(monitor.due_count(now=T0), 1)

    def test_without_a_deadline_the_counts_keep_their_original_shape(self):
        self.assertEqual(monitor.run_due(mock.MagicMock(), now=T0), {"checked": 0, "ready": 0, "expired": 0, "errors": 0})
        self.assertNotIn("deadline_reached", health.run_due(None, now=T0))


class HealthJobCommandTests(EdgeHarness):
    def run_health(self, *args):
        out = io.StringIO()
        call_command("check_domain_health", *args, stdout=out)
        return out.getvalue()

    def test_it_is_a_no_op_while_the_flag_is_off(self):
        with override_settings(RASTISI_DOMAIN_HEALTH_ENABLED=False), mock.patch.object(health, "run_due") as run_due:
            text = self.run_health()
        run_due.assert_not_called()
        self.assertIn("RASTISI_DOMAIN_HEALTH_ENABLED is off", text)

    def test_an_overlapping_run_skips_and_exits_zero(self):
        with override_settings(RASTISI_DOMAIN_HEALTH_ENABLED=True), \
                mock.patch("apps.core.job_lock.single_instance", return_value=Held()), mock.patch.object(health, "run_due") as run_due:
            text = self.run_health()
        run_due.assert_not_called()
        self.assertIn("skipped: another check_domain_health is still running", text)

    def test_dry_run_counts_due_domains_and_probes_nothing(self):
        self.domain("probe-me.example.com", is_primary=True)
        with override_settings(RASTISI_DOMAIN_HEALTH_ENABLED=True), mock.patch.object(health, "run_due") as run_due, \
                mock.patch("apps.stores.services.dns_client.DnsPythonClient") as client:
            report = json.loads(self.run_health("--dry-run"))
        run_due.assert_not_called()
        client.assert_not_called()
        self.assertEqual((report["dry_run"], report["due"]), (True, 1))
        self.assertFalse(DomainInfrastructure.objects.exists())

    def test_a_run_passes_its_limit_and_a_deadline_and_reports_the_counts(self):
        with override_settings(RASTISI_DOMAIN_HEALTH_ENABLED=True), mock.patch("apps.stores.services.dns_client.DnsPythonClient"), \
                mock.patch.object(health, "run_due", return_value={"checked": 3, "errors": 0}) as run_due:
            before = time.monotonic()
            report = json.loads(self.run_health("--limit", "7", "--max-seconds", "100"))
        self.assertEqual(run_due.call_args.kwargs["limit"], 7)
        self.assertGreaterEqual(run_due.call_args.kwargs["deadline"], before + 100)
        self.assertEqual(report["checked"], 3)
        self.assertFalse(report["dry_run"])


class JobRunRecordTests(EdgeHarness):
    def test_a_successful_health_run_is_recorded_with_its_report(self):
        with override_settings(RASTISI_DOMAIN_HEALTH_ENABLED=True), mock.patch("apps.stores.services.dns_client.DnsPythonClient"), \
                mock.patch.object(health, "run_due", return_value={"checked": 3, "errors": 0, "avg_seconds_per_domain": 0.4}):
            call_command("check_domain_health", stdout=io.StringIO())
        row = DomainJobRun.objects.get(job="check_domain_health")
        self.assertEqual((row.last_status, row.consecutive_failures), ("ok", 0))
        self.assertIsNotNone(row.last_success_at)
        self.assertEqual(row.last_report["avg_seconds_per_domain"], 0.4)

    def test_a_failed_run_keeps_the_previous_success_and_counts_the_failure(self):
        with override_settings(RASTISI_DOMAIN_HEALTH_ENABLED=True), mock.patch("apps.stores.services.dns_client.DnsPythonClient"), \
                mock.patch.object(health, "run_due", return_value={"checked": 1}):
            call_command("check_domain_health", stdout=io.StringIO())
        first_success = DomainJobRun.objects.get(job="check_domain_health").last_success_at
        with override_settings(RASTISI_DOMAIN_HEALTH_ENABLED=True), mock.patch("apps.stores.services.dns_client.DnsPythonClient"), \
                mock.patch.object(health, "run_due", side_effect=RuntimeError("boom")), self.assertRaises(RuntimeError):
            call_command("check_domain_health", stdout=io.StringIO())
        row = DomainJobRun.objects.get(job="check_domain_health")
        self.assertEqual((row.last_status, row.consecutive_failures, row.last_success_at), ("failed", 1, first_success))

    def test_the_edge_tick_records_its_cycle_but_a_dry_run_and_a_skip_do_not(self):
        call_command("process_domain_edge", "--dry-run", stdout=io.StringIO())
        self.assertFalse(DomainJobRun.objects.filter(job="process_domain_edge").exists())
        with mock.patch("apps.core.job_lock.single_instance", return_value=Held()):
            call_command("process_domain_edge", stdout=io.StringIO())
        self.assertFalse(DomainJobRun.objects.filter(job="process_domain_edge").exists())
        call_command("process_domain_edge", stdout=io.StringIO())
        row = DomainJobRun.objects.get(job="process_domain_edge")
        self.assertEqual((row.last_status, row.consecutive_failures), ("ok", 0))
        self.assertIn("collected", row.last_report)


class EdgeSymptomTests(EdgeHarness):
    def beat(self, *, at=NOW, nginx_ok=True):
        Path(self.tmp, "spool/results/heartbeat.json").write_text(json.dumps({"ts": int(at), "nginx_ok": nginx_ok, "managed_domains": 2}))

    def checks(self, *, after_seconds=0):
        return {c["check"]: c for c in health_check.collect_domain_edge(T0 + timedelta(seconds=after_seconds))}

    def test_nothing_is_reported_when_the_edge_is_not_configured(self):
        with override_settings(RASTISI_EDGE_SPOOL_DIR=""):
            self.assertEqual(health_check.collect_domain_edge(T0), [])
            self.assertFalse([c for c in health_check.collect(T0) if c["check"].startswith("domain_edge")])

    def test_the_symptoms_are_part_of_the_background_job_health(self):
        self.beat()
        names = {c["check"] for c in health_check.collect(T0)}
        self.assertLessEqual({"domain_edge_agent", "domain_edge_operations_stuck"}, names)

    def test_a_fresh_heartbeat_is_ok(self):
        self.beat()
        self.assertEqual(self.checks(after_seconds=60)["domain_edge_agent"]["level"], health_check.OK)

    def test_the_agent_is_a_warning_after_five_minutes_and_critical_after_thirty(self):
        self.beat()
        for seconds, level in ((299, health_check.OK), (301, health_check.WARN), (1799, health_check.WARN), (1801, health_check.CRIT)):
            with self.subTest(age=seconds):
                self.assertEqual(self.checks(after_seconds=seconds)["domain_edge_agent"]["level"], level)

    def test_a_missing_heartbeat_is_a_warning_that_names_the_cause(self):
        check = self.checks()["domain_edge_agent"]
        self.assertEqual(check["level"], health_check.WARN)
        self.assertIn("never written a heartbeat", check["detail"])

    def test_an_agent_reporting_a_failed_nginx_test_is_flagged_even_while_alive(self):
        self.beat(nginx_ok=False)
        checks = self.checks(after_seconds=30)
        self.assertEqual(checks["domain_edge_agent"]["level"], health_check.OK)
        self.assertEqual(checks["domain_edge_nginx"]["level"], health_check.WARN)

    def test_stuck_operations_are_graded_by_how_long_they_have_been_due(self):
        self.beat()
        domain = self.domain("stuck.example.com")
        operation = Op.objects.create(domain=domain, hostname=domain.hostname, kind=Op.Kind.PROVISION, not_before=T0 - timedelta(minutes=10))
        self.assertEqual(self.checks()["domain_edge_operations_stuck"]["level"], health_check.OK)
        for minutes, level in ((29, health_check.OK), (31, health_check.WARN), (121, health_check.CRIT)):
            Op.objects.filter(pk=operation.pk).update(not_before=T0 - timedelta(minutes=minutes))
            with self.subTest(minutes=minutes):
                self.assertEqual(self.checks()["domain_edge_operations_stuck"]["level"], level)

    def test_an_operation_retrying_after_a_backoff_is_not_stuck(self):
        self.beat()
        domain = self.domain("retry.example.com")
        Op.objects.create(domain=domain, hostname=domain.hostname, kind=Op.Kind.RENEW, not_before=T0 + timedelta(hours=3))
        self.assertEqual(self.checks()["domain_edge_operations_stuck"]["level"], health_check.OK)

    def test_finished_operations_are_never_counted(self):
        self.beat()
        domain = self.domain("done.example.com")
        Op.objects.create(domain=domain, hostname=domain.hostname, kind=Op.Kind.PROVISION, status=Op.Status.SUCCEEDED, not_before=T0 - timedelta(days=2))
        self.assertEqual(self.checks()["domain_edge_operations_stuck"]["level"], health_check.OK)

    def test_the_command_exit_status_follows_the_worst_edge_symptom(self):
        # No heartbeat: WARNING (exit 1), reported by the health command instead of by every minute's tick.
        with mock.patch.object(health_check, "collect", return_value=health_check.collect_domain_edge(T0)), self.assertRaises(SystemExit) as raised:
            call_command("check_background_jobs", stdout=io.StringIO())
        self.assertEqual(raised.exception.code, 1)


class MonitorSymptomTests(EdgeHarness):
    def beat(self):
        Path(self.tmp, "spool/results/heartbeat.json").write_text(json.dumps({"ts": int(NOW), "nginx_ok": True, "managed_domains": 1}))

    def checks(self):
        return {c["check"]: c for c in health_check.collect_domain_edge(T0 + timedelta(seconds=10))}

    def test_a_cycle_that_never_ran_is_a_warning_and_a_stale_one_is_graded(self):
        self.beat()
        self.assertEqual(self.checks()["domain_edge_cycle"]["level"], health_check.WARN)
        for minutes, level in ((5, health_check.OK), (11, health_check.WARN), (31, health_check.CRIT)):
            DomainJobRun.objects.update_or_create(job="process_domain_edge", defaults={"last_success_at": T0 - timedelta(minutes=minutes), "last_status": "ok"})
            with self.subTest(age=minutes):
                self.assertEqual(self.checks()["domain_edge_cycle"]["level"], level)

    def test_health_symptoms_exist_only_while_the_monitor_is_enabled(self):
        self.beat()
        with override_settings(RASTISI_DOMAIN_HEALTH_ENABLED=False):
            self.assertFalse({"domain_health_job", "domain_health_backlog"} & set(self.checks()))
        with override_settings(RASTISI_DOMAIN_HEALTH_ENABLED=True):
            checks = self.checks()
            self.assertEqual(checks["domain_health_job"]["level"], health_check.WARN)     # never ran
            self.assertEqual(checks["domain_health_backlog"]["level"], health_check.OK)   # nothing monitored, nothing late

    def test_a_late_backlog_is_a_warning_and_a_long_one_is_critical(self):
        self.beat()
        domain = self.domain("late.example.com", is_primary=True)
        with override_settings(RASTISI_DOMAIN_HEALTH_ENABLED=True):
            for minutes, level in ((5, health_check.OK), (20, health_check.WARN), (90, health_check.CRIT)):
                DomainInfrastructure.objects.update_or_create(domain=domain, defaults={"health_next_check_at": T0 - timedelta(minutes=minutes), "health_checked_at": T0})
                with self.subTest(late=minutes):
                    self.assertEqual(self.checks()["domain_health_backlog"]["level"], level)
