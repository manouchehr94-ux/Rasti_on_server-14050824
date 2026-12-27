# RastiSi PR #51 — Final Domain Management Completion Report

- **Date:** 2026-12-14
- **Repository:** `manouchehr94-ux/Rasti_on_server-14050824`
- **Pull Request:** [#51](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/51) (Draft, `kiro/custom-domain-management-center` -> `main`)
- **Base `main` SHA Verified:** `97080999e5924f80e7bc0f1d8a15a7b959c9202b`
- **Frozen Checkpoint Preserved:** `7c899fbbfdb65fea14c26f641fa5e0e8240381d6`
- **Verified Remote PR #51 HEAD on GitHub:** `0d7b2957276d56dbe2e0f988242ba13f2a5eb184` (already includes Findings 1–8 commits `8148bfc..f6e7813` + registration/TXT form test; new final completion commits are exported as a clean fast-forward patch bundle because the sandbox has no GitHub push credentials)

## 1. Final Domain Management Completion Mission (2026-12-14)

| # | Item | Status | Implementation & Evidence |
|---|---|---|---|
| A | Real-Nginx Scenario J race (`404 != 200 hand-written`, CI run `49226953854` / job `151441530433`) | **FIXED** | Root cause: `nginx -s reload` exits asynchronously upon signalling `SIGHUP` before Nginx master forks replacement workers or marks old workers `shutting down`. `NginxEdgeMixin.wait_for_reload_to_settle()` polled only worker count and absence of `"shutting down"`, returning while the pre-reload worker was still serving `404 Not Found` from `default_server`. Added `nginx_workers_info()`, `previous_pids` replacement verification in `wait_for_reload_to_settle()`, and `reload_and_settle()` in `apps/stores/tests/test_edge_agent_integration.py`; wired into `scenario_j` (`test_domain_original_scenarios_pebble.py`) and `test_6` (`test_edge_agent_integration.py`) without weakening assertions or adding retries. Added regression test `RealNginxEdgeTests.test_9c_reload_and_settle_waits_until_old_worker_pids_are_replaced` (10 consecutive manual-config reloads, 0 errors). |
| B | Remaining 7 commercial storefront pages on custom domains (`ACCEPTANCE_MATRIX.md` §4b.4) | **IMPLEMENTED & VERIFIED** | Added `apps/stores/tests/test_custom_domain_commercial_pages.py` (7 tests) exercising coupons, wishlist, product reviews, blog/journal, content pages, stock alerts, and order cancellation requests across two dynamically admitted custom-domain tenants (`shop-a.commercial-cd.com` vs `shop-b.commercial-cd.com`), verifying both positive flows and cross-tenant isolation. Wired into `.github/workflows/domain-django-tests.yml`. |
| C | DNS provider docs & Cloudflare registration posture | **VERIFIED** | Cloudflare remains unregistered (`automation_status("cloudflare") == "not_registered"`) pending live isolated test-zone verification via `verify_provider_adapter`. Audited public documentation for ParsPack (`docs.parspack.com/cdn/change-domain-dns/`), IranServer (`blog.iranserver.com/txt-record/`, `blog.iranserver.com/directadmin-dns/`), and MihanWebHost (cPanel/DirectAdmin KB articles) — none provide a unified proprietary DNS panel reference with verified panel URLs/proxy toggles, so `parspack`, `iranserver`, and `mihanwebhost` remain honestly marked `pending_official_documentation` in `domain_provider_guides.py`. |
| D | Full local real-environment verification (Nginx/Pebble/Certbot, Chromium/Playwright, PG 15, Nginx scale) | **PASSED** | Executed all locally runnable CI suites against real Nginx, real Certbot (`5.11.0`) + Pebble (`v2.10.3`), real Chromium + Playwright, and real PostgreSQL 15 (details in Section 3 below). |

## 2. Prior Review Findings 1–8 (Preserved on `0d7b295`)

| # | Finding | Status | Implementation & Evidence |
|---|---|---|---|
| 1 | Cart migration 0010 dependency graph incomplete | **FIXED** | Added `("catalog", "0008_store_scope_catalog_enforce_not_null")` and `("orders", "0005_store_scope_orders_enforce_not_null")` to `apps/cart/migrations/0010_cart_store_checkout_cycle.py`. Verified on PostgreSQL 15 and SQLite (`apps.cart.tests.test_cart_migration_0010`). |
| 2 | Unverified claim TTL reset by TXT refresh | **FIXED** | Anchored `_unverified_claim_expired()` and release age calculations in `apps/stores/services/domain_verification_service.py` to immutable `StoreDomain.created_at`. Refreshing TXT only rotates `verification_requested_at` / `verification_expires_at`. |
| 3 | Challenge actor binding not enforced | **FIXED** | Added exact actor-binding check `_challenge_actor_matches()` in `claim_unverified_domain_with_proof()` both before external DNS lookup and inside the final locked transaction. |
| 4 | Takeover lock order inversion & serial "race" test | **FIXED** | Enforced canonical lock order (`StoreDomain` `select_for_update(of=("self",))` -> `DomainOwnershipChallenge` ascending `pk` order) with strictly lock-free DNS I/O. Verified by real PostgreSQL 15 multi-connection `threading.Barrier(2)` suite `apps/stores/tests/test_domain_takeover_pg_concurrency.py` (`security_pg` tier). |
| 5 | Proof-based takeover skips active assist guard | **FIXED** | Enforced `_claim_has_active_assist()` before challenge issuance and inside the final locked takeover transaction; `domain_assist_service.request_assist()` rejects `released_at is not None` under the same `StoreDomain` row lock. |
| 6 | Proof-based takeover not wired to customer UI | **FIXED** | Added POST-only routes `dashboard:settings-domain-takeover-challenge` and `dashboard:settings-domain-takeover-confirm` with CSRF, `DOMAIN_MANAGE`, tenant scoping, rate limiting, `Cache-Control: no-store, private`, zero raw-token persistence, and owner-only OTP activation preserved. |
| 7 | Released historical rows not filtered from all active queries | **FIXED** | Enforced `released_at__isnull=True` across all active `StoreDomain` and `DomainInfrastructure` query sites while preserving read-only released history in `domain_overview["released_domains"]`. |
| 8 | Cart migration 0010 reverse silently loses data | **FIXED** | Replaced `RunPython.noop` with `restore_legacy_checkout_tokens()`, restoring single non-empty tokens to `Cart.checkout_token` and aborting with `IrreversibleError` before table drop on multi-token carts. |

## 3. Comprehensive Verification Evidence (Local Sandbox, 2026-12-14)

### Static, Migration & Diff Hygiene
- `python3 manage.py check`: `System check identified no issues (0 silenced).`
- `python3 manage.py makemigrations --check --dry-run`: `No changes detected`
- `git diff --check 0d7b2957276d56dbe2e0f988242ba13f2a5eb184..HEAD`: clean (0 whitespace/conflict issues)
- Frozen checkpoint ancestry: `7c899fbbfdb65fea14c26f641fa5e0e8240381d6` and `0d7b2957276d56dbe2e0f988242ba13f2a5eb184` are both strict ancestors of `HEAD`.

### Real Nginx + Real Certbot (`5.11.0`) + Real Pebble (`v2.10.3`)
- `apps.stores.tests.test_edge_agent` + `apps.stores.tests.test_edge_agent_integration` (including `test_6` and `test_9c_reload_and_settle_waits_until_old_worker_pids_are_replaced`): **101+ tests — OK** (`test_6` & `test_9c`: 1.954s).
- `apps.stores.tests.test_domain_original_scenarios_pebble` (Original Scenarios E, F, H, **J**): **1/1 OK** (13.280s, `SCENARIOS_TRAFFIC requests=188 errors=0`).
- `apps.stores.tests.test_edge_agent_acme`: **8/8 OK** (14.124s, `ACME_RENEWAL requests=376 errors=0`).
- `apps.stores.tests.test_domain_e2e_pebble`: **1/1 OK** (4.621s).
- `apps.stores.tests.test_domain_storefront_acceptance`: **1/1 OK** (15.556s, `CROSS_TENANT_CART same_account_signs_in_on_b=True tenant_a_item_visible_in_b_cart=False`).

### Real Chromium + Playwright Browser Suite (`domain-browser.yml`)
- `RASTISI_DOMAIN_BROWSER=1 python3 manage.py test apps.dashboard.tests.test_domain_wizard_browser --noinput -v 2`: **9/9 OK** (15.276s).

### Real Nginx Scale Profile (`domain-edge-integration.yml` `edge-scale`)
- 10 domains (default): **5/5 OK** (18.289s, `requests=3279 errors=0`, `server_names_hash_warning=false`).
- 100 domains (default): **5/5 OK** (107.513s, `requests=21969 errors=0`, `server_names_hash_warning=false`).
- 1000 domains (default): **5/5 OK** (146.568s, `requests=28397 errors=0`, `server_names_hash_warning=true`).
- 1000 domains (shipped tuning `server_names_hash_max_size 8192; server_names_hash_bucket_size 256;`): **5/5 OK** (163.864s, `requests=30992 errors=0`, `server_names_hash_warning=false`).
- Combined scale traffic: **84,637 requests, 0 errors**.

### Real PostgreSQL 15 Isolated Instance (`RASTISI_DNS_VERIFICATION_MODE=real`)
- `test_domain_takeover_pg_concurrency`, `test_domain_pg_concurrency`, `test_cart_migration_0010`, `test_cross_tenant_cart_isolation`, `test_domain_recovery`, `test_custom_domain_commercial_pages`, `apps.orders.tests.test_cat002_checkout_valuation`: **66/66 OK** (34.255s, 0 failures, 0 errors, 0 skipped; `ADMISSION_COST domains=1000 hit_mean_ms=1.658 hit_p95_ms=1.741 miss_mean_ms=1.499`).

### Domain Django CI Suite (`domain-django-tests.yml`, 41 Modules)
- `apps.stores.tests.test_custom_domain_commercial_pages`: **7/7 OK** (3.095s on SQLite; also passed on PG 15 above).
- 40/41 domain CI modules passed locally with 0 failures on Python 3.11. The single remaining module (`apps.notifications.tests.test_producer_wiring:123`) calls `ast.unparse()` on f-strings with backslashes (PEP 701, supported on GitHub Actions CI Python 3.12, not Python 3.11).

## 4. External Blockers & Prerequisites (Not Executed Locally)
- **GitHub Fast-Forward Push & CI on Final SHA**: No GitHub push credentials exist in the sandbox; remote PR #51 HEAD remains `0d7b2957276d56dbe2e0f988242ba13f2a5eb184` until the owner applies the exported patch archive and pushes fast-forward to `kiro/custom-domain-management-center`. All four GitHub Actions workflows (`CI`, `Domain Django tests`, `Domain edge integration` including `unix-identities` & `systemd-install` on Ubuntu 24.04, and `Domain wizard browser tests`) must be verified green on the pushed SHA.
- **Windows PowerShell 5.1 Verification**: Sandbox is Linux without PowerShell; `tools/domain_qa/Start-DomainPreview.ps1` and `Set-FakeInternet.ps1` must be executed by the owner on Windows.
- **Live Cloudflare Isolated Test Zone**: No Cloudflare API token or isolated test zone is available; Cloudflare remains unregistered until `verify_provider_adapter cloudflare` succeeds and its evidence is reviewed.
- **Isolated Staging Server (`STAGING_RUNBOOK.md` Phases 0–9)**: No public Linux staging host, public DNS zone, or Let's Encrypt staging CA run was executed from the sandbox.

## 5. Safety & Release Boundaries
- Draft PR #51 was **not** merged; **no** production or staging deployment was performed; **no** other PR (#40, #50, #56), `main`, `RASTISERVICE`, ThermCo, or any real customer domain/DNS/certificate was modified; zero historical `StoreDomain`, `DomainAssistRequest`, `DomainAssistMessage`, or audit records were deleted.
