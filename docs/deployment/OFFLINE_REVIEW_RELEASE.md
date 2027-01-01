# Offline REVIEW release

This path is local to the RastiSi deployment host. The SSH forced command and online release continue rejecting REVIEW and DESTRUCTIVE. A DESTRUCTIVE release is not permitted by a REVIEW approval: only the explicitly reviewed, installed tooling that supports the exact DESTRUCTIVE approval contract below may activate it under a persistent maintenance fence. A deployment with older tooling must fail closed; an identical TOOLING_VERSION label alone does not establish support. Verify the installed files against the reviewed tooling commit. Do not use manual migrations or a force flag as a substitute. The offline command uses the existing lock, immutable staged package, app helper, symlink switch, smoke checks, and release records. The package being installed can predate the tooling.

## Exact artifact CI

Preferred for new offline candidates: [build and test the exact package inside GitHub Actions, then download it on the deployment host](OFFLINE_CLOUD_CANDIDATE.md). The path below remains available for an already-built, independently verified local package. Neither method authorizes activation.

When the test-only workflow exists on the default branch, run the following from the tooling checkout on Windows with GitHub CLI authenticated with draft release access. The script defaults to the existing Lelefi package and its approved digest.

```powershell
powershell.exe -NoProfile -File .\deploy\release\Submit-OfflineArtifactCI.ps1
```

The script verifies the local hash and submits an unpublished draft release asset. Keep the GitHub release unpublished. The workflow rechecks the digest, archive contents, exported application, and Guard result before passing only the hash-locked dependencies and provenance to the existing CI. The original tar is never uploaded as an Actions artifact. The main-only intake job can read draft releases with repository contents-write access; test jobs keep their existing read-only permissions. Use the resulting successful run URL for the approval. Keep customer data, backup files, environment configuration and credentials outside the runner.

## Deployment lock lifecycle

The installer provisions `state/deploy.lock` as the deploy user and preserves the existing inode on reinstall. A tooling-only exchange swaps the tooling directory and leaves the release layout in place. Before that exchange, confirm the registered deployment layout already has the original regular, deploy-owned lock file. If it is missing, verify the layout and provision it through the installer in a maintenance window with all release, cron and backup operations stopped. Do not replace an existing lock inode. The administrator backup streams refuse a missing lock or a symlink.

## Prepare a maintenance window

- Reconfirm package SHA, tree, digest, exact artifact CI, current and active records, lack of incident, shared lock path, and the scoped RastiSi configuration. Compare the installed tooling and job wrapper against the reviewed tooling. Use the normal stage command before the window, with the same package.
- Inventory RastiSi web, worker, cron, timers, external clients, connection poolers, callbacks and media writers. Agree on payment callback retry and post-window reconciliation. Record the inventory and hash it. Do not change any shared service or RASTISERVICE.
- Establish a persistent host-specific fence. Reject public writes and callbacks at the RastiSi edge, stop and inhibit old web and all other writers, and prevent direct database/media writers from reconnecting. Preserve local read-only smoke routes for the new web process. The fence must survive SSH loss, orchestrator failure and service restart. Prepare the RastiSi-only Lelefi environment flag for the new process before activation. Keep other writers disabled even after the canonical in-progress marker clears.
- With writers fenced, make and verify a fresh database and media backup. Use the host's normal backup workflow before attempting to take the exclusive deploy lock. Verify a restore in private isolation, preserve the resulting evidence and record when this specific backup started. Keep the fence in force between backup and acquiring the exclusive lock. The deploy tool subsequently checks that the current signed laptop receipt or verified restic record is fresh and matches the approved record digest and timestamps.

## Host configuration and approval

The feature fails closed until an administrator implements and reviews the host-specific verifier. Configure absolute paths `offline_fence_verifier` and `offline_approval_dir` in the root-owned RastiSi deploy config. The verifier is an executable with root-owned non-writable ancestry. It runs as the deploy account and takes exactly three arguments: run ID, inventory SHA256, and phase. Use narrow read-only privileged probes if needed. The verifier must read live edge/worker/cron/fence evidence and ensure the fence generation is bound to the run and inventory. Exit nonzero on any uncertainty. On success stdout contains only this JSON shape, with the actual input values:

