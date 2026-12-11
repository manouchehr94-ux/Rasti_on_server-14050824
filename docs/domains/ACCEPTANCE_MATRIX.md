# Custom Domain Management Center: acceptance matrix

Four kinds of evidence are kept apart on every row and never merged: **Implemented** (code in this PR), **Automated** (tests that ran in CI on the exact SHA recorded in the PR; the CI result for that SHA is authoritative), **Staging** (a run on a real staging server: *none has happened*), **Real provider** (a real DNS-provider account: *none has been used*). A row is not "accepted" by this document; acceptance is the platform owner's after staging.

## 1. What the requirement sources are, and what could not be read

* The **original master engineering directive** and the **ThermCo incident report** are not in the repository, the pull request or the agent's workspace, in this or any earlier session. Everything below is taken from the requirement wording recorded when the work began (`.kiro/specs/custom-domain-management-center/requirements.md`, `CUSTOM_DOMAIN_IMPLEMENTATION_PLAN.md`). **Nothing in this matrix was checked against the original text.** When the directive and the report are placed in the workspace, each row below needs one more read against them; the report must not be committed.
* The **original scenario list A–J is also unavailable**. The letters in `E2E_SCENARIOS.md` are this branch's own enumeration and say so. They are NOT mapped to the original A–J here, because mapping requires the original text; a table that pretended to map them would be fabricated. Section 3 shows the branch's enumeration with its evidence so the owner can map each letter to the original wording in one pass.

## 2. Defect and usability requirements (D-01 to D-08, U-01 to U-05)

| ID | Requirement (as recorded) | Implemented | Automated evidence | Staging | Real provider |
|---|---|---|---|---|---|
| D-01 | New authorized domains work without a Django restart; fail-closed host admission | `host_admission`, `DynamicHostAdmissionMiddleware` (before `SecurityMiddleware`; database-driven; default off) | `test_dynamic_host_admission`, `test_domain_public_eligibility`, cross-process revocation in `test_domain_pg_concurrency` | not done | n/a |
| D-02 | Provisioning is automated, not manual SSH | agent, spool, provisioning service, installer, cron schedule `process_domain_edge` | agent unit tests; real Nginx; real systemd; Pebble; `test_domain_provisioning`, `test_domain_schedule` | not done | n/a |
| D-03 | Validated, central connection targets (IPv4 and IPv6) | `connection_targets`; Domain Center «configuration readiness» | pipeline preconditions; `test_domain_center_operations` | not done | n/a |
| D-04 | Verifying a domain never changes the public canonical URL | one eligibility contract; only the primary serves | `test_domain_public_eligibility` | not done | n/a |
| D-05 | Automated certificate issuance and renewal with served-certificate proof | agent + `schedule_renewals`; operator «restore last verified configuration» | real Certbot against Pebble (incl. renewal); `RestoreLastGoodTests`; real-Nginx restore tests | **not done: no public/staging CA run; CA rate limits never exercised** | n/a |
| D-06 | Continuous monitoring and alerting | monitor + health service + notifications; **capacity-bounded, fair, backlog-visible health sweep (this round)** | `test_domain_health`, `test_domain_health_capacity` (100 / 1,000 / 5,000 synthetic domains), `test_domain_schedule` | not done; **real probe latency never measured** | n/a |
| D-07 | Accurate DNS error classification | 19 issue codes | `test_dns_diagnostics` | not done | n/a |
| D-08 | Full target verification (A, AAAA, CNAME), storefront identity proof | target policy + identity proof + `netsafe` | diagnostics + identity tests; `StagingTrustTests` | not done | n/a |
| U-01 | Minimum customer intervention | monitor + provisioning, minimal plan, **customer instructions inside the assisted conversation**, **support-ticket text**, guarded provider workflow (unavailable) | wizard, plan, assist, `test_domain_provider_guidance`, `test_domain_assist_security` | not done | **not done** |
| U-02 | The final confirmation (OTP) stays on the panel | in-panel flow; **OTP mandatory by policy (cannot be configured away); current-owner check at grant and at consumption** | `test_domain_activation_policy`, `test_domain_activation_in_context`, Chromium wizard test | not done | n/a |
| U-03 | Guidance for the customer's DNS provider; an active-domain page | wizard; **provider guides as data (Cloudflare verified from official docs; ParsPack, IranServer, MihanWebHost honest generic until their official documentation is read); manual provider choice; unknown provider** | `test_domain_provider_guidance` | not done | **no provider-specific guide beyond Cloudflare has verified evidence** |
| U-04 | An operator center | Domain Center: counters, inventory, detail, actions; **operational panel (agent, queue, stuck, cycle, DNS and health monitors, certificates, readiness, features, guidance); «send customer instructions» and «restore an earlier configuration» now built** | `test_domain_center`, `test_domain_center_operations`, `test_domain_assist_security` | not done | n/a |
| U-05 | Admin access independent of the storefront domain | already separate (admin subdomain) | admission + adoption tests | not done | n/a |

## 3. This branch's own scenario enumeration (NOT the original A–J)

