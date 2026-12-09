# Custom Domain Management Center: Findings, Design and Status

Branch `kiro/custom-domain-management-center`, Draft PR #51. Baseline `main` @ `97080999e5924f80e7bc0f1d8a15a7b959c9202b`.

Evidence vocabulary used below: **code-read** (source inspected), **local-run** (executed in the authoring sandbox, standard library only), **CI** (GitHub Actions on the exact SHA recorded in the PR), **synthetic** (real software against synthetic inputs, no production, no public CA), **not executed**. Nothing here has run against production, a public CA, real DNS, or a real DNS provider.

## Limits of the evidence

* The ThermCo incident report (`.docx`) was not available. D-01..D-08 and U-01..U-05 below are taken from the mission directive and from code. Reconcile them against the report when it is placed in the workspace. The report must not be committed.
* The authoring sandbox has no PyPI access, so the Django test suite cannot run there. Django tests are verified by CI only. Standard-library modules (`netsafe`, the edge agent) were run locally.

## Concurrent workstreams (corrected)

Changed-file comparison against open PRs (paths, not confirmed merge conflicts):

| Shared path | Also changed by | Nature of my change |
|---|---|---|
| `shop_core/settings.py` | #40, #17 | additive: 1 middleware entry, 6 settings |
| `docs/PROJECT_STATUS.md` | #40, #50, #38 | one added section |
| `apps/portal/platform_admin_views.py` | #40 | `domain_set_primary` now passes an `ActivationAuthorization` (4 lines) |

No overlap with #47. `apps/portal/views.py`, `tools/ci/tiers.json` (one label), `.github/workflows/domain-edge-integration.yml` (new) and `deploy/domains/` (new) are not touched by the PRs compared. Changes under `.github/`, `tools/ci/` and `deploy/` are CI-policy paths: they require independent review and trigger the release-system rehearsal. They are additive and weaken nothing.

## `CI policy source` startup failure (investigated)

`CI policy source` (`pull_request_target`) ends in `startup_failure` with **no job started**, on PR #51 and earlier on PR #50. Both PRs were opened by non-owner accounts; every run by the owner account starts. It is a repository Actions/approval setting for those accounts, not a workflow content problem. It is not a required status for the gate: `CI Policy Gate` (in `ci.yml`) passed. Because this PR now touches policy paths, that workflow's independent-review check applies and needs an approving review from someone other than the author. Nothing was modified to work around it.

## Existing architecture (code-read)

| Area | Location |
|---|---|
| Domain model | `apps/stores/models.py` `StoreDomain` (unique hostname, one primary per store, verification, routing/TLS fields, `retired_at`) |
| Normalisation | `apps/stores/hostnames.py` (IDNA to punycode) |
| Tenant resolution | `apps/stores/resolution.py`, `middleware.py` |
| Ownership, readiness, activation | `apps/stores/services/domain_verification_service.py` |
| Admin separation | `resolve_store_for_admin_request`; admin never served on a custom host |
| Proxy trust | `apps/core/middleware.py` `TrustedProxyHeaderMiddleware` (kept first) |
| Scheduling | cron wrappers (`deploy/cron/`), no Celery |
| Release tooling | `deploy/release/` (not modified) |

## Phase 1 review corrections

