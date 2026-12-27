# Edge domain agent (custom-domain provisioning)

`rastisi_domain_agent.py` is the only privileged component of custom-domain provisioning. It is **not installed or enabled by
this repository** and nothing in the release workflow starts it. Installing it on a server is a separately authorized operation.

## Why a separate agent

The Django application must not run privileged commands. It writes small JSON job files into a spool directory and reads result
files back. The agent (root, systemd-sandboxed, standard library only, installed outside the application tree so the
application user cannot modify the code that runs as root) validates every job with its own strict schema and performs four
fixed operations from fixed templates and fixed argument vectors.

```
Django (app user)                      spool (root-owned root dir)             agent (root, systemd-sandboxed)
 request_operation ─► DomainOperation (DB, durable, idempotent, generation-fenced)
 dispatch_due      ─► pending/<uuid>.json      (app writes) ───────────────►  claim by directory fd (O_NOFOLLOW) → processing/ (agent only)
 cancel / suspend  ─► cancel/<op_id>, fence/<host> (app writes) ──────────►  checked before EVERY side effect (stale job → no-op)
 collect_results   ◄─ results/<uuid>.json, results/heartbeat.json  ◄───────  written by the agent only; the app only READS (group)
```

### Trust boundary (who may write what)

| Path | Owner : group | Mode | Application user | Agent (root) |
|---|---|---|---|---|
| `/opt/rastisi-edge/` (code), `/etc/rastisi-edge/agent.json` | root:root | 0755 / 0644 | read | read |
| `spool/` (root of the spool) | root:root | 0755 | traverse only (cannot rename or replace `results/`) | owner |
| `spool/pending/`, `cancel/`, `fence/` | app:root | 0750 | **write** (requests) | read, claim |
| `spool/processing/` | root:root | 0700 | none | agent-private |
| `spool/results/` (results + `heartbeat.json`) | root:app-group | 0750 | **read only** | **write** |
| `state/`, certificates (`/etc/letsencrypt`) | root | 0750 / 0700 | none | read/write |

The agent runs `check_spool_security()` at the start of every cycle and refuses to work (`insecure_spool`) if a request directory is a symlink or
world-writable, if `results/` or `processing/` is group/world-writable or not agent-owned, or if the spool root is not agent-owned. A job is only
accepted from `allowed_job_uids` (the application user; never root), as a regular file (no symlink, FIFO or directory) of at most 4 KiB, not
group/world-writable, whose name equals its `op_id`, unexpired, with a generation not older than the host's fence. A hostile entry becomes an
`invalid_job` result, never an execution, a hang or a leak. At most 200 jobs are claimed per cycle.

| Operation | Effect | Notes |
|---|---|---|
| `provision` | HTTP/ACME server block, challenge-route check, certificate, HTTPS block, served-certificate check | refuses a host that other Nginx config already serves (`manual_config_conflict`) |
| `renew` | certbot (no-op until due), reload if the certificate changed, served-certificate check | a failed renewal never touches the live config or certificate |
| `remove` | delete that host's managed config, validate, reload | certificates and data are kept |
| `inspect` | read-only report | used to adopt manually provisioned domains |
| `restore` | put the host's config back to `state/last-good/<host>.conf`, validate, reload, prove the served certificate | exact rollback to the previous file if validation, reload or the served-certificate proof fails; started from the Domain Center (typed hostname) |

## Safety properties

* No shell, no caller-supplied path or Nginx text, only a validated ASCII hostname is interpolated. Hostnames inside the platform namespace (`denied_suffixes`) are refused.
* Jobs: `O_NOFOLLOW`, regular file, ≤ 4 KiB, owner in `allowed_job_uids`, not group/world-writable, name equals `op_id`, expiring.
* Every config change: temp file → atomic rename → `nginx -t` → reload; any failure restores the previous file (or absence) and re-validates. A failed domain never leaves invalid config in the include directory.
* One global lock serialises mutations; a crashed cycle resumes from `processing/` idempotently; a job with a result is never executed twice.
* `reconcile_environment()` runs every cycle: removes stale temp files and, if Nginx validation fails, restores managed files from `state/last-good/`.
* Local issuance budget (`max_issuances_per_hour`) protects the CA account; CA rate limits are classified with a retry hint.
* `reload` is asynchronous, so served-certificate and challenge checks poll (bounded) until the new workers answer.

