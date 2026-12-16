# RastiSi Safe CI/CD Acceleration Architecture

## 1. Overview and Security Guarantees

This document describes the risk-based, parallelized CI/CD acceleration architecture for RastiSi. It reduces unnecessary PR wait time for verified low-risk changes while preserving full release validation, security controls, customer data protection, independent SSH OTP owner approval, and rollback safety.

**Non-negotiable invariants preserved:**
- **Operations Center `ci_jobs_passed == ci_jobs_total` compatibility:** FULL release CI executes **20 jobs** (including all 6 tenant shards, both PostgreSQL 16 + Redis shards, `static-core`, `browser-checks`, and all 10 mandatory job display names) with **0 skipped jobs** (`20/20`). The deployed Operations Center accepts FULL release candidates with zero protocol breakage and rejects scoped PR runs, skipped shards, or mixed-attempt runs.
- **All 10 mandatory CI job names preserved verbatim** (`CI Policy Gate` included).
- **Exact-commit release policy:** `release.yml`, `release-candidate.yml`, `schedule` (nightly), `workflow_dispatch` (manual), and `force_full=true` ALWAYS run `FULL`.
- **Trusted base policy execution:** Classification runs via `python3 -I -B "$trusted/change_policy.py" classify` from the trusted base commit snapshot and fails closed to `FULL` on any missing, empty, unreadable, or corrupted classifier snapshot.
- **Older release target compatibility:** Jobs stage trusted `tools/ci/` files from `github.workflow_sha` into `$RUNNER_TEMP/trusted-ci-tools` (outside the candidate tree) so older valid release commits run against trusted `test_gate.py`, `tiers.json`, `verify_aggregate.py`, and `verify_shard_coverage.py`.
- **Owner approval & protected CI source policy:** Production release activation and rollback continue to require the independent SSH OTP owner approval signer (`OTP_REQUIRED = True`, root-only admin socket, peer-credential checks, single-use replay-protected 8-digit codes bound to request/operation/SHA/release). Any PR modifying protected CI/policy files (`.github/`, `tools/ci/`, `deploy/`) requires exact-HEAD approval from the repository owner account via the independent CI Policy Source Review.
- **Artifact promotion explicitly DEFERRED:** Every production release continues to require exact-commit artifact build and FULL release CI.

## 2. Classification and Test Selection (Strictly Fail-Closed)

| Profile | Route | Trigger Conditions (PR / Push to `main` only) | Executed Verification |
| :--- | :--- | :--- | :--- |
| `DOCS_ONLY` | `docs` | Only allowlisted Markdown (`AGENTS.md`, `README.md`, `docs/DEVELOPMENT_WORKFLOW.md`, `docs/PROJECT_STATUS.md`, `docs/RELEASE_WORKFLOW.md`) | `policy` (documentation + link + secret checks) + `CI Policy Gate` |
| `TEXT_ONLY` | `text_only` | Structural-equivalent literal text edits in safe templates, or explicitly reviewed heading/subtitle regions (`pa-pagehead` `h1`/`p.pa-sub`, `pa-cardhead` `h2`) of `apps/ops_center/templates/ops_center/release_history.html` | `source-inputs`, `dependencies`, `static-core`, `static`, `tests-fast` (scoped to owning app / Ops security tests), `CI Policy Gate` |
| `UI_ONLY` | `ui_only` | Conservatively bounded, contrast-verified cosmetic CSS on simple scoped class selectors (old + new verified; WCAG >= 4.5:1 foreground/background contrast, paired background+color, bounded positive spacing `<= 64px`, bounded borders `<= 8px`, no `box-shadow`, no hiding/overlay/`!important`/`var()`/viewport units/global or interactive selectors) | `source-inputs`, `dependencies`, `static-core`, `browser-checks`, `static`, `tests-fast` (scoped), `CI Policy Gate` |
| `SCOPED_FAST` | `scoped_fast` | Isolated non-sensitive Python helpers (old + new AST verified; zero sensitive primitives/dynamic imports; reverse dependency graph across `apps/` and `shop_core/` within cap) | `source-inputs`, `dependencies`, `static-core`, `static`, `tests-fast` (scoped to changed + reverse-dependent apps), `CI Policy Gate` |
| `STANDARD` | `standard` | Broader non-sensitive changes outside security/finance/schema/core boundaries | `source-inputs`, `dependencies`, `static`, `tests-fast` (full fast tier), 6-shard `tests-tenant`, `migrations`, `CI Policy Gate` |
| `FULL` | `full` | Any JS file, non-`TEXT_ONLY` template logic/form/conditional, uncertain or deceptive CSS, auth/permission/CSRF/tenant/grant/owner/payment/checkout/migration/core/CI/deploy change, unknown path, parse/graph error, or release/nightly/manual/forced run | All 20 jobs (0 skipped): `static`, `tests-fast`, 6-shard `tests-tenant`, `tests-security-pg` + `tests-finance-pg` (PostgreSQL 16 + password-protected Redis), `migrations`, `deploy-rehearsal`, `CI Policy Gate` |