| ID | Finding | Resolution | Evidence |
|---|---|---|---|
| R01 | Admission ran after `SecurityMiddleware`; relied on downstream rejection | `DynamicHostAdmissionMiddleware` is now second, right after `TrustedProxyHeaderMiddleware`, before `SecurityMiddleware`. It raises `DisallowedHost` itself for unknown/malformed hosts. `request.get_host` is bound per request instance to the already validated raw `Host` (Django, CSRF, `build_absolute_uri`, `SecurityMiddleware` all call it through the instance; nothing global; `X-Forwarded-Host` untrusted). | `test_dynamic_host_admission.py`: full stack, exact codes, `SECURE_SSL_REDIRECT` with trusted/untrusted proxy; CI |
| R02 | Static `ALLOWED_HOSTS` bypassed the policy | A `CUSTOM_DOMAIN` row now decides even for statically allowed names (ineligible: neutral 404). Platform, admin, dev hosts and IPs are exempt and never queried. Names with no row behave as before. | same file; `ThermCoPatternAdoptionTests`; CI |
| R03 | Verified ≠ activated | `domain_policy.serving_mode`: DENIED / PRE_ACTIVATION / FULL. Unactivated verified domains get a neutral 503 and the identity-proof endpoint only (no tenant data, no cookies). Legacy static hosts are unchanged until `RASTISI_ENFORCE_ACTIVATION_FOR_STATIC_CUSTOM_HOSTS` is set after reconciliation. | tests above; CI |
| R04 | Per-process cache | **Cache removed.** One indexed lookup per non-platform request, reused by tenant resolution (`request.host_admission`) so admission and resolution cannot disagree. Revocation is immediate in every worker. | cross-process test with warm worker processes (PostgreSQL, `security_pg` tier); cost measurement with 1,000 domains printed in CI log |
| R05 | No adoption path | `reconcile_custom_domains` (read-only by default), `--adopt/--unadopt` (dry-run unless `--apply`): never promotes, retires, queues edge work or touches certificates. | `test_domain_activation_and_adoption.py` (synthetic ThermCo pattern); CI |
| R06 | Activation authorization only in views | `activate_custom_domain` requires an `ActivationAuthorization` bound to store public id, hostname and actor; all other state is re-read under row locks. A source-scan test forbids any other module from issuing one. | tests + PostgreSQL concurrency tests; CI |
| R07 | Weak tests | Full-stack tests asserting status and tenant content; PostgreSQL tests are in `security_pg` (`tools/ci/tiers.json`) so they execute on PostgreSQL 16 | CI log for executed names/skips |
| R08 | Default on | Default **off** (`RASTISI_DYNAMIC_HOST_ADMISSION_ENABLED`). An environment change needs a Gunicorn reload through the standard release; it is not instantaneous. Revocation never needs a reload. Procedure in `deploy/domains/README.md`. | docs |

## Network safety (brought forward from Phase 3)

`apps/stores/services/netsafe.py` is the only boundary for probing customer-controlled hostnames. One resolution; **every** returned address must be public (deny list plus `is_global`; IPv4-mapped, 6to4, Teredo, NAT64, CGNAT, link-local, metadata, private, TEST-NET all refused); the socket connects to the validated IP literal (no rebinding window); SNI and hostname verification preserved; ports 80/443 only; redirects reported, never followed; bounded timeouts and sizes; only fixed category messages leave the module. `check_ssl_connection` now uses it; the unsafe `socket.create_connection((hostname, 443))` is gone (asserted by a test). Local-run: 15 tests pass; 4 synthetic-CA TLS tests run in CI where `openssl` exists.

## Phase 2 (implemented; CI result recorded in the PR)

* **Central targets**: `connection_targets.py` validates A/AAAA/CNAME settings; invalid entries are a platform error, never a customer instruction.
* **Durable operations**: `DomainInfrastructure` and `DomainOperation` (migration `0021`, additive). One active operation per domain+kind is a partial unique index. Explicit infrastructure transition table, tested closed.
* **Privileged boundary**: `deploy/domains/rastisi_domain_agent.py` (standard library, self-contained, spool-based, no listener). See `deploy/domains/README.md`.
* **Nginx**: fixed templates, temp file + atomic rename + `nginx -t` + reload, restore on any failure, foreign-config conflict refusal, per-cycle reconcile from `last-good`.
* **Certificates**: webroot certbot with fixed argv; exact challenge-route check; local issuance budget; CA rate-limit classification; the **served** certificate is compared with the issued one; renewal queued inside the window, failures keep the live certificate, backoff, `renewal_failures` recorded.
* **Evidence**: 43 agent unit tests (local-run); real-Nginx + synthetic-CA integration (dedicated workflow) including zero-error continuous traffic during provisioning and renewal; Django-to-agent pipeline tests through the real agent code.
* **Not executed**: ACME protocol against any CA, real DNS, a production Nginx layout, systemd units.

## Phase 3 (implemented; Django-dependent tests await CI)

