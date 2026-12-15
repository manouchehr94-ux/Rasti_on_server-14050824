"""Scale profile of the edge at N managed domains (N = 10, 100, 1000 via ``RASTISI_SCALE_DOMAINS``) with continuous client traffic. Standard library only.

Real: Nginx (``-t``, graceful reload, 2 workers), TLS to every sampled host, the real agent (templates, conflict detection through
``nginx -T``, locks, atomic writes), concurrent client traffic on an unrelated domain during every phase.
Synthetic: the certificate issuer (a local CA via ``openssl`` with EC keys, standing in for Certbot: the ACME protocol is covered by the Pebble
job, not here), so the numbers below measure OUR edge, not a CA.

How the population is built (stated, not hidden): up to 100 domains are provisioned one by one through the real agent. Above that, the first N
domains are seeded with the agent's own HTTPS template plus one certificate each and ONE reload (provisioning 1000 domains one at a time would
spend the whole job on 2000 reloads); then K further domains are provisioned through the real agent ON TOP of the full population, which is the
operation that matters at scale. Measured and printed as ``SCALE_PROFILE {...}`` (and written to ``RASTISI_SCALE_EVIDENCE`` when set).

Nginx tuning. ``RASTISI_SCALE_NGINX_TUNING=tuned`` runs the same profile with the two ``server_names_hash`` directives read from the SHIPPED
``deploy/domains/examples/nginx-tuning.conf.example`` (so the file the operator copies is the file that is tested) and asserts that ``nginx -t``
no longer warns. The default (untuned) run records whether the warning appears. ``ServerNamesHashModelTests`` below needs no Nginx: it checks the
example's values against a model of Nginx's sizing loop; the model is a planning aid, the tuned run against real Nginx is the evidence.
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

ROOT = Path(__file__).resolve().parents[3]
TUNING_EXAMPLE = ROOT / "deploy" / "domains" / "examples" / "nginx-tuning.conf.example"
SCALE_N = int(os.environ.get("RASTISI_SCALE_DOMAINS", "0") or 0)
TUNED = os.environ.get("RASTISI_SCALE_NGINX_TUNING", "default") == "tuned"
EXTRA = int(os.environ.get("RASTISI_SCALE_EXTRA_PROVISIONS", "5"))
RENEWALS = int(os.environ.get("RASTISI_SCALE_RENEWALS", "10"))
STEADY = "steady.scale.example"


def tuning_directives() -> list[str]:
    """The uncommented directives of the shipped tuning example (``name value;`` lines, nothing else)."""
    return [line.strip() for line in TUNING_EXAMPLE.read_text(encoding="utf-8").splitlines() if line.strip() and not line.lstrip().startswith("#")]


def nginx_would_warn(names, max_size, bucket_size):
    """Model of ``ngx_hash_init`` for one server_names hash: True when Nginx cannot build the hash with the given sizes and prints
    "could not build optimal server_names_hash". A planning aid; the tuned scale run against real Nginx is the evidence."""
    mask = (1 << 64) - 1
    elt = lambda name: 8 + (len(name) + 2 + 7) // 8 * 8  # noqa: E731 - pointer size + name rounded up to the pointer size
    usable = bucket_size - 8
    keys = []
    for name in names:
        h = 0
        for byte in name.lower().encode():
            h = (h * 31 + byte) & mask
        keys.append((h, elt(name)))
    start = max(1, len(keys) // (usable // 16))
    if max_size > 10000 and keys and max_size // len(keys) < 100:
        return False  # Nginx jumps straight to max_size - 1000 and accepts it
    for size in range(start, max_size + 1):
        fill = [0] * size
        for h, e in keys:
            fill[h % size] += e
            if fill[h % size] > usable:
                break
        else:
            return False
    return True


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
    nginx_http_extra = " ".join(tuning_directives()) if TUNED else ""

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
        evidence = {"domains": n, "mode": "provisioned_one_by_one" if n <= 100 else "seeded_then_provisioned_on_top", "workers": self.nginx_workers,
                    "nginx_tuning": "tuned" if TUNED else "default", "http_directives": self.nginx_http_extra}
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
            if TUNED:
                self.assertFalse(evidence["server_names_hash_warning"], "the shipped tuning does not silence the server_names_hash warning at this size: " + captured["result"][1][-400:])
            report = self.agent.check_report()  # the operator's `check` command must agree with `nginx -t`
            self.assertEqual(report["server_names_hash_warning"], evidence["server_names_hash_warning"])
            self.assertTrue(report["nginx_valid"] and report["managed_dir_included"])
            evidence["check_report"] = report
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
            Path(target, f"scale-{n}-{'tuned' if TUNED else 'default'}.json").write_text(json.dumps(evidence, indent=2, sort_keys=True))
        self.assertGreater(stats["total"], 100)
        self.assertEqual(stats["errors"], 0, "an unrelated domain saw errors while the edge grew, reloaded and renewed")
        self.assertLess(percentile(lat, 0.99), 5000, "tail latency during reloads is out of bounds")


class ServerNamesHashModelTests(unittest.TestCase):
    """No Nginx needed: the shipped example is well-formed and, by the model, covers the agent's default capacity."""

    @staticmethod
    def hostnames(count, seed=5):
        import string

        rng = random.Random(seed)
        tlds = (".com", ".ir", ".co.ir", ".shop", ".store")
        return ["".join(rng.choice(string.ascii_lowercase + string.digits + "-") for _ in range(rng.randint(6, 30))).strip("-") + rng.choice(tlds) for _ in range(count)]

    def values(self):
        found = dict(line.rstrip(";").split() for line in tuning_directives())
        return int(found["server_names_hash_max_size"]), int(found["server_names_hash_bucket_size"])

    def test_the_example_contains_exactly_the_two_http_directives_and_nothing_else_is_active(self):
        self.assertEqual(sorted(line.split()[0] for line in tuning_directives()), ["server_names_hash_bucket_size", "server_names_hash_max_size"])
        self.assertTrue(all(line.endswith(";") for line in tuning_directives()))
        max_size, bucket = self.values()
        self.assertEqual(bucket & (bucket - 1), 0, "bucket size must be a power of two")
        self.assertGreaterEqual(bucket, 64)

    def test_nginx_defaults_warn_at_a_thousand_names_as_measured_on_real_nginx(self):
        self.assertTrue(nginx_would_warn([f"d{i}.scale.example" for i in range(1000)], 512, 64))  # the scale profile saw the warning at 1000
        self.assertFalse(nginx_would_warn([f"d{i}.scale.example" for i in range(100)], 512, 64))   # and not at 100

    def test_the_shipped_values_cover_the_agents_default_capacity_by_the_model(self):
        max_size, bucket = self.values()
        for count in (1000, 2000, 5000):
            with self.subTest(domains=count):
                self.assertFalse(nginx_would_warn(self.hostnames(count), max_size, bucket))
        self.assertFalse(nginx_would_warn([f"d{i}.scale.example" for i in range(1000)], max_size, bucket))

    def test_the_old_recommendation_is_not_enough_for_two_thousand_realistic_names(self):
        self.assertTrue(nginx_would_warn(self.hostnames(2000), 4096, 128))  # why the example no longer says 4096 / 128
