# ADR: Portable Verified Release Bundle Architecture

> Historical V19 ADR. V20 adds an explicit hybrid host policy; see PORTABLE_RELEASE_BUNDLE_FA.md §4. Exclusive Portable-only remains available. Proof is selected per candidate and the portable receipt/Schema v2 guard is mandatory in hybrid.

- **Status:** V3 Independent Audit Remediation on branch `fix/ops-portable-release-bundle` (Base: `33bc95c5a81afc6fb6e5d48d4c7591228fd91cd8`; awaiting independent V3 audit — NOT declared Production Ready)
- **Repository:** `manouchehr94-ux/Rasti_on_server-14050824` (Immutable Numeric Repository ID: `1458492043`)
- **Tooling Version:** `19-portable-verified-release-bundle` (upgraded from `18-ops-live-progress-observation`)
- **Scope:** Production Release Engine (`deploy/release/`), Operations Center (`apps/ops_center/`), GitHub Actions CI (`.github/workflows/release-candidate.yml`), Windows Owner Sync Tool (`tools/portable_release/`). Zero changes to `RASTISERVICE`, Studio, or Store Admin.

## 1. Context & Problem Statement

Previously, the RastiSi Operations Center required outbound HTTPS access from the Production server to `api.github.com` to discover release candidates, fetch `main` sync status, download release artifacts, and verify CI run status. That created three operational and security constraints:

1. **Network & Filtering Fragility:** The Production server had to reach GitHub API reliably.
2. **Private Repository Friction:** Making the GitHub repository private would require placing a GitHub PAT or GitHub App credential with `Contents: Read` / `Actions: Read` on the Production server, increasing blast radius.
3. **Hardcoded Repository Slug Coupling:** Several components referenced `manouchehr94-ux/Rasti_on_server-14050824` by string name, risking breakage on repository rename.

### Goal
Allow the owner's Windows laptop (`C:\RastiSi\`) to act purely as an **untrusted transport carrier**:
- Sync local tracked `main` snapshot cleanly into `C:\RastiSi\source\main` (without leaking tokens into `.git/config` or command-line args).
- Find or dispatch `.github/workflows/release-candidate.yml` with `portable_mode=true` and monitor `plan -> build -> ci -> finalize-portable-receipt` to completion.
- Download `portable-bundle-<sha>.zip`, verify it locally against the trust anchor, and upload it via resumable chunked HTTPS to the Operations Center quarantine endpoint using a strictly scoped upload token.
- Let the Production server verify the bundle **100% offline** against a root-controlled cryptographic trust anchor, then feed the verified candidate into the **existing single release engine** (`rastisi_release.py` `--portable-bundle`) with all 7 security gates, Package B backup/restore, Migration Guard, and independent single-use SSH owner authorization (`owner_signer_service.py` / `owner_authorization.py`) intact.

## 2. Phase A Codebase Audit & V2 Hardening Summary

Verified against `origin/main` (`33bc95c5a81afc6fb6e5d48d4c7591228fd91cd8`):

| Component | Previous Coupling / V1 Gap | V2 Remediation |
|---|---|---|
| `apps/ops_center/migrations/0007_portable_bundle_intake.py` | Contained `import uuid` and `AlterField` (`REVIEW`, `rollback_safe=false`) | Pure `ADDITIVE` migration (`CreateModel` + nullable `AddField` only), zero `AlterField`, zero `import uuid`. Verified by `migration_guard.py` (`level=ADDITIVE`, `rollback_safe=true`). |
| `apps/ops_center/services/engine_adapter.py` & `runner.py` | `trigger_release_stage` could block portable candidates in GitHub artifact acquisition | Uses `portable_intake.has_trusted_portable_bundle` directly; `runner.py` passes `--portable-bundle <trusted_bundle_path>` to `rastisi_release.py stage` with zero GitHub calls. |
| `deploy/release/rastisi_release.py`, `rastisi_gate.py`, `rastisi_gate_local.py`, `owner_authorization.py` | `if bundle_file.exists():` could skip re-verification; missing immutable receipt archive | Strictly fail-closed in `portable_bundle` mode. Writes immutable `portable-bundle.zip` (`0440`) and `portable-receipt/{final-receipt.json,final-receipt.sig}` + authoritative metadata into staged `release.json`. `owner_authorization.verify_and_consume()` fails closed if any file is missing or tampered. |
| `deploy/release/portable_bundle.py` & `.github/workflows/release-candidate.yml` | 2-job policy accepted; missing `workflow_sha`, `artifact_id`, per-key principal, `policy_epoch`, inner manifest cross-binding, `tooling_version_required` | Enforces all 12 `BASELINE_REQUIRED_CI_JOBS` (matching CI Policy Gate), exact `main_head_sha == target_sha`, `workflow_ref`, `workflow_sha`, per-job `run_id`/`run_attempt`, real `artifact_id`, per-key principal `rastisi-ci-release-signer:<key_id>` + KRL/policy revocation, `policy_epoch` anti-downgrade, inner `release-manifest.json` cross-binding, `tooling_version_required`, and pre-sign validation in CI + server re-verification. |
| `apps/ops_center/services/portable_intake.py` & `views.py` | Session isolation, TTL, invalid `RASTISI_RELEASE_SOURCE` fallback | Enforces `owner_principal` session isolation (`403` cross-principal), session `expires_at`/`revoked_at`, quotas, rate limiting, deterministic quarantine paths (`O_NOFOLLOW`), immutable `0444` trusted bundles, and fail-closed `get_release_source_profile()` (invalid values never fall back to `github_live`). |
| `tools/portable_release/rastisi_portable_sync.py` & `RastiSi-Release-Sync.ps1` | Fragmented menu actions | Unified 10-step `sync` command and Option `[1]` in Windows launcher (server status -> GitHub `main` -> local git snapshot -> find/dispatch CI -> download -> local verify -> chunked upload -> poll worker -> open Ops Center). |