### Scoped vs. FULL Validation and PR vs. Production Release Validation
- **PR acceleration (`TEXT_ONLY`, `UI_ONLY`, `SCOPED_FAST`)** speeds up ordinary PR feedback by running only the verified owning test suite (100% of independently discovered tests for the selected labels) while still running `source-inputs`, `dependencies`, `static-core`, and `CI Policy Gate`.
- **Production release validation** is never accelerated: every release candidate and production deployment runs `FULL` (all 20 jobs, including PostgreSQL 16 + Redis security/finance suites, migration N-1 compatibility, and the ~19-minute real release-system rehearsal with Gunicorn, PostgreSQL, Redis, and restic), followed by independent SSH OTP owner approval.

## 3. Exact Execution Identity Proof

- `tools/ci/test_gate.py` runs Django tests using `structured_test_runner.StructuredDiscoverRunner`, collecting exact per-test outcomes (`ok`, `skipped` + reason, `fail`, `error`, `expected_failure`, `unexpected_success`) directly from `unittest.TestResult` callbacks into a structured JSONL file (`RASTISI_TEST_EVENTS_JSONL`), immune to stdout/stderr log interleaving or multi-line docstrings and compatible with `--parallel 4`.
- Before execution, `test_gate.py` independently discovers expected test identities via `DiscoverRunner` (failing closed on any `unittest.loader._FailedTest` import/syntax error) and compares actual executed identities against expected identities: missing, unexpected, incomplete, or duplicate test executions fail closed.
- All-skipped runs (`executed == 0`) are unconditionally rejected in both `test_gate.py` and `verify_aggregate.py`.

## 4. Parallel Shard Execution, Legacy Empty Modules, and Authorized Skips

- **6-way tenant sharding (`tools/ci/tiers.json`):** `tenant_commerce`, `tenant_dashboard`, `tenant_content`, `tenant_storefront_1`, `tenant_storefront_2`, `tenant_storefront_3`. `tools/ci/verify_shard_coverage.py` proves mathematically that the union of all 6 shards equals the monolithic `tenant` tier (`10,176 == 10,176`, `0 missing`, `0 extra`, `0 duplicates`) and emits an independently discovered expected-tests manifest (`expected-tests-manifest-<run_id>-<run_attempt>`) bound to `target_sha`, `run_id`, and `run_attempt`.
- **2-way PostgreSQL 16 + Redis sharding:** `security_pg` (including real PostgreSQL `OwnerWebAuthnIntegrationTests` and `OwnerSshApprovalIntegrationTests`) and `finance_pg` (with password-protected Redis parity).
- **Verified empty legacy test modules (`_verified_empty_legacy_modules` in `tools/ci/tiers.json`):** Six historical storefront test modules contain zero runnable test methods (five empty files and one docstring-only historical note). Rather than disabling zero-label checks or inventing placeholder tests:
  - These six modules are explicitly listed in trusted `tools/ci/tiers.json` under `_verified_empty_legacy_modules` and remain in deterministic shard label discovery.
  - Both `verify_shard_coverage.py` and `test_gate.py` independently verify that every listed module exists on disk, parses cleanly, imports without error, and has zero AST `test_*` functions/methods or `TestCase` subclasses and zero discovered tests.
  - If a listed module is deleted, fails to import, or later gains real tests, the gate fails closed (stale metadata is flagged and real tests are never suppressed).
  - Unlisted zero-test labels (e.g., accidentally emptied test files or typos) ALWAYS fail closed.
  - Scoped PR tiers (`--tier scoped`) NEVER exempt zero-test labels.
  - `verify_aggregate.py` cross-checks each shard receipt's `verified_empty_legacy_labels` against both trusted `tiers.json` and the independently discovered manifest.