```json
{"run_id":"<run>","inventory_sha256":"<inventory hash>","phase":"before-migration","edge_fenced":true,"other_writers_fenced":true}
```

`before-migration` requires all writers stopped and prevented from restarting including old web. It is also checked after migration before starting new web. `before-reopen` permits only the new local web and read-only smoke while all unrelated writers and public ingress are still fenced. The activation tool also independently checks for PostgreSQL sessions and prepared transactions on the approved database before changing schema.

After the owner approves the exact run, the privileged administrator writes a root-owned approval in the configured directory named `<run-id>.json`. A run ID looks like `20261202T090000Z-9f4d11dc`. Use the actual observed values, UTC timestamps `YYYY-MM-DDTHH:MM:SSZ`, and an expiry no more than one hour ahead.

| Approval fields | Values |
| --- | --- |
| `schema`, `run_id`, `release` | `1`, unique run ID, staged release ID |
| `service`, `backup_database`, `base_dir` | Dedicated values from the active RastiSi deployment config |
| `from_sha`, `to_sha`, `tree_sha`, `artifact_sha256`, `lock_sha256` | Full approved identifiers from status / exact artifact CI |
| `migrations` | Ordered nonempty list from the reviewed live Django plan |
| `migration_level` | `REVIEW` (default) or explicitly `DESTRUCTIVE`, matching the live report |
| `manifest_sha256`, `destructive_ack_phrase`, `recovery_point_ref`, `owner_destructive_approval_ref` | Required for DESTRUCTIVE only. Exact manifest hash from the verified artifact, exact phrase from the verified report, reference to the final verified recovery point, and separate owner approval bound to this run, source, target, artifact and migration plan. These references must be independently reviewed; nonempty strings are not proof. |
| `inventory_sha256`, `fenced_at` | Reviewed writer inventory digest and start of continuous fence |
| `backup_started_at`, `backup_record_sha256` | Actual start of final backup and hash of the current installed receipt/record file |
| `restore_drill_ref`, `artifact_ci_ref`, `expires_at` | References to the verified restore and successful exact artifact CI, and approval expiry |

Run locally as the non-root deploy account in a managed persistent session with output retained:

```bash
/usr/bin/python3 /usr/local/lib/rastisi/rastisi_release.py offline-activate --run-id "$APPROVED_RUN_ID"
```

Follow canonical status and `state/runs/<run-id>/result.json`. An interrupted run ID is never reused. The command keeps public maintenance and worker fences closed. When Active, current, Migration recorder, application health and run result agree, validate storefront, media, cart, checkout and admin. Test the relevant changed features on an approved test store without changing existing stores. For domain ownership, reconcile all original domain IDs, tenant bindings, retired names, registry generations and historical evidence, then verify existing live routes and HTTPS, checkout and payment before reopening. Coordinate public reopening and writer restart with the operator and reconcile callback/worker backlog.

## Controller-driven DESTRUCTIVE release (tooling 15)

This is a distinct, host-specific maintenance operation, not an online override. Install the independently reviewed tooling by the tooling-only update procedure; verify its version AND byte digests, the existing lock inode, the scoped configuration, systemd start guards, and the trusted fence and approval paths. The current controller/verifier supports only its named RastiSi host layout; if the host, writers, payment state, or evidence differ, stop for a new independent review. Do not bypass these checks.

The root-owned, independently reviewed inventory includes `migration_level: DESTRUCTIVE` and the exact `destructive_ack_phrase` from the staged migration report, plus the original source/target, tree, artifact, lock, manifest SHA256 calculated from the exact artifact, ordered migration plan and exact artifact CI references. The controller checks that the staged report matches. A REVIEW inventory (including legacy inventories with no migration_level) never authorizes DESTRUCTIVE.

After fencing and a completed final backup/isolated restore verification, the owner must explicitly approve this exact destructive operation, including the absence of a code-only rollback. The privileged operator records the separately obtained approval in `/etc/rastisi/offline-fence/runs/<run-id>/owner-destructive-approval.json` (root-owned, not writable by app/deploy users). Do not pre-create it or substitute a placeholder. Fields:

