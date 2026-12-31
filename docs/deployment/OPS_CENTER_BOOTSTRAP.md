# نقطه ورود رسمی سیستم انتشار و مرکز عملیات راستی‌سی (Stage 2)

> **راهنمای جاری عملیات انتشار V17 (۲۹ دسامبر ۲۰۲۶):** ابتدا [UPDATE_RUNBOOK_FA.md](UPDATE_RUNBOOK_FA.md) را بخوانید؛ شامل مسیر آنلاین، REVIEW/DESTRUCTIVE آفلاین، بازیابی، ارتقای ابزار، تغییر مخزن و نتیجه حادثه V16 است. جدول V14 زیر و مراحل نصب قدیمی به عنوان سابقه باقی مانده‌اند، نه وضعیت زنده یا مجوز عملیاتی. برای وضعیت هر انتشار از SHA و شواهد واقعی استفاده کنید.

این فایل **نقطه ورود رسمی** برای شناخت سیستم انتشار فعال **راستی‌سی (RastiSi)** است. اگر مدیر فنی، برنامه‌نویس یا ایجنت جدیدی هستید، ابتدا جدول زیر را بخوانید تا دقیقاً بدانید از کدام راهنما شروع کنید و کدام بخش‌ها صرفاً آرشیو تاریخی هستند.

## ۱. وضعیت تأییدشده سیستم انتشار فعال (مرجع سابقه — `2026-12-22`)

| مورد | مقدار تأییدشده |
| --- | --- |
| **مخزن فعال GitHub** | `manouchehr94-ux/Rasti_on_server-14050824` (شناسه پایدار: `1458492043`) |
| **آخرین SHA تأییدشده `main` و Production** | `c4073b7319507833c7a6c32f46ffce2d13d6f235` |
| **نسخه فعال ابزار انتشار (Tooling)** | `14-studio-smoke-host-isolation` |
| **شناسه نسخه فعال سرور / نسخه قبلی** | `20261222T095550Z-c4073b731950` / `20261221T090517Z-8bebd7c4ed8b` |
| **PRهای تکمیل مرحله دوم** | PR #69 (تکمیل سیستم انتشار مرحله دوم) و PR #70 (اصلاح Studio Smoke و کنترل‌های CI) |
| **Release Candidate و پشتیبان تأییدشده** | Run `51018140834` (CI: `22/22 successful`) · Backup `20261222T095613Z-0fb8a734a59b` · انتشار در `2026-12-22 10:00:23 UTC` |
| **وضعیت موتور انتشار و سرویس‌ها** | `busy: false` · `in_progress: null` · `incident: null` · `rollback_safe_to_previous: true` · هر سه سرویس اصلی (`rastisi-rc-20261111.service`, `rastisi-ops-worker.service`, `rastisi-owner-signer.service`) `active` |

> **تذکر:** مقادیر بالا سابقه واقعی تکمیل مرحله دوم هستند؛ برای انتشارهای آینده همیشه `source_sha` را از `/srv/rastisi/state/active.json` و `target_sha` را از `main` بخوانید.

## ۲. از کجا شروع کنید؟ (نقشه مستندات)

| نیاز شما | سند رسمی | نوع سند |
| --- | --- | --- |
| **انتشار روزمره، انتشار تجمیعی، توسعه توسط ایجنت، تغییر مخزن، خطاها و بازیابی، ارتقای Tooling و چک‌لیست‌ها** | [RELEASE_GUIDE_FA.md](RELEASE_GUIDE_FA.md) | **عملیات روزمره (راهنمای اصلی — از اینجا شروع کنید)** |
| **جزئیات فنی قفل، Migration Guard، ایمنی رولبک و قرارداد خط لوله** | [RELEASE_PIPELINE.md](RELEASE_PIPELINE.md) | مرجع فنی تخصصی |
| **معماری پشتیبان Restic، `restore-drill` و بازیابی اضطراری دیتابیس** | [BACKUP_AND_RECOVERY.md](BACKUP_AND_RECOVERY.md) | مرجع بازیابی بحران و بکاپ |
| **سیاست CI، مسیر Docs، و تأیید دقیق HEAD در `ci-policy-source.yml`** | [CHANGE_AWARE_CI.md](CHANGE_AWARE_CI.md) | مرجع سیاست CI |
| **مهاجرت‌های غیرمجاز برای انتشار آنلاین (`REVIEW` تحت پنجره نگهداری)** | [OFFLINE_REVIEW_RELEASE.md](OFFLINE_REVIEW_RELEASE.md) | مرجع عملیات آفلاین |
| **تاریخچه کل پروژه و PRهای اخیر** | [PROJECT_STATUS.md](../PROJECT_STATUS.md) | گزارش وضعیت و سابقه |
| **مراحل راه‌اندازی اولیه مرکز عملیات (بخش‌های ۰ تا ۱۲ همین فایل)** | ادامه همین سند (بخش Historical Archive) | **آرشیو تاریخی — دستورات آن را روی سرور زنده دوباره اجرا نکنید** |

---

## آرشیو تاریخی راه‌اندازی اولیه (Historical Archive — اجراشده در دسامبر ۲۰۲۶)

