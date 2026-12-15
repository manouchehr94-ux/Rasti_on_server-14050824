"""Health-monitor capacity, fairness and backlog at 100, 1,000 and 5,000 synthetic domains. Every probe is a fake: nothing here touches a network.

What these tests prove: the scheduling and bookkeeping (each domain observed exactly once per sweep, oldest-due first, unhealthy domains
prioritised without starving the healthy ones, suspended domains never occupying a slot, overlapping runs never duplicating an observation,
backlog and overdue figures, and a capacity statement that refuses to claim anything without a measured per-domain time).
What they do NOT prove: how long a REAL probe takes. Real TLS, HTTP and DNS latency is not measured by any test; the Domain Center shows the
average of the real runs, and ``capacity()`` is only as good as that measurement."""

import threading
import time
from datetime import timedelta

from django.test import TestCase, override_settings

from apps.stores.models import DomainInfrastructure, Store, StoreDomain
from apps.stores.services import dns_diagnostics as dd
from apps.stores.services import domain_health_service as health
from apps.stores.services import domain_identity_service as identity
from apps.stores.tests.test_domain_health import OURS, T0, tls

V = StoreDomain.VerificationStatus


class ThreadSafeProbes:
    """Fake probes that count every call per host under a lock (workers call them concurrently)."""

    def __init__(self, delay: float = 0.0, bad=()):
        self.lock = threading.Lock()
        self.seen: dict = {}
        self.delay, self.bad = delay, set(bad)
        self.in_flight = 0
        self.max_in_flight = 0

    def probes(self):
        def _tls(host):
            with self.lock:
                self.seen[host] = self.seen.get(host, 0) + 1
                self.in_flight += 1
                self.max_in_flight = max(self.max_in_flight, self.in_flight)
            try:
                if self.delay:
                    time.sleep(self.delay)
                return tls(host not in self.bad)
            finally:
                with self.lock:
                    self.in_flight -= 1

        def _identity(domain):
            return identity.IdentityResult(True, identity.OK)

        def _discover(host, client, **kw):
            return dd.DomainDiscovery(hostname=host, zone="example.com", ns_names=("a.ns.example",), terminal_a=(OURS,))

        return health.Probes(tls=_tls, identity=_identity, discover=_discover)


def populate(count: int, tag: str) -> list:
    """``count`` active stores, each with one primary, verified custom domain (the shape the monitor selects). ``tag`` is ONE character."""
    stores = Store.objects.bulk_create([
        Store(name=f"{tag}{i}", slug=f"{tag}-cap-{i}", admin_subdomain=f"{tag}cap{i}", platform_code=f"{tag}{i:08d}", status=Store.Status.ACTIVE)
        for i in range(count)
    ], batch_size=400)
    stores = list(Store.objects.filter(slug__startswith=f"{tag}-cap-").order_by("pk"))
    StoreDomain.objects.bulk_create([
        StoreDomain(
            store=store, hostname=f"{tag}{i}.cap.example.com", domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN, verification_status=V.VERIFIED,
            verified_at=T0, is_primary=True, routing_status=StoreDomain.RoutingStatus.CONNECTED, tls_status=StoreDomain.TlsStatus.READY,
        ) for i, store in enumerate(stores)
    ], batch_size=400)
    return list(StoreDomain.objects.filter(hostname__endswith=".cap.example.com", hostname__startswith=tag).select_related("store").order_by("pk"))


