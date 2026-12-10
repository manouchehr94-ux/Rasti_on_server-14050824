# Custom domains: security matrix

Each row: the threat, the control in the code, and the test that fails if the control is removed. "CI" means the exact SHA recorded in the PR. Rows marked *not executed* have a control that has only been code-read.

| Threat | Control | Test |
|---|---|---|
| SSRF / DNS rebinding through a customer hostname | one boundary `netsafe`: resolve once, every address public, connect to the validated literal, SNI + certificate verified, ports 80/443, no redirects followed, fixed error categories | `test_netsafe` (local + CI) |
| Host-header injection / unknown Host reaching tenant code | `DynamicHostAdmissionMiddleware` before `SecurityMiddleware`; unknown or ineligible dynamic host = 400 (indistinguishable from unknown), static ineligible = neutral 404; `X-Forwarded-Host` untrusted | `test_dynamic_host_admission` |
| One shop taking over another's hostname | unique hostname; ownership proof; takeover refused | `test_domain_panel_actions`, `test_domain_activation_and_adoption` |
| Activation without the owner | single-use `DomainActivationGrant` bound to store, domain, hostname and actor, issued only after an OTP consumed for that exact target; platform staff and scheduled code cannot issue one; the platform-admin "set primary" only refuses and audits | `ActivationGrantTests`, `test_domain_activation_in_context`, `test_domain_pg_concurrency` (PostgreSQL) |
| Replay of one OTP for another domain | the verified step-up is consumed; a fresh challenge per domain | `test_one_otp_activates_exactly_one_domain...` |
| A suspended domain still serving, redirected to, or listed | one eligibility contract used by admission, routing, canonical redirect, IndexNow and notification links; 301 carries `Cache-Control: private, max-age=300` | `test_domain_public_eligibility` |
| Privilege escalation into the cross-tenant center | specific permissions per action; role setup only adds; a merchant identity (owner profile or active membership) is never an operator unless superuser; a center-only account reaches no other platform page (GET and POST) | `test_domain_center.PermissionTests` |
| Command injection through a hostname | validated canonical ASCII only, fixed templates and argument vectors, no shell, platform namespace refused | `test_edge_agent` (validation, source safety) |
| Application forging a result or agent health | `results/` and the heartbeat are agent-write only; spool root root-owned; the agent refuses to run on a broken layout (`insecure_spool`) | `test_install_and_trust_boundary` (**real unprivileged users**, kernel EACCES/EPERM), job `systemd-install` |
| Hostile spool entries: symlink, FIFO, directory, oversize, injection, races | open with `O_NOFOLLOW|O_NONBLOCK`, regular file only, 4 KiB cap, owner check, name = op_id, directory-fd claims, 200 jobs per cycle, hostile entries removed or quarantined | `test_hostile_pending_entries...`, `test_a_race_against_the_agent...`, `test_edge_agent.SpoolTrustBoundaryTests` |
| Stale or cancelled work undoing a newer decision | generation counter, per-host fence, cancel markers checked before every side effect; stale success not applied; late success of a retired domain queues a removal | `test_edge_agent.FencingAndCancellationTests`, `FencingAndPublicationTests` |
| Private key exposure | keys never leave the certificate store; results carry fingerprints only; installer does not open `/etc/letsencrypt` to the application group | `test_the_application_cannot_read_private_keys...`, `test_results_never_contain_secrets...` |
| Failed renewal breaking a working site | exact restore of the previous config, served-certificate proof, certificate material preserved | `RealNginxFailureTests` (real Nginx) |
| Credentials collected from merchants | no field exists for them; every free text is screened; temporary credentials are not a method | `test_domain_assist.NoCredentialsTests` |
| Provider token leaking or exceeding scope | token only in the `Authorization` header; never in repr, errors, results, pickles or audit; every write passes the scope gate; only TXT/A/AAAA/CNAME; protected records never touched; revocation forgets the token | `test_cloudflare_adapter` (contract, local fake API) |
| Brute force / hammering | rate limits on checks and assist requests; local request budget in the adapter; manual DNS recheck interval; bounded polling in the page | `test_domain_panel_actions`, `test_cloudflare_adapter` |
| XSS / injection into panel pages | Django auto-escaping for every message and record; no `|safe` in the wizard; copy buttons use `data-copy` attributes | `test_domain_wizard` page tests, browser tests |
| Information disclosure in notices | notices carry status and host name only, no address, token or stack trace; audit stores types and statuses, never message text | `test_domain_health`, `NoCredentialsTests.test_audit_trails...` |
| Supply chain of the ACME test environment | Pebble binaries verified by SHA-256 and the source tag by commit; Certbot pinned; CI-only | workflow `acme-pebble` |
| Rate-limit exhaustion of the CA account | local issuance budget; retry hints; backoff | `test_edge_agent` |

**Not executed anywhere:** a penetration test; CA rate-limit behaviour at a public CA; behaviour against a real DNS provider; the production Nginx layout and OS image.
