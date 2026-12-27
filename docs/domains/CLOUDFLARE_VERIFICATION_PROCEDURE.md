# Cloudflare adapter: verification against an isolated real test zone

**Status today: not executed.** The adapter (`cloudflare_adapter.py`) and the guarded workflow that connects it to the assisted-connection architecture (`domain_provider_connection.py`) are implemented and tested against a LOCAL FAKE of Cloudflare's API only. No Cloudflare account, token or zone has been used. Therefore the adapter is **not registered**, no customer can see automated connection, and `automation_status("cloudflare")` reports `not_registered`. This document is the procedure whose recorded success is the precondition for registering it.

## What the verification proves, and what it cannot

It proves, against the real service and a zone created only for this purpose: the token is accepted and scoped as expected; the zone lookup finds exactly the test zone; records are created, read back (including TXT quoting), updated in place and deleted; an independent edit made between planning and applying is never overwritten; protected record types and any name outside the two test names are refused locally without a request; everything the run created is removed and every record that existed before is unchanged.

It does **not** prove: behaviour on a large production zone, provider-side revocation of the token (the account owner does that), rate limits beyond what the documented response headers say (the run sends a few dozen requests and never tries to hit a limit), or the behaviour of any other provider.

## Prerequisites (the owner's, outside this repository)

1. A Cloudflare account and a **zone created only for this verification** (any inexpensive domain not used for anything else). It must hold only a handful of records; the run refuses a zone with more than 50 (`--max-existing-records`).
2. A **zone-scoped API token** with `Zone > DNS > Edit` and `Zone > Zone > Read` (the adapter looks the zone up by name) for that one zone, nothing else. Create it for this run and delete it afterwards.
3. A machine with the project's Python environment (a development machine is fine). The token never goes into the repository, a command line or a log.

## Run

```
# PowerShell
$env:CLOUDFLARE_TEST_TOKEN = "<the zone-scoped token>"
python manage.py verify_provider_adapter cloudflare --zone rastisi-test.example --i-confirm-this-is-an-isolated-test-zone --dry-run
python manage.py verify_provider_adapter cloudflare --zone rastisi-test.example --i-confirm-this-is-an-isolated-test-zone --output cloudflare-evidence.json
Remove-Item Env:CLOUDFLARE_TEST_TOKEN
```

The first command only reads (token status, zone visibility, record count). The second runs the whole procedure. The token is read from the environment only; the command has no `--token` argument by design. Exit status 0 means every check passed.

## The checks (all are in the printed evidence)

`token_is_active`, `zone_is_the_one_named_and_visible_to_the_token`, `zone_is_small_enough_to_be_an_isolated_test_zone`, `plan_creates_exactly_the_two_test_records`, `apply_plan_completes`, `created_records_read_back_with_the_values_written`, `second_plan_is_empty_idempotent`, `update_in_place_keeps_the_record_id`, `independent_edit_is_not_overwritten`, `protected_MX_is_refused`, `protected_TXT_is_refused`, `protected_NS_is_refused`, `write_outside_the_test_names_is_refused`, `everything_created_by_this_run_was_removed_or_reported`, `records_that_existed_before_are_unchanged`. Only `adapter-test.<zone>` and `_rastisi-adapter-test.<zone>` are ever written, only TXT (`rastisi-adapter-test=` values) and A (documentation block `203.0.113.0/24`).

## After a successful run

1. Attach `cloudflare-evidence.json` (it contains no credential) to the pull request; delete the token in the Cloudflare dashboard.
2. A reviewer other than the author reads the evidence and the diff of the registration.
3. Registration is a reviewed code change, never a setting:
   ```python
   register_adapter("cloudflare", CloudflareAdapter, {
       "provider": "cloudflare", "verified_on": "<YYYY-MM-DD>", "zone": "<the test zone>",
       "reviewer": "<name>", "evidence_reference": "<PR comment or document id>"})
   ```
   `register_adapter` refuses an incomplete record. Only then does `automation_status` report `available`.

## What stays true even after registration

* Customers do not get a self-service token form: a specialist uses the workflow inside a customer-opened, customer-scoped, expiring request. The specialist must be the request's assigned specialist (or a supervisor), the zone must equal the zone the customer approved, only TXT/A/AAAA/CNAME records of the exact approved names with the exact expected values are written, a delete is only of a record the same request created, and the request row is locked for the duration of each write (a cancellation lands before a write starts or after it finishes).
* The credential is held in memory for the call and discarded afterwards. The customer's external access (the token or user they created) is marked **«revocation required»** when the request closes and is shown as revoked only when the customer states they removed it; RastiSi cannot see inside their Cloudflare account.
* Partial failures are reported exactly (applied / not applied); a rollback removes only what the same run created and never a record that changed independently since.

## Reproducing the contract tests without credentials

`python manage.py test apps.stores.tests.test_cloudflare_adapter apps.stores.tests.test_provider_verification apps.stores.tests.test_domain_assist_security` (also run in CI) executes everything above against the local fake: minimal-change planning, protected records, authorization, partial failure and rollback, credential handling, fail-closed behaviour of an adapter without a guard, identity checks before update and delete.


## F02 Production Runtime Registration Boundary (PR #51 Final)

- `apps/stores/apps.py` (`StoresConfig.ready()`) calls `domain_provider_connection.configure_runtime_providers_from_settings()` using `settings.RASTISI_DOMAIN_PROVIDER_RUNTIME`.
- **Fail-closed default**: When unconfigured or disabled, `REQUEST_ADAPTERS` and `VERIFICATION_RECORDS` remain empty (`{}`).
- **Strict activation gates**: Runtime registration rejects unknown adapters, dry-run or non-live verification records, version mismatches against `CloudflareAdapter.ADAPTER_VERSION`, missing request-bound credential resolvers, or any global/account-wide token configuration (`allow_global_token` / `account_wide=True` are always refused).
- **Hardened request-bound credential store (`ScopedCredentialStore`)**: Enforces private POSIX ownership (current UID or root) and permissions (`0700`/`0600`, no group/other bits, no symlinks) on both directory and per-request files outside DB/repo; requires bounded TTL (`<= 72h`), controlled issuance metadata (`issued_by`, optional `allowed_issuers`), provider-verified scope metadata (`scope_verified_via == "provider_api_verify"`, `scope_verified_at`, `scope_verified_by`, explicit least-privilege `token_permissions`, optional live `scope_verifier` hook — never treating self-declared `account_wide=False` alone as proof); atomic `0600` revocation scrubbing token bytes from disk; runtime setting standardized as `settings.RASTISI_DOMAIN_PROVIDER_RUNTIME`.
- **Current status**: **EXTERNALLY BLOCKED** for live Cloudflare verification (requires a dedicated non-production test domain/zone and a zone-scoped least-privilege Cloudflare API token).
