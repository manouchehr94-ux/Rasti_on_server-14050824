# Edge scale profile (measured)

Measured by `apps/stores/tests/test_edge_agent_scale.py` in the `edge-scale` job of the `Domain edge integration` workflow: [run 48482486875, job 148933241473](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/48482486875/job/148933241473), commit `e112497`, GitHub-hosted `ubuntu-24.04` runner, Nginx 2 workers, **synthetic CA with EC keys** (not Certbot: the ACME protocol is exercised separately against Pebble). Three client threads hammered one unrelated domain over verified HTTPS during every phase. These are the figures of one run on a shared CI runner, not a capacity promise.

| Managed domains | 10 | 100 | 1000 |
|---|---|---|---|
| How the population was built | provisioned one by one through the real agent | same | **seeded** with the agent's own HTTPS template, one certificate each, ONE reload (provisioning 1000 one by one would be 2000 reloads) |
| Time to build the population | 6.6 s | 90.7 s | 61.1 s (seeding) |
| Provision one domain (real agent) | p50 0.67 s | p50 0.90 s, p95 1.14 s | **p50 8.5 s** (5 new domains on top of the 1000) |
| `nginx -t` | 0.017 s | 0.11 s | 1.17 s |
| `nginx -T` (the conflict scan every provisioning performs) | 0.017 s | 0.12 s | 1.05 s |
| Reload command | 0.018 s | 0.11 s | 1.04 s |
| Renew one certificate (10 renewals) | p50 0.39 s | 0.48 s | 2.7 s |
| Nginx memory (master + 2 workers) | 10 + 17 MB | 24 + 45 MB | 148 + 168 MB |
| Sampled hosts that served their own certificate | 10 of 10 | 25 of 100 | 25 of 1000 |
| Client requests during the run / errors | 3,748 / **0** | 24,891 / **0** | 32,121 / **0** |
| Client latency p50 / p95 / p99 / max | 2.3 / 3.3 / 4.0 / 8.0 ms | 2.3 / 3.4 / 4.1 / 7.0 ms | 2.4 / 3.7 / 4.5 / 12.5 ms |
| `server_names_hash` warning from `nginx -t` | no | no | **yes** |

## What this shows

* Growing, reloading and renewing the edge did not produce a single client error at any size, and the client's tail latency did not move (graceful reload keeps the old workers serving).
* The cost per provisioning operation grows with the number of managed domains (every operation validates the whole configuration several times, scans `nginx -T` for conflicts and reloads twice). At 1000 domains a new domain takes about 8.5 s; extrapolating the same cost model to 5,000 (the agent's default `max_domains`) would be well beyond 30 s per operation. That is acceptable for the expected arrival rate but is the first thing to revisit (batching several jobs into one validation and reload per cycle) before the platform is expected to hold several thousand domains. Nothing was changed for it here.
* Nginx memory is dominated by the loaded certificates and grows roughly linearly: about 0.3 MB per domain in this configuration.
* Above a few hundred names Nginx warns `could not build optimal server_names_hash`. It still works; tune it once in the same `http { }` block (the include example in `deploy/domains/examples/nginx-include.conf.example` now says how: `server_names_hash_max_size 4096; server_names_hash_bucket_size 128;`).

## What it does not show

A public CA, real network latency to clients, a production-sized machine, or concurrent provisioning from several agents (there is exactly one agent and a global lock).