- `schema: 1`, `approved: true`, `run_id`, `source`, `target`, `release`, `inventory_sha256`, `tree_sha`, `artifact_sha256`, `lock_sha256`, `manifest_sha256`, ordered `migrations`, `destructive_ack_phrase`: exact reviewed run binding.
- `backup_record_sha256`, `restore_drill_sha256`: hashes of the verified **final** backup and matching restore evidence read by the controller.
- `expires_at`: actual UTC expiration, within one hour. The downstream engine approval expires at the earlier of this deadline or the normal controller deadline.

The controller hashes this record into its engine approval, pins the owner-approved manifest digest independently of the deploy-owned state, binds the recovery point to the final backup record and refuses if any value differs. The engine rechecks the staged manifest, deployed files, report, live migration plan, fence and backup before mutation. The active state records the exact manifest hash; ordinary code-only rollback is forbidden.

After activation, keep the fence closed. Independently compare actual pre/post domain IDs, tenant ownership, retired names, history, grants, messages and registry generations; confirm migration plan empty, local HTTPS/checkout/payment/media health, and edge and writer fences. Preserve actual evidence references. Write a reviewed root-owned `post-migration-evidence.json` in the same run directory with exact `run_id` and `target`, nonempty `evidence_refs` pointing to the actual retained observations, and boolean true only for verified checks: `domain_records_reconciled`, `ownership_history_reconciled`, `retired_hostname_preserved`, `migration_plan_empty`, `cart_checkout_payment_verified`, `existing_local_https_verified`, `edge_worker_fencing_verified`, `media_verified`. These are operator attestations, not automatic checks or fabricated test results. Any failure or unknown is a hard stop; keep the fence closed. Once the owner separately approves reopening, the privileged operator records `owner-destructive-reopen.json` with `schema: 1`, `approved: true`, the same exact run binding fields (through `destructive_ack_phrase` above) and `post_migration_evidence_sha256` for the reviewed file. The controller refuses opening without both matching records. After reopening, verify public routes and reconcile payment callback/worker backlog separately.

## Reviewed carry-forward of historical subscription attempts (tooling 16)

An unpaid invoice is not itself a release blocker. A locally pending provider
session is not proof of either payment or non-payment. For an offline
DESTRUCTIVE run with independently reviewed cart/store migration bodies
that leave finance data and callback/recovery semantics intact, an old
Zibal subscription attempt on an already fully paid invoice can be carried
forward without deciding its provider outcome before the window. This first
scope is deliberately conservative; it does not exempt pending attempts
on open invoices, new attempts, unresolved SMS/order/reconciliation/webhook
activity, or migrations in other apps.

The database observer exposes a read-only payment snapshot containing
eligibility and SHA-256 digests (no merchant keys, payment tokens or
session identifiers). The eligibility check requires a pending Zibal
attempt older than seven days, no payment ID, a session, a paid invoice
with positive total and zero balance, matching amount/currency/store, and
another successful attempt for that invoice. Age is not evidence that a
provider session expired. Digests cover the complete attempt and invoice
and all successful siblings, and must match at preflight, under the
fence, and before reopening; deletion, a new attempt or a changed
snapshot refuses the release.

Use the existing independently reviewed inventory/evidence workflow.
The inventory opts in with
`historical_payment_policy: carry-forward-paid-invoice-v1`. Its payment
witness contains the existing required fields, `reviewed_unpaid` (which can
be empty) and `historical_carry_forward`, each entry having exactly
`id`, `provider: zibal`, `disposition: unresolved-historical-carry-forward`
and the observed `snapshot_sha256`. The two lists must be disjoint;
do not describe a deferred attempt as expired or unpaid.