## 3. Cryptographic Provider & Trust Anchor Contract

### Implemented Provider: `github_actions_env_ed25519` (OpenSSH Ed25519)
- **Allowed Issuer Providers (`ALLOWED_ISSUER_PROVIDERS`):** `{"github_actions_env_ed25519"}` only.
- **Unimplemented Provider Notice:** `external_oidc_kms_ed25519` is **NOT IMPLEMENTED / NOT TESTED** and has been removed from `ALLOWED_ISSUER_PROVIDERS` in code so no unimplemented provider is accepted or claimed.
- **SSH Namespace (`SSH_NAMESPACE`):** `rastisi-ci-release-receipt-v1`
- **Per-Key Principal Binding (`signer_principal_for_key(key_id)`):** `rastisi-ci-release-signer:<key_id>` (e.g., `rastisi-ci-release-signer:ci-ed25519-2026-01`). Each `key_id` is cryptographically bound to its exact OpenSSH public key line in `ci_receipt_allowed_signers`.
- **Signed Payload:** Canonical UTF-8 JSON (`sort_keys=True`, `separators=(",", ":")`) of `final-receipt.json` with strict duplicate-key rejection on parse.
- **GitHub Environment & Secrets/Vars:**
  - Environment: `release-receipt-signer`
  - Secret: `RASTISI_CI_RECEIPT_SIGNING_KEY`
  - Variables: `RASTISI_CI_RECEIPT_KEY_ID` (default `ci-ed25519-2026-01`), `RASTISI_PORTABLE_POLICY_EPOCH` (default `1`), `RASTISI_PORTABLE_REQUIRED_JOBS_JSON` (optional override; cannot drop any of the 12 baseline jobs)
- **Root-Controlled Trust Directory on Server (`RASTISI_PORTABLE_TRUST_DIR`):** `/etc/rastisi/portable-release-trust/` (owned by `root:root`, mode `0755` dir / `0644` files; web/worker processes have read-only access):
  - `trust_policy.json` — pins `trusted_repository_id` (`1458492043`), `allowed_workflow_paths`, `policy_epoch`, `max_receipt_age_seconds`, `allowed_issuer_providers`, `required_jobs` (must be a superset of all 12 `BASELINE_REQUIRED_CI_JOBS`), `allowed_key_ids`, `revoked_key_ids`, and snapshot issue/expiry timestamps.
  - `ci_receipt_allowed_signers` — OpenSSH `allowed_signers` file mapping `rastisi-ci-release-signer:<key_id>` to its Ed25519 public key.
  - `revoked_keys.krl` (optional) — OpenSSH Key Revocation List checked via `ssh-keygen -Y verify -r`.
- **Strict Bundle Container Contract (4-File Allowlist ZIP, `ALLOWED_BUNDLE_MEMBERS`):**
  1. `release.tar.gz` — standard RastiSi release archive containing `release-manifest.json` and `requirements.lock` cross-bound to the receipt (`sha`, `tree_sha`, `from_sha`, `lock_sha256`, `migration_report`).
  2. `final-receipt.json` — canonical signed receipt metadata (`schema`, `purpose`, `issuer_provider`, `key_id`, `repository_id`, `repository_slug`, `ref`, `workflow_ref`, `workflow_sha`, `run_id`, `run_attempt`, `artifact_id`, `source_sha`, `target_sha`, `main_head_sha`, `artifact_sha256`, `manifest_sha256`, `tree_sha`, `lock_sha256`, `migration_level`, `migration_report_sha256`, `policy_id`, `policy_version`, `policy_epoch`, `policy_digest`, `tooling_version_required`, `required_jobs`, `issued_at`, `expires_at`).
  3. `final-receipt.sig` — detached OpenSSH Ed25519 signature over `final-receipt.json`.
  4. `migration-report.json` — migration guard classification report cross-bound to `migration_report_sha256`.
  - Any extra file, symlink, path traversal (`..`), absolute path, or uncompressed size overflow is rejected fail-closed.

