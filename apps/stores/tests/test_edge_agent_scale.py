"""Scale profile of the edge at N managed domains (N = 10, 100, 1000 via ``RASTISI_SCALE_DOMAINS``) with continuous client traffic. Standard library only.

Real: Nginx (``-t``, graceful reload, 2 workers), TLS to every sampled host, the real agent (templates, conflict detection through
``nginx -T``, locks, atomic writes), concurrent client traffic on an unrelated domain during every phase.
Synthetic: the certificate issuer (a local CA via ``openssl`` with EC keys, standing in for Certbot: the ACME protocol is covered by the Pebble
job, not here), so the numbers below measure OUR edge, not a CA.

How the population is built (stated, not hidden): up to 100 domains are provisioned one by one through the real agent. Above that, the first N
domains are seeded with the agent's own HTTPS template plus one certificate each and ONE reload (provisioning 1000 domains one at a time would
spend the whole job on 2000 reloads); then K further domains are provisioned through the real agent ON TOP of the full population, which is the
operation that matters at scale. Measured and printed as ``SCALE_PROFILE {...}`` (and written to ``RASTISI_SCALE_EVIDENCE`` when set).
"""

import json
import os
import random
import statistics
import subprocess
import threading
import time
import unittest
from pathlib import Path

from apps.stores.tests.test_edge_agent_integration import (
    EDGE_ENV_OK, EDGE_SKIP_REASON, NginxEdgeMixin, agent_mod, leaf_sha256,
)

SCALE_N = int(os.environ.get("RASTISI_SCALE_DOMAINS", "0") or 0)
EXTRA = int(os.environ.get("RASTISI_SCALE_EXTRA_PROVISIONS", "5"))
RENEWALS = int(os.environ.get("RASTISI_SCALE_RENEWALS", "10"))
STEADY = "steady.scale.example"


def percentile(values, q):
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(len(ordered) * q))]


def nginx_rss_kb(pid_file: str) -> dict:
    """Resident memory of the Nginx master and its workers, read from /proc (no external tool)."""
    try:
        master = int(Path(pid_file).read_text().strip())
    except (OSError, ValueError):
        return {"master": 0, "workers": 0, "worker_count": 0}

    def rss(pid):
        try:
            for line in Path(f"/proc/{pid}/status").read_text().splitlines():
                if line.startswith("VmRSS:"):
                    return int(line.split()[1])
        except OSError:
            pass
        return 0

    workers = []
    for entry in os.listdir("/proc"):
        if entry.isdigit():
            try:
                fields = Path(f"/proc/{entry}/stat").read_text().rsplit(")", 1)[1].split()
            except OSError:
                continue
            if int(fields[1]) == master:
                workers.append(int(entry))
    return {"master": rss(master), "workers": sum(rss(p) for p in workers), "worker_count": len(workers)}


