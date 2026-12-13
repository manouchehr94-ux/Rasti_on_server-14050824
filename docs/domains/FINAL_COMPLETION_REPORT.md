# RastiSi Custom Domain Management Center — Final Completion Report (PR #51)

**Date:** 2026-12-13  
**Repository:** `manouchehr94-ux/Rasti_on_server-14050824`  
**Branch:** `kiro/custom-domain-management-center` (PR #51, Draft -> `main`)  
**Frozen Checkpoint Preserved:** `7c899fbbfdb65fea14c26f641fa5e0e8240381d6`  
**Previous Verified Remote HEAD Preserved:** `f5f40be82aa4ae7aceb0cde1b53e13f05f2f9862`  
**Merge / Production Deployment Status:** Not merged; not deployed to production; live production, PR #50, and `thermco.ir` untouched.

---

## 1. Executive Summary & Honest Readiness Classification

| Status Category | Current State |
|---|---|
| **Code complete** | **Yes** — Full store-scoped cart + `CartStoreCheckoutCycle` per-store idempotency (Mission A), safe unverified-domain reservation expiry + cryptographic one-time `DomainOwnershipChallenge` + lock-free DNS lookup + history-preserving `released_at` + Edge generation fencing (Mission B), CI path triggers, and updated acceptance/reconciliation docs. |
| **Migrations verified** | **Yes** — Two additive, reversible migrations (`apps/cart/migrations/0010_cart_store_checkout_cycle.py` with safe legacy backfill, `apps/stores/migrations/0029_domain_reservation_release_and_challenges.py`) pass `manage.py check` and `makemigrations --check --dry-run` with zero drift. |
| **Locally verified** | **Yes** — Comprehensive local Django regression suites pass with 0 failures (`test_cross_tenant_cart_isolation`, `test_checkout_token_cycle`, `test_cart_views`, `test_checkout_service`, `test_checkout_correctness`, `test_cat002_checkout_valuation`, `test_domain_unverified_claim_release`, `test_domain_original_scenarios`, `test_domain_verification_service`, `test_domain_public_eligibility`, `test_dynamic_host_admission`, `test_domain_recovery`, `test_dns_verification_modes`, `test_domain_assist_security`, `test_domain_activation_policy`, `test_netsafe`, `test_edge_agent`, `test_custom_domain_views`). |
| **CI verified** | **Previous HEAD (`f5f40be`) verified; new commits pending push.** Prior runs on `f5f40be`: CI `48984989375`, Domain Django tests `48984989385`, Domain edge integration `48984989393`, Domain wizard browser tests `48984989468`. Because this Linux sandbox has no GitHub push token, the complete patch series (`f5f40be..HEAD`) is exported for fast-forward push to PR #51 and CI re-verification. |
| **Windows verified** | **Externally blocked** — No Windows/PowerShell runtime in this Linux sandbox; static launcher guards pass. |
| **Staging / Provider verified** | **Externally blocked** — No isolated staging server (real Nginx / public CA / public DNS / systemd / PR #50 restore host) or live Cloudflare test zone/token in this sandbox. |
| **Owner accepted** | **Pending** — Requires applying patches in clean Worktree 03, pushing to Draft PR #51, verifying all 4 CI workflows green on the final SHA, and running Windows/staging checks. |

---

## 2. Mission A — Store-Scoped Cart & Per-Store Checkout Idempotency

- **Model & Migration (`apps/cart/models.py`, `apps/cart/migrations/0010_cart_store_checkout_cycle.py`)**:
  - Added `CartStoreCheckoutCycle(cart, store, checkout_token)` with DB unique constraints `uniq_cart_store_checkout_cycle` on `(cart, store)` and partial `uniq_cart_store_checkout_token_when_set` on `checkout_token` when non-empty.
  - Reversible `RunPython` backfill safely migrates unambiguous legacy `Cart.checkout_token` values.
- **Lifecycle (`apps/cart/services/cart_service.py`, `apps/orders/services/checkout_service.py`, `apps/customers/services/auth_service.py`)**:
  - `get_or_create_checkout_token(cart, *, store=None)` and `_rotate_checkout_token(cart, *, store=None)` lock `Cart` then `CartStoreCheckoutCycle` under `select_for_update()` (preserving `Product/Variant -> Cart -> CartItem` lock order).
  - `start_new_checkout_cycle_if_empty(locked_cart, *mirrors, store=None, store_id=None)` clears ONLY the target store's cycle token when that store's subset in `locked_cart` is empty—never touching another store's active cycle.
  - `merge_guest_cart` resets checkout cycles strictly per distinct `store_id` present in `guest_cart.items`.
  - `finalize_order` resolves `store` once, uses store-scoped idempotency key, reprices only `store`'s items, selects `vendor` from `store`'s items, creates the order with `scope_to_store=True`, and deletes ONLY `cart.items.filter(product__store=store)` after commit.
  - All storefront cart endpoints (`cart_detail`, `cart_item_update`, `cart_item_remove`, `cart_item_gift_wrap`, `cart_preview_partial`, `cart_badge`) enforce `product__store=store` on both drawer and full-page paths.

---

## 3. Mission B — Safe Unverified-Domain Reservation Expiry, Cryptographic Proof & History Preservation

- **Model & Migration (`apps/stores/models.py`, `apps/stores/migrations/0029_domain_reservation_release_and_challenges.py`)**:
  - Added `StoreDomain.released_at` (distinct from permanent `retired_at`) and `StoreDomain.verification_expires_at`.
  - Replaced `hostname(unique=True)` with partial DB `UniqueConstraint(fields=["hostname"], condition=Q(released_at__isnull=True), name="uniq_active_or_retired_domain_hostname")` plus 4 DB `CheckConstraint`s (`released_domain_is_never_verified`, `released_domain_is_never_primary`, `released_domain_is_never_retired`, `released_domain_is_custom_only`).
  - Added `DomainOwnershipChallenge(store, actor, hostname, purpose, token_hash, expires_at, consumed_at, invalidated_at, consumed_domain)` storing only the SHA-256 hex digest of a 128-bit `secrets.token_hex(16)` random secret, with partial unique constraint `uniq_active_domain_ownership_challenge` and `challenge_not_both_consumed_and_invalidated`.
- **Service Hardening (`apps/stores/services/domain_verification_service.py`, `resolution.py`, `middleware.py`, `domain_provisioning_service.py`, `domain_recovery_service.py`)**:
  - **Lock-free external DNS lookup**: `verify_ownership()` and `claim_unverified_domain_with_proof()` perform bounded DNS TXT lookups strictly outside `transaction.atomic()`, then enter a short transaction with `select_for_update()` to re-verify state, token/challenge, hostname, store, and expiry before committing.
  - **Explicit TTL enforcement**: `RASTISI_VERIFICATION_TOKEN_TTL_HOURS=72`, `RASTISI_UNVERIFIED_DOMAIN_CLAIM_TTL_HOURS=72`, `RASTISI_TAKEOVER_CHALLENGE_TTL_HOURS=24`. Expired tokens/challenges are rejected even if the old TXT record stays published.
  - **Zero CASCADE data loss**: Releasing an unverified reservation sets `released_at` in-place (never calls `existing.delete()`), preserving `StoreDomain`, `DomainAssistRequest`, `DomainAssistMessage`, consent, completion evidence, and `AuditLogEntry` records intact.
  - **Edge safety & fencing**: Active `DomainOperation` rows block release; releasing a reservation with `DomainInfrastructure` calls `domain_provisioning_service.fence_domain()` so late Edge Worker results are rejected by generation fencing.
  - **Preserved security invariants**: Current active Store OWNER + exact-bound 10-minute single-use OTP activation grant, `netsafe` SSRF/DNS-rebinding defenses, consent-scoped credential-free `DomainAssistRequest`, and permanent `retired_at` non-reassignment remain untouched.

---

## 4. Skipped Tests (Explicit Accounting)

- `apps.orders.tests.test_cat002_checkout_valuation`: **3 tests skipped** on local SQLite (require PostgreSQL for multi-connection `select_for_update` concurrency; execute in GitHub Actions PostgreSQL tier).
- `deploy/domains/tests/test_install_and_trust_boundary.py`: **15 tests skipped** in non-root sandbox (require `root` + two unprivileged Linux users; execute in GitHub Actions `domain-edge-integration.yml`).

---

## 5. Windows Manual Preview Command

```powershell
python manage.py runserver 127.0.0.1:8000 --noreload
```
(Or via the hardened Windows preview launcher `tools/domain_qa/Start-DomainPreview.ps1` per `docs/domains/WINDOWS_PREVIEW.md`.)