> **هشدار:** بخش‌های زیر صرفاً برای مستندسازی تاریخچه راه‌اندازی اولیه مرکز عملیات (PR #50 و نسخه‌های قدیمی ابزار v5 تا v9) حفظ شده‌اند. تمام مراحل راه‌اندازی اولیه انجام شده و نسخه فعال فعلی Tooling برابر `14-studio-smoke-host-isolation` است. **هیچ‌یک از دستورات راه‌اندازی اولیه زیر را برای عملیات روزمره اجرا نکنید**؛ برای تمام عملیات جاری به [RELEASE_GUIDE_FA.md](RELEASE_GUIDE_FA.md) مراجعه کنید.

# Operations Center: production bootstrap runbook

Historical Archive Status (Dec 2026 — **already executed during initial bootstrap**): Do **NOT** re-run these one-time bootstrap commands on the live production host. Every command below is
either read-only or needs the explicit owner approval named next to it (section 11). Preparation is not authorisation.

Scope: install the Operations Center on the existing production host through the existing release architecture (the SSH
forced-command gate, `rastisi_release.py`, `release.yml`). No parallel deployment engine exists or is introduced.
RASTISERVICE / `rasti.service` is not inspected, restarted or modified by any step here.

## 0. Facts verified from GitHub before preparing this (2026-12-11)

| Item | Value |
|---|---|
| PR #50 HEAD at takeover | `0a254169bd7b79f59c444199f40ef3c78751896c` (draft, author `tassiatmanouchehr-cloud`) |
| `main` | `97080999e5924f80e7bc0f1d8a15a7b959c9202b` |
| Production active release (prefix) | `96b599604e87`. The full SHA must be read from `state/active.json` by the preflight. Git resolves the prefix to `96b599604e87c60f8e43aa48a63b73d4f4662b8d` (merge of PR #46 on `release/product-media-hotfix`). |
| Production tooling | `5-resumable-offline-review-cancel` (the last `release.yml` run on 2026-12-08 passed the version check against `main`) |
| Branch ruleset on `main` | 1 approving review, stale approvals dismissed on push, last-push approval, required status check **CI Policy Gate**, no force push |

## 0.1 The whole sequence on one page (read sections 3 to 9 before running any line)

`ACTIVE` is read from the host, never typed from memory: `ACTIVE="$(jq -r .sha /srv/rastisi/state/active.json)"`.
Lines marked ⛔ change the production host or GitHub and need the approval named in section 11.

```text
 1  [any machine]  owner approves PR #50 exact HEAD (A1) -> merge (A2)         [PR #47 merged separately (A3)]
 2  [any machine]  python3 deploy/bootstrap/build_ops_candidate.py ...          read-only; prints candidate sha, ADDITIVE
 3  ⛔ [A4]        git push origin <candidate sha>:refs/heads/release/ops-center-bootstrap   (new branch, fast-forward only, never main)
 4  [server, rastisi]   python3 deploy/bootstrap/preflight.py --stage pre ...    read-only; must not be BLOCKED
 5  ⛔ [A5]        python3 deploy/bootstrap/provision_ops_identities.py         dry run first; then --apply (root): rastisi-ops + rastisi-owner-signer
 6  ⛔ [A5]        bash deploy/bootstrap/provision_scratch_pg.sh --adopt-existing  dry run first; then --apply (root) for Dec 12 16/scratch (or omit --adopt-existing if fresh)
 7  ⛔ [A5]        Phase C bootstrap backup + verify with the INSTALLED tooling (section 6)
 8  ⛔ [A5]        install_ops_tooling.py ... (dry run) then --apply (root)    transactional; nothing enabled or started
 9  [server, rastisi]   preflight --stage pre again                             tooling now 9-ops-webauthn-owner-signer; scratch PASS
10  ⛔ [A5]        first isolated restore with the NEW backup script (it refuses without an independent scratch)
11  ⛔ [A6]        owner pastes the read-only GitHub token into /etc/rastisi/ops-center.env (root)
12  ⛔ [A7]        verified Restic evidence -> guarded manifest policy activation -> release.yml sha=<candidate> from_sha=$ACTIVE (owner approves environment)
13  ⛔ [A8]        provision owner signer key + trust file, enable rastisi-owner-signer.service, enroll owner WebAuthn authenticator, enable rastisi-ops-worker.service
14  [server, root]      sudo python3 deploy/bootstrap/preflight.py --stage post  fail-closed: worker, heartbeat, owner-signer, trust file, socket, enrolled credential, isolation probes
15  ⛔ [A9]        section 9 acceptance, one authorised action at a time
```

## 1. Blockers found in the handed-over work, and what was done about each

The previous report said "all 10 CI jobs passed". That was true, and it did not cover the Operations Center itself.

| # | Finding (verified in code or in the CI logs) | Resolution in this PR |
|---|---|---|
| B1 | **`apps.ops_center` was in no CI tier.** The fast tier ran 2132 tests and none of them was an Operations Center test. The "107/107" figure was a local Windows run. | `apps.ops_center` added to the `fast` tier in `tools/ci/tiers.json`. Its result is now a required part of "CI Policy Gate". |
| B2 | **Every evidence gate failed in production.** `engine_adapter` imported `backup_evidence` from `<app>/deploy/release`, but release artifacts never contain `deploy/` (`build_release.APP_TOP`). | The module is loaded from the root-owned installed tooling (`/usr/local/lib/rastisi`), the same copy the release engine uses, with the source tree only as a fallback for dev/CI. Missing everywhere: `ImportError`, fail closed. |
| B3 | **The bootstrap candidate was classified REVIEW**, which `release.yml` and the Operations Center both refuse: one `AlterField` (a `choices`-only change to a column) in `ops_center/0003` on a table `0001` creates. | The final choices moved into `0001`; `0003` no longer alters. Model and migration state verified identical. Migration guard now says **ADDITIVE, rollback-safe, no `--allow-migrations`**. No environment ever applied these migrations (the preview used throwaway SQLite). |
| B4 | **Production to `main`, or to PR #50 as it stands, is DESTRUCTIVE** (an edited published migration, `0047`) and then REVIEW (`storefront_builder.0023` adds a constraint). `main` is 59 commits ahead of production. Merging PR #50 does not make anything deployable. | The first install uses *production baseline + only the Operations Center* (the shape of the accepted PR #46 hotfix). `build_ops_candidate.py` builds and verifies it. See section 3. |
| B5 | Worker timeouts: every engine command had a flat **300 s** limit and a 30-minute "stale job" cutoff. A real backup with isolated restore runs for hours. | Per-job-type limits (backup and restore 8 h, activation 2 h, stage 1 h ...); a timeout kills the whole process group (exit 124). Stale cutoff = limit + 15 min. |
| B6 | The worker heartbeat was written to `/srv/rastisi/state`, which the application user cannot write, and read under different key names, so the UI could never show a live worker and never a dead one. | Heartbeat lives in the worker's own `RASTISI_OPS_RUNTIME_DIR` (`/var/lib/rastisi-ops`), refreshed every 20 s during a job, and a heartbeat older than 120 s is reported as **failed**. |
| B7 | **Backup runner and release engine need different users** (`rastisi` vs `rastisi-deploy`) and nothing joined them. | Release jobs go through the existing gate (`rastisi_gate.py`) via a one-command sudo bridge. Section 5. |
| B8 | **Nothing produced or authenticated CI evidence.** The GitHub path was a dead stub (it deliberately omitted the artifact digest), evidence files were optional-HMAC, and no workflow wrote them. A real release run reports job names as `Tests for exactly this commit / ...` and `skipped` for the rehearsal, so even a perfect run could never match the required list. | New `release-candidate.yml` (no deploy, no secrets, no environment) and a server-side GitHub reader. Section 7. |
| B9 | `seed_ops_preview` creates a superuser with a published default password and had no mode guard; `RASTISI_OPS_MODE=local_preview` was honoured on any database. | The command refuses unless the mode is `local_preview` on SQLite; the mode itself falls back to `production` on any other database. |
| B10 | The restore drill silently used the **live PostgreSQL cluster and the application role** when no scratch server was configured, and kept the live port if the env file omitted `PGPORT`. | `require_independent_scratch = yes` (set by the config upgrade) makes the drill refuse unless it targets another server with its own role. |
| B11 | Approval binding at execution time did not compare the CI run. | `verify_integrity` now also compares `ci_run_id`. |
| B12 | `install_backup_v5.sh` was not transactional (new script with old units on a mid-way failure; `.prev` overwritten on re-run). | `deploy/bootstrap/install_ops_tooling.py`, a journalled, tested transaction. Section 5. |
| B13 | `release.yml` `restore_drill_ref` is checked only for its *format*. | Unchanged (existing gate); it is an opaque pointer the owner reads, not evidence. The real gate is the backup receipt/evidence. |

Unresolved, needs a decision: section 12.

## 2. What was and was not verified (be careful what you infer)

| Verified by executing it in tests / CI | Not yet executed on the live production host |
|---|---|
| `apps.ops_center` full Django test suite (runner, GitHub evidence, WebAuthn owner auth, scheduler systemd inspection & `daemon-reload`, mode guards, RBAC) — passed locally and in PR #50 CI (`#344` / Policy Source `#285`; re-verified by CI on each new HEAD) | Live production host execution: PostgreSQL 16 `16/scratch` adoption, Restic 0.16.4 real backup/restore, real systemd units, real sudoers, and real disk capacity numbers |
| bridge, gate, owner signer (`owner_signer_service.py`), and release engine: `stage`, `activate`, repeated `activate`, `rollback`, repeated `rollback`, single-use grant consumption, replay rejection, WebAuthn origin/RP-ID enforcement, refusal of unauthorized callers/args | Real owner hardware/WebAuthn authenticator enrollment on `https://platformadmins.rastisi.ir` |
| transactional installer (`install_ops_tooling.py`, tooling v9 `9-ops-webauthn-owner-signer`): dry run, full install, idempotent re-run, failure injection & crash rollback for every step, lock-held refusal, tampered/extra/missing manifest checks | The first real Operations-Center-managed release on production |
| identity provisioning (`provision_ops_identities.py`), scratch PostgreSQL provisioning/adoption (`provision_scratch_pg.sh` + `--adopt-existing`), config upgrade (`upgrade_backup_conf.py`), and fail-closed preflight (`preflight.py`, 65 cases incl. PR #56 origin contract, heartbeat freshness, socket/trust/enrollment checks) | Whether the bootstrap candidate branch's own `release.yml` CI run passes after branch push |
| candidate builder (`build_ops_candidate.py`): strict isolation verification, reproducibility, `ADDITIVE` migration classification, zero unrelated app edits | |

The suites also pass as an unprivileged user on Python 3.9 (the CI runner is not root; production runs 3.12.3).

## 3. Phase A: source and migration reconciliation

Production runs the hotfix branch (`catalog.0047` depends on `0044`); `main` has `0045`, `0046` and an edited `0047` that depends on `0046`.
Deploying anything from `main` onto production without PR #47 fails with `InconsistentMigrationHistory`, and even with it the range is REVIEW
(`catalog.0048` is an empty merge migration, `storefront_builder.0023` adds a constraint).

**Integration order**

1. PR #50: owner approval of the exact final HEAD, then merge (needed so `release.yml` and `release-candidate.yml` run from `main`
   with tooling `9-ops-webauthn-owner-signer`).
2. PR #47 (catalog graph reconciliation, CI green): independent of the bootstrap; must be merged before any release built from `main`.
3. Branch `release/ops-center-bootstrap` at the candidate commit (below).

**Build the candidate (read-only until `--create-commit`; never moves a branch)**

```sh
python3 deploy/bootstrap/build_ops_candidate.py --repo . \
  --baseline "$(jq -r .sha /srv/rastisi/state/active.json)" \
  --main-base 97080999e5924f80e7bc0f1d8a15a7b959c9202b \
  --pr-head <final PR #50 HEAD> --create-commit
```

It refuses unless: the Operations Center files are byte-identical to the PR; nothing that production ships differs except the 44
files of the Operations Center and its 7 integration files (nav, URL wiring, one CSS, one JS, `INSTALLED_APPS`, two settings/URL
files); `deploy/cron/` stays exactly as production has it (main's crontab schedules `queue_stock_alerts`, which production lacks);
no migration outside `ops_center` changes; and the guard classifies the result NONE or ADDITIVE. Measured on the real repository:
**ADDITIVE, rollback-safe, 3 new migrations, zero storefront/catalog/billing/orders/stores files changed.**

Push of `release/ops-center-bootstrap` is an owner-authorised step (A4). `release.yml` then tests that exact commit again with the
repository's own CI.

## 4. Phase B: preflight (read-only, sanitized)

Run as the application user so the answers describe what the worker will see. It never writes, restarts, restores or keeps a lock.

```sh
sudo -u rastisi python3 deploy/bootstrap/preflight.py --stage pre \
     --source <checkout of the exact reviewed commit> --json /tmp/preflight-pre.json
```

Verdict `BLOCKED` (exit 2) means: change nothing. It checks only what is genuinely unresolved: active sha from `active.json` (prefix
`96b599604e87` enforced), `current` link vs `active.json`, `INCIDENT`/`in_progress.json`, lock free and its device:inode (printed, to
be compared after the install), running engines, tooling version, `deploy.conf` and `backup-v5.conf` (parse, permissions, pending
upgrade), Restic repository present and the password file `0600` (content never read), failure markers, last backup and
**release-eligible evidence for the active sha**, live database size (two read-only queries, numbers only), **independent scratch
PostgreSQL** (explicit `PGPORT`, own non-superuser role, a different server by start time and port), storage maths with the same
formulas as the backup tool (`2*dump + media + 32 MiB` scratch, `dump + media` repository, 15 % stop reserve) per filesystem, inodes,
service state, timers (`enabled` is surfaced), clock sync, GitHub reachability if a token exists.

Before installing tooling, provision the two isolated non-login Linux accounts (`rastisi-ops` and `rastisi-owner-signer`) with:

```sh
python3 deploy/bootstrap/provision_ops_identities.py            # dry run (default)
sudo python3 deploy/bootstrap/provision_ops_identities.py --apply
```

If the scratch checks fail: `deploy/bootstrap/provision_scratch_pg.sh` (dry run by default, `--apply` as root) supports both fresh
creation and safe reconciliation of the existing Dec 12 production cluster `16/scratch` on `127.0.0.1:5433` via `--adopt-existing`
(never drops or recreates an existing cluster). It ensures loopback-only binding (`127.0.0.1:5433`), verifies server independence
against live port `5432`, provisions or reconciles the non-superuser role `rastisi_drill` (`LOGIN CREATEDB NOSUPERUSER NOCREATEROLE NOREPLICATION`),
writes `/etc/rastisi/backup/drill-scratch.env` (`0600`, owned by `rastisi`, never overwriting an existing file and never printing the
password), sets `drill_admin_env_file` in `/etc/rastisi/backup-v5.conf` only when unset, and runs an independent scratch database
create/write/drop verification probe. fsync is off on that cluster only.

## 5. Phase D: tooling and configuration (transactional)

Everything is verified against a manifest **before** anything on the host moves, and the manifest hash must come from somewhere other
than this host.

```sh
# on a trusted machine, from the exact reviewed commit (merged main):
git archive --format=tar.gz -o ops-bootstrap.tar.gz <merge commit> deploy
mkdir src && tar -xzf ops-bootstrap.tar.gz -C src
python3 src/deploy/bootstrap/install_ops_tooling.py --source src --make-manifest manifest.sha256   # prints the manifest sha256
# record that value in the PR / issue; the reviewer recomputes it independently from GitHub. Transfer tarball + manifest.

# on the server, as root, with the value taken from the independent record:
python3 src/deploy/bootstrap/install_ops_tooling.py --source src --manifest manifest.sha256 --expect-manifest-sha256 <value>           # dry run
python3 src/deploy/bootstrap/install_ops_tooling.py --source src --manifest manifest.sha256 --expect-manifest-sha256 <value> --apply
```

Order of the commit phase (each step journals its intent first and keeps what it needs for an exact undo):
1 stage the new tooling tree **beside** the installed one and verify it (hashes, no symlinks, root-owned, no group/world write,
version) · 2 backup script (previous copy kept) · 3 `backup-v5.conf` upgrade · 4 directories · 5 `ops-center.env` (only if absent;
runner token generated locally, never printed), web drop-in, sudoers rule (`visudo -c` first) · 6 eight backup units + the worker
unit (**none enabled, none started**) · 7 `daemon-reload` · 8 **atomic `renameat2(RENAME_EXCHANGE)` of `/usr/local/lib/rastisi`**,
the last step, so a failure can never leave new tooling beside old units or an old backup script. The deploy lock is held
exclusively throughout and its device:inode compared afterwards. No timer is enabled; nothing is restarted.

Failure: the completed steps are undone in reverse order and the previous tooling tree is exchanged back. A crash leaves the journal:
`install_ops_tooling.py --source src --manifest ... --expect-manifest-sha256 ... --rollback /var/lib/rastisi-bootstrap/<txn>`.
The previous tooling tree is kept at `/usr/local/lib/rastisi-tools-<manifest sha12>`. Inspect which version is actually installed
before any retry (`cat /usr/local/lib/rastisi/TOOLING_VERSION`).

**Configuration upgrade of `/etc/rastisi/backup-v5.conf`** (also runnable alone: `upgrade_backup_conf.py` plans by default, `--apply`
writes, `--rollback FILE` restores the exact bytes). Existing values are never changed (a different value is reported as
"kept"); only absent or empty keys are added: `active_release_file`, `deploy_lock_file`, `tmp_dir`, `pg_bin_dir`, `min_free_mb=512`,
`alert_free_percent=25`, `retention_mode=plan-only`, `keep_sets=3`, `run_restore_drill_on_run=yes`, `require_restore_for_release=yes`,
`release_max_age_minutes=90`, `require_independent_scratch=yes`. `config_files` keeps its entries and gains
`deploy.conf`, `backup-v5.conf`, `active.json`, `history.jsonl` **only if each exists and the application user can read it**.
`retention_mode` is never set to `apply`. `check_read_data_subset = 100%` stays.

## 6. Phase C: bootstrap backup (before the new tooling is installed)

The currently installed `rastisi_backup.py` is the trusted mechanism. The Operations Center does not authorise its own installation.

```sh
sudo -u rastisi env RASTISI_BACKUP_CONF=/etc/rastisi/backup-v5.conf python3 /usr/local/lib/rastisi-backup/rastisi_backup.py status
sudo systemd-run --unit=rastisi-bootstrap-backup --property=User=rastisi --property=Environment=RASTISI_BACKUP_CONF=/etc/rastisi/backup-v5.conf \
     --collect python3 /usr/local/lib/rastisi-backup/rastisi_backup.py run
journalctl -u rastisi-bootstrap-backup -f          # a transient unit survives an SSH drop; nothing is scheduled
```

then `verify` (restic `check --read-data`, 100 %). **Do not run `restore-drill` with the currently installed script unless the
scratch server is provisioned and configured.** The script on `main` (and presumably the host) already reads `drill_admin_env_file`,
but with nothing configured it creates its `<live database>_drill_<timestamp>` scratch database on **whatever server the application
credentials point to, which is the live cluster**. It then drops it again, and it refuses the live database's own name, but "next to
production data, with the application role" is exactly what must not happen. The independent-scratch refusal (`require_independent_scratch`)
exists only in the new script. So the sequence is:

1. scratch PostgreSQL provisioned and `preflight` shows `scratch.*` PASS, **then**
2. the first isolated restore is performed by the **new** script right after Phase D (it refuses to start otherwise), and before the release.
   If the owner wants a restore proof earlier than that, it can only be done after step 1 by adding `drill_admin_env_file` to the
   *existing* config by hand (the upgrade tool adds it nowhere: it is a deployment-specific path).

A successful `run` is **not** evidence of recoverability: only a finished isolated restore is. Existing snapshots are retained; the
repository is never re-initialised and `retention_mode` stays `plan-only`.

## 7. Phase E: deploying the Operations Center itself

**Production-specific correction (2026-12-12):** live inspection confirmed tooling version 5 and `backup_mode = restic`, with
`backup_record = /var/lib/rastisi-backup-v5/state/last_backup.json` and a 90-minute release window.
Do NOT switch this host to laptop mode or issue a laptop receipt. A fresh legacy backup passed on Dec 12, and PostgreSQL 16/scratch
was created on loopback port 5433; the dedicated role, credentials, new tooling and independent restore remain to be accepted.
Before any activation, perform the new verified backup and isolated restore, then use the guarded
`switch_release_backup_mode.py --check` and separately authorised `--apply --owner-approved-sha <active sha>` to enforce manifest
and restore requirements. Do not treat the existing legacy record as Package B evidence. A preflight failure for missing evidence or
configuration must be remediated; it is not permission to deploy.

1. Phase D done; preflight `--stage pre` re-run and not BLOCKED; the owner has put the GitHub token (section 8) into
   `/etc/rastisi/ops-center.env` **before** the release, so the web restart performed by the activation picks the settings up
   (the web drop-in only takes effect at a restart; installing it restarts nothing).
2. Owner: require fresh, source-bound, verified-and-restored Restic evidence and enforce the manifest/restore policy in deploy.conf.
   Verify the active SHA again before dispatch. The gate applies even to code-only releases.
3. `release.yml` from `main`: `sha = <candidate>`, `from_sha = <active sha>`, `restore_drill_ref = <opaque id of the evidence>`.
   The owner approves the `production` environment. Expected: ADDITIVE, 3 migrations, a Gunicorn restart. **No zero-downtime
   claim**: the existing architecture restarts one Gunicorn and the post-activation health check follows.
4. After success, as root: `systemctl enable --now rastisi-ops-worker.service` (owner approval A8). The unit runs as `rastisi-ops`, uses only
   allowlisted job types, and exits after a release so systemd restarts it on the new code.
5. Post-install: `sudo python3 deploy/bootstrap/preflight.py --stage post` must show the worker, its heartbeat, the sudo
   bridge and the env settings; the deploy lock device:inode must equal the pre-install value.

**Worker model (revised):** the web process remains `rastisi`; the worker runs as a separate non-login system account
`rastisi-ops` with its own primary group and supplementary application group. The installer refuses a missing or incorrectly
configured worker account; provision it separately with the owner's permission. The worker-only credential is injected by systemd
from `/etc/rastisi/ops-worker.env` (root:root 0600), not the web environment. Worker runtime and artifacts are worker-owned,
group-readable, non-writable by the web user. The two exact sudo commands are isolated Python entrypoints; backup commands execute
as the existing backup account with a bounded argument allowlist and no retention apply, and release commands execute as the deploy
user. The web account has no local release sudo permission. No existing backup ownership or secrets are widened.
Post-install preflight must run as root and verify both positive and negative permission probes. The worker re-fetches authoritative
GitHub CI evidence before stage/activation and disregards DB-supplied artifact paths in gate mode.
**Independent authorization boundary (tooling v9 — `9-ops-webauthn-owner-signer`):** local activation and explicit rollback require an independently
signed, host-bound, exact-run owner grant, verified under the real deployment lock and consumed in a deploy-owned ledger.
The trusted signer list is `/etc/rastisi/owner_release_allowed_signers` (root-controlled), namespace `rastisi-ops-release`,
principal `rastisi-owner`. The untrusted transport is `/var/lib/rastisi-owner-grants/<run_id>.json`.
Post-install `preflight.py --stage post` (run as root) fails closed unless `rastisi-ops-worker.service` is enabled and active,
the worker heartbeat is fresh (<=120 s), `rastisi-owner-signer.service` is enabled and active, `RASTISI_OWNER_AUTH_ORIGIN` and
`RASTISI_OWNER_AUTH_RP_ID` match `https://platformadmins.rastisi.ir` / `platformadmins.rastisi.ir`, the root-owned trust file
exists with a single `rastisi-owner` entry, `/run/rastisi-owner-signer/control.sock` is present with non-world permissions,
`/var/lib/rastisi-owner-signer/credentials.json` contains at least one enrolled owner authenticator, and all identity/permission probes pass. A grant expires within
15 minutes and activation binds current SHA, target SHA, staged artifact, CI run, migration level and exact verified backup
evidence. The Django HMAC is not accepted as independent owner proof. Existing SSH release workflow and automatic recovery
inside the engine remain unchanged.
**Independent WebAuthn owner workflow (implemented in PR #50, pending production provisioning & enrollment):**
The Operations Center now uses the independent `rastisi-owner-signer` Unix-socket service (`owner_signer_client.py`,
7 owner-only CSRF-protected JSON endpoints, `ops-owner-webauthn.js`, and persisted `OpsOperationJob.owner_grant_run_id`)
for one-click Windows Hello / FIDO2 release activation and controlled rollback over `https://platformadmins.rastisi.ir`
(RP ID `platformadmins.rastisi.ir`). Legacy checkbox production routes return HTTP 403. No signing key or enrollment code
is created by the installer; before enabling `rastisi-ops-worker.service` on production, root must provision the
`rastisi-owner-signer` account and key (`owner_signer_service.py provision`), enable `rastisi-owner-signer.service`,
generate a one-time enrollment code (`owner_signer_service.py create-enrollment-code`) to enroll the owner's authenticator
via the Operations Center UI, and pass `preflight.py --stage post` (including all 8 positive/negative signer isolation probes).

## 8. Phase F: authentic GitHub evidence

There is no shared signing secret to protect. The server reads GitHub itself over TLS with a read-only token that exists only in
`/etc/rastisi/ops-center.env` (`root:rastisi 0640`) and never in a workflow, so pull-request code cannot reach it.

1. Owner creates a **fine-grained** token for this one repository with `Actions: Read`, `Contents: Read`, `Metadata: Read` and nothing else,
   and pastes it into `RASTISI_GITHUB_TOKEN=` as root. It is never sent through chat or a command line.
2. A candidate is produced with `release-candidate.yml` (dispatch on `main`; inputs `sha`, `from_sha`; no deploy job, no environment, no
   secret): plan, build artifact `release-<sha>`, the repository's full CI on that exact commit and artifact, and a small record artifact
   `candidate-<sha>` holding the artifact SHA-256 and the migration report.
3. The Operations Center accepts the run only if: it is the `release-candidate.yml` run on branch `main` of this repository and not a pull
   request; its title names the exact commit; all 10 required jobs succeeded, including the mandatory real release rehearsal
   (a skipped rehearsal is refused); the
   record artifact's digest equals what GitHub reports for it; the record names the same run, attempt, repository, commit and source
   commit. The release tarball is later extracted from `release-<sha>`, the zip checked against GitHub's digest and the tarball against the
   digest in the record. Credentials are never forwarded to the storage host.
4. `RASTISI_CI_EVIDENCE_REQUIRE_HMAC=1` (template default): an evidence *file* on disk is accepted only with a valid HMAC.
5. **Checked against the real GitHub API (read-only, real run `48064294910`):** the job list, its pagination, the
   `/attempts/{n}/jobs` path, the workflow-runs filter parameters, and the field names the reader depends on (`path`, `event`,
   `head_branch`, `repository`, `head_repository`, `display_title`, artifact `digest` with its `sha256:` prefix, `workflow_run.id`);
   all 10 required job names resolve after removing the `Tests for exactly this commit / ` prefix, and only the rehearsal is
   `skipped`. **What could not be checked from here:** the artifact download. It needs a token with Actions read permission, which this
   environment's token lacks (HTTP 403), so the "302 redirect to a signed storage URL, followed without credentials" behaviour is
   an assumption taken from GitHub's documented contract, not an observation. Phase G step 3 and 4 observe it for real.
6. **D1 rejected:** the exact-release workflows now require a successful rehearsal, with regression coverage. The earlier skipped
   run is historical evidence only and cannot authorize a new candidate.

## 9. Phase G: real operational acceptance (each line is an owner-authorised action)

1. `preflight --stage post` is not BLOCKED; worker heartbeat `verified`; Overview shows a production banner, not preview.
2. **Backup (new tooling):** `systemd-run ... rastisi_backup.py run --with-restore-drill` (or the Operations Center "backup" button).
   Check: `check --read-data` at 100 %, scratch restore finished and dropped, `release_evidence.json` present for the **active** sha,
   `backup_evidence.verify_release_evidence` OK within 90 minutes, manifest hash stable.
3. **Discovery:** dispatch `release-candidate.yml`; "discover" must list the commit with `ci_source = github_api`, the real run id and
   attempt, artifact digest, migration level. Re-sync after editing nothing must keep the same values.
4. **Staging:** the worker downloads the artifact; both digests verified; `stage` through the gate; `release.json` on the server matches.
5. **Authorisation:** one explicit owner action; the approval records source, target, artifact, backup set, manifest hash, evidence hash, CI run;
   it is single-use. A second click must be refused. A changed CI run or backup set after approval must invalidate it.
6. **Activation** through the gate; post-release health; automatic post-release backup job queued; `active.json` equals the target.
7. **Rollback** to the previous release only when the owner decides to prove it (it flips code, never the database); then the
   automatic post-rollback backup.
8. Alerts: a deliberate failure (for example a stale evidence window) must raise an alert with an audited delivery status; scheduler
   state is read back from the system, not echoed; jobs and audit history show every step; a non-superuser without
   `can_approve_release` gets 403 on every mutating view; the platform admin host is the only host that serves `/ops/`; storefront
   hosts return 404 for it and serve normally.
9. Confirm the enforced manifest/restore configuration is still active after release and rollback. The existing Restic deployment
   must not be switched to laptop mode. Timers stay disabled until their own staged acceptance; retention remains disabled or plan-only.

Fail-closed expectations to check, not to assume: missing, stale, tampered or unbound evidence blocks; a held deploy lock blocks; an
INCIDENT blocks; the worker down shows `failed`; the GitHub token missing shows "unavailable", never "verified".

## 10. Rollback by phase

| Phase | If it goes wrong | Command / action |
|---|---|---|
| A | nothing changed on any host | close the draft branch |
| B | read-only | nothing to undo |
| scratch PG | a new cluster and one role were created | `pg_dropcluster 16 scratch --stop`, remove `/etc/rastisi/backup/drill-scratch.env` (only these; the live cluster is never touched) |
| C | a new snapshot exists | nothing to undo; snapshots are retained, never pruned; a failed run leaves a marker that the next successful run clears |
| D | automatic undo on failure; after a crash | `--rollback <txn dir>`; the old tooling tree stays at `rastisi-tools-<sha12>`; config copy at `backup-v5.conf.bak-<UTC>`; `upgrade_backup_conf.py --rollback FILE` |
| E, before activation | release refused or rolled back by the engine | exit codes 0/1/2/3/4/75 as documented in `RELEASE_PIPELINE.md`; exit 2 means a person reads `state/INCIDENT` and does not re-run blindly |
| E, after activation | the release is bad | the existing rollback path (`rollback.yml`, previous release). ADDITIVE migrations stay applied and N-1 code runs on them (checked by CI). The new tables are empty and unused by the storefront |
| worker | misbehaves | `systemctl disable --now rastisi-ops-worker.service`; nothing else depends on it |
| owner-signer | misbehaves | `systemctl disable --now rastisi-owner-signer.service`; local one-click activation/rollback stops fail-closed while SSH `release.yml`/`rollback.yml` remain unaffected |
| deploy.conf switch | evidence path misbehaves | `switch_release_backup_mode.py --rollback deploy.conf.bak-<UTC>` |

## 11. Exact owner approvals

| # | Approval | Needed before |
|---|---|---|
| A1 | GitHub **Approve** on the exact final HEAD of PR #50 by `manouchehr94-ux` (the ruleset needs it; `ci-policy-source.yml` needs it on that exact commit and it is invalidated by any later push) | merge |
| A2 | Merge PR #50 | everything below |
| A3 | Merge PR #47 (separate) | any release built from `main` |
| A4 | Push `release/ops-center-bootstrap` at the candidate sha printed by the builder | `release.yml` |
| A5 | Production changes, one "go" each: provision scratch PostgreSQL; bootstrap backup (Phase C); install tooling (Phase D) | each step |
| A6 | Create the read-only fine-grained token and paste it into `ops-center.env` as root | Phase E |
| A7 | Enforce verified Restic manifest/restore gate; approve the `production` environment in `release.yml` | activation |
| A8 | Start the worker | Phase G |
| A9 | Each of: first real Operations-Center-managed activation; rollback proof; the `deploy.conf` switch; (much later) timers | itself |
| D1 | Rejected: all ten mandatory jobs must succeed (section 8) | Phase G step 3 |

The repository owner cannot be bypassed: nothing here approves, merges or deploys by itself. Note on `ci-policy-source.yml`: GitHub blocks `issue_comment` triggers in this repository, so editing or deleting an owner confirmation comment does **not** automatically revoke a prior `success` status on the same `head_sha`; re-evaluate `CI Policy Source Review` by re-running the PR's latest `pull_request_target` run (`gh run rerun <RUN_ID> --failed` or `gh run rerun <RUN_ID> --job <JOB_ID>`) immediately before merge. Temporary dependency audit exceptions in `tools/ci/audit_exceptions.json` (including `CVE-2026-137940` for `pillow==13.0.0`, `reviewed_at=2026-12-22`, `expires=2027-01-09`, `auto_renew=false`) require mandatory lock upgrade and exception removal as soon as the upstream fix ships.

## 12. Unresolved blockers and residual risks (do not read past these)

| # | Item |
|---|---|
| U1 | **Releases built from `main` still require separate migration reconciliation.** After PR #47 (and follow-up PRs #54/#55 for N-1 compatibility), shipping the commits between production baseline `96b599604e87` and `main` must still pass `migration_guard.py`. The Operations Center bootstrap candidate (`build_ops_candidate.py`) is unaffected and stays strictly `ADDITIVE`. |
| U2 | **The bootstrap candidate branch's own CI has not run yet.** It runs automatically once the owner pushes `release/ops-center-bootstrap` (step A4). |
| U3 | **GitHub CI re-validation on the final PR #50 HEAD** is required after pushing the readiness completion commit; prior PR #50 CI (`#344`, Policy Source `#285`) passed on `ff49fbbeb57b`, and the local Django `apps.ops_center` + bootstrap + backup suites pass on this HEAD. |
| R1 (resolved in v9) | Worker (`rastisi-ops`), web (`rastisi`), deploy (`rastisi-deploy`), and owner signer (`rastisi-owner-signer`) are separate non-login OS accounts with isolated private primary groups and fail-closed permission probes. |
| R2 & R4 (resolved in v9) | Production activation and controlled rollback require an independent WebAuthn / FIDO2 assertion verified by `rastisi-owner-signer`, issuing an Ed25519 SSHSIG-signed, host-bound, single-use owner grant with a 15-minute expiry consumed under the deploy lock. |
| R3 | The worker unit (`rastisi-ops-worker.service`) cannot set `NoNewPrivileges` because the two bounded sudo bridge commands require setuid `sudo`; `rastisi-owner-signer.service` runs with `NoNewPrivileges=yes` and zero persistent supplementary groups. |
| R5 | Real production `sudo`, systemd timers, PostgreSQL 16 `16/scratch` adoption, Restic 0.16.4, and hardware WebAuthn enrollment are verified by the host preflight (`--stage pre` / `--stage post`) and Phase G acceptance steps on the live host. |
| R6 | The legacy `install_backup_v5.sh` is superseded by transactional `install_ops_tooling.py` for production; it remains only for non-production reference. |

## 13. Independent SSH-Based Owner Approval (`10-ops-ssh-owner-approval`)

### 13.1 Trust model & policy separation

Tooling version `10-ops-ssh-owner-approval` adds an independent, server-based SSH approval path alongside WebAuthn / FIDO2 (`Windows Hello` / USB security key). Both methods share the exact same downstream cryptographic architecture: `rastisi-owner-signer` mints an Ed25519 SSHSIG-signed, host-bound, single-use owner grant with a 15-minute expiry, verified and consumed under the deploy lock by `rastisi_release.py` (`owner_authorization.py`).

**Explicit trust-model distinction:**

- **WebAuthn / FIDO2 (`webauthn`)** binds approval to a personal hardware-backed cryptographic authenticator enrolled by the owner and verified against `RASTISI_OWNER_AUTH_ORIGIN` / `RASTISI_OWNER_AUTH_RP_ID`.
- **Independent SSH Server Approval (`ssh`)** combines:
  1. An authenticated **platform-owner web session** (`is_superuser`, CSRF-validated, on `platformadmins.rastisi.ir`), which creates an immutable pending intent bound to `operation`, `release_id`, `source_sha`, `target_sha`, `artifact_sha256`, `ci_run_id`, `migration_level`, `backup_set_id`, `manifest_sha256`, `evidence_sha256`, `run_id`, and `machine_id`, plus a 5-minute TTL.
  2. **Root-verified server-administrator approval** via SSH running `sudo rastisi-ops approve <REQUEST_ID>`, which connects exclusively to the root-only admin socket (`/run/rastisi-owner-signer-admin/admin.sock`, mode `0600` in a `0700` directory, enforced with `SO_PEERCRED uid == 0`), displays the full immutable intent and SHA-256 digest, and requires typing exact `APPROVE`.
  3. Because SSH approval relies on root-level SSH access to the host rather than a personal FIDO2 device, it is **root-verified server-administrator approval**, distinct from personal hardware identity. WebAuthn remains intact and can be used anytime or enforced exclusively via root policy.

**Root-controlled method policy (`/etc/rastisi/owner-signer.env`, `0640 root:rastisi`):**

- `RASTISI_OWNER_AUTH_METHODS=ssh,webauthn` (allowed values: `ssh`, `webauthn`, or `ssh,webauthn`; invalid or empty values fail closed).
- `RASTISI_OWNER_AUTH_DEFAULT_METHOD=ssh` (must be in `RASTISI_OWNER_AUTH_METHODS`; defaults to `ssh` when enabled).
- `RASTISI_OWNER_SIGNER_ADMIN_SOCKET=/run/rastisi-owner-signer-admin/admin.sock`.
- The web application (`rastisi`), worker (`rastisi-ops`), and deploy (`rastisi-deploy`) users have **zero** access to the admin socket and cannot call admin actions on the web socket (`/run/rastisi-owner-signer/control.sock`).

### 13.2 Transactional v9 → v10 upgrade & rollback (zero Django restart)

1. Verify the v10 manifest SHA-256 and run dry-run first:
   ```bash
   sudo python3 deploy/bootstrap/install_ops_tooling.py \
     --manifest /path/to/ops_tooling_manifest_v10.txt \
     --manifest-sha256 <EXACT_MANIFEST_SHA256>
   ```
2. Apply the v10 tooling upgrade transactionally (installs `10-ops-ssh-owner-approval`, updated `rastisi-owner-signer.service`, and `/usr/local/bin/rastisi-ops`):
   ```bash
   sudo python3 deploy/bootstrap/install_ops_tooling.py \
     --manifest /path/to/ops_tooling_manifest_v10.txt \
     --manifest-sha256 <EXACT_MANIFEST_SHA256> \
     --apply
   ```
   *(If upgrading an existing v9 host, `install_ops_tooling.py` preserves pre-enabled units and never enables new units.)*
3. Update `/etc/rastisi/owner-signer.env` as `root` to add `RASTISI_OWNER_AUTH_METHODS=ssh,webauthn`, `RASTISI_OWNER_AUTH_DEFAULT_METHOD=ssh`, and `RASTISI_OWNER_SIGNER_ADMIN_SOCKET=/run/rastisi-owner-signer-admin/admin.sock` (keep `0640 root:rastisi`).
4. Reload systemd and restart **only** `rastisi-owner-signer.service` (do **not** restart Django/gunicorn):
   ```bash
   sudo systemctl daemon-reload
   sudo systemctl restart rastisi-owner-signer.service
   sudo rastisi-ops status
   ```
5. Verify installed tooling and host readiness:
   ```bash
   sudo python3 deploy/bootstrap/install_ops_tooling.py \
     --manifest /path/to/ops_tooling_manifest_v10.txt \
     --manifest-sha256 <EXACT_MANIFEST_SHA256> \
     --verify-installed
   sudo python3 deploy/bootstrap/preflight.py --stage post
   ```
6. **Rollback (if needed):**
   ```bash
   sudo python3 deploy/bootstrap/install_ops_tooling.py --rollback /var/lib/rastisi-ops-install/txn-<ID>
   sudo systemctl daemon-reload
   sudo systemctl restart rastisi-owner-signer.service
   ```

### 13.3 Persistent GitHub API connectivity remediation (fail-closed preserved)

If the production server experiences intermittent timeouts reaching `api.github.com` (e.g., broken IPv6 routing or regional egress filtering), **never** weaken or bypass CI verification (`ci_status` must remain `github_api`-verified). Instead, remediate outbound connectivity cleanly at the host/environment layer:

1. **Diagnose IPv4 vs. IPv6 and DNS resolution** from the host:
   ```bash
   curl -4 -fsS --max-time 10 -o /dev/null -w "IPv4 HTTP %{http_code} in %{time_total}s\n" https://api.github.com/zen
   curl -6 -fsS --max-time 10 -o /dev/null -w "IPv6 HTTP %{http_code} in %{time_total}s\n" https://api.github.com/zen || true
   ```
2. **Prefer IPv4 when IPv6 egress is broken:** enable `precedence ::ffff:0:0/96  100` in `/etc/gai.conf` so glibc/Python `urllib` prefers IPv4 without disabling loopback IPv6.
3. **Use a dedicated outbound HTTPS proxy if direct egress to GitHub is throttled/blocked:** configure `HTTPS_PROXY` and `NO_PROXY=127.0.0.1,localhost,.rastisi.ir` strictly inside `/etc/rastisi/ops-center.env` (never system-wide for customer storefront traffic), then verify with:
   ```bash
   sudo python3 deploy/bootstrap/preflight.py --stage post
   ```
   Confirm `github.api` reports `PASS` with the read-only fine-grained token before syncing candidates or running release activation.

## 2026-12-28 offline release reliability follow-up

For current offline REVIEW/DESTRUCTIVE releases, especially after the
production incident on 2026-12-28, follow the tooling 17 candidate requirements
in [Offline release incident prevention](OFFLINE_REVIEW_RELEASE.md#production-incident-prevention-tooling-17).
The historical bootstrap version numbers and snapshots above are not the
current production baseline. Read actual active SHA and tooling digests.
Do not start a maintenance window on green CI alone: the service-identity
preflight and isolated lifecycle rehearsal are mandatory. Keep tooling-only
installation separate from application publication and never repeat an
already-applied migration to reconcile a tooling change.


## 14. Integrated Web Release Dispatch, Credential Isolation & Tooling Upgrade Plan (Phase F)

### 14.1 Isolated Worker Dispatch Token (`/etc/rastisi/ops-dispatch.env`, B03)

To trigger `.github/workflows/release-candidate.yml` from `/platform-admin/ops/releases/` without ever placing write credentials in the web application process:

1. **Strict Read/Write Separation:**
   - The web service (`/etc/rastisi/ops-center.env`, readable by Gunicorn/Django) holds **only** the read-only `RASTISI_GITHUB_TOKEN` (`Actions: read`, `Contents: read`, `Metadata: read`) plus the non-secret flag `RASTISI_GITHUB_DISPATCH_ENABLED=1`.
   - The web process **never** holds `RASTISI_GITHUB_DISPATCH_TOKEN` and never sends outbound GitHub write `POST` requests. Clicking **«درخواست ساخت بسته نسخه جدید»** only verifies live numeric repository identity against `RASTISI_TRUSTED_GITHUB_REPO_ID` and creates a durable `ReleaseBuildRequest(status="requested")` row in PostgreSQL.
   - The isolated `rastisi-ops-worker` process reads `/etc/rastisi/ops-dispatch.env` (`chmod 0600`, owned by `rastisi-ops:rastisi-ops`, unreadable by the web account) via `RASTISI_GITHUB_DISPATCH_TOKEN_FILE` (no root or broad `sudo` required), atomically claims `requested -> dispatched`, re-verifies the live numeric repository ID on GitHub, and dispatches `.github/workflows/release-candidate.yml` on `ref: main`.
2. **Fine-Grained PAT Scope:**
   - Repository access: **Only select repositories** → `manouchehr94-ux/Rasti_on_server-14050824` (numeric repo ID `1458492043`).
   - Permissions: **Actions = Read and write**, **Metadata = Read**. All other permissions (`Contents`, `Pull requests`, `Administration`, `Environments`, `Secrets`, `Workflows`) MUST remain **No access**.
3. **Threat Model & Honest Blast-Radius Disclosure (`Actions: write`):**
   - GitHub Fine-Grained PATs do **not** currently support per-workflow-file scoping for `Actions: write`. Consequently, if the worker-only dispatch token were compromised, an attacker could trigger `workflow_dispatch` on other dispatchable workflows in the same repository, re-run/cancel Actions runs, or consume Actions minutes.
   - **Compensating Controls:**
     1. The token is completely absent from the web service environment (`ops-center.env`) and isolated in a `0600` worker-only file (`ops-dispatch.env`).
     2. The repository also contains release.yml and rollback.yml with deployment environments and DEPLOY_SSH_KEY references. Actual configured secrets and environment protection are not established by code review. Before provisioning Actions Write, the owner must verify the live environment rules, independent approvals and SSH restrictions; leave dispatch disabled until this is documented. The release-candidate.yml workflow itself has no deploy job. The Ops Center activation path retains independent owner authorization and its security gates.
     3. Before every enqueue and every dispatch, RastiSi independently fetches `GET /repos/{slug}` and verifies its live numeric `id` matches server-side `RASTISI_TRUSTED_GITHUB_REPO_ID` (fail-closed in Production).
     4. The persisted request UUID is echoed in the workflow run title and digest-verified candidate.json. Legacy/manual runs remain discoverable, but cannot satisfy an Ops Center request. Multiple matching runs are ambiguous; never retry a dispatch blindly.
4. **Rotation / Revocation:** Replace `RASTISI_GITHUB_DISPATCH_TOKEN` inside `/etc/rastisi/ops-dispatch.env` (`0600`), restart `rastisi-ops-worker`, and revoke the old token in GitHub. Setting `RASTISI_GITHUB_DISPATCH_ENABLED=0` (or removing `/etc/rastisi/ops-dispatch.env`) fails closed cleanly while keeping read-only discovery functional.

### 14.2 Host Tooling Upgrade Plan (Phase F) & Explicit Independent Blocker (B10)

**Status: Designed & Testable Plan — NOT Web-Automated Yet (Independent Blocker Declared).**

Routine application releases (`apps/*`, `shop_core/*`) never modify `/usr/local/lib/rastisi/` or `deploy/release/TOOLING_VERSION`. Upgrading host Tooling (`install_ops_tooling.py`, `rastisi_release.py`, `rastisi_backup.py`, systemd units) crosses a **root privilege boundary** and MUST NOT be executed by the unprivileged web or ops-worker account.

**Safe, Testable Phase F Design:**
1. **Immutable Versioned Tooling Bundle & Signed Manifest:** CI builds a reproducible tooling tarball + `manifest.json` containing SHA-256 digests of every file under `deploy/release/`, `deploy/backup/`, and `deploy/bootstrap/`, plus target `TOOLING_VERSION`.
2. **Independent Owner Cryptographic Grant:** A distinct `tooling_upgrade` grant kind (separate from `activate` and `rollback`) signed out-of-band by the Owner via `rastisi-owner-signer`, bound to `(host, current_tooling_version, target_tooling_version, manifest_sha256, expiry)`.
3. **One-Time Root Bootstrap Bridge (Allowlisted, Non-Interactive):** A root-owned systemd path/socket unit (`rastisi-tooling-upgrader.service`) that accepts only a verified `manifest_sha256` + `owner_grant`, runs `install_ops_tooling.py --dry-run` first, executes `--apply` into an immutable directory with transactional journal, runs `check-config` + `smoke`, and auto-rolls back the tooling transaction on any failure without touching `active.json`, application releases, or PostgreSQL.
4. **UI Visibility (Implemented Today):** Operations Center displays the live installed `TOOLING_VERSION` on Overview and Releases so operators immediately detect drift between `main` and host Tooling.

**Explicit Independent Blocker:**
- Enabling web-initiated Tooling upgrades requires a **one-time root bootstrap on the Production host** (installing the root-owned `rastisi-tooling-upgrader` unit and `tooling_upgrade` grant verification policy) plus **separate explicit Owner authorization**. Because this patch does not modify Production or host root units, web-automated Tooling upgrades are **explicitly NOT claimed as complete**; until that one-time root bootstrap is approved and installed, Tooling upgrades continue via the audited root CLI transaction (`install_ops_tooling.py`) documented in `RELEASE_GUIDE_FA.md` Section K.
---

## 15. Portable Verified Release Bundle Trust Anchor (`portable_bundle` Mode)

To decouple Production from outbound GitHub API access and remove all GitHub PATs from the server, configure the root-owned trust directory `/etc/rastisi/portable-release-trust/` (`0755` dir, `0644` files, owned by `root:root`):
- `trust_policy.json` (template: `deploy/bootstrap/examples/portable-trust-policy.json.example`) pinning `trusted_repository_id: 1458492043`, `policy_epoch`, `max_receipt_age_seconds`, and fresh trust snapshot issue/expiration times.
- `ci_receipt_allowed_signers` containing the OpenSSH Ed25519 public key(s) for namespace `rastisi-ci-release-receipt-v1`.
- Optional `revoked_keys.krl` for emergency key revocation.
- Set `RASTISI_RELEASE_SOURCE=portable_bundle` (alias `RASTISI_RELEASE_SOURCE_PROFILE`), `RASTISI_PORTABLE_TRUST_DIR=/etc/rastisi/portable-release-trust`, and `RASTISI_PORTABLE_UPLOAD_TOKEN` in the ops web/worker environment; remove legacy GitHub PATs.

See `docs/deployment/PORTABLE_RELEASE_BUNDLE_ADR.md` and `docs/deployment/PORTABLE_RELEASE_BUNDLE_FA.md` for full setup, private-repo GitHub plan requirements, and owner commissioning prerequisites.

V3.1: the Ops installer provisions /var/lib/rastisi-ops/portable-quarantine (app:app, 02770) and /var/lib/rastisi-ops/portable-trusted (worker:app, 02750); no broad permissions on release state are needed. The worker verifies its private copy before atomic publication. Confirm ownership and actual UID isolation before enabling the portable source in all services.
