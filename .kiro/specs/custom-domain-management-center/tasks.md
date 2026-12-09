# Tasks

Status values: Not started, Investigating, Implementing, Implemented, Targeted tests passed, CI verified, Independently reviewed, Awaiting owner acceptance, Accepted, Externally blocked.

| Task | Status | Evidence |
|---|---|---|
| Investigation and plan doc | Implemented | `docs/domains/CUSTOM_DOMAIN_IMPLEMENTATION_PLAN.md`; incident .docx unavailable |
| P1 dynamic host admission (middleware, service, signals, settings) | Implemented | tests in `apps/stores/tests/test_dynamic_host_admission.py`; not yet run (no PyPI in sandbox) |
| P1 safe canonical URL selection | Implemented | same test file |
| P1 adoption of manually configured domains (ThermCo pattern) | Not started | needs reconcile command |
| P2 provisioning agent, Nginx, ACME, renewal | Not started | |
| P3 DNS discovery, diagnostics, SSRF-safe probes | Not started | |
| P4 wizard, provider guides, OTP flow fix | Not started | OTP defect not yet reproduced |
| P5 platform center, permissions, audit | Not started | |
| P6 assisted connection | Not started | |
| P7 provider adapters | Not started | |
| P8 monitoring, security matrix, load, acceptance scenarios | Not started | |