* `dns_providers.py`: authoritative-NS-based identification with confidence. Only Cloudflare is `HIGH` (verified against its documentation on 2026-12-09, URL in the registry). AWS, Google, Azure, GoDaddy, Namecheap and DigitalOcean patterns are `MEDIUM` ("appears to be", never stated as fact). **ParsPack, IranServer and MihanWebHost are not detected**: no verified name-server evidence exists, so they are reported as unknown (`PENDING_EVIDENCE`). A mixed or vanity NS set is unknown.
* `dns_diagnostics.py`: discovery (NS walk, SOA, A/AAAA/CNAME chain with loop detection, TXT, CAA, DS) from both the resolver and each authoritative server; name-server addresses are validated with `netsafe` before any query. Distinct codes: `txt_missing`, `txt_wrong_value`, `nxdomain`, `servfail`, `refused`, `timeout`, `no_authoritative_reachable`, `incorrect_delegation`, `resolver_inconsistency`, `propagation_pending`, `a_incorrect`, `aaaa_incorrect`, `cname_incorrect`, `cname_loop`, `conflicting_records`, `proxy_unverified`, `caa_blocks_issuance`, `platform_config_error`, `prohibited_nameserver`. Customer text is separate from operator detail. A lookup failure is classed transient and is never a blocking customer error.
* Target policy: A set must be a subset of the approved set (extra addresses are `conflicting_records`); unexpected IPv6 is `aaaa_incorrect`; CNAME must reach the approved target; a proxy in front is accepted only when proxy mode is enabled **and** the storefront identity proof succeeds.
* `domain_identity_service.py`: HMAC identity proof (hostname, store, nonce) served by the admission middleware, fetched through `netsafe` (pinned address, TLS verified, no redirects). This is the D-08 "correct store" check.
* `domain_monitor_service.py`: automatic checks with backoff 1/2/5/10/30 min, 1/2/4/6 h, 7-day lifetime, rate-limited manual recheck, never lowers ownership, never retires, requests edge provisioning when DNS is correct. Off by default (`RASTISI_DNS_MONITOR_ENABLED`). Provider names are persisted in `DomainInfrastructure` (migration 0022/0023).
* `dns_client.py`: dnspython adapter (`owner-name filtering`, validated direct queries).
* **Local-run**: 33 diagnostics tests. **CI**: dnspython adapter, monitor and identity tests.

## Phase 4 (service layer only)

`domain_customer_plan.py`: ten semantic Persian customer states, exact copyable records from the real token and configured targets, skip-what-is-correct, "update this value" for wrong records, `remove` only for an unexpected AAAA, `name_server_change` always False, generic guide only (no provider guide is claimed), proxy hint. **Not done**: the Persian RTL wizard templates and views, provider-specific guides, one-click copy UI, the OTP navigation fix (U-02 is not reproduced: the defect report is unavailable).

## Phase 5 (implemented; CI pending)

