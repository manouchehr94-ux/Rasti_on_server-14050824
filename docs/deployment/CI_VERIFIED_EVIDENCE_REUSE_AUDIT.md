# CI evidence reuse — audit and baseline (2026-12-31)

Base: `ddd030bc05768da246ddaa1ca3e67663817a719c`, tree `ffb7e84045b42c8012eaef65648e48e0c26e3cf4`; numeric repository ID 1458492043. GitHub API and local clone agreed. Open PR list empty and proposed branch absent at initial audit. No production access. The previous portable release commissioning remains a separate owner acceptance.

## Observed baseline
API runs and each run's jobs were fetched from GitHub with per_page=100 and total_count matched the full returned list. Wall = updated_at minus created_at, initial queue = first started_at minus created_at, job span = last completed_at minus first started_at, job sum = sum of non-skipped jobs' completed_at minus started_at. Wall includes approvals and internal waiting; initial queue is not total queue time; sum is not billed minutes. All times seconds. No claim about GitHub billing or plan.

| Run | Event | Conclusion | Wall | Initial queue | Job span | Job sum | Longest job | Success/total | Skipped | Failed |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| [52954862791](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/52954862791) | push | success | 1334 | 2 | 1332 | 7177 | 1269 | 20/20 | 0 | 0 |
| [52949145825](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/52949145825) | pull_request | success | 1717 | 3 | 1714 | 7797 | 1651 | 20/20 | 0 | 0 |
| [52928624368](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/52928624368) | workflow_dispatch | success | 1708 | 5 | 1702 | 7616 | 1621 | 22/23 | 1 | 0 |
| [52938139846](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/52938139846) | workflow_dispatch | failure | 4512 | 5 | 4506 | 7143 | 1583 | 22/23 | 0 | 1 |
| [52914559175](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/52914559175) | push | success | 1693 | 2 | 1690 | 7161 | 1624 | 20/20 | 0 | 0 |
| [52939902021](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/52939902021) | schedule | success | 1218 | 3 | 1214 | 6398 | 1153 | 20/20 | 0 | 0 |
| [52758015484](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/52758015484) | workflow_dispatch | success | 1733 | 3 | 1729 | 7460 | 1637 | 22/22 | 0 | 0 |
| [52752382696](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/52752382696) | push | success | 1695 | 3 | 1691 | 7238 | 1629 | 20/20 | 0 | 0 |
| [52491243351](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/52491243351) | push | success | 1339 | 3 | 1336 | 5969 | 1277 | 19/20 | 1 | 0 |
| [52482623619](https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/52482623619) | pull_request | success | 1105 | 3 | 1101 | 6214 | 1045 | 19/20 | 1 | 0 |

The two release candidates on d6dfc66 did not produce eligible portable evidence: one finalizer skipped, one failed. A successful CI run is not necessarily a signed candidate. The historical documentation PR #77 and its main push unexpectedly executed wide CI, not a pure DOCS_ONLY case (only rehearsal skipped); do not infer risk profile from title. No verified live DOCS_ONLY or low-risk scoped baseline in these 10 samples; those routes are exercised in existing classifier tests. The main and PR samples have different SHA, while main and release candidate have different artifact/migration inputs; none justify cross-run reuse. Main push and PR flows unchanged. Workflows already share dependency preparation and run in parallel. Build/dependency job times generally 10–25s; tenant_commerce and rehearsal dominate.

## After / expected measurable benefit

| Metric | Baseline | Candidate |
|---|---|---|
| First PR → main → release, sensitive change | 3 FULL runs | 3 FULL runs retained |
| Repeat **same original signed package**, exact source/main/policy, valid unexpired signature | another FULL dispatch in old sync | 0 dispatched CI jobs on hit, original 22 signed jobs + separately successful finalizer verified; no new signer |
| Repeat with no valid signed package | FULL | FULL unchanged |
| Valid hit, local test-key fixture | old path dispatches | 0 fresh jobs, seven GET API calls, real Ed25519 verification, zero POST/dispatch; timing in local test output, not a real GitHub benchmark |
| Real after wall / billed time / test counts | see before API | NOT TESTED until a commissioned main signed release and acceptable retry; no fabricated percentage |

Observed cost of one historical candidate: 7,460–7,616 job-seconds (~124–127 job-minutes), wall ~28–29 min without failed signer/approval delay. This is a conditional avoided-work estimate on a future valid hit, not measured savings. No eligible live same-identity signed package on current main in inspected history. This candidate uses precisely the same signed tar, no new artifact or receipt, so prior proof remains traceable to original run and attempt. Reuse does not claim that a hypothetical new runner run would be equivalent.

## Scope and compatibility
See [ADR](CI_VERIFIED_EVIDENCE_REUSE_ADR.md). Root tooling, schema, policy, workflow, lock/dependencies, application, CI assertions, migration semantics, gate counters, signer, backup, owner SSH, stage, activation and rollback unchanged. Laptop only, plus test and documentation. No production/merge permission. Fresh fallback preserves existing V19 workflow, not a new policy. Existing full CI still mandatory for this change (test file under deploy/). Local fixture exercises rename, exact archived bytes, original jobs, no dispatch, malformed/missing/expired/mismatched API and signed data, stale source, forced fresh, duplicate JSON keys, policy epoch and revocation. Original tests cover tampered signed tar, signature/key, policy, migration, CLI regression #81 etc. Live GitHub protected signer and live Windows acceptance remain NOT TESTED; no server changes or secret access.

## Raw job timing summary
The API endpoint for each row is `https://api.github.com/repos/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/{id}/jobs?per_page=100`. The current sample's observed attempt is 1. The underlying run and job IDs are linked above; see the attached machine-readable job summary for review.