### Explicit Refusals (Non-Negotiable)
- **No symmetric HMAC:** Shared secrets on the server would allow a compromised web/worker process to forge CI receipts.
- **No laptop-signed receipts:** The owner's laptop is an untrusted carrier; any `hmac`, `laptop`, or unsigned issuer is unconditionally rejected.
- **No GitHub PAT on Production server:** In `portable_bundle` mode, the server performs zero GitHub API calls and blocks GitHub-coupled endpoints/jobs.

### Private Repository & Official GitHub Plan Compatibility Matrix
Grounded in official GitHub documentation (`docs.github.com/en/actions/reference/workflows-and-actions/deployments-and-environments` and `docs.github.com/actions/deployment/targeting-different-environments/using-environments-for-deployment`):

| Capability | Public Repository | Private Repo — GitHub Free | Private Repo — GitHub Pro (Personal) / Team (Org) | Private Repo — GitHub Enterprise |
|---|---|---|---|---|
| **Environments & Environment Secrets (`release-receipt-signer`)** | Supported | **Not supported** | **Supported** | **Supported** |
| **Deployment branches and tags rule (restrict secret to `main`)** | Supported | **Not supported** | **Supported** | **Supported** |
| **Required reviewers, Wait timers, Disallow admin bypass** | Supported | **Not supported** | **Not supported** | **Supported** |
| **External OIDC-Verifying KMS Signer (`external_oidc_kms_ed25519`)** | **NOT IMPLEMENTED / NOT TESTED** | **NOT IMPLEMENTED / NOT TESTED** | **NOT IMPLEMENTED / NOT TESTED** | **NOT IMPLEMENTED / NOT TESTED** |

> **Operational Implication for Private Repository:** Before switching `manouchehr94-ux/Rasti_on_server-14050824` to private while using `github_actions_env_ed25519`, the repository account must be on at least **GitHub Pro** (for personal accounts) or **GitHub Team/Enterprise** (for organizations) so the `release-receipt-signer` Environment and its `main`-only deployment branch rule remain enforced. Required reviewers / wait timers / disallow admin bypass on private repos require **GitHub Enterprise**.

## 4. Tooling Version V18 -> V19 Rollout & Rollback Compatibility

| Transition | Behavior & Compatibility |
|---|---|
| **V18 (`18-ops-live-progress-observation`) -> V19 (`19-portable-verified-release-bundle`)** | Migration `0007_portable_bundle_intake` is strictly `ADDITIVE` (`rollback_safe=true`). Existing `github_live` mode continues working unchanged until `RASTISI_RELEASE_SOURCE=portable_bundle` is explicitly enabled. First V19 release can be deployed via legacy `github_live` (or pre-installed V19 tooling), after which `tooling_version_required` enforces `>= 19` for portable bundles. |
| **V19 -> V18 Code Rollback** | Safe without DB rollback because `0007_portable_bundle_intake` only adds a new table (`ops_center_portablebundleupload`) and nullable/defaulted columns on `ops_center_releasecandidate`; V18 code ignores them cleanly. |
| **Unified Release Source Contract (P0-15)** | Canonical `release_source` (`deploy.conf`) and `RASTISI_RELEASE_SOURCE` (env/settings) accept strictly `github_live` or `portable_bundle` (legacy aliases `release_source_profile` / `RASTISI_RELEASE_SOURCE_PROFILE` allowed only if equal; conflicts or invalid values fail closed). Legacy `stage` and `activate` are refused on `portable_bundle` hosts; rollback uses Schema v2 owner authorization (`build_rollback_owner_intent`) and supports rolling back from portable to a previously active legacy release. |

## 5. Threat Model Summary