## Install / upgrade / audit / rollback (one script, idempotent)

`install.sh` is **not run by any workflow against a real server** and nothing in the release workflow starts it. Running it on a server is a
separately authorized operation. It needs root, the (existing, non-root) application user and nothing else:

```
sudo bash deploy/domains/install.sh --app-user APPUSER --acme-email OPS@MAILBOX \
     --acme-server https://acme-staging-v02.api.letsencrypt.org/directory      # staging first; omit only for production
sudo bash deploy/domains/install.sh --app-user APPUSER --check                 # read-only audit, exit 1 on any deviation
sudo bash deploy/domains/install.sh --rollback                                 # previous agent code and unit files
```

What it does, and what it never does:

* creates the directories above with the exact owners and modes, repairs drift, installs the agent code root-owned (`*.prev` keeps the previous version), renders the systemd service and timer and the certbot deploy hook from `examples/`;
* creates `/etc/rastisi-edge/agent.json` **once** (application uid, `results_group`, ACME server and e-mail); afterwards the config is operator-owned: `--check` audits it (application uid present, root not allowed as a submitter, results group matches) but never rewrites it;
* a second run prints `unchanged` and modifies nothing; an upgrade replaces only the code and units;
* does **not** edit `nginx.conf` (add the one `include` line from `examples/nginx-include.conf.example` after review), does not create the app-locations snippet, does not touch any file in `/etc/nginx` outside `rastisi-domains.d/` (manually provisioned domains keep serving; a host served by hand-written config is never shadowed, the agent refuses it with `manual_config_conflict`), deletes nothing, restarts or reloads nothing, and enables nothing unless `--enable` is given;
* `--root DIR` prefixes every path (used by the tests); `--create-app-user NAME` is for a new staging host only.

After the install: add the include line, run `python3 -I /opt/rastisi-edge/rastisi_domain_agent.py --config /etc/rastisi-edge/agent.json check`
(`"nginx_valid": true, "managed_dir_included": true`, and `"server_names_hash_warning": false`, see "Nginx for 1,000+ domains"), set `RASTISI_EDGE_SPOOL_DIR=/var/lib/rastisi-edge/spool` for the application, add
the two cron entries (already in `deploy/cron/rastisi.crontab`: `process_domain_edge --max-seconds 45` every minute and `check_domain_health --max-seconds 240` every 5 minutes; the second is a no-op until `RASTISI_DOMAIN_HEALTH_ENABLED=true`), then `install.sh ... --enable` (or `systemctl enable --now rastisi-domain-agent.timer`).

The application-side schedule. `process_domain_edge` collects agent results, expires stale leases, queues renewals and dispatches operations; without it nothing a customer requests is ever completed. It takes a PostgreSQL advisory lock (an overlapping run prints `skipped: another process_domain_edge is still running` and exits 0), stops starting optional work after `--max-seconds`, and takes `--dry-run` (reads and reports only). It exits non-zero only on a real exception: a stopped agent is reported as `agent_alive: false` and, graded, by `check_background_jobs` (`domain_edge_agent`: WARNING after 5 minutes without a heartbeat, CRITICAL after 30; `domain_edge_operations_stuck`: an operation due for more than 30 minutes, CRITICAL after 2 hours), so the cron wrapper does not send an alert every minute.

## Nginx for 1,000+ domains

What was measured, on which Nginx, and what is only a recommendation. Figures: `docs/domains/SCALE_PROFILE.md`.

