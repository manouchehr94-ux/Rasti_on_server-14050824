# Custom Domain Management Center: Findings, Design and Status

Branch `kiro/custom-domain-management-center`, Draft PR #51. Baseline `main` @ `97080999e5924f80e7bc0f1d8a15a7b959c9202b`.

Evidence vocabulary used below: **code-read** (source inspected), **local-run** (executed in the authoring sandbox, standard library only), **CI** (GitHub Actions on the exact SHA recorded in the PR), **synthetic** (real software against synthetic inputs, no production, no public CA), **not executed**. Nothing here has run against production, a public CA, real DNS, or a real DNS provider.

## Limits of the evidence

* The ThermCo incident report (`.docx`) was not available. D-01..D-08 and U-01..U-05 below are taken from the mission directive and from code. Reconcile them against the report when it is placed in the workspace. The report must not be committed. The names of the original scenarios A–J were later supplied by the owner and are mapped in `ACCEPTANCE_MATRIX.md` section 3; `E2E_SCENARIOS.md` is a different list, numbered N1–N10.
* The authoring sandbox has no PyPI access and no Nginx/OpenSSL, so the Django test suite and the real-Nginx tests run only in CI. Standard-library modules (`netsafe`, the edge agent, the installer, the real-Unix-identity tests, the Cloudflare adapter against its local fake, the DNS diagnostics) were also run locally.
* **Never executed anywhere:** a public CA (Let's Encrypt staging or production), CA rate limits (Pebble does not emulate them), real DNS and propagation, a real DNS provider account (Cloudflare or any other), the production Nginx layout and OS image, Windows.

## Concurrent workstreams (corrected)

Changed-file comparison against open PRs (paths, not confirmed merge conflicts):

| Shared path | Also changed by | Nature of my change |
|---|---|---|
| `shop_core/settings.py` | #40, #17 | additive: 1 middleware entry, 8 settings (all default off or inert) |
| `docs/PROJECT_STATUS.md` | #40, #50, #38 | one section |
| `apps/portal/platform_admin_views.py` | #40 | `domain_set_primary` refuses and audits; the team-login helper accepts a center permission |
| `apps/notifications/{registry,producers}.py`, `services/admin_events.py`, `tests/test_producer_wiring.py` | not compared against open PRs | 5 new event types and their producer chain; one assertion lists the new flag-gated events |

`.github/`, `tools/ci/` and `deploy/` are CI-policy paths: the PR needs an independent review and triggers the release-system rehearsal. Everything there is additive and weakens nothing. No other agent's branch (#40, #43, #38, #39, #47, #50) was touched.

## `CI policy source` startup failure (investigated, not modified)

`CI policy source` (`pull_request_target`) ends in `startup_failure` with **no job started**, on PR #51 and earlier on PR #50. Both PRs were opened by non-owner accounts; runs by the owner account start. It is a repository Actions/approval setting for those accounts, not a workflow content problem, and it is not a required gate: `CI Policy Gate` (in `ci.yml`) passes. The cause was not established beyond that and nothing was changed to work around it.

## Architecture in one page

| Area | Location |
|---|---|
| Domain model, eligibility | `apps/stores/models.py`; **one public eligibility contract** in `apps/stores/resolution.py` (`domain_is_eligible_for_routing`, `exclude_suspended`) used by admission, routing, canonical redirect, IndexNow and notification links |
| Admission | `DynamicHostAdmissionMiddleware` (before `SecurityMiddleware`), `host_admission.py`, `domain_policy.py`; no cache, one indexed query |
| Ownership, readiness, activation | `domain_verification_service.py`; activation only with a single-use `DomainActivationGrant` issued after an OTP consumed for that exact store+domain |
| Network safety | `netsafe.py` (the only boundary for customer-controlled hostnames) |
| Provisioning | `domain_provisioning_service.py` (durable operations, generations, fences, cancel, post-commit publication, late-result sweep), `edge_spool.py`, `deploy/domains/rastisi_domain_agent.py` (root, spool-based, no listener) |
| Trust boundary | request side app-writable (`pending/ cancel/ fence/`), result side agent-write only (`results/` + heartbeat), `processing/` agent-private, spool root root-owned; `install.sh` creates and audits it |
| DNS | `dns_diagnostics.py`, `dns_providers.py`, `dns_client.py`, `domain_monitor_service.py` |
| Customer experience | `domain_customer_plan.py`, `apps/dashboard/services/domain_wizard_service.py`, `settings_domain.html`, in-panel OTP (`domain_activation_flow.py`) |
| Operations | `domain_center_service.py`, `platform_admin_domain_center.py`, health `domain_health_service.py`, assistance `domain_assist_service.py` |
| Providers | `dns_provider_adapters.py` (contract + planner), `cloudflare_adapter.py` (**not registered**) |

## Second review (REVIEW-01..07), batch A

| ID | Finding | Resolution | Evidence |
|---|---|---|---|
| REVIEW-01 | A suspended domain stayed a canonical target; legacy static hosts were inconsistent | One eligibility contract everywhere; suspended dynamic host = 400 (looks unknown), static host = neutral 404; the 301 carries `Cache-Control: private, max-age=300`; the platform fallback stays; a disconnected domain is never auto-restored (`restore` refuses, `reconnect` is explicit and still needs the owner's re-activation) | `test_domain_public_eligibility` (incl. the flag matrix), `test_domain_center`; CI |
| REVIEW-02 | Platform staff could bypass the owner's OTP; a dataclass was "proof" | `ActivationAuthorization` and the `platform_staff` kind are gone. `DomainActivationGrant`: single-use, 10-minute, bound to store/domain/hostname/actor, revocable, consumed only after every check under row locks. Platform admin "set primary" only refuses and audits. | `ActivationGrantTests`, `test_domain_activation_in_context`, PostgreSQL `test_domain_pg_concurrency`; CI |
| REVIEW-03 | A failed reprovision/renewal could leave the site broken | Exact previous config restored byte for byte, reloaded, and an accountable certificate is proven served; otherwise `rollback_unverified` (never success). Disk certificate and served certificate are reported separately. | `ReprovisionAndRollbackTests` (fake runner) and `RealNginxFailureTests` (real Nginx, reload fault injection, continuous traffic, 0 client errors); edge workflow |
| REVIEW-04 | Stale or cancelled work could resurrect a removed domain | Generation per decision, per-host fence, cancel markers checked before every side effect, stale success never applied, late success of a retired domain queues a removal, publication after commit (a crash in between is recovered by lease expiry), the agent (not the application) garbage-collects results | `FencingAndCancellationTests`, `FencingAndPublicationTests`; CI |
| REVIEW-05 | Ambiguous spool ownership; application could forge results | See the trust boundary above. The agent refuses to run on a broken layout. Found and fixed by the tests: a FIFO planted as a job blocked the root agent; a directory planted as a job jammed every cycle; a flooded spool was unbounded (200 per cycle now) | real unprivileged users in `test_install_and_trust_boundary` (edge workflow job `unix-identities`) |
| REVIEW-06 | No reproducible install; ACME never exercised | `deploy/domains/install.sh` (install/upgrade/`--check`/`--rollback`, idempotent, never overwrites the operator's config, never touches other Nginx files, never starts anything unless `--enable`); real systemd service + timer in CI; real Certbot against Pebble (issuance, forced renewal, wrong DNS, no DNS, CA down) | jobs `systemd-install`, `acme-pebble` |
| REVIEW-07 | Flag combinations unverified; adoption might bypass checks | `RolloutMatrixTests` covers dynamic admission on/off x static enforcement on/off x primary/non-primary/adopted/suspended/disconnected; adoption never promotes and never skips ownership or owner authorization; live ThermCo was never touched | `test_domain_public_eligibility`, `test_domain_activation_and_adoption` |

## Network safety

`netsafe.py` is the only boundary for probing customer-controlled hostnames: one resolution, every address must be public, connect to the validated literal, SNI and certificate verified, ports 80/443, redirects reported not followed, bounded sizes and time, fixed error categories. The Cloudflare adapter has its own fixed host and never accepts a customer URL.

## Phase 3: DNS diagnostics and provider registry

19 distinct diagnostic codes with separate customer and operator text; a lookup failure is transient, never a customer error. Provider identification uses **authoritative NS records only** (registrar and DNS host are different questions) and states the **kind of evidence**:

| Provider | NS pattern | Confidence | Evidence |
|---|---|---|---|
| Cloudflare | `*.ns.cloudflare.com` | HIGH | vendor documentation (URL and review date in the registry) |
| ParsPack | `ns1..ns4.parspack.co` | MEDIUM | third-party observation: the names serve unrelated domains in public lookup aggregators (checked 2026-12-09); **not vendor documentation** |
| ParsPack | `rock.parspack.net`, `tundra.parspack.net` | LOW | the project owner's historical report only; no independent public evidence was found; never shown to a customer |
| AWS, Google, Azure, GoDaddy, Namecheap, DigitalOcean | well-known patterns | MEDIUM | not re-verified here; "appears to be" |
| IranServer, MihanWebHost | none shipped | none | no evidence; reported unknown |

A mixed NS set is unknown. No provider-specific guide exists: the wizard shows the generic guide and says so.

## Phase 4: the customer wizard

`domain_wizard_service` (pure presentation over stored data: a page render performs no DNS lookup and no edge access) and `settings_domain.html`: four-step stepper with `aria-current`, a live status region, exact records with copy buttons (accessible names, 44 px targets, keyboard focus ring), one step at a time (the routing record is not asked for before ownership is proven), "update this value" for a wrong record, last and next automatic check, a silent status poll (a GET that reads the database only) that reloads when the state changes, an active domain collapsed, generic guide with an explicit note. U-02 was traced by code reading to two causes (the activate button linked to the owner-portal host and its unrelated chrome; the old OTP verification was session-wide for 15 minutes and replayable across domains); it is fixed in the panel with a shared flow and a consumed, domain-bound step-up. Not reproduced in a browser before the fix (the incident report was unavailable); the Chromium test asserts the fixed behaviour. A failure of the wizard falls back to the previous block.

## Phase 5: operations center

13 counters (definitions in code), filterable paginated inventory with a query count independent of its size, detail page with permission-gated sections, actions (refresh DNS, recheck ownership, provision, retry, reconcile, renew, assign/unassign, suspend/restore, disconnect, reconnect, cancel, escalate, and the assist actions) each requiring a **specific** permission, typed-hostname confirmation for suspend/disconnect, store and platform audit records. Role review: a merchant identity (owner profile or active membership) is never a center operator unless superuser, so a wide group assignment cannot make a merchant a cross-tenant reader; a center-only account reaches no other platform page (GET and POST swept). Not built: "send customer instructions" and "restore an earlier configuration".

## Phase 6: assisted connection

`DomainAssistRequest` / `DomainAssistMessage` (migration 0026). Preference order: delegated access with limited rights, a scoped one-time API token, a guided screen session. Temporary credentials are **not** a method. No credential is collected or stored anywhere: no field exists for one and every free text is screened. The merchant authorizes a scope (the ownership TXT and the A/AAAA/CNAME of the hostname only), valid 72 hours, cancellable at any time; `authorize_change` is the single gate every specialist or adapter write must pass and every refusal is audited. Specialist workflow in the center (assign, start, ask, complete, decline, cancel) with the same permissions as the rest of the center. Tests: `test_domain_assist`, `test_domain_assist_views`.

## Phase 7: provider adapter

`cloudflare_adapter.py`: the official REST API only, fixed host, a scoped token used only in the `Authorization` header and never present in repr, errors, results, pickles or audit, scope gate before any write, only TXT/A/AAAA/CNAME, protected records untouched, DNS-only (no proxy), minimum-change planning, rate limits (provider 429 + `Retry-After`, a local budget), bounded retries (reads only; a write is repeated only when the provider says it did not process it), rollback that refuses to overwrite an independent edit. Verified against a **local fake of the documented API** (25 contract tests, run locally and in CI). **Not registered** (`REGISTRY` is empty): it has never run against a real Cloudflare account because no credentials were available; `PENDING_REAL_VERIFICATION` lists what must be done first.

## Phase 8: monitoring, notifications, scale, end to end

* **Health** (`domain_health_service`, flag `RASTISI_DOMAIN_HEALTH_ENABLED`, default off): verified TLS and the signed identity proof every 15 minutes (5 when unhealthy), authoritative DNS hourly. A change is confirmed after 3 consecutive bad observations (recovery after 2 good), one notice per incident and per 24 hours, one escalation to the platform after an hour, certificate expiry at 14/7/3/1 days per exact certificate, our own resolver failing is inconclusive. It only observes and notifies: it never suspends, disconnects, re-points or provisions. Notices go through the existing inbox engine (5 registered event types, producer chains verified by the existing AST tests). Migration 0027.
* **Scale** (`test_edge_agent_scale`, job `edge-scale`): 10, 100 and 1000 managed domains with continuous traffic; up to 100 provisioned one by one, above that seeded with the agent's own template and one reload, then new domains provisioned on top through the real agent. Measures `nginx -t`, the `nginx -T` conflict scan, reload, memory, per-operation latency, renewals, sampled hosts, traffic errors. Measured figures and what they mean are in `SCALE_PROFILE.md`: 0 client errors at 10/100/1000; a new domain takes about 0.7 s, 0.9 s and 8.5 s at those sizes (the per-operation cost grows with the population: the first thing to revisit before several thousand domains); at 1000 names Nginx warns about `server_names_hash`, and the include example now carries the tuning directives.
* **End to end** (`test_domain_e2e_pebble`): Django services + spool + agent + real Certbot + Pebble + real Nginx proxying to the live application.
* Documents: `E2E_SCENARIOS.md`, `SECURITY_MATRIX.md`, `SCALE_PROFILE.md`, `WINDOWS_PREVIEW.md`.

## Installation and operation

`deploy/domains/README.md` (layout, trust boundary, installer, rollout order, rollback, what each test proves and does not). Rollout order unchanged: application with the feature off -> reconcile and adopt legacy domains -> install the agent against ACME **staging** on a staging host -> enable admission -> only then consider static enforcement.

## Defect closure matrix

Status words: *Implemented* (code present), *Tests written* (CI result for the exact SHA is authoritative and recorded in the PR), *Pending real-world verification*. No row is "closed" without CI, review and owner acceptance.

| Defect | Root cause | Implementation | Tests | Status | Remaining |
|---|---|---|---|---|---|
| D-01 | `ALLOWED_HOSTS` is static | host admission middleware | full stack + cross-process | Implemented, tests written | rollout, owner acceptance |
| D-02 | No provisioning code; manual SSH | agent, spool, provisioning service, installer | unit, real Nginx, real systemd, Pebble, end to end | Implemented, tests written | install on a staging host |
| D-03 | Unvalidated env targets, no IPv6 | `connection_targets` | pipeline preconditions | Implemented | |
| D-04 | Verified custom domain became canonical | one eligibility contract; primary only | eligibility tests | Implemented, tests written | |
| D-05 | No issuance/renewal automation | agent + `schedule_renewals` | real Certbot against Pebble | Implemented, tests written | **a public CA staging run** |
| D-06 | Autocheck off, read-only | monitor, health, notifications | monitor, health, wiring | Implemented, tests written (flags default off) | enable per rollout; real outage drill |
| D-07 | Every DNS error became "not found" | 19 codes | 35 local + CI | Implemented, tests passed | |
| D-08 | A-record intersection only | full target policy, identity proof | diagnostics + identity | Implemented, tests written | |
| U-01 | Customer-heavy steps | monitor + provisioning, minimum plan, assisted connection | plan, wizard, assist | Implemented, tests written | owner acceptance of the wording |
| U-02 | OTP flow left the panel | in-panel flow, domain-bound consumed step-up | Django + Chromium | Implemented, tests written | not reproduced before the fix |
| U-03 | Static guide, no active-domain page | wizard, collapse, generic guide, provider guides as data (`domain_provider_guides.py`), manual provider choice | wizard + Chromium, `test_domain_provider_guidance` | Implemented, tests written | Cloudflare guide is based on official documentation; ParsPack, IranServer and MihanWebHost carry generic steps only (official documentation not readable: HTTP 403 to automated access); no screenshots |
| U-04 | No operator center | center + operations panel + health + assist; `restore_configuration` and `assist_instructions` | center tests, `test_domain_center_operations`, `test_domain_assist_security` | Implemented, tests written | operator-initiated push notifications to customers were not built (instructions are shown inside an active assist conversation) |
| U-05 | Admin tied to the storefront | already separate | admission + adoption | Verified by tests | |