@unittest.skipUnless(EDGE_ENV_OK and SCALE_N > 0, EDGE_SKIP_REASON + " and RASTISI_SCALE_DOMAINS=<n>")
class ScaleProfileTests(NginxEdgeMixin, unittest.TestCase):
    certbot_newkey = ["-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256"]
    nginx_workers = 2

    @classmethod
    def configure(cls, raw):
        return {**raw, "max_domains": 20000, "max_issuances_per_hour": 10_000_000, "served_check_timeout_seconds": 60, "command_timeout_seconds": 300}

    @classmethod
    def setUpClass(cls):
        cls.start_edge()

    @classmethod
    def tearDownClass(cls):
        cls.stop_edge()

    # -- helpers -------------------------------------------------------------------------------------------------------------
    def host(self, i):
        return f"d{i}.scale.example"

    def issue(self, host):
        subprocess.run([f"{self.tmp}/fake-certbot", "certonly", "--cert-name", host], check=True, capture_output=True, timeout=60)

    def seed(self, count):
        for i in range(count):
            host = self.host(i)
            self.issue(host)
            agent_mod.atomic_write(self.cfg.conf_path(host), agent_mod.render_https(host, self.cfg).encode())
        ok, out = self.agent.nginx_test()
        self.assertTrue(ok, out[-300:])
        self.agent.nginx_reload()

    def wait_serving(self, host, timeout=60):
        deadline = time.time() + timeout
        while True:
            try:
                if self.client_get(host)[0] == 200:
                    return
            except OSError:
                pass
            if time.time() > deadline:
                self.fail(f"{host} never started serving")
            time.sleep(0.2)

    def timed(self, fn):
        started = time.perf_counter()
        fn()
        return time.perf_counter() - started

    # -- the profile ---------------------------------------------------------------------------------------------------------
    def test_profile(self):
        n = SCALE_N
        evidence = {"domains": n, "mode": "provisioned_one_by_one" if n <= 100 else "seeded_then_provisioned_on_top", "workers": self.nginx_workers}
        self.agent.provision(STEADY)
        stats = {"total": 0, "errors": 0, "lat": []}
        stop = threading.Event()
        threads = [threading.Thread(target=self.traffic, args=(STEADY, stop, stats), daemon=True) for _ in range(3)]
        [t.start() for t in threads]
        try:
            time.sleep(0.5)
            started = time.perf_counter()
            per_domain = []
            if n <= 100:
                for i in range(n):
                    per_domain.append(self.timed(lambda host=self.host(i): self.agent.provision(host)))
            else:
                self.seed(n)
            evidence["population_seconds"] = round(time.perf_counter() - started, 2)
            if per_domain:
                evidence["provision_seconds"] = {"p50": round(percentile(per_domain, 0.5), 3), "p95": round(percentile(per_domain, 0.95), 3), "max": round(max(per_domain), 3)}
            managed = len([f for f in os.listdir(self.cfg.nginx_conf_dir) if f.endswith(".conf")])
            self.assertEqual(managed, n + 1)  # the population plus the steady domain

            # the costs that grow with N: validation, reload, memory, the conflict scan (nginx -T) that every provisioning performs
            captured = {}
            evidence["nginx_t_seconds"] = round(self.timed(lambda: captured.update(result=self.agent.nginx_test())), 3)
            self.assertTrue(captured["result"][0], captured["result"][1][-300:])
            evidence["server_names_hash_warning"] = "could not build optimal server_names_hash" in captured["result"][1]
            evidence["nginx_T_dump_seconds"] = round(self.timed(self.agent.nginx_dump), 3)
            evidence["reload_command_seconds"] = round(self.timed(self.agent.nginx_reload), 3)
            time.sleep(1.0)
            evidence["nginx_rss_kb"] = nginx_rss_kb(f"{self.tmp}/nginx.pid")
            evidence["config_dir_bytes"] = sum(f.stat().st_size for f in Path(self.cfg.nginx_conf_dir).glob("*.conf"))

            # the operation that matters at scale: provisioning NEW domains on top of the full population, under traffic
            extra = [self.timed(lambda host=f"new{i}.scale.example": self.agent.provision(host)) for i in range(EXTRA)]
            evidence["provision_on_top_seconds"] = {"count": EXTRA, "p50": round(percentile(extra, 0.5), 3), "max": round(max(extra), 3)}

            # renewals under traffic: new certificates are served after a graceful reload, with no client error
            renewal_hosts = [self.host(i) for i in range(min(RENEWALS, n))]
            Path(f"{self.tmp}/le/FORCE_NEW").write_text("1")
            try:
                renew = [self.timed(lambda host=host: self.agent.renew(host)) for host in renewal_hosts]
            finally:
                os.unlink(f"{self.tmp}/le/FORCE_NEW")
            evidence["renewal_seconds"] = {"count": len(renew), "p50": round(percentile(renew, 0.5), 3), "max": round(max(renew), 3) if renew else 0}

            # a random sample of the population really serves its own certificate
            rng = random.Random(7)
            sample = rng.sample(range(n), min(25, n))
            for i in sample:
                host = self.host(i)
                self.wait_serving(host)
                status, body, fingerprint = self.client_get(host)
                self.assertEqual((status, body.strip()), (200, f"app-for-{host}"))
                self.assertEqual(fingerprint, leaf_sha256(f"{self.cfg.live(host)}/fullchain.pem"))
            evidence["sampled_hosts_verified"] = len(sample)
        finally:
            stop.set()
            [t.join(timeout=15) for t in threads]
        lat = stats["lat"]
        evidence["traffic"] = {
            "requests": stats["total"], "errors": stats["errors"], "p50_ms": round(statistics.median(lat), 1) if lat else 0,
            "p95_ms": round(percentile(lat, 0.95), 1), "p99_ms": round(percentile(lat, 0.99), 1), "max_ms": round(max(lat), 1) if lat else 0,
        }
        line = "SCALE_PROFILE " + json.dumps(evidence, sort_keys=True)
        print("\n" + line)
        if target := os.environ.get("RASTISI_SCALE_EVIDENCE"):
            Path(target).mkdir(parents=True, exist_ok=True)
            Path(target, f"scale-{n}.json").write_text(json.dumps(evidence, indent=2, sort_keys=True))
        self.assertGreater(stats["total"], 100)
        self.assertEqual(stats["errors"], 0, "an unrelated domain saw errors while the edge grew, reloaded and renewed")
        self.assertLess(percentile(lat, 0.99), 5000, "tail latency during reloads is out of bounds")
