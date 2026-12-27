# Custom Domain Management Center: staging runbook

Status: **written, not executed.** Nothing in this document has been run on a staging or production server. Every step below is derived from the code and the CI evidence of PR #51 (see "What is already proven" at the end). Executing it is a separately authorized operation by the platform owner. It never touches production, RASTISERVICE or any existing customer domain: a staging host is a separate machine (or a separate Nginx and application instance) with its own database.

Use it in this order. Every phase has a check that must pass and a stop condition. Do not skip ahead.

| Phase | Goal |
|---|---|
| 0 | Prerequisites and decisions |
| 1 | Deploy the release with the feature OFF |
| 2 | Install the edge agent against the ACME **staging** CA (not enabled) |
| 3 | Nginx include and tuning, agent self-check |
| 4 | Application configuration (environment). **Automatic DNS monitoring is enabled here, before any fully automatic onboarding scenario** |
| 4a | Trust for the ACME staging chain (isolated, staging only) |
| 5 | Cron schedule and health capacity |
| 6 | Enable the agent, provision one synthetic domain |
| 7 | Verification checklist (including suspension, restore, rollback, failure and rate-limit drills) |
| 8 | Health monitor: measure real probe time first, then size |
| 9 | Stop conditions, rollback, evidence to collect |

## Phase 0. Prerequisites