After independently reviewing the exact migration bodies, documented
callback/recovery arrangements, and the residual risk of an externally
completed payment during a maintenance window, the operator records
`historical_finance_schema_reviewed`,
`historical_callback_recovery_reviewed` and
`historical_unresolved_risk_accepted` as true only when established.
`recovery_plan_ref` must identify a real, retained, hash-bound witness
source documenting who will recover missed callbacks and how the normal
idempotent payment reconciliation path will handle unresolved historical
sessions after reopening (including sessions outside its default age
window). Do not use a placeholder, declare the provider outcome known, or
enable this path without an accepted recovery plan. The owner approves
the exact inventory digest with the normal final backup and destructive
approval; no earlier approval can be reused.

Before granting the resume permit the controller writes a durable
`historical-payment-recovery-pending.json` handoff with the exact
fingerprints, recovery plan reference and unknown provider outcomes.
It does not contact the gateway or change/delete any payment records.
The handoff is not a reconciliation-success receipt; follow the reviewed
recovery plan after public reopening and retain the actual outcomes.
All existing writer fences, final backup/restore, migration and separate
owner reopening approvals still apply. The normal confirmed-unpaid
path remains available and fail-closed.

## Exact combined REVIEW carry-forward (tooling 22, separate opt-in)

`carry-forward-paid-invoice-combined-review-v2` supersedes the earlier content-only
v1 scope; it is **not** a generic REVIEW exception. Source remains
`ddd030bc05768da246ddaa1ca3e67663817a719c`, and the ordered live plan remains
`storefront_builder.0031_live_hero_slide_content_set`,
`content.0029_live_hero_slide_content_set`,
`content.0030_backfill_live_hero_slide_content_sets`,
`content.0031_storefront_popup_campaign`. The reviewed combined application base
is merged main `366f705857f031ecf91f0e01ea071b800a8b1830` (PRs 86, 88, 87),
plus only the V22 tooling-version assertion in the shipped application test module.
PR 87's financial presentation changes add logos, not payment business logic or
financial schema changes; its catalogue and shipping-form changes add no migration.
The exact base package (run 53176236505) passed all 22 jobs including finance,
security, migration and release rehearsal. Its 2,616-file export digest
`b0e7e9555ffe684de5522acc0d4d28c4c5c1dc2835f6e0930b0639d809e1a7ac`
was matched against the Git tree and the owner-provided verified package.
The only dependency-lock difference from the previous package is pycparser
3.12 to 3.13; the new tested lock is pinned at
`fbf219a7b9b5e91b3bbc81b74c04f7b666ad2fc5f0318015fe5d7efee5301104`.
The verifier pins the entire final 2,616-file canonical app map SHA256
`97b656ab734ee34f4efdb21e5b41fbaccfa9ebd8c673327a329cba692ebf9138`.
Old content-v1 scope, old lock, or any other app map must fail closed. A further
dependency or application change requires fresh review; no dynamic wildcard
or automatic acceptance is introduced.

It validates the independently reviewed inventory manifest SHA256, target/source,
artifact, tree and lock identity, and uses the existing manifest integrity
verifier to reject changed, extra, missing or symlinked application files at
each payment fence (including preflight and before reopening). No runtime code
from that export is executed by the verifier. Source, plan, application export
or lock differences fail closed; a distinct future release requires its own
review, not extending a label-based wildcard.

The owner must approve the exact new run/inventory and separately approve
maintenance stages. The payment witness uses the same historical carry-forward
eligibility, exact immutable snapshots, independent finance/schema and callback
review flags and real recovery-plan reference described above. Other unresolved
orders, webhooks, SMS, reconciliation, new/mutated attempts, unexplained provider
outcomes and all existing backup, restore, writer fence and activation checks
remain unchanged. The content migrations create content sets and popup schema,
backfill hero content and preserve forward-only reversal refusal; do not infer
payment success/failure or mutate payment records. A durable unresolved handoff
is recorded before resume exactly as for the previous scope. Reconcile the
historical attempts after reopening via the reviewed recovery plan. This change
does not authorize a specific live run, approve host witness evidence, or allow
online REVIEW activation.

## Recovery