| Threat | Mitigation Implemented | Verification Test |
|---|---|---|
| **Laptop compromise / tampered ZIP** | Ed25519 signature verification over canonical `final-receipt.json` + SHA-256 cross-binding of `release.tar.gz`, inner `release-manifest.json`, `requirements.lock`, and `migration-report.json`. | `test_portable_bundle.py`, `tests_portable_release.py::test_03` |
| **Incomplete CI / 2-job policy bypass / non-main commit** | Enforces all 12 `BASELINE_REQUIRED_CI_JOBS`, exact `main_head_sha == target_sha`, exact `workflow_ref` & `workflow_sha`, per-job `run_id`/`run_attempt`, and real `artifact_id`. | `test_portable_bundle.py` (22 tests) |
| **Cross-principal upload session hijacking** | `owner_principal` bound on session creation; Bearer token cannot read/chunk/finalize a web user's session (`403`) and vice versa. Sessions expire via `expires_at` / `revoked_at`. | `tests_portable_release.py::test_08` |
| **Stolen scoped upload Bearer token** | Strictly scoped to `/ops/releases/portable/*` (status/upload only). Cannot access approve, stage, activate, rollback, backup, or permissions endpoints. Never stored in plaintext profile JSON. | `tests_portable_release.py::test_02`, `test_07` |
| **Web process / DB tampering after import** | Worker and `rastisi_release.py` re-verify the immutable on-disk bundle (`0444`) cryptographically against root-owned `/etc/rastisi/portable-release-trust/` before Stage and Activate, cross-checking DB and staged `release.json` fields. Missing `portable-bundle.zip` or receipt files fail closed. | `tests_portable_release.py::test_03`, `test_09` |
| **Wrong repository / forked repo / repo rename** | Trust policy pins immutable numeric `repository_id` (`1458492043`), not repo slug. Renaming the repo with the same numeric ID succeeds; a different numeric ID fails closed. | `test_portable_bundle.py`, `tests_portable_release.py::test_04` |
| **Replay / expired / downgraded receipt / revoked key** | Enforces `issued_at`/`expires_at`, `policy_epoch >= policy_epoch`, per-key principal `rastisi-ci-release-signer:<key_id>`, `revoked_key_ids`, and OpenSSH KRL (`revoked_keys.krl`). | `test_portable_bundle.py`, `tests_portable_release.py::test_04` |
| **Silent fallback to GitHub in portable mode** | Invalid `RASTISI_RELEASE_SOURCE` fails closed. In `portable_bundle` mode, GitHub views/jobs are blocked and zero outbound calls to GitHub occur. | `tests_portable_release.py::test_05`, `test_08`, `test_09` |
| **Bypassing independent owner approval** | Importing a portable bundle only creates a `ReleaseCandidate` (`verified`). Activation still requires all 7 gates, Package B backup/restore evidence, and single-use SSH owner signature (`owner_authorization.verify_and_consume`) bound to Schema v2 `receipt_sha256`, `repository_id`, `ci_run_attempt`, and `policy_epoch`. | `test_owner_signer_service.py`, `tests_portable_release.py::test_06`, `test_09` |

## 6. Explicit Owner Commissioning Blockers (NOT TESTED Live)

The following items **cannot** be completed from code/tests alone and are explicitly marked **BLOCKED / REQUIRES OWNER COMMISSIONING**:

1. **Live Ed25519 Signing Key Provisioning:** Owner must generate an Ed25519 keypair, store the private key in GitHub Environment `release-receipt-signer` under secret `RASTISI_CI_RECEIPT_SIGNING_KEY` (and set `RASTISI_CI_RECEIPT_KEY_ID`, `RASTISI_PORTABLE_POLICY_EPOCH`), and confirm GitHub Pro / Team / Enterprise plan eligibility before switching the repository to private.
2. **Root Trust Anchor Installation on Production Server:** Server administrator (`root`) must install `/etc/rastisi/portable-release-trust/trust_policy.json` (from `deploy/bootstrap/examples/portable-trust-policy.json.example`) and `ci_receipt_allowed_signers` (`rastisi-ci-release-signer:<key_id> namespaces="rastisi-ci-release-receipt-v1" ssh-ed25519 ...`), then set `RASTISI_RELEASE_SOURCE=portable_bundle` and `RASTISI_PORTABLE_UPLOAD_TOKEN`.
3. **Live Windows Laptop & Private-Repo End-to-End Acceptance:** Running `C:\RastiSi\launcher\Start-RastiSi-Release.cmd` (Option `[1]`) on the owner's actual Windows machine against a live GitHub Actions run on the private repository and completing a real Staging/Production handoff.

### V3.1 review fixes
The laptop resolves repositories by numeric ID, correlates a fresh dispatch via unique request ID and verifies receipt signature before upload. The installer provisions separate app-writable quarantine and worker-writable trusted directories. The verifier uses one bounded private disk snapshot; the worker verifies the exact private bytes it publishes. No live Windows, protected environment, PostgreSQL, restic, systemd or production acceptance is asserted by these changes.
