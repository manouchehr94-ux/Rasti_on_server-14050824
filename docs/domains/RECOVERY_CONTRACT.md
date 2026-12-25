# Recovery contract: database restore, edge state, generation fencing (PR #51 with PR #50)

Status: **implemented and tested with a synthetic rehearsal; never run against a real restore.** Nothing in PR #50 was modified or run; this document
describes what was read of it (head `082a2d4`, read-only) and what has to be verified after the two are integrated.

## 1. The facts this contract rests on

| Fact | Where it comes from |
|---|---|
| A backup set of PR #50 holds the **database dump, the media tree and encrypted configuration**, with exact snapshot ids and a manifest; the restore drill restores them to an isolated scratch PostgreSQL and checks media references and a few schema invariants (`catalog_productimage`, `orders_order`) | `deploy/backup/rastisi_backup.py` of PR #50 (read, not run) |
| It does **not** contain the edge: `/etc/letsencrypt` (certificates and private keys), `/var/lib/rastisi-edge` (agent state, last-good copies, issuance budget), `/etc/nginx/rastisi-domains.d` (managed server blocks), `/etc/rastisi-edge/agent.json`, the spool | the same file: no path of the edge is listed |
| Its drill invariants say nothing about `stores_domaininfrastructure`, `stores_domainoperation`, `stores_domainactivationgrant` | the same file |
| The fence of a host (`spool/fence/<host>`) is the **minimum generation** the agent accepts; it is written by the application, only ever rises, and a removal publishes it after the database decision commits | `edge_spool.write_fence`, `domain_provisioning_service` |
| Every job carries the generation of the decision that created it; the agent refuses a job older than the fence before every step | `rastisi_domain_agent._guard` |
| `process_domain_edge` never lowers a generation and never un-fences | code |

## 2. What goes wrong when only the database is restored

A restored database is older than the edge. Two failures follow, both shown by `TheProblemTests` in `test_domain_recovery.py`:

1. **Refusal.** The database's generation for a host is lower than the fence the edge already holds. Every new provisioning, renewal or removal is
   refused by the agent with `stale_job`. The domain is stuck, and certificate renewal stops without any visible cause until the certificate expires.
2. **Replay.** A job the old timeline published and the agent had not run yet (for example a `remove`) is still in `spool/pending`. The restored
   database has no record of it, yet the agent runs it and takes a live domain off the air.

Unsafe routing **cannot** result from the application side: a host the restored database does not know is refused (HTTP 400, exactly like an unknown
name); a domain whose activation happened after the backup is back to "prepared, not public" (HTTP 503 until its owner confirms again with the OTP);
a certificate the database no longer knows is simply not used for any decision. The risks are the two above plus the edge facts in section 5.

## 3. The contract

Run once, after restoring the database, **before** the edge agent and the cron job are started again:

```
python manage.py recover_domain_infrastructure             # read-only report (default)
python manage.py recover_domain_infrastructure --apply     # act
```

`--apply`:

1. **Refuses while the edge agent's heartbeat is fresh** (stop `rastisi-domain-agent.timer` and the service, wait three minutes) **and while the normal
   `process_domain_edge` cycle holds its lock** (PostgreSQL advisory lock; on SQLite there is none).
2. For every host the database knows and every host only the spool knows, computes
   `new generation = max(database generation, fence on disk, highest generation of a pending job for that host) + 1`.
3. Raises the database's `edge_generation` to it (never lowers) and publishes the fence at it. Every job of the old timeline is now older than the
   fence and is refused; every job issued from now on is valid. The database and the fence always agree afterwards.
4. **Cancels every operation still PENDING or SUBMITTED** (a job file is withdrawn, or a cancellation marker is written). They belong to a timeline
   that no longer exists; what is still wanted is asked for again.
5. Writes one audit entry per host (`store.custom_domain_recovery_fenced`, with the before and after values).
6. **Does not** touch the edge: no Nginx call, no Certbot call, no file. It activates nothing, issues nothing and removes nothing.
7. Reports the hosts that need an operator (`needs_attention`: a transient state or a cancelled operation) and the hosts only the spool knows
   (`unknown_to_database`: fenced so the agent can never provision them; never provisioned, never adopted).

A second run only ever raises. Running it on a healthy system changes generations and fences but no behaviour.

After it, an operator (Domain Center) re-requests or reconciles what is still wanted. The *reconcile* action (a read-only `inspect` at the edge) re-learns
what the edge really serves; the health monitor reports a domain the database believes is served but is not.

## 4. Evidence: the synthetic rehearsal

`apps/stores/tests/test_domain_recovery.py` runs the real services and the real agent code (fake nginx/certbot runner) through this exact story: a
domain is provisioned (the "backup"), the edge moves on (removed, provisioned, removed: fence 4), the database is restored to the backup moment.

| Test | Shows |
|---|---|
| `test_without_recovery_the_edge_refuses_every_new_job_of_the_restored_database` | failure 1 is real |
| `test_without_recovery_a_job_of_the_old_timeline_still_runs` | failure 2 is real |
| `test_the_report_names_exactly_what_is_behind_and_changes_nothing`, `test_a_healthy_installation_reports_nothing_behind`, `test_the_command_prints_a_report_by_default` | the read-only report |
| `test_it_is_refused_while_the_agent_is_running` | the safety gate |
| `test_after_recovery_the_domain_can_be_provisioned_again_and_the_fence_and_the_database_agree` | failure 1 is fixed |
| `test_a_job_of_the_old_timeline_is_refused_and_the_live_domain_stays_up` | failure 2 is fixed |
| `test_operations_in_flight_in_the_restored_database_are_cancelled_not_replayed` | in-flight work is not replayed |
| `test_a_host_only_the_spool_knows_is_fenced_and_reported_and_never_provisioned` | a domain registered after the backup gets no certificate |
| `test_it_is_audited_and_a_second_run_never_lowers_anything`, `test_it_never_activates_issues_or_touches_the_edge` | audit, monotonic, no side effect |