* A staging server that is **not** production: its own PostgreSQL database (the cron wrapper refuses SQLite), its own copy of the application release (the candidate SHA of PR #51, never `main` until the PR is merged), Nginx, Certbot, OpenSSL, Python 3 for the agent, systemd.
* A public DNS name you own for testing (for example `staging-domains.<your-test-domain>`), and a **second** name for the platform-side A/CNAME target. Real customer domains are never used.
* The staging server is reachable from the public internet on ports 80 and 443. The ACME staging CA validates over HTTP-01 from the internet, so a private network or a firewall that blocks port 80 makes every issuance fail with `challenge_failed`.
* The existing, non-root application user (the same one that runs Gunicorn) and its group.
* A monitored mailbox for ACME account mail and one for cron alerts.
* Decisions: ACME directory. **Staging first:** `https://acme-staging-v02.api.letsencrypt.org/directory`. Staging certificates are not trusted by browsers; that is expected, and the staging CA has its own, much higher and independent limits ([Let's Encrypt staging environment](https://letsencrypt.org/docs/staging-environment/)). Production issuance is a later, separate decision; read the current [rate-limit page](https://letsencrypt.org/docs/rate-limits/) the same day, because the limits change (they include a per-account new-orders limit and a per-registered-domain certificate limit).

Stop if any prerequisite is missing. Nothing below works around one.

## Phase 1. Deploy the release with the feature off

Use the standard release procedure (`docs/RELEASE_WORKFLOW.md`, `docs/deployment/RELEASE_GUIDE_FA.md`) for the candidate SHA. With every variable of Phase 4 unset the application behaves exactly as before: dynamic host admission is off, no edge directory is configured, the new cron jobs print a skip line.

Run, as the application user, the read-only reconciliation and review every line before anything is enabled:

```
python manage.py migrate                               # migrations 0021-0027 of apps.stores are part of the release
python manage.py setup_domain_center_roles             # creates the four permission groups; adds permissions only
python manage.py reconcile_custom_domains --json       # read-only report of legacy domains; adopt with --adopt HOST --apply only after review
```

Check: the release procedure's own health checks pass and `reconcile_custom_domains --json` lists no domain you did not expect. Stop on any migration error and investigate; do not re-run blindly.

## Phase 2. Install the edge agent (staging CA, not enabled)

As root on the staging server:

```
sudo bash deploy/domains/install.sh --app-user APPUSER --acme-email OPS@MAILBOX \
     --acme-server https://acme-staging-v02.api.letsencrypt.org/directory
sudo bash deploy/domains/install.sh --app-user APPUSER --check          # read-only audit, exit 0 expected
```

Without `--enable` nothing is started. The script creates `/opt/rastisi-edge`, `/etc/rastisi-edge/agent.json` (once; afterwards operator-owned), `/var/lib/rastisi-edge/{spool,state}`, `/etc/nginx/rastisi-domains.d/` and the systemd service and timer. It does not edit `nginx.conf`, touch any other file in `/etc/nginx`, reload or restart anything. A second run prints `unchanged`.

Check: `--check` exits 0. Review `/etc/rastisi-edge/agent.json`: `acme_server` is the **staging** URL, `allowed_job_uids` contains only the application user's uid (never 0 on a real host), `denied_suffixes` contains the platform's own suffix, `max_issuances_per_hour` is deliberate (default 10 first-time certificates per hour).

Stop if `--check` reports any deviation.

## Phase 3. Nginx include, tuning and the agent self-check

1. Create the two snippets the agent includes (the installer does not create them because they must match the platform's real server block):
   * `/etc/nginx/snippets/rastisi-app-locations.conf`: the **same** application location blocks (proxy to the Gunicorn upstream, `/static/`, `/media/`, proxy headers) as the platform server block. Forward only the Host header Nginx matched, strip client copies of `X-Forwarded-*`, expose no `/_internal` path. See the notes in `deploy/domains/examples/nginx-include.conf.example`.
   * `/etc/nginx/snippets/rastisi-ssl.conf`: protocols and ciphers for managed domains.
2. Add **once**, after review, to the `http { }` block of the staging `nginx.conf`:
   ```
   include /etc/nginx/rastisi-domains.d/*.conf;
   ```
   and, for any server that will hold many domains, the two directives of `deploy/domains/examples/nginx-tuning.conf.example` (`server_names_hash_max_size`, `server_names_hash_bucket_size`). Also size `worker_rlimit_nofile`, `worker_connections` and the nginx unit's `LimitNOFILE` as described in `deploy/domains/README.md`, section "Nginx for 1,000+ domains". Those three are sizing rules and have not been load-tested.
3. `sudo nginx -t` and reload through your standard procedure.
4. Run the agent self-check as root:
   ```
   sudo python3 -I /opt/rastisi-edge/rastisi_domain_agent.py --config /etc/rastisi-edge/agent.json check
   ```
   Expected: `"nginx_valid": true`, `"managed_dir_included": true`, `"server_names_hash_warning": false`. `managed_dir_included` is true when the `include` line (or any managed file) appears in Nginx's effective configuration; if it is false the include is missing or in the wrong context. A `server_names_hash_warning` of true never fails the check; it means the tuning is missing or too small for the number of names.

Stop if `nginx -t` fails or an existing, manually provisioned domain stops answering. Revert the include line (rollback below).

## Phase 4. Application environment

Set these in `RASTISI_ENV_FILE` (the full production environment file the web app and the cron wrapper both read). Environment changes need a Gunicorn reload (the environment is read at start).

| Variable | Default | Staging value and effect |
|---|---|---|
| `RASTISI_EDGE_SPOOL_DIR` | empty (feature unavailable) | `/var/lib/rastisi-edge/spool`. The application only exchanges small JSON files with the agent through it. The application user must be able to read `results/` through the results group the installer configured. |
| `RASTISI_EDGE_JOB_TTL_SECONDS` | 900 (minimum 60) | Lease of one agent job. Leave the default; it must exceed the slowest provisioning. |
| `RASTISI_CERT_RENEW_WINDOW_DAYS` | 30 | Renewal is queued when a certificate is within this many days of expiry. |
| `RASTISI_CUSTOM_DOMAIN_A_TARGETS` | empty | Comma-separated public IPv4 address(es) customers must point their A record to. Required before any merchant can pass the DNS readiness check. |
| `RASTISI_CUSTOM_DOMAIN_AAAA_TARGETS` | empty | Same for IPv6. Leave empty if the server has no public IPv6 route (and set `"ipv6": false` in `agent.json`). |
| `RASTISI_CUSTOM_DOMAIN_CNAME_TARGET` | empty | Hostname customers may CNAME to (a subdomain you own that resolves to the server). Optional. |
| `RASTISI_DYNAMIC_HOST_ADMISSION_ENABLED` | off | Turns on admission of verified custom hosts (the application accepts a Host it has verified in the database). Enable only after Phase 1 reconciliation. Disabling needs a Gunicorn reload; revoking one domain never does. |
| `RASTISI_ENFORCE_ACTIVATION_FOR_STATIC_CUSTOM_HOSTS` | off | Holds legacy statically allowed custom domains to the activation rule too. Consider only after every legacy domain was reviewed and adopted. Never on the first staging pass. |
| `RASTISI_DNS_VERIFICATION_MODE` | `real` | **Leave unset.** `real` is the only mode for staging and production. `simulated` is the local preview and the application refuses it unless `DJANGO_DEBUG=True` and the database is SQLite. A documentation address (203.0.113.10 and its kin) in `RASTISI_CUSTOM_DOMAIN_A_TARGETS` or `..._AAAA_TARGETS` stops start-up: use the edge server's real address. |
| `RASTISI_DNS_MONITOR_ENABLED` | off | **Required `true` before Phase 6 and before any scenario that expects fully automatic onboarding.** Without it a merchant's DNS change is only noticed when the merchant presses "check", so a "publish the record and wait" scenario never advances by itself. DNS queries only, through the safe-network boundary; evaluated by `process_domain_edge`. Verify after the reload: the Domain Center operations panel shows the "DNS monitoring" readiness row as on (it warns while off) and `process_domain_edge` reports a `dns_monitor` object in its JSON line. |
| `RASTISI_DOMAIN_HEALTH_ENABLED` | off | Continuous health probes and owner/platform notices (`check_domain_health`). Observes and notifies only. Phase 8. |
| `RASTISI_DOMAIN_HEALTH_WORKERS` | 8 | Parallel network probes per `check_domain_health` run (network I/O only; all database writes stay in the main thread). Raise only after measuring (Phase 8). |
| `RASTISI_DOMAIN_HEALTH_BATCH_LIMIT` | 600 | Upper bound of domains one run may claim. The run also stops at `--max-seconds`; the limit never guarantees the interval, measured time does (see `docs/domains/HEALTH_MONITORING.md`). |
| `RASTISI_PROBE_EXTRA_CA_FILE` | unset | **Staging only.** Absolute path of a PEM file with the ACME staging root(s). Added on top of the system trust store for the application's own TLS and identity probes. Phase 4a. Production must leave it unset. |
| `RASTISI_PROBE_EXTRA_CA_STAGING_ONLY` | unset | Must be `true` whenever `RASTISI_PROBE_EXTRA_CA_FILE` is set. The application refuses to start otherwise (startup validation in `shop_core/env_config.py`). The Domain Center shows a "probe_trust" readiness warning while the anchor is active. |

Check: reload Gunicorn through the standard procedure; the platform admin Domain Center page (`domain-center/` on the platform admin host) loads for a superuser. Its "operations" panel shows the agent state (online or offline, last heartbeat), pending and stuck operations, the last successful cycle, DNS and health monitoring status, overdue health checks, certificate renewal problems and configuration readiness. Until the first heartbeat exists (Phase 6) the agent is shown as offline, and `check_background_jobs` reports `domain_edge_agent` as WARNING; the `agent_alive` field of the `process_domain_edge` log line says the same.

## Phase 4a. Trust for the ACME staging chain

Why this phase exists. Staging certificates are signed by a staging root that no system trust store contains. The application's identity probe and strict TLS validation (the check that the certificate served on the custom host is valid for that exact hostname and that the host really reaches this platform) therefore fail on staging with a certificate verification error, which is the correct behaviour. Turning verification off would hide real faults and is **not** how this is solved. The only supported way is an additive, staging-only trust anchor.

1. Get the staging root certificate(s) from the page [Let's Encrypt staging environment](https://letsencrypt.org/docs/staging-environment/). Use only what that page lists, downloaded over HTTPS on a machine you trust, and check that the subject names contain "(STAGING)". Do not paste certificate URLs from anywhere else. The current set of staging roots can change; read the page the same day.
2. Put the **root certificates only** (no intermediates, no leaf, no private key) into one PEM file outside the repository, for example `/etc/rastisi/staging-ca.pem`, owned by root, mode 0644. The file must be at most 256 KB and contain certificates only; anything else makes the application refuse to start.
3. Set in `RASTISI_ENV_FILE`:
   ```
   RASTISI_PROBE_EXTRA_CA_FILE=/etc/rastisi/staging-ca.pem
   RASTISI_PROBE_EXTRA_CA_STAGING_ONLY=true
   ```
   Reload Gunicorn. Do not add the staging roots to the operating system trust store, to `certifi`, or to any browser profile used for anything else.
4. Compare what the server really presents with what you trust: 
   ```
   openssl s_client -connect TEST.DOMAIN:443 -servername TEST.DOMAIN -showcerts </dev/null 2>/dev/null | openssl x509 -noout -issuer
   ```
   The issuer chain must end in a staging root that is in the PEM file. If it ends anywhere else, stop and investigate; do not widen the trust file to make a check pass.
5. What this does and does not change: certificate validation and hostname checking stay mandatory; the anchor is **added** to the system store, it does not replace it, and it applies to the application's probes only. The agent's loopback fingerprint comparison on the server itself is a different mechanism (it compares the served leaf with the file the agent wrote) and is unchanged.
6. Before any production use: unset both variables, reload, and check the Domain Center. The "probe_trust" readiness row (trust of the certificate chain in checks) must be back to "ok" with the text that only the system CAs are trusted; its warning means an extra CA is still accepted. Production configuration with `RASTISI_PROBE_EXTRA_CA_FILE` set but without the staging-only flag refuses to start by design.

Stop if the application will not start (read the message; it names the failed rule) or if the chain does not end in the staging roots.

## Phase 5. Cron schedule and health capacity

The repository ships the two entries in `deploy/cron/rastisi.crontab`:

```
*    * * * *  $JOB domain_edge   process_domain_edge --max-seconds 45
*/5  * * * *  $JOB domain_health check_domain_health --max-seconds 240
```

Health capacity. One `check_domain_health` run claims domains that are due (unhealthy domains get up to half of the slots, suspended domains are excluded in the query), probes them with `RASTISI_DOMAIN_HEALTH_WORKERS` parallel workers, and stops at `--max-seconds` or `RASTISI_DOMAIN_HEALTH_BATCH_LIMIT`. Each run is recorded (domains checked, seconds per domain, overdue count). The Domain Center shows the capacity as **unknown** until a run has measured the real seconds per domain; it never shows a promised interval. Do not size the interval from the batch limit: size it from the measured value (Phase 8).

`process_domain_edge` is the application side of provisioning: it collects results, expires stale leases, queues renewals and dispatches operations. Without it nothing a customer requests is ever completed. Install the crontab as the application user with real paths (see the comment block at the top of the file), then:

```
RASTISI_ALERT_TO=... deploy/cron/run_job.sh --check-config
RASTISI_ALERT_TO=... deploy/cron/run_job.sh --test-alert
bash deploy/cron/validate_jobs.sh                 # step 12 runs both domain jobs with --dry-run
```

Facts that matter in operation:

* Overlapping runs skip (`skipped: another process_domain_edge is still running`, exit 0).
* A **stopped agent does not make the job fail**. It is `agent_alive: false` in the job's JSON line and a graded symptom of `check_background_jobs` (`domain_edge_agent`: WARNING after 5 minutes without a heartbeat, CRITICAL after 30; `domain_edge_operations_stuck`: an operation due for more than 30 minutes, CRITICAL after 2 hours). Those alerts come from the existing 15-minute health job.
* `--dry-run` reads and reports; it collects, queues and dispatches nothing and makes no DNS query.

Check: after two minutes `/var/log/rastisi/domain_edge.log` shows `end domain_edge rc=0` lines and the JSON report. Stop if the wrapper refuses to start; fix the configuration it names, never bypass it.

## Phase 6. Enable the agent and provision one synthetic domain

1. `sudo bash deploy/domains/install.sh --app-user APPUSER --acme-email OPS@MAILBOX --acme-server <staging URL> --enable` (or `systemctl enable --now rastisi-domain-agent.timer`).
2. After a minute the heartbeat is fresh: `python manage.py check_background_jobs` shows `domain_edge_agent` OK, and `process_domain_edge` logs `"agent_alive": true`.
3. Create a synthetic merchant store on staging and add the test domain through the store's domain wizard (`/app/stores/<id>/domains/`). Publish the ownership TXT record and the A/CNAME record the wizard shows, in your DNS zone.
4. Watch the operation: wizard status, the Domain Center detail page, the agent journal (`journalctl -u rastisi-domain-agent`), `domain_edge.log`.
5. Complete activation in the panel (the in-panel OTP step; activation is never granted automatically and there is no staff bypass).

Check, on the staging server:

```
curl -sS -o /dev/null -w '%{http_code}\n' http://TEST.DOMAIN/.well-known/acme-challenge/probe    # 404 from the challenge route, never a redirect loop
openssl s_client -connect TEST.DOMAIN:443 -servername TEST.DOMAIN </dev/null 2>/dev/null | openssl x509 -noout -issuer -dates
```

The issuer must be the ACME **staging** CA ("(STAGING)" in the issuer name), and the storefront of the synthetic store must answer on that host (browsers and `curl` without `-k` will reject the staging certificate; use `curl -k` or import the staging root for the manual check).

## Phase 7. Verification checklist

Record each item with its evidence (command output, screenshot, log line). A box that cannot be ticked is a blocker, not a footnote.

| # | Check | Expected |
|---|---|---|
| 1 | `install.sh --check` | exit 0 |
| 2 | Agent `check` | `nginx_valid` true, `managed_dir_included` true, hash warning false |
| 3 | Heartbeat | fresh; `check_background_jobs --json` shows `domain_edge_agent` OK |
| 4 | Wizard to ACTIVE | operation `succeeded`; the certificate fingerprint Nginx serves equals the leaf in `/etc/letsencrypt/live/<host>/fullchain.pem` |
| 5 | Storefront on the custom host | 200, the synthetic store's content; `/admin-portal/` and the dashboard are not served on it |
| 6 | Unknown host | a Host that is not registered is refused (400 from the application, or the Nginx default server's 404); never a store |
| 7 | Suspend the domain from the Domain Center | the application refuses that host on the next request (400; database-driven, no reload); resume restores it |
| 8 | Renewal | request a renewal from the Domain Center; a new certificate is served after one graceful reload with no client error. (With the staging CA a renewal inside the window issues a new certificate; if Certbot says it is not yet due, there is nothing to verify yet.) |
| 9 | Kill the agent timer for 10 minutes | WARNING `domain_edge_agent` after the next health tick; no per-minute alert storm from `domain_edge`; restart restores OK |
| 10 | Existing manually provisioned host (if the staging box has one) | unchanged before and after |
| 11 | Remove the domain | the Nginx file is removed, certificate material kept, the host no longer serves |
| 12 | Overlap | start two `process_domain_edge` at once: one prints `skipped: another ...` |
| 13 | Domain Center operations panel | shows the agent online and its last heartbeat, pending and stuck operations, the last successful cycle, DNS and health monitoring status, overdue health checks, certificate renewal problems and the readiness rows (including `probe_trust` while the staging anchor is set). No secret appears on the page |
| 14 | Strict TLS and identity probe on staging | with the Phase 4a anchor the identity proof succeeds on the staging certificate; with the anchor removed (and Gunicorn reloaded) it fails with a certificate error, which proves verification was never switched off. Put the anchor back afterwards |
| 15 | Restore-configuration drill | on the synthetic domain, use "restore configuration" in the Domain Center (typed hostname required). Expected: a `restore` operation succeeds, the host config equals `state/last-good/<host>.conf`, the served certificate fingerprint still matches. Then break the target on purpose (for example make the last-good file invalid on staging) and check that the agent rolls back to the previous file and reports the failure with the previous config serving |
| 16 | Suspension and restore | suspension (row 7) also stops health probing of that host: it must not appear in the overdue health count and must not take a due-query slot; resume re-enters it |
| 17 | Rollback | run `sudo bash deploy/domains/install.sh --rollback`, then `--check`. Previous agent code and units return; Nginx files and certificates keep serving; forward again with the install command |
| 18 | Failure handling: broken DNS | point the test domain's A record to an address that is not the platform, then request provisioning. Expected: no certificate issued, the operation reports `acme_validation_failed` (a retryable error class; HTTP-01 cannot be validated), the failure reaches the Domain Center and the wizard in plain words, the previous state is unchanged. Restore the record and retry |
| 19 | Failure handling: agent stopped | row 9. In addition the Domain Center operations panel must show the agent offline and the pending operation as waiting, then drain after restart |
| 20 | CA rate-limit handling (controlled, never exhausted) | do **not** try to hit the public CA's limits. Instead lower `max_issuances_per_hour` in `agent.json` to 2 on staging, request three first-time issuances, and check that the third is refused locally with `ca_rate_limited` and a retry time, the operation shows it, and nothing was sent to the CA for it. Restore the value. The mapping from the CA's own rate-limit response text to `ca_rate_limited` is covered by unit tests only; it has not been observed against a real CA |
| 21 | Fully automatic onboarding | with `RASTISI_DNS_MONITOR_ENABLED=true` (Phase 4): publish the records, do not press "check"; the DNS monitor must advance the domain by itself. If this row fails, Phase 4 was skipped |
| 22 | Storefront on the staging custom domain (after activation) | with the staging trust anchor in the browser profile used only for this: homepage, a product with its image, search, a category, sign-up and login, add to cart, checkout up to the payment step; every address stays on the custom host; `/admin-portal/` and `/admin/` are 404 there; the merchant panel on the merchant host still works. `apps/stores/tests/test_domain_storefront_acceptance.py` is the automated version of this list |
| 23 | Payment on staging | **never with real money.** Use the payment provider's own sandbox with a callback registered for the custom host, or leave payment disabled. Record what the provider required (merchant callback domain registration, if any) in the evidence: it is the precise external dependency that the repository cannot verify |
| 24 | Recovery rehearsal | take a PR #50 backup set of the staging database with one provisioned domain, let the edge move on (renew, remove, provision again), stop `rastisi-domain-agent.timer`, wait three minutes, restore the database into staging, run `recover_domain_infrastructure` (report), then `--apply`, start the agent, reconcile in the Domain Center. Expected: no domain is taken off the air, the domain can be provisioned and renewed again, no `stale_job` result remains. See `RECOVERY_CONTRACT.md` |

## Phase 8. Health monitor: measure first, then size

Enable `RASTISI_DNS_MONITOR_ENABLED` first (already required by Phase 4) and watch one full propagation. Then enable `RASTISI_DOMAIN_HEALTH_ENABLED` (Gunicorn reload).

1. `check_domain_health --dry-run` shows how many domains are due and how many would be claimed; it probes nothing.
2. Run one real, small batch: `check_domain_health --limit 20 --max-seconds 120`. The run is recorded; read `avg_seconds_per_domain` in the Domain Center operations panel (it is stored in the run report; `docs/domains/HEALTH_MONITORING.md` describes the fields). That number is the **real probe latency of this server and these hosts**. It has never been measured by this repository (CI uses synthetic, instant probes).
3. Compute the capacity yourself: domains per run is roughly `workers / avg_seconds_per_domain * max_seconds`. Compare with the number of domains and the check interval you want. If the capacity is below the domain count, raise `RASTISI_DOMAIN_HEALTH_WORKERS` (watch CPU, memory and outbound connections), lengthen the interval, or accept a longer cycle. The panel shows overdue health checks and the backlog; an overdue count that keeps growing is the signal that capacity is insufficient.
4. Do not publish a promised interval to customers. The repository only proves bounded batches, fair selection, claim protection, suspended-domain exclusion and incident timing on synthetic domains at 100, 1,000 and 5,000 (see `HEALTH_MONITORING.md`); it does not prove a wall-clock interval on a real network.

The monitor needs 3 consecutive bad observations to confirm an incident and 2 good ones to recover (the incident start is the first bad observation), an inconclusive DNS answer neither opens nor clears a DNS incident, reminds in rolling 24-hour buckets, escalates to the platform once after 60 minutes, and sends certificate-expiry notices at 14, 7, 3 and 1 days. It never changes a domain's state.

## Phase 9. Stop conditions, rollback, evidence

Stop at once, and do not continue to the next phase, if any of these occurs:

* an existing domain or the platform host changes behaviour;
* `nginx -t` fails, or a reload is rejected twice in a row;
* the agent reports `capacity_exceeded`, `manual_config_conflict` for a host you did not expect, or repeated `rate_limited`;
* the wrapper or `check_background_jobs` reports CRITICAL for the domain edge and the cause is not understood;
* a certificate served does not match the one the agent recorded.

Rollback, least to most invasive (nothing here deletes certificates, databases, backups or store data):

1. Remove the two cron lines. Provisioning pauses; domains keep serving.
2. `sudo systemctl disable --now rastisi-domain-agent.timer`. Existing Nginx files and certificates keep serving.
3. Unset `RASTISI_DYNAMIC_HOST_ADMISSION_ENABLED` and reload Gunicorn. Custom hosts stop being admitted; the platform host is unaffected.
4. `sudo bash deploy/domains/install.sh --rollback` restores the previous agent code and unit files (including the `restore` job kind, which then becomes unknown to the older agent; an older agent rejects such a job as `invalid_job` until you roll forward again).
5. One domain: queue a `remove` operation from the Domain Center, or delete `/etc/nginx/rastisi-domains.d/<host>.conf`, `nginx -t && nginx -s reload`.
6. Remove the `include` line from `nginx.conf`, `nginx -t`, reload.

Evidence to collect (attach to the PR or `docs/PROJECT_STATUS.md`, with the candidate SHA and times): the output of every check above, `install.sh --check`, the agent `check` JSON, the heartbeat file, `check_background_jobs --json` before and after, the served certificate chain, the Nginx error log for the window, the cron log lines, the Domain Center audit entries (and, because the Domain Center does not display the agent's heartbeat, the `check_background_jobs --json` output is the record of agent liveness). Never include `agent.json` secrets, ACME account keys, private keys, the environment file or customer data.

## What is already proven, and what is not

Proven by automated tests in CI on GitHub-hosted runners (run URLs are in the PR description): agent logic against a fake runner; the real agent against **real Nginx** with a synthetic CA and failure injection; real Unix identities for the spool trust boundary; the installer and systemd units; **real Certbot 5.11.0 against a local Pebble ACME server**, including renewal; a scale profile at 10, 100 and 1000 domains; the application side (Django tests) including the cron contract and the health symptoms; wizard and Domain Center in Chromium.

**Not proven by anything in this repository**, and exactly what this runbook exists to test: a public CA (including its rate limits, which Pebble does not emulate), public DNS and real registrars or DNS providers, the production Nginx layout and OS image, a systemd or Python version other than the CI runner's, `worker_rlimit_nofile` and connection sizing under real load, and a real Cloudflare account (the Cloudflare adapter is verified only against a local fake and is deliberately not registered).

## Isolated Staging Proposal & Backup/Recovery Gaps (INF-12)

Before any production rollout of custom-domain provisioning or provider automation, execute an isolated staging validation on a dedicated VPS/VM with zero shared state with production or `RastiService`:

1. **Strict isolation**: Separate Linux host, PostgreSQL database, Redis instance, Nginx config directory, ACME state/certificates, edge spool directory, and dedicated staging base domain (e.g., `staging-domains.<disposable-domain>`). Never use production databases, production Nginx, or real customer domains/credentials.
2. **Staged ACME & DNS verification**:
   - Use a disposable Cloudflare test zone owned by the project and run `provider_verification.run_cloudflare_verification()` against it only after owner authorization, archiving the redacted evidence artifact before any `register_adapter()` enablement.
   - Run Certbot against Let's Encrypt Staging CA first (`--staging`), then run one real issuance + renewal cycle on the disposable staging hostname against Let's Encrypt Production CA.
3. **Backup & recovery gaps to close during staging rehearsal**:
   - **Durable assist operation journal**: `DomainAssistRequest.completion_evidence["journal"]` records credential-free `in_flight`/`ambiguous` writes inside PostgreSQL. After a DB point-in-time recovery or process crash during an external provider API call, operators must inspect any `in_flight`/`ambiguous` journal entries and reconcile live DNS state before allowing domain activation (activation is automatically blocked while ambiguous entries remain).
   - **Pending edge cleanup replay**: When `disconnect()` cannot enqueue a `REMOVE` operation (e.g., spool unavailable or full), durable reconciliation intent is persisted in `DomainInfrastructure.dns_last_summary["pending_edge_cleanup"]` alongside generation fencing. Staging recovery rehearsal should verify replaying `REMOVE` for fenced hosts with `pending_edge_cleanup` once the edge spool recovers so no stale Nginx vhost remains on disk.


## F03 Bound Destructive Offline Installation & Live Infrastructure Test Plan (PR #51 Final)

### Offline Destructive Release Authorization (`deploy/release/offline_release.py`)
- PR #51 migrations (`stores.0029..0035`, `cart.0010`) classify as `DESTRUCTIVE` (`rollback_safe: false`, `requires_destructive_ack: true`) because `stores.0031`, `stores.0033`, and `stores.0035` contain irreversible `RunPython` operations preserving historical ownership/evidence invariants.
- Online `deploy/release/rastisi_release.py` remains **unchanged** and continues to block `DESTRUCTIVE` migrations.
- `deploy/release/offline_release.py` preserves `REVIEW` as the default approval level and adds an audited, strictly bound `migration_level: "DESTRUCTIVE"` path that requires all existing fence, idle-DB, post-fence backup, and artifact/lock/migration-plan bindings **plus**:
  - `destructive_ack_phrase`: exact match to `I-ACCEPT-DESTRUCTIVE-MIGRATION-<to_sha[:12]>` from `migration_guard.py`
  - `recovery_point_ref`: verified pre-migration `pg_dump` / snapshot recovery point identifier
  - `owner_destructive_approval_ref`: explicit product-owner authorization reference for the exact run
- Missing, empty, or mismatched fields are refused before migration; approved runs record `migration_level`, `recovery_point_ref`, `owner_destructive_approval_ref`, and `destructive_ack_sha256` in `state/history.jsonl`.

### Live Infrastructure Verification Plan (Externally Blocked Until Staging/Live Credentials Supplied)
1. **Dedicated test domain & Cloudflare zone**: Provision a dedicated non-production domain on Cloudflare with a zone-scoped API token (`Zone:DNS:Read`, `Zone:DNS:Edit` on that single zone only). Execute `CLOUDFLARE_VERIFICATION_PROCEDURE.md` and record the live verification proof.
2. **Staging server (PostgreSQL + Nginx + Certbot + public CA)**: Deploy PR #51 to an isolated staging host via the fenced offline destructive workflow, verify cron (`process_domain_edge`, `check_domain_health`, `check_background_jobs`) and `rastisi-domain-agent.timer`, issue a real Let's Encrypt staging/production certificate, and run storefront checkout/callback verification.
3. **Rollback boundary & explicit rehearsal scope**: Because `stores.0031/0033/0035` are non-reversible in place, rollback from a failed migration window uses the verified post-fence `pg_dump` recovery point (`pg_restore` to the baseline `c4073b7` schema). The local isolated PostgreSQL 15 rehearsal verified schema upgrade, backfill, row counts, and `pg_restore` restoration on a **synthetic database** only; it did **not** establish zero-downtime production installation or complete live payment callback / order cutover safety. Both remain mandatory staging and release acceptance requirements before any production rollout.