`domain_center_service.py` + `platform_admin_domain_center.py` + templates: 13 real counters (definitions in code), filterable paginated inventory (query count independent of inventory size, tested at 30 vs 600 rows), detail page with permission-gated sections, 12 real actions (refresh DNS, recheck ownership, provision, retry, inspect, renew, assign/unassign, suspend/restore, disconnect, escalate) each checked against a **specific** permission (`stores.domain_center_*`, migration 0023), typed-hostname confirmation for suspend/disconnect, store-level and platform audit records. Roles via `setup_domain_center_roles`. Disconnect keeps every row and all store data, restores the previous platform address and queues edge removal. Platform login accepts holders of a center permission (3-line change in `platform_admin_views.py`; shared file with PR #40). **Not done**: "send customer instructions" and "restore an earlier configuration" actions.

## Phase 6 (not started)

Assisted connection (request model, authorization scope, specialist workflow, secret handling) is not implemented. No credential collection of any kind exists in the code base.

## Phase 7 (contract only)

`dns_provider_adapters.py`: capability enum, support levels, minimal change planning that never touches MX/SPF/DKIM/DMARC/CAA/NS, partial-failure reporting, rollback that refuses to overwrite later independent changes, synthetic in-memory test adapter. `REGISTRY` is empty: **no real provider integration exists or is claimed**. Every provider is `generic_guidance`. Real activation is blocked on provider credentials/sandbox/agreement.

## Phase 8 (partially covered)

Covered: cross-process revocation, concurrency, security-matrix items for admission/activation/network, continuous-traffic evidence with real Nginx, failure/rollback in the edge agent, adoption of a synthetic ThermCo pattern. **Not done**: alert/notification wiring and deduplication, certificate-expiry alerts, a 10/100/1000-domain provisioning load profile, browser/RTL/accessibility tests, the integrated end-to-end scenario document, Windows preview instructions.

## Measured evidence (CI, SHA 113bc1c)

* Real Nginx 1.24 + OpenSSL 3.0.13, synthetic CA, workflow `Domain edge integration`: 9 integration + 43 unit tests passed; during provisioning of 3 domains and one renewal, 909 client requests to an existing domain, **0 errors**, p95 3.8 ms, max 5.8 ms.
* PostgreSQL 16 `security_pg` tier: 653 tests, 0 failing, no skips (646 before, +7 new). Admission lookup with 1,000 domains: mean 3.8 ms, p95 10.0 ms on a hit, mean 1.1 ms on a miss. These are single-query latencies on a CI runner, not a capacity claim.
* Fast tier, static checks, migration checks, release rehearsal: passed. Tenant tier: see the PR.

## Owner preview on Windows (existing development server; not executed on Windows by the author)

Uses only what the project already requires; nothing new to install. In the repository folder, with the usual development environment (`DJANGO_DEBUG=True`):

```powershell
python manage.py migrate
python manage.py setup_domain_center_roles
python manage.py runserver
```

Open `http://platformadmins.rastisi.localhost:8000/domain-center/` and sign in with the platform-owner account (a superuser holds every Domain Center permission). The edge agent, Nginx and certificates are **not** part of this preview; the center shows the persisted state only. To see an inventory, create custom domains through the existing store panel. `python manage.py reconcile_custom_domains` prints the read-only classification of existing domains.

## Defect closure matrix

Status words: *Implemented* (code present), *Targeted tests written* (CI result is authoritative and is recorded in the PR), *Not started*. No row is "closed" without CI and review.

| Defect | Root cause (from code) | Implementation | Tests | Status | Remaining |
|---|---|---|---|---|---|
| D-01 | `ALLOWED_HOSTS` is static | `host_admission`, `DynamicHostAdmissionMiddleware` | full-stack + cross-process | Implemented, tests written | rollout, owner acceptance |
| D-02 | No provisioning code; manual SSH | agent, spool, `domain_provisioning_service` | agent unit + integration + pipeline | Implemented, tests written | install on staging |
| D-03 | Unvalidated env tuples, no IPv6 | `connection_targets` | pipeline preconditions | Implemented | customer-facing generation in Phase 4 |
| D-04 | Verified custom domain became canonical URL | `resolve_storefront_url_for_store` requires primary | admission tests | Implemented, tests written | |
| D-05 | No issuance/renewal automation | agent + `schedule_renewals` | agent, integration, pipeline | Implemented, tests written | real ACME staging run |
| D-06 | Autocheck off, read-only | heartbeat, `certificate_state`, `process_domain_edge`, DNS monitor | pipeline, monitor | **Partial** | alerts and notification dedup: Phase 8 |
| D-07 | Every DNS error → "not found" | `dns_diagnostics` (19 codes) | 33 local + CI | Implemented, tests passed locally | UI use of the codes (Phase 4) |
| D-08 | A-record intersection only | target policy, AAAA/CNAME/proxy rules, identity proof | diagnostics + identity tests | Implemented (diagnostics local-run; identity CI) | wire identity into readiness |
| U-01 | Customer-heavy steps | automatic monitor + provisioning, minimal plan | plan tests | **Partial** | wizard UI, assisted path |
| U-02 | OTP redirect | not reproduced | | Not started | needs the incident report |
| U-03 | Static guide | `customer_state`, `build_connection_plan` | plan tests | **Partial** | templates and active-domain page |
| U-04 | No operator center | domain center (service, views, templates, roles) | center tests | Implemented, CI pending | two actions not built |
| U-05 | Admin tied to storefront | already separate (`resolve_store_for_admin_request`); now regression-tested on custom hosts | admission + adoption tests | Verified by tests written | |

