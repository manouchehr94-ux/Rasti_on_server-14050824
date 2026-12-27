# Tasks

Status values: Not started, Investigating, Implementing, Implemented, Targeted tests passed, CI verified, Independently reviewed, Awaiting owner acceptance, Accepted, Externally blocked.
"Targeted tests passed" is used only for tests that actually ran; Django tests run in CI only (the authoring sandbox cannot install Django).

| Task | Status | Evidence |
|---|---|---|
| Investigation and plan | Implemented | `docs/domains/CUSTOM_DOMAIN_IMPLEMENTATION_PLAN.md`; incident report and the A–J scenario list unavailable |
| P1 admission, serving modes, one eligibility contract | CI verified (earlier SHA); current SHA recorded in the PR | `test_dynamic_host_admission`, `test_domain_public_eligibility` |
| REVIEW-01 suspension/eligibility, REVIEW-07 flag matrix | Implemented, tests written | PR |
| REVIEW-02 owner-only activation grants, in-panel OTP | Implemented, tests written | PR (PostgreSQL tier included) |
| REVIEW-03 exact rollback, REVIEW-04 fencing, REVIEW-05 trust boundary | Targeted tests passed (agent: stdlib, real unprivileged users) | edge workflow + PR |
| REVIEW-06 installer, systemd, real Certbot against Pebble | Targeted tests passed in the edge workflow | workflow runs recorded in the PR |
| Network safety (`netsafe`) | CI verified | |
| P2 edge agent, Nginx, certificates, renewal, operations | CI verified (earlier SHA); extended since | |
| P2 real ACME against a public staging CA | Externally blocked | needs a staging server and owner authorization |
| P3 provider registry (evidence-graded), diagnostics, targets | Targeted tests passed (35 local) | ParsPack MEDIUM (third-party observation) / LOW (owner report) |
| P4 customer wizard, in-panel OTP, Chromium tests | Implemented, tests written | workflow `domain-browser.yml` |
| P5 operations center, role and platform-login review | Implemented, tests written | |
| P6 assisted connection | Implemented, tests written | `test_domain_assist*`; no credentials anywhere |
| P7 Cloudflare adapter | Targeted tests passed (25 contract tests against a local fake API) | **not registered; real verification pending** (no credentials) |
| P8 continuous health + notifications | Implemented, tests written | flag `RASTISI_DOMAIN_HEALTH_ENABLED`, default off |
| P8 scale profile 10/100/1000 | Targeted run in the edge workflow | job `edge-scale`; figures in the PR |
| P8 end-to-end, security matrix, Windows preview | Implemented | `E2E_SCENARIOS.md`, `SECURITY_MATRIX.md`, `WINDOWS_PREVIEW.md` |
| Final closure: application cron schedule (`process_domain_edge`, `check_domain_health`), edge-agent symptoms in `check_background_jobs` | Implemented, tests written (Django tests run in CI only) | `test_domain_schedule.py`; `deploy/cron/rastisi.crontab`; the PR records the CI run |
| Final closure: Nginx tuning for 1000+ domains | Targeted tests passed locally (model + agent `check` report); real-Nginx verification runs in the `edge-scale` job | `nginx-tuning.conf.example`, `SCALE_PROFILE.md`; 5000 domains only on demand (`edge-scale-large`) |
| Final closure: staging runbook, environment reference | Implemented (written, **not executed**) | `STAGING_RUNBOOK.md`, `examples/rastisi-env.example` |
| Final closure: reconciliation with PRs #40, #50, #17 | Implemented (textual merge analysis, no combined CI) | `RECONCILIATION_WITH_OPEN_PRS.md` |
| Real staging run, public ACME staging CA, real DNS, real provider account | Externally blocked | needs a staging server, DNS zone and owner authorization |
| Final acceptance corrections 1-10: health capacity (worker pool, claims, fairness, suspended exclusion, incident timing), operations panel, restore configuration, mandatory OTP and owner membership, assisted-connection authorization and external-access states, provider guides, Cloudflare readiness procedure, staging trust anchor, acceptance matrix, Windows preview launcher | Implemented, tests written (Django tests run in CI only; the launcher is not executed or parsed) | `ACCEPTANCE_MATRIX.md`, `HEALTH_MONITORING.md`, `CLOUDFLARE_VERIFICATION_PROCEDURE.md`, `WINDOWS_PREVIEW.md`; the PR records the CI runs |
| Final functional acceptance: reload-settle fix of the real-Nginx test, commercial storefront acceptance on a custom domain (Django + Nginx TLS + Certbot/Pebble), the original scenarios A to J mapped by name and completed as integrated journeys, recovery contract with a synthetic restore rehearsal and `recover_domain_infrastructure`, launcher review and static guard, `/admin/` refused on tenant domains | Implemented, tests written (Django and edge tests run in CI only) | `ACCEPTANCE_MATRIX.md` sections 3, 4, 6; `RECOVERY_CONTRACT.md`; the PR records the CI runs |
| Mission D: Unverified domain claim TTL auto-release & proof-based DNS TXT takeover (Scenario G) | Targeted tests passed (local; CI rerun pending push) | `RASTISI_UNVERIFIED_DOMAIN_CLAIM_TTL_HOURS=72`, `claim_unverified_domain_with_proof`, `test_domain_unverified_claim_release`, `ScenarioGUnauthorizedClaimTests` (49 tests OK) |
| Mission E: Multi-tenant store-scoped cart & checkout isolation | Targeted tests passed (local; CI rerun pending push) | `apps/cart/*`, `apps/orders/services/{checkout,order}_service.py`, `test_cross_tenant_cart_isolation` + existing cart/order/checkout suites (136 tests OK) |
| Mission H: 2026-12-12 open PR reconciliation (#50 `196819c47dd3`, #40 `df2514263d8c`, #52 `eae777988eb3`, #53 `b0e65b85a565`) & final acceptance package | Implemented | `RECONCILIATION_WITH_OPEN_PRS.md`, `RECOVERY_CONTRACT.md`, `ACCEPTANCE_MATRIX.md`, `FINAL_COMPLETION_REPORT.md` |
| Windows PowerShell preview execution on real Windows | Externally blocked | No Windows / PowerShell runtime in Linux sandbox; static guard passes |
| Push new completion commits to GitHub PR #51 & verify all 4 CI workflows on new HEAD | Externally blocked | No GitHub push credentials in sandbox; ready-to-push git bundle and patch series exported |
| One-pass hardening: `CartStoreCheckoutCycle` per-store idempotency (`0010_cart_store_checkout_cycle`) & `merge_guest_cart` per-store cycles | Targeted tests passed (local; CI rerun pending push) | `test_cross_tenant_cart_isolation`, `test_checkout_token_cycle`, `test_checkout_service`, `test_checkout_correctness`, `test_cat002_checkout_valuation` (113 tests OK, 3 PG-only skipped) |
| One-pass hardening: `StoreDomain.released_at`, `verification_expires_at`, `DomainOwnershipChallenge` (`0029_domain_reservation_release_and_challenges`), lock-free DNS lookup, history-preserving release & edge fencing | Targeted tests passed (local; CI rerun pending push) | `test_domain_unverified_claim_release`, `test_domain_original_scenarios`, `test_domain_verification_service`, `test_domain_public_eligibility`, `test_dynamic_host_admission`, `test_domain_recovery` |
| Final completion: real-Nginx Scenario J worker-PID reload settle fix (`dbfa801`) | Targeted tests passed (local real Nginx + Pebble + Certbot; CI rerun pending push) | `apps/stores/tests/test_edge_agent_integration.py`, `test_9c_reload_and_settle_waits_until_old_worker_pids_are_replaced`, `test_domain_original_scenarios_pebble` (188 reqs, 0 errors), `test_edge_agent_acme` (376 reqs, 0 errors) |
| Final completion: custom-domain tests for remaining 7 commercial storefront pages (`3f2ebd7`) | Targeted tests passed (SQLite & PostgreSQL 15; CI rerun pending push) | `apps/stores/tests/test_custom_domain_commercial_pages.py` (7/7 OK), wired into `.github/workflows/domain-django-tests.yml` |
| Final completion: full local real-environment verification (Nginx/Pebble/Certbot, Chromium/Playwright, PG 15, Nginx 10/100/1000 scale) | Targeted tests passed (local; CI rerun pending push) | `test_domain_wizard_browser` (9/9 OK), PG 15 suite (66/66 OK), `test_edge_agent_scale` (20/20 OK, 84,637 reqs, 0 errors) |
