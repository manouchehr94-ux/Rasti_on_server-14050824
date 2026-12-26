# Custom domain ownership and application recovery

PR 51 implements option A. Release approval remains separate. The supported rollback binary is
`c4073b7319507833c7a6c32f46ffce2d13d6f235` (release `20261222T095550Z-c4073b731950`
in PROJECT_STATUS). Verify the target environment's release ledger before use.

## Storage contract

* StoreDomain is the routing projection. Hostnames pass through normalize_hostname (IDNA, case, trailing dot).
  The column has unconditional UNIQUE and released_at must be NULL. Never choose between owners using ordering.
  A reserved or proved row cannot publish a storefront. Only owner activation promotes a proof to verified.
  Retired names stay reserved permanently. Suspension and disconnection are operational states.
* DomainRegistry serializes a normalized hostname even while vacant. The open period is the current pointer.
  Generation increases on each reservation. The edge floor survives release. Lock the registry before looking
  up a row for mutation, including first claim. Django get_or_create retries a conflicting unique insert under
  SELECT FOR UPDATE. Acquire multiple registries in sorted canonical order.
* DomainOwnershipPeriod retains original_domain_id, store, generation, state, time bounds, proof metadata
  and actor IDs. The live one-to-one FK equals the original ID until closure. A hostname has a single open
  period and each generation occurs once. A reservation becomes proved after TXT, or closes as expired or
  released. A retired period is terminal and blocks reuse. A proof may be observed before the new row is
  inserted in a takeover. Its time is distinct from the database row insertion time.
* DomainOwnershipEvent is an append-only historical fact. Correlation IDs link a consumed challenge to
  the new period and sender starts to finishes. Store scalar actor IDs and bounded structured flags. Never
  copy raw tokens or provider credentials. PostgreSQL rejects history UPDATE/DELETE as applicable.
  SQLite tests use ORM deletion protection and update triggers. SQLite flush uses DELETE and raw SQLite
  deletion lacks the PostgreSQL guarantee. Restrict DDL and TRUNCATE to the maintenance role.

## Retention and tenant checks

| Record | Prior link | Retention and reconciliation check |
| --- | --- | --- |
| DomainInfrastructure | domain one-to-one CASCADE | nullable protected FK + period. Preserve edge and monitor evidence, fence and stop monitoring before detaching. |
| DomainOperation | domain CASCADE | nullable protected FK + period. Check hostname and retain operation UUID, attempt, generation, result and timestamps. |
| DomainActivationGrant | domain CASCADE | protected nullable domain + period. Verify store and host, revoke unused grants and refuse release after consumption. |
| DomainAssistRequest | domain CASCADE | nullable protected domain + period. Match store and hostname. Keep consent, timestamps, journal, completion, customer and assignee. |
| DomainAssistMessage | request CASCADE | PROTECT request. Never reparent or recreate the thread. Check message IDs, body and consent on recovery. |
| DomainOwnershipChallenge | consumed_domain SET_NULL | preserve the consumed FK and bind consumed_period. New issuance binds source_period. Invalidate pre-upgrade outstanding challenges whose source is unknown. Never infer historical source from hostname alone. |
| EmailSenderIdentity | operational domain SET_NULL | retain sender ID snapshot on period, detach and inactivate sender, stop rechecks. Require same store. External sender calls bracketed by correlated events. |
| AuditLogEntry and platform audit | object IDs | no FK rewrite. Resolve historical IDs through original_domain_id and retain original tenant, actors and event times. |

Period and event store references are PROTECT. Grant, assist and challenge store links are also protected.
Never show archived requests through a lookup on hostname. Query by current domain ID and authenticated
store. An owner transfer of the store changes membership, revokes grants and invalidates outstanding
challenges. It does not change the historical store. A domain takeover creates a new operational ID.

## Request and worker protocol

Reservation and token TTL default to 72 hours each. Renewal never moves the reservation anchor.
A takeover challenge defaults to 24 hours. Require the exact issuing owner, store, purpose, source period,
expiry and token digest. Recheck after network I/O under the registry lock. Close, detach, remove the
single checked projection, create the next identity and consume the challenge in one transaction.

Order competing locks by registry, domain, infrastructure, operation, assist, period, challenge.
Skip unused tiers. For cross-store decisions serialize the target store after its registries and before
checking its owner. Activation locks the selected domain then takes a NO KEY UPDATE store lock.
Sender setup serializes different hostnames on the store before taking the sender row. Locking a store
must not pull in unrelated joined rows. Check membership again before granting and consuming approval.
DNS and provider calls run outside ownership transactions. Revalidate record IDs and generations after I/O.