## 5. Not solved by this contract, and why (for the integrated verification)

These need PR #50 and a staging host, and must not be claimed before they are run:

1. **The edge is not in PR #50's backup sets.** Losing the edge host means every certificate must be issued again. The agent's issuance budget
   (`max_issuances_per_hour`) throttles it, and a public CA's rate limits then decide how long recovery takes. Whether to add an *edge* class to the
   backup manifest (encrypted, because it holds private keys) is a decision for the owner of PR #50. Until then, the edge is rebuilt from
   `deploy/domains/install.sh`, the application's records, and re-provisioning.
2. **The restore drill does not check the domain tables.** After integration, add `stores_storedomain`, `stores_domaininfrastructure`,
   `stores_domainoperation` row counts and the unique `hostname` constraint to the drill's invariants, and run the drill with at least one provisioned
   domain in the source database.
3. **Order of operations in a real recovery** (stop edge agent, restore database, `recover_domain_infrastructure --apply`, start the agent, reconcile
   in the Domain Center) has been written and rehearsed only synthetically. It must be rehearsed once on staging with a real PR #50 restore.
4. **Activations made after the backup are lost** with the database (their OTP grants and the `is_primary` flags). The owner confirms again; nothing
   re-activates automatically, by design.
5. **Customers' notifications and health history** after the backup are lost with the database; the monitor starts again from the restored state.
6. **A job in `processing/`** (claimed by the agent when it stopped) cannot be read by the application. A destructive kind (`remove`) is always
   fenced, so it is refused; a non-destructive kind (`provision`, `renew`, `restore`) of the old timeline may complete after the agent restarts and is
   harmless (it converges on the same configuration).
7. **Combined CI of #50 and #51** has never run. The textual merge analysis is in `RECONCILIATION_WITH_OPEN_PRS.md`.

## 6. For PR #50's owner (nothing was changed on that branch)

* Keep the domain tables inside the database dump (they are: it is a full `pg_dump`), and add the invariants of section 5.2.
* Decide section 5.1.
* The one application-level coupling is this command; it does not depend on any backup tooling, so either PR can merge first.

## 7. Re-verification against PR #50 (`196819c47dd3`, 2026-12-12)

PR #50 advanced from `082a2d4` to `196819c47dd3` (Package B v5 verified backup sets, isolated restore drill, manifest-based retention, and monitoring). Read-only inspection of `deploy/backup/rastisi_backup.py` at `196819c47dd3` confirms:
* Backup sets continue to snapshot PostgreSQL, media, and encrypted application config without touching `/etc/nginx`, `/etc/letsencrypt`, or `/var/lib/rastisi-domains`.
* The two-step post-restore reconciliation contract (`rastisi_backup.py` restore -> `recover_domain_infrastructure --apply` -> start edge agent -> reconcile in Domain Center) remains completely valid and requires no changes to either PR.
* Combined staging rehearsal of PR #50 restore + `recover_domain_infrastructure --apply` remains an external staging gate.


## F01 Scheduled Recovery & Owner-Authorized Historical Reconciliation (PR #51 Final)

- **Scheduled worker integration**: `process_domain_edge` invokes `domain_assist_service.sweep_abandoned_in_flight(deadline=...)` and `expire_due(deadline=..., sweep_abandoned=False)` every worker cycle (and `expire_due()` itself invokes the sweeper by default when called standalone).
- **Bounded work & locking**: Each sweep processes at most `limit=100` rows within the configured deadline, scanning active requests plus closed requests within a bounded 7-day lookback window, acquiring canonical domain-first row locks (`StoreDomain` -> `DomainAssistRequest`) so concurrent PostgreSQL workers cannot double-process or corrupt state.
- **Pending cancellation & late-worker protection**: Sweeping an expired `in_flight` lease transitions it to `ambiguous` and finalizes `cancel_pending` -> `cancelled` once no `in_flight` entries remain. Late worker exceptions/results cannot overwrite entries that are no longer `in_flight`.
- **Owner-authorized read-only historical recovery**: Historical requests (`expired`, `cancelled`, `completed`) with unresolved `ambiguous` entries can be reconciled **only** after the current store owner grants a fresh, expiring, single-use read-only recovery grant via `authorize_historical_reconciliation(...)` bound to all 11 fields (`store`, `domain`, `hostname`, `period`, `ownership_generation`, `historical_request`, `provider`, `approved_zone`, `operation_attempt`, `exact_record_scope`, `expires_at`). Historical write authorization is never reactivated (`read_only=True`, `write_guard=None`).
- **Exact 7-field comparison & safe escalation**: Reconciliation preserves exact comparison of record type, canonical hostname, record ID, full SHA-256 value fingerprint, TTL, proxy state, and comment. Duplicate/contradictory provider responses or independent modifications are rejected; operators can escalate via `escalate_unresolved_operation(...)` while keeping activation safely blocked.