| Letter here | Journey | Automated evidence | Staging | Real provider |
|---|---|---|---|---|
| A | new customer connects a subdomain | pipeline, Pebble end-to-end, Chromium wizard | not done | not done |
| B | customer mistakes in DNS | diagnostics, plan, wizard | not done | n/a |
| C | propagation delay and automatic status | monitor tests, status polling | not done | n/a |
| D | ACME failures | classifier unit tests, failure-injection with real Nginx; rate limits only by controlled classifier tests | **not done** | n/a |
| E | provisioning breaks Nginx | exact-rollback tests (real Nginx) | not done | n/a |
| F | certificate renewal | real Certbot renewal against Pebble; real Nginx renewal under traffic | not done | n/a |
| G | post-activation outage | health state machine, incident accuracy, capacity | not done | n/a |
| H | operator actions (suspend, restore, disconnect, reconnect, restore configuration) | center tests | not done | n/a |
| I | assisted connection | assist, assist security, provider workflow against a local fake | not done | **not done** |
| J | a hand-provisioned domain (the ThermCo pattern) | adoption and flag-matrix tests | not done; **live ThermCo was never accessed** | n/a |

## 4. Acceptance scenarios that remain UNVERIFIED (not covered by any test in this PR, or covered only in isolation)

Stated because the feature touches the public path of every store:

1. **Storefront on a custom host with real TLS in front.** Admission, identity proof and a live-server page are tested; a full catalog, product and search browse through Nginx and a trusted chain on a custom host is not.
2. **Cart, session and CSRF on a custom host.** The default 10,000-test suite runs with dynamic admission OFF (its default). No test posts a cart or checkout form from a dynamically admitted custom host.
3. **Checkout and the payment callback on a custom host.** `payment_callback` URLs are built from the request host (`orders.views`), so a custom host becomes the gateway callback address. Whether the gateway accepts it, and the return flow, is untested here and is a provider matter.
4. **Media and static files.** The edge snippet is operator-owned; media rules for a custom host are only simulated in tests.
5. **Tenant isolation under dynamic admission.** Cross-store admission, revocation across worker processes and cache-free lookups are tested; the full tenant-isolation regression with admission enabled is not.
6. **Recovery.** Last-known-good self-healing of Nginx files and the exact rollback are tested, and the operator restore now exists. A full disaster-recovery rehearsal (database restore with `DomainInfrastructure` state against an edge that kept running, or an edge host rebuilt from the installer) was not run; PR #50's backup sets were not combined with this feature.
7. **Existing customers' domains.** Never touched; the adoption/reconcile tooling is tested, but the first production reconcile is a rollout step.

## 5. Final acceptance corrections (this round): item, code, evidence

| # | Correction | Code | Automated evidence | Remaining |
|---|---|---|---|---|
| 1 | Health monitoring capacity | worker pool, claim leases, fair selection (unhealthy share), suspended exclusion, per-observation timestamps, incident dated from its first bad observation, DNS incident recovery only on a conclusive DNS result, backlog and capacity statements, measured per-domain time | `test_domain_health`, `test_domain_health_capacity` | real probe latency (measured by the first staging runs; the Domain Center shows it) |
| 2 | Domain Center operational data | `operations_overview` + panel; restore and instruction actions; agent `restore` job | `test_domain_center_operations`, `RestoreLastGoodTests`, `RealNginxRestoreTests` | none beyond staging |
| 3 | Final activation | `MANDATORY_STEP_UP_ACTIONS`; `GRANT_REFERENCE_OTP`; `_require_current_owner` | `test_domain_activation_policy` | none beyond staging |
| 4 | Assisted-connection security | `guarded_write`, strict `_evaluate_write`, external-access states, completion evidence, adapter write guard and identity checks | `test_domain_assist_security`, `test_cloudflare_adapter`, PG `AssistedWriteVersusCancellationTests` | real provider |
| 5 | Provider guidance | `domain_provider_guides`, wizard block, chooser, ticket text | `test_domain_provider_guidance` | read the official ParsPack / IranServer / MihanWebHost documentation when reachable; no screenshots exist |
| 6 | Cloudflare readiness | `domain_provider_connection` (unavailable), `provider_verification` + `verify_provider_adapter`, `CLOUDFLARE_VERIFICATION_PROCEDURE.md` | `test_provider_verification`, workflow tests | **a run against an authorized test zone** |
| 7 | Staging readiness | isolated additive trust anchor `RASTISI_PROBE_EXTRA_CA_FILE`; runbook rewritten | `StagingTrustTests`, `ProbeExtraCaTests` | **the runbook has never been executed** |
| 8 | This matrix | | | original directive, report, A–J |
| 9 | Windows preview | `Start-DomainPreview.ps1`, `Set-FakeInternet.ps1`, `prepare_domain_preview`, `RASTISI_SQLITE_PATH` | `test_domain_preview_command`, `SqlitePathTests` | **never executed on Windows; the PowerShell was not even parsed by PowerShell** |
| 10 | Delivery | PR description, runbook | CI | independent review |
