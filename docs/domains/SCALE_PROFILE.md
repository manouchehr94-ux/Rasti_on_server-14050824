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
* Above a few hundred names Nginx warns `could not build optimal server_names_hash`. It still works; tune it once in the same `http { }` block with the directives in `deploy/domains/examples/nginx-tuning.conf.example` (`server_names_hash_max_size 8192; server_names_hash_bucket_size 256;`). See "Nginx tuning at 1000 domains" below.

## What it does not show

A public CA, real network latency to clients, a production-sized machine, or concurrent provisioning from several agents (there is exactly one agent and a global lock).

## Nginx tuning at 1000 domains

The 1000-domain table above was measured with Nginx's **default** hash sizes. A second run at 1000 reads the two directives from the shipped `deploy/domains/examples/nginx-tuning.conf.example`, applies them to the same real Nginx and asserts that `nginx -t` no longer prints the warning and that the agent's `check` report agrees (`server_names_hash_warning`). Both runs are in the `edge-scale` job; their JSON evidence is uploaded as `scale-<n>-default.json` and `scale-1000-tuned.json`.

The values were chosen with a model of Nginx's own sizing loop (`ServerNamesHashModelTests` in the same test module; it needs no Nginx and is a planning aid, not evidence). By that model the old recommendation (`4096` / `128`) is enough at 1000 hostnames but not at 2000 realistic ones, while `8192` / `256` covers 5000. It reproduces the measured facts: a warning at 1000 names with defaults, none at 100. Real Nginx confirmed the 1000 and 5000 cases for the synthetic hostnames of the profile (`dN.scale.example`); the model covers longer random hostnames. At 5000 domains (the agent's default `max_domains`) the on-demand `edge-scale-large` job was executed once on real Nginx (section "Executed evidence" below); it is not part of every run.

Not tested anywhere: `worker_rlimit_nofile`, `worker_connections`, `LimitNOFILE`. The rule in `deploy/domains/README.md` ("Nginx for 1,000+ domains") is derived from how Nginx works (certificates are read at load, a proxied request holds two sockets), not from a measurement. A production-sized machine, real client traffic and real ECDSA/RSA certificate mix may differ.

## Executed evidence

Commit `1f907c2`, GitHub-hosted `ubuntu-24.04` runners, Nginx from the runner image, synthetic CA with ECDSA P-256 certificates, three client threads on an unrelated domain. One run each; not a capacity promise. Workflow `Domain edge integration`: [run 48724507888](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/48724507888) (pull request, job 149778651611 for 1000 domains) and [run 48727148240](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/48727148240) (manual dispatch, job 149787320726 for 5000).

| | 1000, Nginx defaults | 1000, shipped tuning | 5000, shipped tuning (manual job) |
|---|---|---|---|
| `server_names_hash` warning in `nginx -t` | **yes** | **no** | **no** |
| Agent `check` report `server_names_hash_warning` | true | false | false |
| `nginx -t` / `nginx -T` / reload command | 1.24 / 1.13 / 1.07 s | 1.25 / 1.10 / 1.14 s | 4.13 / 3.94 / 3.89 s |
| Provision one new domain on top of the population | p50 8.9 s (5 domains) | p50 8.8 s (5 domains) | p50 **28.2 s** (2 domains) |
| Renew one certificate | p50 2.8 s (10 renewals) | p50 2.8 s (10 renewals) | p50 8.3 s (3 renewals) |
| Nginx memory, master + 2 workers | 145 + 167 MB | 145 + 167 MB | 604 + 775 MB (about 0.28 MB per domain) |
| Time to seed the population | 61.8 s | 62.3 s | 213.8 s |
| Sampled hosts that served their own certificate | 25 of 1000 | 25 of 1000 | 25 of 5000 |
| Client requests during the run / errors | 33,727 / **0** | 33,658 / **0** | 79,767 / **0** |
| Client latency p50 / p95 / p99 / max | 2.3 / 3.5 / 4.5 / 11.1 ms | 2.4 / 3.6 / 4.6 / 11.6 ms | 1.8 / 2.6 / 3.2 / 21.1 ms |

What this adds to the table above:

* The shipped tuning silences the warning on real Nginx at 1000 and at 5000 domains (the agent's default `max_domains`), and the tuning has no measurable cost at 1000.
* At 5000 domains one new provisioning takes about 28 s and a renewal about 8 s: the per-operation cost keeps growing with the population, roughly linearly (0.9 s at 100, 8.9 s at 1000, 28 s at 5000, in a configuration where every operation validates, scans and reloads the whole configuration). The agent's `command_timeout_seconds` (default 120 s) leaves a margin of about four times at 5000 on this runner; a slower disk or CPU reduces it. This is still the first thing to revisit (batching) if the platform is expected to hold several thousand domains.
* Tail latency of an unrelated domain stayed in single-digit milliseconds at the 99th percentile in all three runs, with zero errors during seeding, provisioning, renewals and the reloads between them.
* Still not measured: `worker_rlimit_nofile`, `worker_connections` or `LimitNOFILE` under real concurrency, RSA certificates (larger than the ECDSA ones used here), a production-sized host, and a public CA.