The edge wire protocol does not authenticate ownership periods. Operation PK and attempt UUID,
period, domain, hostname, store and edge generation must agree locally. Do not reuse a reservation
after any possible dispatch, including cancellation or timeout. Suspended infrastructure, outstanding
cleanup, an active request, unresolved journal, unrevoked access or unfinished sender work blocks reuse.
A lease timeout alone is insufficient. Stop and inspect the agent spool, actual configuration, DNS
and provider receipts under maintenance. Keep the name quarantined if completion cannot be demonstrated.
There is no automatic override for a previously dispatched operation.

## Upgrade and recovery

1. Treat stores.0029 as potentially deployed (case C). No repository evidence covers every persistent
   environment. Never edit it. Check the migration ledger and rehearse on an isolated restored clone.
   Require a verified backup, restore test and an approved maintenance window. Stop web writers,
   cron, queue consumers, sender workers and edge submission. Drain external work and keep routing
   offline through the transient 0029 schema.
2. Run the normal migration process under the release guard. 0030 creates history and nullable links.
   0031 groups by hostname in creation order, checks chronology, ownership and dependent IDs, backfills
   history and detaches closed projections. It fails on ambiguity, unknown references or unsafe dispatch.
   Count affected references before and after. The diagnostic includes domain, store, group and reason.
   Any failure rolls back the entire data step. Keep maintenance active. Reconcile only with independently
   verified records, rerun from the migration ledger, and compare the preserved evidence. Do not fake
   migration state or delete a disputed record. 0032 restores UNIQUE. 0033 installs history and binding
   triggers. 0034 protects historical relationships against ORM cascades.
   On PostgreSQL 0035 checks canonical registry keys, binds periods to the registry and checks
   tenant, hostname and generation at creation. DNS observation can precede projection creation
   during takeover. Do not rewrite that timestamp. Existing proof times cannot move backwards.
3. Check pg_constraint and pg_indexes, singleton open periods, prior/current stores, message bodies,
   grants, journal entries and consumed proof IDs. Verify the agent fence and readiness before restarting.
   The migration guard and release policy remain mandatory.
4. For application rollback stop N and all workers. With the N binary on database N run
   `python manage.py domain_rollback_gate freeze`. Abort on any error. It holds unsafe verified rows
   as proved, revokes outstanding grants and installs a database trigger blocking custom-domain
   insertion, editing and deletion. Keep domain actions unavailable in the proxy/UI during N-1.
   Keep the edge and new ownership writers stopped. Leave ordinary store, portal, checkout and payment
   traffic available. The gate can also hold a previously live domain with stale readiness. Check the
   actual routing matrix before opening traffic. A raw write rejected by the trigger can surface as an
   error in N-1. Do not run N-1 migrations.
5. To return to N stop N-1, inspect the ledger, journals, edge and current identities, run
   `python manage.py domain_rollback_gate resume` with N and require fresh readiness and owner OTP for
   held domains. Resume workers after reconciliation. No automatic promotion.
6. Populated schema reversal is unsupported. 0035, 0033 and 0031 are irreversible. Keep global uniqueness and
   history on database N. On a partial upgrade before 0035, Django may already have unwound the metadata-only 0034 when
   it reaches the 0033 stop. If reversal was attempted, keep writers offline, run N's forward
   migrate, check the ledger has no outstanding migrations and repeat all retention checks.
   Prefer forward repair. For disaster recovery restore in isolation, reconcile
   newer audit, provider and edge evidence and fence old jobs before cutover. Never restore an older
   snapshot over live history. Cart 0010 independently maps order-linked or unambiguous single-store
   tokens, clears unscoped legacy tokens and refuses to reverse several non-empty store tokens into one.

## Disposable PostgreSQL rehearsal

Use clean detached checkouts of N-1 and 49e283b. On loopback PostgreSQL create an empty database named
`test_history_pr51`. Run migrate --noinput at 49e283b. From N using that DATABASE_URL and
RASTISI_N1_CHECKOUT set to the absolute N-1 checkout run

```sh
python manage.py shell -c 'exec(open("tools/ci/rehearse_domain_history.py").read())'
```

The rehearsal intentionally inserts conflicting synthetic data and attempts reverse migrations.
Use a fresh disposable database for every run. Independently test a fresh install and an upgrade from
N-1. Run both PostgreSQL concurrency modules on isolated workers. Inspect PG_RACE and server logs for
exceptions even when a best-effort hook returned success. Dedicated edge CI, verified backups, staging
rehearsal, the migration guard, owner approval and production change control remain external gates.
