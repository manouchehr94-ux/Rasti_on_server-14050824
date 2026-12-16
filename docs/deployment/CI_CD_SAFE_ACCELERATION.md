# RastiSi Safe CI/CD Acceleration Architecture (Closure Revision)

## 1. Overview and Security Guarantees

This document describes the risk-based, parallelized CI/CD acceleration architecture implemented for RastiSi without weakening security, data protection, owner approval, release integrity, or rollback safety.

**Non-negotiable invariants preserved:**
- **Operations Center `ci_jobs_passed == ci_jobs_total` compatibility:** FULL release CI executes **20 jobs** (including all 6 tenant shards, both PostgreSQL+Redis shards, `static-core`, `browser-checks`, and all 10 mandatory job display names) with **0 skipped jobs** (`20/20`). The currently deployed Operations Center (`db65b2a`) accepts FULL release candidates with zero protocol breakage and continues to reject scoped PR runs, skipped shards, or mixed-attempt runs.
- **All 10 mandatory CI job names preserved verbatim** (`CI Policy Gate` included).
- **Exact-commit release policy:** `release.yml`, `release-candidate.yml`, `schedule` (nightly), `workflow_dispatch` (manual), and `force_full=true` ALWAYS run `FULL`.
- **Trusted base policy execution:** Classification runs via `python3 -I -B "$trusted/change_policy.py" classify` from the trusted base commit snapshot. `_load_sibling()` registers the dynamically loaded module in `sys.modules` before `exec_module()` (preventing Python 3.12+ `@dataclass` failures) and fails closed to `FULL` on any missing, empty, unreadable, or corrupted classifier snapshot.
- **Older release target compatibility:** Jobs stage trusted `tools/ci/` files from `github.workflow_sha` into `$RUNNER_TEMP/trusted-ci-tools` (outside the candidate tree) so older valid release commits (verified directly against `db65b2a`) run against trusted `test_gate.py`, `tiers.json`, `verify_aggregate.py`, and `verify_shard_coverage.py`.
- **Artifact promotion explicitly DEFERRED:** `tools/ci/artifact_promotion.py` has been removed. Every production release continues to require exact-commit artifact build and FULL release CI.

## 2. Strictly Fail-Closed Risk Profiles

| Profile | Route | Trigger Conditions (PR / Push only) | Executed Verification |
| :--- | :--- | :--- | :--- |
| `DOCS_ONLY` | `docs` | Only allowlisted Markdown (`AGENTS.md`, `README.md`, `docs/DEVELOPMENT_WORKFLOW.md`, `docs/PROJECT_STATUS.md`, `docs/RELEASE_WORKFLOW.md`) | `policy` (documentation + link + secret checks) + `CI Policy Gate` |
| `TEXT_ONLY` | `text_only` | Structural-equivalent literal text edits in safe templates, or explicitly reviewed heading/subtitle regions (`pa-pagehead` `h1`/`p.pa-sub`, `pa-cardhead` `h2`) of `apps/ops_center/templates/ops_center/release_history.html` | `source-inputs`, `dependencies`, `static-core`, `static`, `tests-fast` (scoped to owning app), `CI Policy Gate` |
| `UI_ONLY` | `ui_only` | Cosmetic-only CSS changes (old + new verified; no hiding/overlay/`content:`/security selectors/`url()`/`@import`/escapes) | `source-inputs`, `dependencies`, `static-core`, `browser-checks`, `static`, `tests-fast` (scoped), `CI Policy Gate` |
| `SCOPED_FAST` | `scoped_fast` | Isolated non-sensitive Python helpers (old + new AST verified; zero sensitive primitives/dynamic imports; reverse dependency graph across `apps/` and `shop_core/` within cap) | `source-inputs`, `dependencies`, `static-core`, `static`, `tests-fast` (scoped to changed + reverse-dependent apps), `CI Policy Gate` |
| `STANDARD` | `standard` | Broader non-sensitive changes outside security/finance/schema/core boundaries | `source-inputs`, `dependencies`, `static`, `tests-fast` (full fast tier), 6-shard `tests-tenant`, `migrations`, `CI Policy Gate` |
| `FULL` | `full` | Any JS file, non-`TEXT_ONLY` template logic/form/conditional, auth/permission/CSRF/tenant/grant/owner/payment/checkout/migration/core/CI/deploy change, parse/graph error, or release/nightly/manual/forced run | All 20 jobs (0 skipped): `static`, `tests-fast`, 6-shard `tests-tenant`, `tests-security-pg` + `tests-finance-pg` (both PostgreSQL 16 + password-protected Redis), `migrations`, `deploy-rehearsal`, `CI Policy Gate` |

