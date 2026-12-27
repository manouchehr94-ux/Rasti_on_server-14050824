# Iranian DNS Provider Capability Matrix (F02)

Last verified: 2026-12-25 (authoritative public documentation check; no live provider credentials or customer zones touched).

## Policy
- **Fail-closed runtime**: Automatic provider API mutations are disabled by default (`REQUEST_ADAPTERS = {}`, `VERIFICATION_RECORDS = {}`).
- **No fabricated automation**: A provider is never advertised as supporting automated API writes unless it has an official zone-scoped DNS records API, a verified adapter, and live verification evidence against a dedicated non-production zone.
- **Customer fallback for unsupported/unverified providers**: All unsupported or unverified providers automatically route to the **Guided Manual Connection** (copyable exact DNS records, provider-specific plain-Persian step guide, automated verification & SSL provisioning) or **Assisted Connection** (support ticket / operator assistance without exposing Nginx, Certbot, or SSH details to merchants).

## Provider Matrix

| Provider | Authoritative Documentation Checked | Public Zone-Scoped DNS Records API | Current RastiSi Mode | Customer Experience |
| --- | --- | --- | --- | --- |
| **Cloudflare** | Official Cloudflare DNS Records API v4 (zone-scoped token `Zone:DNS:Edit` / `Zone:DNS:Read`) | Yes (adapter implemented & verified against simulated HTTP API; live verification **EXTERNALLY BLOCKED** pending dedicated test zone & scoped token) | Disabled at runtime until live verification record is registered (`RASTISI_DOMAIN_PROVIDER_RUNTIME`) | Guided manual + assisted; ready for runtime enablement once live-verified |
| **ParsPack** | [ParsPack API Reference](https://docs.parspack.com/reference/api/instructions/) (documents Cloud Server / VM endpoints under `my.parspack.com/cserver/api/v1/vms`; no documented public zone-scoped DNS records API). Observed NS pattern: `ns1..ns4.parspack.co` | **Not documented / Unsupported** | Guided Manual & Assisted only | Automatic NS detection (where observable) -> guided manual records with copy buttons + support/operator assistance |
| **IranServer** | [IranServer API Portal](https://www.iranserver.com/api/) explicitly lists CDN/DNS/Security API as **"در حال توسعه..." (Under Development)**; manual panel guide at [IranServer DNS Settings Docs](https://docs.iranserver.com/iranserver-domain/domain-management/dns-settings/) | **Under Development / Unsupported** | Guided Manual & Assisted only | Guided manual records following IranServer DNS panel steps + support/operator assistance |
| **MihanWebHost** | No documented public zone-scoped DNS records API found; shared-hosting NS pattern `ns<N>.mihanwebhost.com` observed in public DNS records | **Not documented / Unsupported** | Guided Manual & Assisted only | Guided manual records with copy buttons + support/operator assistance |
| **ArvanCloud** | [ArvanCloud DNS Help Center](https://www.arvancloud.ir/help/en/cat/cdn/dns-setting/) (candidate for future adapter evaluation; no live-verified RastiSi adapter yet) | Future candidate (unverified in RastiSi) | Guided Manual & Assisted only | Guided manual records with copy buttons + support/operator assistance |
