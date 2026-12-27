# Reconciliation of PR #51 with the open PRs #40, #50 and #17 (and the other open PRs)

Method (read-only; no other agent's branch was modified or pushed to): `git fetch origin pull/<n>/head` into temporary local refs, file lists from `git diff --name-only <merge-base> <head>`, and `git merge-tree --write-tree` (git 2.50.1) of the candidate tree of the final-acceptance-corrections commit (built from the working tree before that commit existed, so it is the exact content of the commit on top of `4f32e51`) against each head and, to attribute a conflict, of `origin/main` against the same head. Re-run on 2026-12-09 for the heads below. Results are valid for the SHAs listed here and must be repeated after either side moves.

| PR | Head | Base state | Files shared with #51 | Textual merge with #51 | Same PR against `main` |
|---|---|---|---|---|---|
| #40 R4 composition foundation | `f194274` | 18 commits behind `main` | `apps/dashboard/urls.py`, `apps/portal/platform_admin_nav.py`, `apps/portal/platform_admin_urls.py`, `apps/portal/platform_admin_views.py`, `docs/PROJECT_STATUS.md`, `shop_core/settings.py` | **clean** | clean |
| #50 Package B backup sets / ops center | `082a2d4` (moved twice: `9f79b94`, `0a25416`; the result below was re-run for `082a2d4`) | on current `main` (`97080999`) | `apps/portal/platform_admin_nav.py`, `apps/portal/platform_admin_urls.py`, `docs/PROJECT_STATUS.md`, `shop_core/settings.py` | **one conflict**: `apps/portal/platform_admin_urls.py` | clean |
| #17 P0 availability evidence | `bab6ceb` | 106 commits behind `main` | `shop_core/settings.py` | conflicts in `shop_core/settings.py` and `apps/core/availability_evidence.py` | **the same two conflicts**: they exist without #51 |

`main` is still `97080999e5924f80e7bc0f1d8a15a7b959c9202b`; it has not moved since #51 was opened.

The other open PRs were checked the same way (heads: #43 `0b0da14`, #47 `eaf17cf`, #39 `5b9ee04`, #38 `de1489f`, #22 `fe38be7`, #19 `9771175`, #18 `7128422`). #47, #22, #19 and #18 merge cleanly with #51. #43 (`deploy/release/tooling-files.txt`), #39 (`apps/billing/tests/test_trial_to_paid_transition.py`) and #38 (`docs/PROJECT_STATUS.md`) conflict, but the same conflict exists between that PR and `main` alone, so #51 is not the cause. The conflict in #38 is in the status document, where #51 also appends a section.

## What each overlap is, and whether it is semantic

**#40 (clean).** The shared files are edited in different places.
* `apps/dashboard/urls.py`: #40 adds `storefront-builder/r4/v4/...` routes; #51 adds `settings/domain/<id>/{assist,status,activate}` routes. No shared URL name or path.
* `platform_admin_nav.py` / `platform_admin_urls.py`: #40 adds a `template_factory` nav group and four routes; #51 adds one item (`domain-center`) to an existing group and two routes. No shared name.
* `platform_admin_views.py`: #40 adds `_local_master_preview` (a DEBUG-only local preview gated on `platformadmins.rastisi.localhost`, SQLite and loopback); #51 changes the login redirect for domain-center staff and makes `domain_set_primary` refuse platform activation. Different functions.
* `settings.py`: #40 appends two `RASTISI_R4_*` flags near the end; #51 adds a middleware line and the `RASTISI_CUSTOM_DOMAIN_*`, edge and flag settings. No shared setting name.
* `docs/PROJECT_STATUS.md`: both append their own section.
* No migration collision: #40 adds `storefront_builder` 0023-0030; #51 adds `stores` 0021-0028. No other open PR touches `apps/stores/migrations`.

**#50 (one trivial conflict).** The conflict is two adjacent import lines in `apps/portal/platform_admin_urls.py`: #51 adds `from . import platform_admin_domain_center as domain_center_views`, #50 adds `from apps.ops_center import views as ops_views`. Resolution is to keep both lines. Everything else merges: #50 adds an `ops` nav group and `ops/...` routes (no shared name), `apps.ops_center` to `INSTALLED_APPS` (a different line from #51's settings), and its own migrations in a different app. Whichever PR merges second takes the import resolution; neither needs a functional change.

**#17 (no interaction with #51).** Its conflicts with `main` already exist because the branch is 106 commits old and `apps/core/availability_evidence.py` was added on both sides. #51 is not a cause. Functionally #17 inserts `AvailabilityEvidenceMiddleware` at position 0 of `MIDDLEWARE`; #51 inserts `DynamicHostAdmissionMiddleware` after `TrustedProxyHeaderMiddleware`. The evidence middleware reads only `X-Request-ID` and never calls `get_host()`, so it cannot raise `DisallowedHost` before the admission middleware has run. One operational note: #17's sample Nginx `access_log ... if=$rastisi_log_evidence` has to be declared where managed custom-domain servers inherit it. The agent's generated server blocks contain no `access_log` directive, so a directive set at `http { }` level covers custom domains; one set only in the platform's own `server { }` block does not.

## Decisions

* #51 was not changed for any of the three. Nothing in it needs to move to be compatible, and nothing was done to the other branches.
* Merge order is the owner's decision. Textually #51 and #40 are independent. After #51 or #50 merges, the other needs the one-line import resolution above. #17 needs its own rebase on `main` whatever happens to #51.
* This reconciliation is textual plus a read of the overlapping hunks. It is **not** a combined test run: no CI run has tested #51 together with #40, #50 or #17. Before the second of any two overlapping PRs merges, the combined tree must pass CI.

## Coordination with #50: the recovery contract (added in the final functional acceptance)

PR #50's backup sets cover the **database, media and encrypted configuration**, not the edge. A restore of the database therefore leaves the edge ahead of the application. The two failure modes (the edge refusing every new job of the restored database, and an old job replaying a removal), the command that reconciles them (`recover_domain_infrastructure`), the synthetic rehearsal and the list of what only a combined run can verify are in [`RECOVERY_CONTRACT.md`](RECOVERY_CONTRACT.md). The two PRs are independent for merging: #51 adds no dependency on #50's tooling, and #50's drill does not need #51. Nothing on #50's branch was modified; it was read from a temporary local ref that was deleted afterwards.

Re-checked on 2026-12-11 against `082a2d4` (head of #50 at that time): one trivial conflict, the two adjacent import lines in `apps/portal/platform_admin_urls.py`; `tools/ci/tiers.json` and `shop_core/settings.py` merge without conflict; #50 adds no `apps/stores` migration (#51 adds 0021 to 0028).

## Re-check on 2026-12-12 (Master Takeover Completion Round)

Re-verified via read-only `git fetch` and `git merge-tree --write-tree` against the live GitHub PR heads on 2026-12-12 (no other PR branch was modified):

| PR | Current Head (2026-12-12) | Target | Merge-tree result with PR #51 | Exact conflict / compatibility notes |
|---|---|---|---|---|
| #50 Package B verified backup sets | `196819c47dd3` | `main` | **1 trivial conflict** | `apps/portal/platform_admin_urls.py` only (adjacent import line + route blocks: keep both `domain_center_views` and `ops_views` and both `domain-center/*` and `ops/*` routes). Zero migration collision; `deploy/backup/rastisi_backup.py` remains 100% compatible with `recover_domain_infrastructure`. |
| #40 R4 composition foundation | `df2514263d8c` | `main` | **Clean** | Zero textual conflicts; zero migration collisions. |
| #52 Ops-owner WebAuthn issuer | `eae777988eb3` | `gemini/package-b-verified-backup-sets` | **1 trivial conflict** | Same single `apps/portal/platform_admin_urls.py` conflict inherited from PR #50. |
| #53 Ops-owner WebAuthn foundation | `b0e65b85a565` | `main` | **Clean** | Zero textual conflicts; zero migration collisions. |

The new Mission D (unverified domain claim release/takeover) and Mission E (multi-tenant store-scoped cart & checkout isolation) commits add **zero** Django migrations and touch no files overlapping with PR #50, #40, #52, or #53 outside `shop_core/settings.py` (single new setting `RASTISI_UNVERIFIED_DOMAIN_CLAIM_TTL_HOURS`, clean merge).
