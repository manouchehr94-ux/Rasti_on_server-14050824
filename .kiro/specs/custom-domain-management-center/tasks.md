# Tasks

Status values: Not started, Investigating, Implementing, Implemented, Targeted tests passed, CI verified, Independently reviewed, Awaiting owner acceptance, Accepted, Externally blocked.
"Targeted tests passed" is used only for tests that actually ran; Django tests run in CI only (the authoring sandbox cannot install Django).

| Task | Status | Evidence |
|---|---|---|
| Investigation and plan | Implemented | `docs/domains/CUSTOM_DOMAIN_IMPLEMENTATION_PLAN.md`; incident report unavailable |
| P1 admission, serving modes, canonical URL | Implemented | CI #273 passed the first version; corrected version awaiting CI |
| P1-R01..R08 review corrections | Implemented | plan doc table; CI pending |
| P1 legacy reconcile/adopt | Implemented | `reconcile_custom_domains`; CI pending |
| Network safety boundary (`netsafe`) | Targeted tests passed (stdlib, local) | 15 run locally, 4 TLS tests need openssl (CI) |
| P2 targets, models, services, agent, Nginx, certificates, renewal | Implemented | agent unit tests ran locally (43); CI pending for the rest |
| P2 real-Nginx integration | Implemented | workflow `domain-edge-integration.yml`; not run locally (no nginx/openssl) |
| P2 real ACME against staging CA | Externally blocked | needs a staging server and owner authorization |
| P3 DNS discovery, classification, propagation monitor | Not started | |
| P4 wizard, provider guides, OTP flow | Not started | U-02 not yet reproduced |
| P5 platform center, permissions, audit UI | Not started | |
| P6 assisted connection | Not started | |
| P7 provider adapters | Not started | no provider credentials available |
| P8 monitoring, alerts, security matrix, scale, acceptance | Not started | |
