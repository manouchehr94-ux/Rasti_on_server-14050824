# Custom Domain Management Center: staging runbook

Status: **written, not executed.** Nothing in this document has been run on a staging or production server. Every step below is derived from the code and the CI evidence of PR #51 (see "What is already proven" at the end). Executing it is a separately authorized operation by the platform owner. It never touches production, RASTISERVICE or any existing customer domain: a staging host is a separate machine (or a separate Nginx and application instance) with its own database.

Use it in this order. Every phase has a check that must pass and a stop condition. Do not skip ahead.

| Phase | Goal |
|---|---|
| 0 | Prerequisites and decisions |
| 1 | Deploy the release with the feature OFF |
| 2 | Install the edge agent against the ACME **staging** CA (not enabled) |
| 3 | Nginx include and tuning, agent self-check |
| 4 | Application configuration (environment) |
| 5 | Cron schedule |
| 6 | Enable the agent, provision one synthetic domain |
| 7 | Verification checklist |
| 8 | Optional: feature flags, health monitor |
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
| `RASTISI_DNS_MONITOR_ENABLED` | off | Automatic DNS propagation monitoring (DNS queries only, through the safe-network boundary). Evaluated by `process_domain_edge`. |
| `RASTISI_DOMAIN_HEALTH_ENABLED` | off | Continuous health probes and owner/platform notices (`check_domain_health`). Observes and notifies only. Phase 8. |

Check: reload Gunicorn through the standard procedure; the platform admin Domain Center page (`domain-center/` on the platform admin host) loads for a superuser. The agent's liveness is not shown there: it is reported by `check_background_jobs` (`domain_edge_agent`, WARNING until the first heartbeat exists in Phase 6) and by the `agent_alive` field of the `process_domain_edge` log line.

## Phase 5. Cron schedule

The repository ships the two entries in `deploy/cron/rastisi.crontab`:

```
*    * * * *  $JOB domain_edge   process_domain_edge --max-seconds 45
*/5  * * * *  $JOB domain_health check_domain_health --max-seconds 240
```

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

## Phase 8. Optional: monitoring and health

Enable `RASTISI_DNS_MONITOR_ENABLED` first and watch one full propagation. Then `RASTISI_DOMAIN_HEALTH_ENABLED` (Gunicorn reload). `check_domain_health --dry-run` shows how many domains are due; `--limit` and `--max-seconds` bound a run. The monitor needs 3 consecutive bad observations to confirm an incident and 2 good ones to recover, reminds in rolling 24-hour buckets, escalates to the platform once after 60 minutes, and sends certificate-expiry notices at 14, 7, 3 and 1 days. It never changes a domain's state.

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
4. `sudo bash deploy/domains/install.sh --rollback` restores the previous agent code and unit files.
5. One domain: queue a `remove` operation from the Domain Center, or delete `/etc/nginx/rastisi-domains.d/<host>.conf`, `nginx -t && nginx -s reload`.
6. Remove the `include` line from `nginx.conf`, `nginx -t`, reload.

Evidence to collect (attach to the PR or `docs/PROJECT_STATUS.md`, with the candidate SHA and times): the output of every check above, `install.sh --check`, the agent `check` JSON, the heartbeat file, `check_background_jobs --json` before and after, the served certificate chain, the Nginx error log for the window, the cron log lines, the Domain Center audit entries (and, because the Domain Center does not display the agent's heartbeat, the `check_background_jobs --json` output is the record of agent liveness). Never include `agent.json` secrets, ACME account keys, private keys, the environment file or customer data.

## What is already proven, and what is not

Proven by automated tests in CI on GitHub-hosted runners (run URLs are in the PR description): agent logic against a fake runner; the real agent against **real Nginx** with a synthetic CA and failure injection; real Unix identities for the spool trust boundary; the installer and systemd units; **real Certbot 5.11.0 against a local Pebble ACME server**, including renewal; a scale profile at 10, 100 and 1000 domains; the application side (Django tests) including the cron contract and the health symptoms; wizard and Domain Center in Chromium.

**Not proven by anything in this repository**, and exactly what this runbook exists to test: a public CA (including its rate limits, which Pebble does not emulate), public DNS and real registrars or DNS providers, the production Nginx layout and OS image, a systemd or Python version other than the CI runner's, `worker_rlimit_nofile` and connection sizing under real load, and a real Cloudflare account (the Cloudflare adapter is verified only against a local fake and is deliberately not registered).
