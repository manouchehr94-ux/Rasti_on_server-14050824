# Edge domain agent (custom-domain provisioning)

`rastisi_domain_agent.py` is the only privileged component of custom-domain provisioning. It is **not installed or enabled by
this repository** and nothing in the release workflow starts it. Installing it on a server is a separately authorized operation.

## Why a separate agent

The Django application must not run privileged commands. It writes small JSON job files into a spool directory and reads result
files back. The agent (root, systemd-sandboxed, standard library only, installed outside the application tree so the
application user cannot modify the code that runs as root) validates every job with its own strict schema and performs four
fixed operations from fixed templates and fixed argument vectors.

```
Django (app user)                     spool                       agent (root, sandboxed)
 request_operation  ──►  DomainOperation (DB, durable, idempotent)
 dispatch_due       ──►  pending/<uuid>.json  ───────────────►  validate → processing/ → act
 collect_results    ◄──  done/<uuid>.json     ◄───────────────  result (no secrets) + heartbeat.json
```

| Operation | Effect | Notes |
|---|---|---|
| `provision` | HTTP/ACME server block, challenge-route check, certificate, HTTPS block, served-certificate check | refuses a host that other Nginx config already serves (`manual_config_conflict`) |
| `renew` | certbot (no-op until due), reload if the certificate changed, served-certificate check | a failed renewal never touches the live config or certificate |
| `remove` | delete that host's managed config, validate, reload | certificates and data are kept |
| `inspect` | read-only report | used to adopt manually provisioned domains |

## Safety properties

* No shell, no caller-supplied path or Nginx text, only a validated ASCII hostname is interpolated. Hostnames inside the platform namespace (`denied_suffixes`) are refused.
* Jobs: `O_NOFOLLOW`, regular file, ≤ 4 KiB, owner in `allowed_job_uids`, not group/world-writable, name equals `op_id`, expiring.
* Every config change: temp file → atomic rename → `nginx -t` → reload; any failure restores the previous file (or absence) and re-validates. A failed domain never leaves invalid config in the include directory.
* One global lock serialises mutations; a crashed cycle resumes from `processing/` idempotently; a job with a result is never executed twice.
* `reconcile_environment()` runs every cycle: removes stale temp files and, if Nginx validation fails, restores managed files from `state/last-good/`.
* Local issuance budget (`max_issuances_per_hour`) protects the CA account; CA rate limits are classified with a retry hint.
* `reload` is asynchronous, so served-certificate and challenge checks poll (bounded) until the new workers answer.

## Install (reviewed manual steps; do not run on a live server without the release owner)

1. Create `/opt/rastisi-edge/` (root:root 0755) and copy `rastisi_domain_agent.py` (0644). Create `/etc/rastisi-edge/agent.json` from `examples/agent.json.example` (root:root 0644), set `acme_email`, `allowed_job_uids` (the application user's uid) and, for staging, `acme_server` to the CA's **staging** directory URL.
2. Create `/var/lib/rastisi-edge/spool/{pending,done}` owned by the application user with group = agent group, mode `2750` (`pending`: app writes; `done`: agent writes, app reads). The application's `RASTISI_EDGE_SPOOL_DIR` points at `/var/lib/rastisi-edge/spool`.
3. Add the single `include` line from `examples/nginx-include.conf.example` to `nginx.conf` and create the app-locations snippet (same locations as the main RastiSi server block). Run `nginx -t`.
4. `python3 /opt/rastisi-edge/rastisi_domain_agent.py --config /etc/rastisi-edge/agent.json check` must print `"nginx_valid": true, "managed_dir_included": true`.
5. Install the systemd service/timer from `examples/`, and `examples/certbot-reload-hook.sh` as a certbot deploy hook.
6. Add `process_domain_edge` to the existing cron wrapper (see `deploy/cron/rastisi.crontab`), every minute.

## Rollout order (production)

1. Deploy the application release with the feature **off** (`RASTISI_DYNAMIC_HOST_ADMISSION_ENABLED` unset). No behaviour change.
2. Run `manage.py reconcile_custom_domains --json` and review every domain. Adopt reviewed legacy domains with `--adopt HOST --apply`.
3. Install the agent against the **ACME staging** directory on staging first; provision a synthetic domain; verify `check`, heartbeat and results.
4. Enable `RASTISI_DYNAMIC_HOST_ADMISSION_ENABLED=1` (a Gunicorn reload through the standard release procedure). Revocation of a domain needs no reload at any time: it is database-driven.
5. Only after step 2 is complete may `RASTISI_ENFORCE_ACTIVATION_FOR_STATIC_CUSTOM_HOSTS=1` be considered.

## Rollback

* Application: unset `RASTISI_DYNAMIC_HOST_ADMISSION_ENABLED` and reload Gunicorn (an environment change is **not** instantaneous; it needs the reload). Domain revocation itself never needs it.
* Agent: `systemctl disable --now rastisi-domain-agent.timer`. Existing Nginx files and certificates keep serving.
* One domain: queue a `remove` operation, or delete `/etc/nginx/rastisi-domains.d/<host>.conf` and `nginx -t && nginx -s reload`.
* Nothing here deletes certificates, databases, backups or store data.

## What the tests prove, and what they do not

* `apps/stores/tests/test_edge_agent.py`: agent logic against a fake nginx/certbot/openssl runner (validation, atomic apply, rollback, idempotency, locking, crash recovery, conflict refusal, source safety).
* `apps/stores/tests/test_edge_agent_integration.py` (workflow `domain-edge-integration.yml`): real Nginx, real TLS, synthetic CA, continuous client traffic during provisioning and renewal, real `nginx -t`/`-T`/reload.
* `apps/stores/tests/test_domain_provisioning.py`: the Django services and the real agent code through the real spool.
* **Not exercised:** the ACME protocol against any CA (the synthetic CA replaces certbot in tests), real DNS, real public certificates, a production Nginx layout, systemd unit behaviour. These need the staging step above.