## 3. Parallel Sharding and Policy Parity

- **6-way tenant sharding (`tools/ci/tiers.json`):** `tenant_commerce`, `tenant_dashboard`, `tenant_content`, `tenant_storefront_1`, `tenant_storefront_2`, `tenant_storefront_3`. Mathematically proven equal to monolithic `tenant` (`10,176 == 10,176` on `e49def7`; `10,130 == 10,130` on `db65b2a`; `0 missing`, `0 extra`, `0 duplicates`).
- **2-way PostgreSQL + Redis sharding:** `security_pg` (655 tests, including real PostgreSQL `OwnerWebAuthnIntegrationTests` and `OwnerSshApprovalIntegrationTests`) and `finance_pg` (2,293 tests, with password-protected Redis parity).
- **Parent-tier registry enforcement:** `test_gate.py` enforces expiry of parent-tier (`tenant`) entries in `known_failures.json` and `flaky_tests.json` across every shard, and maps parent-tier stale-entry detection deterministically to the owning shard.
- **Trusted aggregate verification (`verify_aggregate.py`):** Loads per-shard `min_tests` and group `aggregate_min_tests` from trusted `tools/ci/tiers.json` (never trusting receipt-declared thresholds alone) and enforces `target_sha`, `run_id`, `run_attempt`, `discovered_labels_sha256`, and absence of duplicate/extra receipts.

## 4. Production Release Bottleneck Transparency

The mandatory `Release system rehearsal` job (`deploy-rehearsal`) takes approximately 19 minutes in recent Production releases and remains mandatory for every exact-commit Production release. Therefore, **PR feedback** for `TEXT_ONLY` / `UI_ONLY` / `SCOPED_FAST` changes achieves rapid turnaround (minutes), while **Production release candidates** remain bounded by the mandatory full rehearsal, backup/restore verification, and independent SSH OTP owner approval.

## Execution Integrity & Suite-Specific Scoped Coverage (V3 Closure)

- `tools/ci/test_gate.py` always runs Django tests with `-v 2`, independently discovers expected test identities via `DiscoverRunner`, and compares actual executed test identities against expected identities (rejecting missing, unexpected, incomplete, or duplicate executions).
- All-skipped runs (`executed == 0`) are unconditionally rejected in both `test_gate.py` and `verify_aggregate.py`. Only explicitly authorized backend/environment skips are permitted on SQLite tiers; PostgreSQL and Redis skips are strictly forbidden on `postgresql+redis` tiers (`security_pg`, `finance_pg`).
- `tools/ci/verify_shard_coverage.py` emits an independently discovered expected-tests manifest (`--write-manifest`) bound to `target_sha`, `run_id`, and `run_attempt`, and `verify_aggregate.py` (`--expected-manifest`) verifies every shard's `discovered_labels_sha256`, `executed_tests_sha256`, exact test identity set, and cross-shard uniqueness.
- Scoped PR profiles (`TEXT_ONLY`, `UI_ONLY`, `SCOPED_FAST`) use verified suite-specific execution coverage (`min_tests=0` -> 100% of independently discovered tests for every selected label, e.g., 7/7 for `apps.blog`) instead of arbitrary universal constants, falling back to `FULL` whenever coverage cannot be reliably established.