@override_settings(RASTISI_CUSTOM_DOMAIN_A_TARGETS=(OURS,), RASTISI_CUSTOM_DOMAIN_CNAME_TARGET="")
class SweepTests(TestCase):
    """One full 15-minute sweep: three runs, five minutes apart, each taking an equal share of the active domains."""

    def sweep(self, count, tag, *, workers):
        populate(count, tag)
        per_run = -(-count // 3)
        fake = ThreadSafeProbes()
        results = [
            health.run_due(None, now=T0 + timedelta(minutes=5 * run), limit=per_run, probes=fake.probes(), workers=workers) for run in range(3)
        ]
        # every domain was observed exactly once in the sweep: no domain skipped, none observed twice
        self.assertEqual(len(fake.seen), count)
        self.assertEqual(set(fake.seen.values()), {1})
        self.assertEqual(sum(r["checked"] for r in results), count)
        self.assertTrue(all(r["errors"] == 0 and "deadline_reached" not in r for r in results))
        self.assertEqual(DomainInfrastructure.objects.filter(
            domain__hostname__startswith=tag, domain__hostname__endswith=".cap.example.com", health_state="healthy").count(), count)
        # nothing is due or late just before the first domain's next check, and the whole population is due again after the sweep
        self.assertEqual((health.backlog(T0 + timedelta(minutes=14))["due"], health.backlog(T0 + timedelta(minutes=14))["late"]), (0, 0))
        after = health.backlog(T0 + timedelta(minutes=45))
        self.assertEqual((after["active"], after["due"], after["late"], after["never_checked"]), (count, count, count, 0))
        return results

    def test_100_domains_are_swept_once_in_fifteen_minutes(self):
        self.sweep(100, "a", workers=1)

    def test_1000_domains_are_swept_once_in_fifteen_minutes_by_a_worker_pool(self):
        results = self.sweep(1000, "b", workers=8)
        self.assertEqual(results[0]["workers"], 8)

    def test_5000_domains_are_swept_once_in_fifteen_minutes_by_a_worker_pool(self):
        self.sweep(5000, "c", workers=16)

    def test_too_small_a_batch_leaves_a_visible_backlog_instead_of_pretending(self):
        populate(300, "d")
        fake = ThreadSafeProbes()
        for run in range(3):
            health.run_due(None, now=T0 + timedelta(minutes=5 * run), limit=50, probes=fake.probes(), workers=4)
        backlog = health.backlog(T0 + timedelta(minutes=15))
        self.assertEqual(len(fake.seen), 150)
        self.assertEqual((backlog["never_checked"], backlog["due"]), (150, 200))   # 150 never reached + the 50 of the first run, due again
        later = health.backlog(T0 + timedelta(minutes=60))
        self.assertGreater(later["late"], 0)
        self.assertGreater(later["oldest_late_minutes"], 0)


@override_settings(RASTISI_CUSTOM_DOMAIN_A_TARGETS=(OURS,), RASTISI_CUSTOM_DOMAIN_CNAME_TARGET="")
class SelectionTests(TestCase):
    def set_state(self, domains, state, next_check):
        for domain in domains:
            DomainInfrastructure.objects.update_or_create(domain=domain, defaults={"health_state": state, "health_next_check_at": next_check, "health_checked_at": T0})

    def test_the_oldest_due_domains_are_taken_first(self):
        domains = populate(10, "e")
        for age, domain in enumerate(domains):   # domain 0 is the least overdue, domain 9 the most
            self.set_state([domain], "healthy", T0 - timedelta(minutes=age))
        chosen = health.select_due(T0, 3)
        self.assertEqual([d.pk for d in chosen], [domains[9].pk, domains[8].pk, domains[7].pk])

    def test_never_checked_domains_come_before_scheduled_ones(self):
        domains = populate(6, "f")
        self.set_state(domains[:3], "healthy", T0 - timedelta(minutes=30))
        chosen = health.select_due(T0, 3)
        self.assertEqual({d.pk for d in chosen}, {d.pk for d in domains[3:]})

    def test_unhealthy_domains_are_served_first_but_never_take_more_than_their_share_while_healthy_ones_wait(self):
        domains = populate(40, "g")
        bad, good = domains[:30], domains[30:]
        self.set_state(bad, "down", T0 - timedelta(minutes=1))
        self.set_state(good, "healthy", T0 - timedelta(minutes=20))   # the healthy ones are MORE overdue
        chosen = health.select_due(T0, 10)
        self.assertEqual(len(chosen), 10)
        chosen_bad = [d for d in chosen if d.pk in {b.pk for b in bad}]
        self.assertEqual(len(chosen_bad), 5)                       # half the run is reserved for the unhealthy...
        self.assertEqual([d.pk for d in chosen[:5]], [d.pk for d in chosen_bad])   # ...and they are observed first
        self.assertEqual(len([d for d in chosen if d.pk in {g.pk for g in good}]), 5)  # the healthy sweep is not starved by an outage

    def test_unused_share_flows_to_the_other_side(self):
        domains = populate(20, "h")
        self.set_state(domains, "down", T0 - timedelta(minutes=1))
        self.assertEqual(len(health.select_due(T0, 10)), 10)       # nothing healthy is waiting: all slots go to the unhealthy
        self.set_state(domains[:3], "down", T0 - timedelta(minutes=1))
        self.set_state(domains[3:], "healthy", T0 - timedelta(minutes=1))
        chosen = health.select_due(T0, 10)
        self.assertEqual(len(chosen), 10)
        self.assertEqual(len([d for d in chosen if d.pk in {b.pk for b in domains[:3]}]), 3)   # fewer unhealthy than their share: the rest is healthy

    def test_suspended_domains_never_occupy_a_slot_and_are_reported_separately(self):
        domains = populate(60, "i")
        suspended, normal = domains[:50], domains[50:]
        for domain in suspended:
            DomainInfrastructure.objects.create(domain=domain, suspended_at=T0, suspension_reason="operator")   # next check NULL: due forever before the fix
        chosen = health.select_due(T0, 10)
        self.assertEqual({d.pk for d in chosen}, {d.pk for d in normal})
        fake = ThreadSafeProbes()
        counts = health.run_due(None, now=T0, limit=10, probes=fake.probes(), workers=1)
        self.assertEqual((counts["checked"], counts["skipped"], counts["selected"]), (10, 0, 10))
        self.assertEqual(len(fake.seen), 10)
        backlog = health.backlog(T0)
        self.assertEqual((backlog["active"], backlog["excluded_suspended"]), (10, 50))
        self.assertEqual(health.due_count(now=T0), 0)

    def test_a_restored_domain_is_picked_up_again(self):
        (domain,) = populate(1, "j")
        DomainInfrastructure.objects.create(domain=domain, suspended_at=T0, suspension_reason="operator")
        self.assertEqual(health.select_due(T0, 5), [])
        DomainInfrastructure.objects.filter(domain=domain).update(suspended_at=None, suspension_reason="")
        self.assertEqual([d.pk for d in health.select_due(T0, 5)], [domain.pk])


@override_settings(RASTISI_CUSTOM_DOMAIN_A_TARGETS=(OURS,), RASTISI_CUSTOM_DOMAIN_CNAME_TARGET="")
class ConcurrencyAndTimingTests(TestCase):
    def test_probes_run_concurrently_up_to_the_worker_limit_and_no_further(self):
        populate(40, "k")
        fake = ThreadSafeProbes(delay=0.03)
        counts = health.run_due(None, now=T0, limit=40, probes=fake.probes(), workers=4)
        self.assertEqual(counts["checked"], 40)
        self.assertGreater(fake.max_in_flight, 1)
        self.assertLessEqual(fake.max_in_flight, 4)

    def test_one_worker_never_overlaps_probes(self):
        populate(10, "l")
        fake = ThreadSafeProbes(delay=0.005)
        health.run_due(None, now=T0, limit=10, probes=fake.probes(), workers=1)
        self.assertEqual(fake.max_in_flight, 1)

    def test_a_crashing_probe_in_a_worker_is_isolated_and_retried_soon(self):
        domains = populate(12, "m")
        broken = domains[5].hostname

        class Crashing(ThreadSafeProbes):
            def probes(self):
                inner = super().probes()

                def _tls(host):
                    if host == broken:
                        raise RuntimeError("probe crashed")
                    return inner.tls(host)
                return health.Probes(tls=_tls, identity=inner.identity, discover=inner.discover)

        counts = health.run_due(None, now=T0, limit=12, probes=Crashing().probes(), workers=4)
        self.assertEqual((counts["checked"], counts["errors"]), (11, 1))
        self.assertEqual(DomainInfrastructure.objects.get(domain=domains[5]).health_next_check_at, T0 + health.CHECK_EVERY_UNHEALTHY)

    def test_every_observation_is_stamped_when_it_was_made_not_when_the_run_began(self):
        populate(3, "n")
        before = time.time()
        health.run_due(None, limit=3, probes=ThreadSafeProbes(delay=0.02).probes(), workers=1)
        stamps = list(DomainInfrastructure.objects.exclude(health_checked_at=None).order_by("health_checked_at").values_list("health_checked_at", flat=True))
        self.assertEqual(len(stamps), 3)
        self.assertLess(stamps[0], stamps[-1])             # three sequential probes of 20 ms: three distinct moments
        self.assertGreaterEqual(stamps[0].timestamp(), before - 1)

    def test_the_deadline_stops_a_pool_run_and_leaves_the_rest_due(self):
        populate(60, "o")
        fake = ThreadSafeProbes(delay=0.02)
        counts = health.run_due(None, limit=60, probes=fake.probes(), workers=2, deadline=time.monotonic() + 0.15)
        self.assertTrue(counts["deadline_reached"])
        self.assertLess(counts["checked"], 60)
        self.assertGreater(counts["checked"], 0)
        self.assertEqual(health.due_count(), 60 - counts["checked"])    # the unreached domains were never claimed, so they are still due

    def test_the_run_reports_a_measured_time_per_domain(self):
        populate(5, "p")
        counts = health.run_due(None, now=T0, limit=5, probes=ThreadSafeProbes(delay=0.01).probes(), workers=1)
        self.assertGreaterEqual(counts["avg_seconds_per_domain"], 0.01)
        self.assertIn("elapsed_seconds", counts)


class CapacityStatementTests(TestCase):
    def test_without_a_measurement_nothing_is_claimed(self):
        stated = health.capacity(5000, workers=8, batch_limit=600, run_seconds=240, seconds_per_domain=None)
        self.assertEqual((stated["known"], stated["sustained"], stated["effective_interval_minutes"]), (False, None, None))

    def test_the_default_sized_monitor_does_not_keep_the_interval_at_5000_domains(self):
        stated = health.capacity(5000, workers=8, batch_limit=600, run_seconds=240, seconds_per_domain=1.5)
        self.assertEqual((stated["per_run"], stated["per_interval"], stated["sustained"]), (600, 1800, False))
        self.assertEqual(stated["effective_interval_minutes"], 42)      # ceil(15 * 5000 / 1800)

    def test_a_larger_pool_and_batch_keep_it(self):
        stated = health.capacity(5000, workers=32, batch_limit=2000, run_seconds=240, seconds_per_domain=1.5)
        self.assertEqual((stated["per_run"], stated["sustained"], stated["effective_interval_minutes"]), (2000, True, 15))

    def test_slow_probes_cap_the_run_by_time_not_by_the_batch_limit(self):
        stated = health.capacity(1000, workers=8, batch_limit=5000, run_seconds=240, seconds_per_domain=8.0)
        self.assertEqual(stated["per_run"], 240)                         # 240 s * 8 workers / 8 s
        self.assertFalse(stated["sustained"])

    def test_the_run_cadence_constant_matches_the_crontab(self):
        from pathlib import Path
        import re

        text = (Path(__file__).resolve().parents[3] / "deploy" / "cron" / "rastisi.crontab").read_text(encoding="utf-8")
        line = next(l for l in text.splitlines() if "check_domain_health" in l and not l.lstrip().startswith("#"))
        self.assertEqual(re.match(r"\*/(\d+)\s", line).group(1), str(health.RUN_EVERY_MINUTES))
