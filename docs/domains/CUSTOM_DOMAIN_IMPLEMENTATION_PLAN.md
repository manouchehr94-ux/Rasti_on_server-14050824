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

## Defect closure matrix

Status words: *Implemented* (code present), *Targeted tests written* (CI result is authoritative and is recorded in the PR), *Not started*. No row is "closed" without CI and review.

| Defect | Root cause (from code) | Implementation | Tests | Status | Remaining |
|---|---|---|---|---|---|
| D-01 | `ALLOWED_HOSTS` is static | `host_admission`, `DynamicHostAdmissionMiddleware` | full-stack + cross-process | Implemented, tests written | rollout, owner acceptance |
| D-02 | No provisioning code; manual SSH | agent, spool, `domain_provisioning_service` | agent unit + integration + pipeline | Implemented, tests written | install on staging |
| D-03 | Unvalidated env tuples, no IPv6 | `connection_targets` | pipeline preconditions | Implemented | customer-facing generation in Phase 4 |
| D-04 | Verified custom domain became canonical URL | `resolve_storefront_url_for_store` requires primary | admission tests | Implemented, tests written | |
| D-05 | No issuance/renewal automation | agent + `schedule_renewals` | agent, integration, pipeline | Implemented, tests written | real ACME staging run |
| D-06 | Autocheck off, read-only | heartbeat, `certificate_state`, `process_domain_edge` | pipeline | **Partial** | monitoring/alerts: Phase 8 |
| D-07 | Every DNS error → "not found" | not started | | Not started | Phase 3 |
| D-08 | A-record intersection only | identity-proof endpoint added; verifier not started | endpoint tests | **Partial** | Phase 3 |
| U-01 | Customer-heavy steps | automation groundwork only | | **Partial** | Phase 4 |
| U-02 | OTP redirect | not reproduced | | Not started | Phase 4 |
| U-03 | Static guide | not started | | Not started | Phase 4 |
| U-04 | No operator center | not started | | Not started | Phase 5 |
| U-05 | Admin tied to storefront | already separate (`resolve_store_for_admin_request`); now regression-tested on custom hosts | admission + adoption tests | Verified by tests written | |

## Remaining phases

Phases 3 (DNS discovery/diagnostics/propagation monitoring), 4 (Persian wizard, provider guides, OTP flow), 5 (platform center), 6 (assisted connection), 7 (provider adapters), 8 (monitoring, alerts, security/scale/acceptance) are **not started**. See `.kiro/specs/custom-domain-management-center/tasks.md`.
