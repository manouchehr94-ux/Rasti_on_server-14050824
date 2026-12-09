# Custom Domain Management Center: Findings and Implementation Plan

Branch: `kiro/custom-domain-management-center`. Baseline: `main` @ `97080999e5924f80e7bc0f1d8a15a7b959c9202b` (verified equal to `origin/main` at start).
Concurrent draft PRs checked and left untouched: #40 (R4/Studio V4), #47 (catalog migration reconciliation), #50 (verified backup sets), plus #17, #18, #19, #22, #38, #39, #43.

Evidence level used below: **Code-read** means the source was read in this branch. **Not verified** means no source or runtime evidence has been gathered yet. Nothing here was run against production.

## Limitations of this investigation

- The incident report `RastiSi-Custom-Domain-ThermCo-Report-FA (1).docx` was **not available** in the workspace or repository. D-01..D-08 and U-01..U-05 below are therefore reconstructed from the mission directive and from code, not from the report text. Row evidence must be re-checked against the report when it is supplied.
- The sandbox has no PyPI access, so the Django test suite could not be run locally. New tests are verified by CI only (see the PR for CI status).

## Existing architecture (code-read)

| Area | Location | Notes |
|---|---|---|
| Domain model | `apps/stores/models.py` `StoreDomain` | Unique `hostname`, one primary per store (partial unique index), verification fields, `routing_status`, `tls_status`, `tls_certificate_expires_at`, `retired_at`. Retirement is permanent; a hostname is never reassigned. |
| Hostname normalisation | `apps/stores/hostnames.py` | IDNA to punycode, strips trailing dot, rejects scheme/path/port/credentials. Reused unchanged. |
| Tenant resolution | `apps/stores/resolution.py`, `middleware.py` | Eligibility = verified + store ACTIVE + not retired. Fails closed to `None`. |
| Ownership + readiness + activation | `apps/stores/services/domain_verification_service.py` | TXT ownership check, A/CNAME check against `RASTISI_CUSTOM_DOMAIN_A_TARGETS`/`_CNAME_TARGET`, TLS handshake probe, `activate_custom_domain` (locks, requires recent readiness, sets primary). Step-up OTP is applied in the view layer. |
| Guidance / autocheck | `domain_guide_service.py`, `domain_autocheck_service.py`, `recheck_domains` command | Autocheck is off unless `RASTISI_DOMAIN_AUTOCHECK_ENABLED`. |
| Host validation | `shop_core/settings.py` `ALLOWED_HOSTS` from `DJANGO_ALLOWED_HOSTS`; `USE_X_FORWARDED_HOST` forbidden in production (`env_config.py`, `checks.py`) | Static list, so each custom domain needed an env change and a restart. |
| Admin separation | `resolve_store_for_admin_request` | Merchant admin is only served on `<admin_subdomain>.<suffix>` (or dev hosts), never on a custom storefront host. |
| Proxy trust | `apps/core/middleware.py` `TrustedProxyHeaderMiddleware` | Strips forwarded-proto unless the peer is trusted. Kept first in `MIDDLEWARE`. |

## Capability inventory

| Capability | State |
|---|---|
| Hostname validation / IDNA / uniqueness | Implemented (code-read; tests exist) |
| TXT ownership verification | Implemented; collapses every DNS failure into "not found" (**incomplete**, D-07) |
| Dynamic Host admission | Was **missing**; added in Phase 1 (this PR) |
| Canonical URL selection | Was **defective** (verified, non-activated custom domain became the public URL); fixed in Phase 1 |
| Primary-domain activation | Implemented; requires readiness fresher than 900 s |
| DNS target check | **Incomplete**: A intersect or CNAME equality only. Ignores AAAA, extra A records, CNAME chains, proxies (D-08) |
| TLS probe | **Incomplete / security-sensitive**: `socket.create_connection((hostname, 443))` connects to whatever the customer's DNS returns (SSRF/rebinding exposure). No SSRF guard (Phase 3.6) |
| Nginx / ACME / certificate issuance and renewal | **Missing in the application**. No provisioning agent found. Any manual setup lives outside this repo. Not yet inspected: `deploy/`, release tooling |
| Health monitoring | Autocheck exists, off by default, read-only; no certificate-expiry alerting found (not fully verified) |
| Central target configuration | Env-based tuples exist; no validation, no IPv6 support |
| Platform domain center, assisted connection, provider adapters | Not yet inspected; platform admin views live in `apps/portal/platform_admin_views.py` |
| OTP step-up flow (U-02) | **Not verified.** `custom_domain_activate` action exists; redirect behaviour not yet reproduced |

## Phase 1 design (implemented in this PR)

1. `apps/stores/services/host_admission.py` + `DynamicHostAdmissionMiddleware`, placed directly after `TrustedProxyHeaderMiddleware` and `SecurityMiddleware`, before tenant resolution, sessions and CSRF.
   - Only runs when Django's static `ALLOWED_HOSTS` check already rejected the host.
   - Admits a host only if a `CUSTOM_DOMAIN` row matches the canonical hostname and passes the existing `domain_is_eligible_for_routing`. IP literals and Rastisi-owned names are never admitted this way. No wildcard.
   - Pins `request.get_host` for that request, so CSRF origin checks, `build_absolute_uri` and tenant resolution see a normal host. Only the `Host` header is used (`X-Forwarded-Host` stays untrusted).
   - Positive-only per-process cache, TTL 10 s (`RASTISI_DYNAMIC_HOST_ADMISSION_TTL_SECONDS`), cleared on `StoreDomain`/`Store` save and delete. Suspension, retirement, deletion take effect immediately in the writing process and within the TTL elsewhere. `QuerySet.update()` writes do not fire signals, so they rely on the TTL.
   - Kill switch: `RASTISI_DYNAMIC_HOST_ADMISSION_ENABLED=0`.
2. `resolve_storefront_url_for_store`: the custom-domain tier now requires `is_primary`, which only `activate_custom_domain` sets (after recent routing + TLS readiness and owner step-up). Verification alone no longer changes the public URL. The existing redirect middleware already required primary.
3. No migration. Existing rows, constraints and activation code are unchanged. Existing manually provisioned domains that are verified and primary keep working. A manually provisioned domain that is verified but **not** primary will stop being used as the storefront URL, which matches the intended safety rule. It must be activated or adopted (Phase 8.8).

Concurrency: hostname uniqueness and one-primary-per-store are database constraints; `activate_custom_domain` already locks the domain and store rows. Phase 1 adds a PostgreSQL-only race test (skipped on SQLite).

## Known risks / integration points

- Production still needs the reverse proxy to forward unknown hosts to Django and to serve a certificate for each domain. Without Phase 2, the application admits the host but TLS and Nginx still need manual setup.
- Per-worker cache means a removed domain may be admitted for up to the TTL on other Gunicorn workers.
- No shared file is touched beyond `shop_core/settings.py` (3 additive lines + 1 middleware entry) and `apps/stores/apps.py` (signal hookup). No migrations, so no overlap with PR #47.

## Remaining phases

Phases 2 through 8 are **Not started**. See `.kiro/specs/custom-domain-management-center/tasks.md`.
