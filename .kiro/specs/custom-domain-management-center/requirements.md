# Requirements: Custom Domain Management Center

Source: master engineering directive (8 phases). Defect IDs D-01..D-08, U-01..U-05 come from the ThermCo incident report, which was not available to the agent; wording below is from the directive.

| ID | Requirement | Phase |
|---|---|---|
| R1 / D-01 | New authorized domains work without a Django restart; fail-closed host admission | 1 |
| R2 / D-04 | Verification alone never changes the public canonical URL | 1 |
| R3 / U-05 | Admin access is independent of storefront domains | 1 |
| R4 / D-02, D-03 | Automated, validated provisioning and central target config | 2 |
| R5 / D-05 | Automated certificate issuance, renewal and served-cert verification | 2 |
| R6 / D-07, D-08 | Accurate DNS classification; full target verification; SSRF-safe probes | 3 |
| R7 / U-01, U-02, U-03 | Minimal customer steps, correct OTP context, active-domain presentation | 4 |
| R8 / U-04 | Platform Domain Management Center with permissions and audit | 5 |
| R9 | Assisted connection with scoped, time-limited authorization | 6 |
| R10 | Provider adapter contract with explicit capabilities | 7 |
| R11 / D-06 | Continuous health monitoring, alerting, end-to-end acceptance | 8 |