| Topic | Verified by | Result / rule |
|---|---|---|
| `server_names_hash` warning | CI, real Nginx (`edge-scale` job, 1000 domains, defaults vs. the shipped tuning) | With Nginx's defaults `nginx -t` prints `could not build optimal server_names_hash` at 1000 names (measured). With `examples/nginx-tuning.conf.example` (`server_names_hash_max_size 8192; server_names_hash_bucket_size 256;`) the same run must not print it; the job fails otherwise. The old advice (4096 / 128) works at 1000 but, by the sizing model, not for 2000 realistic hostnames. |
| 5,000 domains (the agent's default `max_domains`) | CI, on demand only (`edge-scale-large`, workflow_dispatch); executed once | No hash warning with the shipped tuning, zero client errors; one new provisioning about 28 s, one renewal about 8 s, Nginx memory about 1.4 GB. Figures and limits: `SCALE_PROFILE.md`. Not part of every run. |
| Memory | CI, 10 / 100 / 1000 | About 0.3 MB per domain across master and workers (ECDSA P-256 certificates). During a reload old and new workers coexist: plan for about twice the steady figure. |
| `worker_rlimit_nofile`, `worker_connections`, `LimitNOFILE` | **Not tested.** Sizing rule only | Certificates are read at configuration load, not held open per domain, so descriptors scale with concurrent connections, not with the number of domains. A proxied request holds two sockets: set `worker_rlimit_nofile` to at least `2 x worker_connections` and raise the systemd `LimitNOFILE` of nginx to match. |
| Cost of one provisioning | CI, 10 / 100 / 1000 | Grows with the population: 0.67 s, 0.9 s, 8.5 s (at 1000 on top of 1000). Every operation runs `nginx -t` several times, `nginx -T` and two reloads. The agent timeout `command_timeout_seconds` (default 120 s) and `served_check_timeout_seconds` must stay well above it; the scale job raises both. |
| Other limits | Code | `max_domains` (default 5000) refuses a new domain above it with `capacity_exceeded`; `max_issuances_per_hour` (default **10**) is the local issuance budget for first-time certificates, so raise it deliberately for a migration of many domains and keep it below the CA's own limits. |

How to apply: copy the two directives from `examples/nginx-tuning.conf.example` into the `http { }` block of the operator's `nginx.conf` once (after review), `nginx -t`, reload through the standard procedure, then run the agent `check`:
`"server_names_hash_warning": false` is the target. The warning never fails `check` (exit status stays 0 when the configuration is valid and the managed directory is included); it is reported with a hint so the operator can act before names are silently dropped from the optimal table. When it returns at higher counts, raise `server_names_hash_max_size` first (16384, 32768), then `server_names_hash_bucket_size` (a power of two).

## Trust anchor for the ACME staging chain

The application's own strict TLS validation and identity probe use the system trust store. A staging certificate is signed by a root that no system store holds, so on a staging server these probes fail unless a staging-only anchor is added: `RASTISI_PROBE_EXTRA_CA_FILE` (absolute PEM path, certificates only, at most 256 KB) together with `RASTISI_PROBE_EXTRA_CA_STAGING_ONLY=true`. The anchor is added to the system store, hostname and chain validation stay mandatory, and the application refuses to start if only one of the two variables is set. It is not for production. The agent's own loopback fingerprint comparison is a separate mechanism and is not affected. Procedure: `docs/domains/STAGING_RUNBOOK.md`, phase 4a.

## Health monitoring capacity

`check_domain_health` runs every 5 minutes, probes in a bounded worker pool (`RASTISI_DOMAIN_HEALTH_WORKERS`, `RASTISI_DOMAIN_HEALTH_BATCH_LIMIT`, `--max-seconds`) and records every run. Whether it keeps up with the number of domains depends on the real probe time, which this repository has not measured on a real network. See `docs/domains/HEALTH_MONITORING.md`.

## After a database restore

The edge keeps running while a restored database is older than it. Before starting the agent and the cron job again, run `python manage.py recover_domain_infrastructure` (report) and then `--apply`. It raises the database's generation above every fence and pending job, publishes the matching fence and cancels in-flight operations, and it changes nothing at the edge. It refuses while the agent is running. Contract, evidence and what is not covered: `docs/domains/RECOVERY_CONTRACT.md`.

## Rollout order (production)

1. Deploy the application release with the feature **off** (`RASTISI_DYNAMIC_HOST_ADMISSION_ENABLED` unset). No behaviour change.
2. Run `manage.py reconcile_custom_domains --json` and review every domain. Adopt reviewed legacy domains with `--adopt HOST --apply`.
3. Install the agent against the **ACME staging** directory on staging first; provision a synthetic domain; verify `check`, heartbeat and results.
4. Enable `RASTISI_DYNAMIC_HOST_ADMISSION_ENABLED=1` (a Gunicorn reload through the standard release procedure). Revocation of a domain needs no reload at any time: it is database-driven.
5. Only after step 2 is complete may `RASTISI_ENFORCE_ACTIVATION_FOR_STATIC_CUSTOM_HOSTS=1` be considered.

## Rollback

* Application: unset `RASTISI_DYNAMIC_HOST_ADMISSION_ENABLED` and reload Gunicorn (an environment change is **not** instantaneous; it needs the reload). Domain revocation itself never needs it.
* Agent: `systemctl disable --now rastisi-domain-agent.timer`. Existing Nginx files and certificates keep serving. A bad agent upgrade: `install.sh --rollback`.
* One domain: queue a `remove` operation, or delete `/etc/nginx/rastisi-domains.d/<host>.conf` and `nginx -t && nginx -s reload`.
* Nothing here deletes certificates, databases, backups or store data.

## What the tests prove, and what they do not

| Test | Environment | Proves |
|---|---|---|
| `apps/stores/tests/test_edge_agent.py` | stdlib, fake nginx/certbot/openssl | validation, atomic apply, exact rollback, fencing/cancel, spool checks, idempotency, crash recovery, conflict refusal, source safety |
| `apps/stores/tests/test_edge_agent_integration.py` | real Nginx, real TLS, synthetic CA | provisioning/renewal under continuous traffic; failure injection: new domain, reprovision with invalid config, failed reload, certificate on disk ≠ served, renewal then reload failure, crash between issuance and activation |
| `deploy/domains/tests/test_install_and_trust_boundary.py` | root, **two real unprivileged users**, real `install.sh` | idempotent install/upgrade/rollback/audit, manual-domain preservation, kernel-enforced denial of result/heartbeat forgery, symlink/FIFO/directory/oversize/injection/race entries, no secret in results |
| workflow job `systemd-install` | real systemd service + timer, real Nginx | the unit starts, sandboxing does not break a cycle, results/heartbeat readable by the app user and not forgeable, timer advances the heartbeat, manual domain untouched |
| `apps/stores/tests/test_edge_agent_acme.py` (job `acme-pebble`) | real Certbot, **real ACME protocol against Pebble**, mock DNS, real Nginx | http-01 through the agent's own server block, issuance, forced renewal with zero client errors, wrong-DNS and no-DNS validation failures, CA unreachable (`ca_unavailable`, retryable), failed renewal changes nothing served, served chain verified against Pebble's root |
| `apps/stores/tests/test_domain_provisioning.py` | Django + the real agent code through the real spool | the application side: generation, publication ordering, results handling |

**Not exercised anywhere:** a public CA (Let's Encrypt staging or production), CA rate limits (Pebble does not emulate them; only the text classifier is unit-tested), public DNS, real registrar/DNS providers, the production Nginx layout and the production OS image, a systemd/Python version other than the CI runner's. These remain for the staging step above.