If a refusal happens before schema changes, diagnose it under the fence. Revalidate the old release before reopening it. If an `offline-*` marker exists or a migration may have run, preserve the fence, logs, backup and on-disk state. Terminate only confirmed surviving RastiSi migration processes. Inspect actual schema and migration recorder, current/previous/active, static files and new writes. Decide with the owner whether to fix forward or to restore the final verified snapshot into an independent recovery destination and validate it before any Production recovery. Never use code-only rollback after REVIEW or DESTRUCTIVE, even if the current link still points to the old release. Reconcile under maintenance before resolving an incident. Do not reopen based solely on a successful marker or an interrupted SSH session.

## Production incident prevention (tooling 17)

The 2026-12-28 release of `4d4d74caa6df` completed all 16 migrations but
failed to start the new web process. The service gate could not traverse a
root-only run directory, and the 42,866-byte release metadata exceeded its
16 KiB control-record limit. The earlier close timeout occurred after the
live edge, service and DB fence had already been established; the exact
timed-out subprocess was not retained. The public outage extended while the
host was safely fenced and operators investigated. The first two failures
must be detected **before** any public maintenance marker is published.

- Keep maintenance records root-owned and non-writable. The controller sets
  the run directory to traverse-only for non-root users (0711); individual
  sensitive evidence remains 0600. It checks the source/target metadata,
  current link, active record and absence of the resume permit using the
  actual configured identity of each gated service. A refusal stops before
  ingress or service changes. Only release metadata has a separate bounded
  1 MiB reader; marker, phase, resume and active records still have a 16 KiB
  bound. This is not a start authorization.
- The controller retries a read-only final fence observation once on a
  subprocess timeout. If close was interrupted after physical fencing, use
  the same reviewed run and explicitly authorized root command
  `maintenance_controller.py recover-close --owner-approved-run <run-id>`.
  This command only verifies the complete fence against the original
  inventory, unchanged source and migration ledger, and records the fenced
  milestone. It never replays the edge reload, stops services, alters ACLs,
  migrates, backs up or opens the site. Partial or unknown fencing remains
  an incident requiring review.
- A zero exit from systemctl does not guarantee a service started (an
  ExecCondition can skip it). The offline engine explicitly checks the web
  service and records a bounded failure reason and phase rather than waiting
  for the health timeout in that case.
- A failed post-migration activation is not a code-only rollback candidate.
  Preserve the original incident and migration ledger; do not clear a fence
  or alter approvals by hand. The above changes prevent known start failures
  but do not constitute a general post-migration recovery engine.

Before authorizing another production maintenance window, require a
production-like isolated rehearsal using the actual service users, 0700
private run directory, realistic release metadata (at least 43 KiB), exact
migration class, actual systemd gate, PostgreSQL, Nginx, backup/restore and
full close -> activate -> reconcile -> reopen path. Inject a skipped
ExecCondition and an observation timeout; verify no premature public access,
no migration replay and clear diagnostics. Green generic CI alone is not
evidence that this full host-specific path is safe. Timing must be recorded;
ensure public endpoints, workers and exact active SHA are checked after
reopen. The emergency host-only gate adjustment from the incident must be
reconciled by installing reviewed tooling, not by rolling back the active
application or repeating migrations. Keep this incident's journal intact.

### Dedicated V17 incident regression job

The `Offline release incident rehearsal` workflow runs on a disposable
GitHub-hosted Ubuntu 24.04 runner, with read-only repository permissions
and no deployment credentials. The host test refuses non-hosted execution,
a non-systemd environment or an existing RastiSi installation. Never run
it on a live or shared server. It creates synthetic services and two
private, socket-only PostgreSQL clusters, not a copy of production data.
It uses the actual pinned V16 guard and current V17 guard, real service
identities, live systemd, nginx and PostgreSQL ACL operations, controller
preflight/close recovery/resume components, and a separate failed
migration generation. Check the job log for each PASS and the final
`OFFLINE INCIDENT HOST REHEARSAL: PASS` line, plus the separate engine
and controller regression step. A missing, skipped or failed job is not
acceptance for this incident follow-up. The host test uses fixture HTTP
probes and observation/SQL endpoint adapters; synthetic migration and
canonical state changes are not Django, the full release-engine approval
path, production TLS or automatic recovery from a real partial migration.
The ordinary CI rehearsal and independent production review remain
mandatory; do not treat this test as production authorization.
