# RastiSi PR #51 — Final Correction Mission Completion Report

- **Date:** 2026-12-13
- **Repository:** `manouchehr94-ux/Rasti_on_server-14050824`
- **Pull Request:** [#51](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/pull/51) (Draft, `kiro/custom-domain-management-center` -> `main`)
- **Frozen Checkpoint Preserved:** `7c899fbbfdb65fea14c26f641fa5e0e8240381d6`
- **Verified Remote HEAD on GitHub:** `f5f40be82aa4ae7aceb0cde1b53e13f05f2f9862` (not yet pushed from sandbox due to missing GitHub push credentials)

## 1. Eight Verified Review Findings — Resolution Matrix

| # | Finding | Status | Implementation & Evidence |
|---|---|---|---|
| 1 | Cart migration 0010 dependency graph incomplete | **FIXED** | Added `("catalog", "0008_store_scope_catalog_enforce_not_null")` and `("orders", "0005_store_scope_orders_enforce_not_null")` to `apps/cart/migrations/0010_cart_store_checkout_cycle.py`. Verified via `MigrationLoader`, fresh PostgreSQL 15 `migrate` from zero, and `apps.cart.tests.test_cart_migration_0010`. |
| 2 | Unverified claim TTL reset by TXT refresh | **FIXED** | Anchored `_unverified_claim_expired()` and release age calculations in `apps/stores/services/domain_verification_service.py` to immutable `StoreDomain.created_at`. Refreshing TXT only rotates `verification_requested_at` / `verification_expires_at`. Verified by `test_finding_2_txt_refresh_does_not_extend_72h_reservation_ttl`. |
| 3 | Challenge actor binding not enforced | **FIXED** | Added exact actor-binding check `_challenge_actor_matches()` in `claim_unverified_domain_with_proof()` both before external DNS lookup and inside the final locked transaction. Verified by `test_finding_3_challenge_actor_binding_enforced_pre_dns_and_under_lock`. |
| 4 | Takeover lock order inversion & serial "race" test | **FIXED** | Enforced one canonical lock order (`StoreDomain` `select_for_update(of=("self",))` -> `DomainOwnershipChallenge` ascending `pk` order) across issue, consume, reissue, TTL release, and assist creation; DNS I/O remains strictly lock-free. Added real PostgreSQL 15 `TransactionTestCase` multi-connection `threading.Barrier(2)` suite in `apps/stores/tests/test_domain_takeover_pg_concurrency.py` (5/5 passed on PG 15) and wired into `tools/ci/tiers.json` (`security_pg`). |
| 5 | Proof-based takeover skips active assist guard | **FIXED** | Enforced `_claim_has_active_assist()` before challenge issuance and inside the final locked takeover transaction; updated `domain_assist_service.request_assist()` to reject `released_at is not None` under the same `StoreDomain` row lock. Verified in both unit tests and PG 15 concurrency test `test_assist_creation_races_safely_with_proof_based_takeover`. |
| 6 | Proof-based takeover not wired to customer UI | **FIXED** | Added POST-only routes `dashboard:settings-domain-takeover-challenge` and `dashboard:settings-domain-takeover-confirm` (`apps/dashboard/views_domain.py`, `apps/dashboard/urls.py`, `apps/dashboard/templates/dashboard/domain_takeover_confirm.html`, `apps/dashboard/templates/dashboard/partials/settings_domain.html`) with CSRF, `DOMAIN_MANAGE`, tenant scoping, rate limiting, `Cache-Control: no-store, private`, zero DB/session/URL/audit persistence of raw tokens, and owner-only OTP activation preserved. Verified by `test_finding_6_customer_takeover_ui_end_to_end_and_security`. |
| 7 | Released historical rows not filtered from all active queries | **FIXED** | Audited all `StoreDomain` and `DomainInfrastructure` query sites; added `released_at__isnull=True` across active dashboard, host admission, consistency audit, domain center, autocheck, health, monitor, provisioning renewals, reconciliation, recovery, namespace, typo, checklist, mail provisioning, and platform admin active queries; preserved read-only released history in `domain_overview["released_domains"]`. Verified by `test_finding_7_released_historical_row_excluded_from_active_actions_and_shown_read_only`. |
| 8 | Cart migration 0010 reverse silently loses data | **FIXED** | Replaced `RunPython.noop` with `restore_legacy_checkout_tokens()`, restoring single non-empty tokens to `Cart.checkout_token`, leaving zero-token carts empty, and aborting with `IrreversibleError` before table drop if any cart has >1 non-empty store token. Verified on live PostgreSQL 15 (`cart 0010 -> 0009 -> 0010` + multi-token refusal) and in `test_cart_migration_0010.py`. |

## 2. Verification Evidence (Local Sandbox)

### Static & Diff Hygiene
- `django check`: `System check identified no issues (0 silenced).`
- `makemigrations --check --dry-run`: `No changes detected`
- `git diff --check f5f40be..HEAD`: clean (0 whitespace/conflict issues)
- Secret scan across full `f5f40be..HEAD` diff: `SECRET_SCAN_CLEAN`

### PostgreSQL 15 Verification (Real Local PG 15 Instance)
- Fresh `migrate` from zero through all migrations: **PASSED**
- Live rollback `cart 0010 -> 0009` (single-token restore), upgrade `0009 -> 0010`, and multi-token refusal (`IrreversibleError` before table drop, table & rows preserved): **PASSED**
- Real PostgreSQL concurrency & migration test run (`apps.stores.tests.test_domain_takeover_pg_concurrency`, `apps.cart.tests.test_cart_migration_0010`, `apps.orders.tests.test_cat002_checkout_valuation`): **33 tests ran in 18.303s — OK (0 failed, 0 errors, 0 skipped)**

### Full SQLite Regression Suite (23 Modules)
- 21 core/cart/orders/domain/dashboard modules: **457 tests ran — OK (skipped=5 PG-only concurrency tests verified above on PG 15)**
- Remaining 2 modules (`apps.orders.tests.test_checkout_token_cycle`, `apps.portal.tests.test_custom_domain_views`): **34 tests ran in 19.243s — OK (skipped=3)**
- Combined local test total across SQLite + PostgreSQL runs: **491 SQLite tests + 33 PostgreSQL tests, 0 failures, 0 errors**.

## 3. External Blockers (Not Run Locally)
- **GitHub Push & CI on Final SHA**: No GitHub push credentials in sandbox; remote PR #51 HEAD remains `f5f40be82aa4ae7aceb0cde1b53e13f05f2f9862` until the owner applies the exported patch archive in clean Worktree 03 (`pr51/gemini-completion-local`) and runs a fast-forward push. All four GitHub Actions workflows (`CI`, `Domain Django tests`, `Domain edge integration`, `Domain wizard browser tests`) must be verified green on the pushed SHA.
- **Windows PowerShell 5.1 Verification**: Sandbox is Linux; cannot access `D:\Projects\RastiSi\...` or execute `tools/domain_qa/Start-DomainPreview.ps1` / `python manage.py runserver 127.0.0.1:8000 --noreload` on Windows.
- **Staging & Live DNS Provider Validation**: Isolated staging infrastructure and live provider credentials are not available in this sandbox (`NOT RUN / EXTERNALLY BLOCKED`).

## 4. Safety & Release Boundaries
- Draft PR #51 was **not** merged; **no** production or staging deployment was performed; **no** other worktree, PR #50, PR #40, `main`, or any customer domain was modified; all 69 registered templates and R4 design engine remain untouched; zero historical `StoreDomain`, `DomainAssistRequest`, `DomainAssistMessage`, or audit records were deleted.
