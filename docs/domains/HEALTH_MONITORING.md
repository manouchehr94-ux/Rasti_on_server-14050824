# Health monitoring of active custom domains: capacity, fairness and timing

The monitor (`check_domain_health`, cron every 5 minutes, flag `RASTISI_DOMAIN_HEALTH_ENABLED`, default off) probes every ACTIVE custom domain: a verified TLS handshake, the storefront identity proof, the certificate's remaining life and, hourly, the authoritative DNS. It observes and notifies; it never changes a domain.

## The interval, stated honestly

A healthy domain is due **every 15 minutes**; an unhealthy one every 5. Whether a given installation *keeps* that interval depends on how long a real probe takes, which no test in this repository can measure (probes go through the public-network boundary; nothing in CI reaches a real host). So the documentation makes no claim about real throughput. What is guaranteed and tested is the arithmetic and the bookkeeping:

* a run starts at most `RASTISI_DOMAIN_HEALTH_BATCH_LIMIT` checks (default 600) with at most `RASTISI_DOMAIN_HEALTH_WORKERS` in flight (default 8, clamped to 1..32), and starts no new check after `--max-seconds` (default 240);
* capacity per 15 minutes = runs per interval (3) x min(batch limit, `max-seconds x workers / measured seconds per domain`). The **measured** seconds per domain is the average of the last real run, stored in `DomainJobRun` and shown in the Domain Center. Until a first real run exists the Domain Center says «not measured yet» and claims nothing;
* when capacity is below the number of active domains the Domain Center shows the effective interval (for example about 42 minutes) instead of 15, with the settings to raise. Example arithmetic (tested): 5,000 domains, 8 workers, batch 600, 1.5 s per domain gives 1,800 checks per interval, a real interval of about 42 minutes; 32 workers and batch 2,000 give 6,000 and keep 15.

The old design (one thread, 100 domains per run) could check at most 300 domains per 15 minutes, so 5,000 domains would have taken more than four hours. That is what this round replaced.

## Scheduling rules (all tested at 100, 1,000 and 5,000 synthetic domains)

1. **Fair**: due domains are taken oldest-due first; never-checked domains first of all; ties by primary key. A full sweep in three runs observes every domain exactly once.
2. **Unhealthy domains first, but not at the expense of the sweep**: at most half of a run is reserved for degraded/down domains (they are observed first); the rest goes to the healthy sweep; a side that does not need its share lends it to the other.
3. **Suspended or disconnected domains never occupy a slot**: they are excluded in SQL (they used to be selected, skipped and left due, run after run) and are counted separately as «excluded».
4. **No duplicate observation**: a domain is claimed by a short lease on its next-check time (10 minutes) before it is probed; an overlapping run skips it; a crashed run's lease expires. An observation older than the one already recorded is never folded in.
5. **Bounded resources**: probes run in a worker pool that does network I/O only; every database write happens in the calling thread; no new probe starts after the deadline; probes already running finish within the network timeouts of the safe-network boundary.
6. **Backlog is visible**: `check_background_jobs` reports `domain_health_job` (last successful run) and `domain_health_backlog` (late = more than 10 minutes past due: WARNING; oldest late over an hour: CRITICAL); the Domain Center shows due, late, never-checked, unhealthy and excluded counts and the capacity statement.

## Incident and recovery timing

* An incident starts at its **first bad observation**, not at the third that confirms it (three consecutive bad observations are still required before anyone is notified). Reminders are rolling 24-hour buckets from that start; one escalation to the platform after 60 minutes.
* Every observation carries the time it was made, not the time the batch began.
* Recovery needs two consecutive conclusive good observations and is announced once, at the second.
* A failure of the monitor's own DNS lookup is **inconclusive**: it neither raises an incident nor clears one. While a DNS incident is open the DNS comparison is repeated on every check (not hourly), and only a conclusive good comparison counts towards recovery. A recovery from a TLS or identity incident is not blocked by a DNS step that could not run.

## Tuning

Raise `RASTISI_DOMAIN_HEALTH_WORKERS` (each worker is one probe in flight: mind the number of open connections and the outbound policy of the host) and `RASTISI_DOMAIN_HEALTH_BATCH_LIMIT` until the Domain Center says the 15-minute interval is kept; keep `--max-seconds` below the 5-minute cron period.