- **Authorized skip handling:** Only explicitly categorized backend/environment skips are allowed on SQLite tiers (PostgreSQL-only, Redis-only, opt-in browser, optional external tool, and storefront fixture applicability). On `postgresql+redis` tiers (`security_pg`, `finance_pg`), PostgreSQL, Redis, browser, and external-tool skips are strictly forbidden. `verify_aggregate.py` re-validates every skipped test ID for uniqueness, membership in both executed and independently discovered sets, and backend authorization.
- **Parent-tier registry enforcement:** `test_gate.py` enforces expiry of parent-tier (`tenant`) entries in `known_failures.json` and `flaky_tests.json` across every shard and maps stale-entry detection to the owning shard.

## 5. Safe Rerun Procedure and Failure Handling

- **Attempt-bound fail-closed receipts:** Every shard receipt and the expected-tests manifest are bound to `(target_sha, run_id, run_attempt)` both in artifact naming (`*-<run_id>-<run_attempt>`) and inside the JSON payload verified by `verify_aggregate.py`.
- **Supported rerun procedure:** Because GitHub Actions increments `GITHUB_RUN_ATTEMPT` on retries, **Re-run failed jobs** intentionally fails closed at the aggregate gate rather than mixing receipts from attempt 1 and attempt 2. After fixing a transient runner failure or investigating a failed shard, always use **Re-run all jobs** (or push a new commit) so every shard and the expected-tests manifest are freshly produced under the same `run_attempt`.
- **Failure handling:**
  - If a shard fails with missing/unexpected test identities, inspect the uploaded `<shard>.log` and `<shard>.json` artifact (never relax the missing-identity gate or add blanket flaky exceptions).
  - If a change unexpectedly routes to `FULL`, inspect the `policy` job summary for the exact escalation reason (e.g., CSS contrast/spacing bound, template tag/attribute change, or sensitive reverse dependency).

## 6. How to Make a Text-Only Change Safely

For example, to update a heading or descriptive subtitle on `apps/ops_center/templates/ops_center/release_history.html`:
1. Edit **only** literal text inside the reviewed regions (`<h1>` or `<p class="pa-sub">` inside `<div class="pa-pagehead">`, or `<h2>` inside `<div class="pa-cardhead">`).
2. Do **not** alter HTML tags, attributes, classes, Django `{% ... %}` / `{{ ... }}` tags, approval warnings, forms, buttons, links, or JavaScript.
3. Open a PR targeting `main`. The classifier verifies identical template skeleton and safe text regions, selects `TEXT_ONLY`, and runs `OpsAccessControlMatrixTests`, `OpsCenterSecurityRegressionTests`, and `OwnerSshApprovalIntegrationTests` (plus `source-inputs`, `dependencies`, `static-core`, and `CI Policy Gate`) without running unrelated tenant/finance/rehearsal suites during PR validation.
4. When ready to deploy to Production, the exact release commit still goes through full `FULL` release CI and SSH OTP owner approval.

## 7. Final Acceptance and Deployment Prerequisites

Before merging and considering any production release:
1. All 6 tenant shards, `verify_shard_coverage.py`, and `verify_aggregate.py` pass with zero missing/unexpected/duplicate test identities and zero unauthorized skips.
2. `fast`, `security_pg`, `finance_pg`, `static-core`, `browser-checks`, `migrations`, `deploy-rehearsal`, and `CI Policy Gate` all pass on real GitHub Actions.
3. The exact candidate HEAD receives independent repository-owner approval on the CI Policy Source Review check.
4. Production deployment remains solely authorized by the owner through Operations Center and the existing Tooling v11 SSH OTP approval flow.
