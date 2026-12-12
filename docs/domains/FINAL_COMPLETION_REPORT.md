# RastiSi Custom Domain Management Center — Final Completion Report (PR #51)

**Date:** 2026-12-12  
**Repository:** `manouchehr94-ux/Rasti_on_server-14050824`  
**Branch:** `kiro/custom-domain-management-center` (PR #51, Draft -> `main`)  
**Frozen Checkpoint Preserved:** `7c899fbbfdb65fea14c26f641fa5e0e8240381d6`  
**Previous Verified Remote HEAD Preserved:** `f5f40be82aa4ae7aceb0cde1b53e13f05f2f9862`  
**Merge / Production Deployment Status:** Not merged; not deployed to production; live production and `thermco.ir` untouched.

---

## 1. Executive Summary & Honest Readiness Classification

This report closes all engineering work that can be legitimately implemented and verified inside the repository and local Linux test environment, and strictly isolates the remaining external environment gates that require owner credentials or dedicated hosts.

| Status Category | Current State |
|---|---|
| **Code complete** | **Yes** — All PR #51 subsystems plus both previously open security/product defects (Mission D: unverified domain claim permanent squatting; Mission E: cross-tenant cart & checkout exposure) are implemented with zero schema migrations and zero weakened security or test assertions. |
| **Locally verified** | **Yes** — Full local Django test suites executed against Python 3.11.2 / Django 5.2.20 (`780+` domain, cart, order, checkout, portal, and edge-agent tests passed, 0 failures). |
| **CI verified** | **Previous HEAD (`f5f40be`) verified; new completion commits pending push.** GitHub Actions runs on `f5f40be` passed across all 4 workflows (`48984989375`, `48984989385`, `48984989393`, `48984989468`). Because this execution environment has no GitHub push token, the new commits are packaged as a ready-to-push Git bundle and patch series for one-command push to PR #51 and CI re-verification. |
| **Windows verified** | **Externally blocked** — No Windows or PowerShell runtime exists in the Linux sandbox. Static launcher guards (`test_domain_preview_launcher_static`) and Django preview command tests (`test_domain_preview_command`, `test_dns_verification_modes`) pass. |
| **Staging verified** | **Externally blocked** — No isolated staging server with real Nginx, public DNS, public ACME CA, systemd, or live PR #50 backup host is accessible here. |
| **Provider verified** | **Externally blocked** — Cloudflare adapter passes 25 contract tests against a local fake API; live execution of `verify_provider_adapter` requires an authorized Cloudflare test zone and scoped API token. Customer-facing provider automation remains deliberately disabled (`automation_available=False`) until a dated live verification record exists. |
| **Owner accepted** | **Pending** — Requires owner review, push/CI green on final SHA, staging runbook execution, and Windows preview sign-off. |

---

## 2. Commit History Preserved & New Engineering Work

All prior accepted commits—including frozen checkpoint `7c899fbbfdb65fea14c26f641fa5e0e8240381d6` and verified DNS-mode correction `f5f40be82aa4ae7aceb0cde1b53e13f05f2f9862`—are preserved intact with no rebase, reset, or force-push.

Three coherent commits were added on top of `f5f40be`:

1. **Mission D — Unverified Domain Claim TTL Auto-Release & Proof-Based DNS TXT Takeover (Scenario G)**
   - `shop_core/settings.py`: Added `RASTISI_UNVERIFIED_DOMAIN_CLAIM_TTL_HOURS` (default `72`, `0` disables TTL auto-release).
   - `apps/stores/services/domain_verification_service.py`:
     - Added `_is_releasable_unverified_claim`, `_claim_has_active_assist`, `_unverified_claim_ttl_hours`, `_unverified_claim_expired`, `takeover_challenge_token`, `build_takeover_challenge`, `claim_unverified_domain_with_proof`, and `TAKEOVER_VALUE_PREFIX = "rastisi-verify-takeover="`.
     - Updated `request_custom_domain(..., now=None)` with `select_for_update()` to atomically release stale unverified custom-domain claims older than TTL (only when unverified, non-primary, non-retired, `custom_domain`, and with no active `DomainAssistRequest`), recording audit events on both the previous store (`store.custom_domain_unverified_claim_released`) and claiming store (`store.custom_domain_requested` with `reclaimed_stale_unverified=True`).
     - Added immediate proof-based DNS TXT takeover (`claim_unverified_domain_with_proof`) using a deterministic, store-bound HMAC-SHA256 TXT token at `_rastisi-verify.<hostname>` (`rastisi-verify-takeover=<32-hex>`). Verified, primary, retired, and platform domains are strictly protected from takeover, and taken-over domains always start with `is_primary=False` (owner-only in-panel OTP activation remains mandatory).
   - `apps/stores/tests/test_domain_unverified_claim_release.py` (new) & `apps/stores/tests/test_domain_original_scenarios.py` (`ScenarioGUnauthorizedClaimTests` updated).

2. **Mission E — Multi-Tenant Store-Scoped Cart & Checkout Isolation**
   - Resolved the pre-existing cross-tenant cart scoping defect at the service, view, pricing, and checkout layers with **zero schema migrations** and full backward compatibility:
     - `apps/cart/context_processors.py`: Scopes `cart_badge` count strictly to `product__store=store` for both authenticated and guest sessions.
     - `apps/cart/views.py`: Scopes `_cart_context`, `cart_item_update`, `cart_item_remove`, and `cart_item_gift_wrap` to `product__store=store` (foreign store item IDs return `404`).
     - `apps/cart/services/pricing.py` & `apps/cart/services/cart_service.py`: Scopes `cart_totals` and `reprice_cart_items` strictly to the active store's items.
     - `apps/orders/services/checkout_service.py` & `apps/orders/services/order_service.py`: Scopes `build_context` and `finalize_order` to `product__store=store` (`scope_to_store=True`), resolves `vendor` only from the active store's items, and clears **only** the active store's cart items on order creation (preserving other stores' items while retaining strict mixed-cart `ValueError` enforcement for direct `create_order_from_cart(..., scope_to_store=False)` callers).
   - `apps/cart/tests/test_cross_tenant_cart_isolation.py` (new), `apps/orders/tests/test_checkout_service.py` (updated `CouponTenantIsolationTests`), and `apps/stores/tests/test_domain_storefront_acceptance.py` (inverted session-replay and cross-tenant cart assertions to enforce isolation).

3. **Documentation, CI Workflow Wiring & Open-PR Reconciliation**
   - `.github/workflows/domain-django-tests.yml`: Added `apps.stores.tests.test_domain_unverified_claim_release` and `apps.cart.tests.test_cross_tenant_cart_isolation` to the per-module domain CI workflow.
   - Updated `docs/domains/ACCEPTANCE_MATRIX.md`, `docs/domains/RECONCILIATION_WITH_OPEN_PRS.md`, `docs/domains/RECOVERY_CONTRACT.md`, `.kiro/specs/custom-domain-management-center/tasks.md`, and created this `docs/domains/FINAL_COMPLETION_REPORT.md`.

---

## 3. Verified Test Evidence (Local Linux Execution, 2026-12-12)

All tests below ran directly against Python 3.11.2 / Django 5.2.20 in the local repository working tree with `DJANGO_SETTINGS_MODULE=shop_core.settings` and zero test skips/removals:

| Suite / Scope | Modules | Result |
|---|---|---|
| Baseline DNS modes | `test_dns_verification_modes` | **40 tests — OK** |
| Baseline core/preview/recovery | `test_domain_original_scenarios`, `test_domain_verification_service`, `test_domain_recovery`, `test_domain_preview_launcher_static`, `test_domain_preview_command` | **72 tests — OK** |
| Mission D (unverified claim TTL + proof takeover) | `test_domain_unverified_claim_release`, `test_domain_verification_service`, `test_domain_original_scenarios` | **49 tests — OK** |
| Mission E (new isolation + order boundaries) | `test_cross_tenant_cart_isolation`, `test_order_store_boundary`, `test_checkout_integrity` | **24 tests — OK** |
| Mission E (existing commerce core regression) | `test_cart_views`, `test_cart_preview`, `test_pricing`, `test_catalog_store_boundary`, `test_checkout_service` | **112 tests — OK** |
| Full `apps.stores` domain suite (incl. 100/1,000/5,000 health capacity) | 24 modules (`test_cloudflare_adapter`, `test_dns_diagnostics`, `test_dns_provider_adapters`, `test_domain_activation_and_adoption`, `test_domain_activation_policy`, `test_domain_assist`, `test_domain_assist_security`, `test_domain_autocheck`, `test_domain_center`, `test_domain_center_operations`, `test_domain_consistency`, `test_domain_customer_plan`, `test_domain_guide_service`, `test_domain_health`, `test_domain_health_capacity`, `test_domain_monitor`, `test_domain_namespace_write_guards`, `test_domain_provisioning`, `test_domain_public_eligibility`, `test_domain_schedule`, `test_domain_typo_service`, `test_dynamic_host_admission`, `test_platform_code_and_domain_type`, `test_provider_verification`) | **515 tests — OK** |
| Edge agent & portal domain views | `apps.stores.tests.test_edge_agent`, `apps.portal.tests.test_custom_domain_views` | **99 tests — OK** |
| Edge trust-boundary Unix identity suite | `deploy/domains/tests/test_install_and_trust_boundary.py` | **15 tests — skipped** (requires root + two unprivileged Linux users; runs in GitHub Actions `domain-edge-integration.yml`) |

### Previous Authoritative GitHub Actions CI Baseline (`f5f40be82aa4ae7aceb0cde1b53e13f05f2f9862`)
- `CI`: Run `48984989375` — Success
- `Domain Django tests`: Run `48984989385` — Success
- `Domain edge integration`: Run `48984989393` — Success
- `Domain wizard browser tests`: Run `48984989468` — Success

*Note: All 4 workflows must be re-run on the new final SHA once pushed to PR #51.*

---

## 4. Open PR Reconciliation (Verified 2026-12-12)

Read-only `git merge-tree --write-tree` checks against live GitHub heads (no other branch modified):

- **PR #50 (`196819c47dd3`, Package B verified backup sets):** 1 trivial conflict in `apps/portal/platform_admin_urls.py` only (keep both `domain_center_views` and `ops_views` imports and both route groups). Zero migration collisions. `deploy/backup/rastisi_backup.py` remains 100% compatible with `recover_domain_infrastructure`.
- **PR #40 (`df2514263d8c`, R4 composition foundation):** Clean merge.
- **PR #52 (`eae777988eb3`, WebAuthn issuer):** Same single `apps/portal/platform_admin_urls.py` conflict inherited from PR #50.
- **PR #53 (`b0e65b85a565`, WebAuthn foundation):** Clean merge.

---

## 5. Remaining External Gates & Owner Actions Required

1. **Push local completion commits to PR #51 and verify CI green:** Apply the exported git bundle/patches onto `kiro/custom-domain-management-center`, push to origin, and confirm all 4 GitHub Actions workflows (`CI`, `Domain Django tests`, `Domain edge integration`, `Domain wizard browser tests`) pass on the new HEAD.
2. **Windows Preview Verification (Mission A):** Run `tools/domain_qa/Start-DomainPreview.ps1` and `Set-FakeInternet.ps1` on an actual Windows machine with PowerShell 5.1/7 to verify real-mode refusal, explicit simulated-mode banner, and all TXT scenarios end-to-end.
3. **Live Cloudflare Provider Verification (Mission B):** Execute `python manage.py verify_provider_adapter` against an authorized Cloudflare test zone per `docs/domains/CLOUDFLARE_VERIFICATION_PROCEDURE.md` before enabling customer-facing Cloudflare automation.
4. **Isolated Staging & PR #50 Restore Rehearsal (Missions F, G, H):** Execute `docs/domains/STAGING_RUNBOOK.md` on an isolated Linux staging server with real Nginx, public DNS, Let's Encrypt staging CA, systemd timers, and a real PR #50 restore + `recover_domain_infrastructure --apply` drill.
5. **Production Rollout Protection:** Keep PR #51 as Draft until steps 1–4 pass; do not touch live `thermco.ir` or production Nginx/certificates without an approved rollout window.
