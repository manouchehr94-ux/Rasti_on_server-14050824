# ADR: reuse the original signed portable release, never fabricate a new CI run

Status: proposed, independent review and live portable commissioning required. Base `ddd030bc05768da246ddaa1ca3e67663817a719c` (repository ID 1458492043); V19 unchanged.

## Decision before implementation

The laptop `find_or_dispatch_portable_run` currently always generates a new UUID and dispatches, even if an exact, complete signed package already exists. The safe unit of reuse is the **original complete signed bundle** (and its original run/attempt), not individual jobs or a new receipt. Do not copy jobs into another run, rebuild the archive, extend expiry, or request a new signature. Use GitHub read-only discovery, verify the original signature and bytes with the installed trusted verifier, then upload those bytes through the current quarantine/owner gates. `--fresh-ci` disables discovery entirely. A miss or incomplete GitHub response invokes the existing FULL dispatch flow; a changed main or active source stops the operation instead. This is a transport optimization, not a change to the authoritative trust boundary.

| Option | Decision |
|---|---|
| Reuse PR results on main | Reject: synthetic merge SHA, policy base and history differ. |
| Reuse main push results for release | Reject for V19: no exact tested release artifact/from_sha binding and incompatible single-run job contract. |
| Cross-run individual jobs | Reject: would require a coordinated new version, independent signer/verifier and evidence schema. |
| Re-sign an unsigned or expired package | Reject: no valid existing final receipt; fresh FULL. |
| Return the original signed bundle | Implement: original artifact and evidence preserved, no new CI or signer invocation. |
| Dependency cache and parallelism | Already present; actual run timings show build and dependency setup small compared with test shards and rehearsal. Keep unchanged in this phase. |

## Threat model and contract

- Exact current numeric repository ID, workflow ID/path, `main`, `workflow_dispatch`, target SHA and tree; both repository and head repository must match. Only a completed successful first attempt is eligible (partial reruns not proven). Choose the latest matching successful run deterministically, never combine runs. Missing fields, incomplete/overlarge lists, duplicates, failed/skipped jobs, malformed metadata, disabled workflow, missing/expired/ambiguous artifact, wrong run identity or archive digest are misses.
- Fetch the original portable ZIP by its numeric artifact ID, verify the GitHub archive digest and size, then use the existing V19 offline Ed25519 verifier against authenticated trust files. Bind source and target, original run and attempt, receipt request ID/title, original release artifact ID, complete API job set (excluding the separately successful finalizer), tree, policy epoch and tooling. The receipt already binds tar/manifest/lock/migration digests, validity and trust policy. Never use an unsigned candidate record as proof. Exact package reuse is not proof of equivalence to a hypothetical new runner/environment; if a new environment/tooling/lock/policy/validation is required, use fresh CI. The original signed package is all that is eligible here.
- Recheck current server source and GitHub main before dispatch/upload; authority remains server-side and offline, with its own immutable trust files. A local policy snapshot cannot supersede revoked keys or newer server policy. Server rejection stops the operation; do not retry an authorization failure automatically. Owner authorization/backup/rehearsal/stage/activate/health/rollback untouched. No secrets or new permissions. No main/PR/signer workflow changes or root tooling installation.
- An attacker controlling laptop/UI/DB cannot turn these checks into server authorization: V19 re-verifies signature, artifacts, source and owner intent. API artifacts are not proof without signed receipt. If trust/configuration changes, refresh the public trust snapshot from the authorized source and force fresh CI; never change policy to make an old package pass.

## Flow

Before: `status -> main -> dispatch FULL -> build/test/sign -> download/verify -> quarantine -> independent gates`.

After: `status -> main -> discover exact completed run -> validate original artifact + original signed evidence -> recheck source/main -> quarantine -> independent gates`; on miss, `dispatch FULL -> build/test/sign -> download/verify` as before. No new receipt or job counter.

Rollback: use `sync --fresh-ci` or revert laptop launcher changes. No DB migration, changes to schemas, root tooling or trust policy. Commissioning only after independent portable release acceptance; no deployment from this branch.
