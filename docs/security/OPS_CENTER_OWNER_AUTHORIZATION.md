# Operations Center — Independent Owner Authorization

Status: **partially implemented in PR #50; not production-enabled.** The standalone verifier, signer service, regression tests, service unit, environment template and transactional installer wiring are present. Django/UI integration and end-to-end acceptance remain pending.

Parent baseline: Package B PR #50, branch `gemini/package-b-verified-backup-sets`, HEAD
`4a7e1dab8abe79e12a7f6994406158e33e31e37a`.

This work closes the explicit gap recorded in
`docs/deployment/OPS_CENTER_BOOTSTRAP.md`: the deployment gate verifies a signed,
host-bound, single-use owner grant, but no production issuer or delivery workflow
currently exists. The existing checkbox and Django approval digest are not an
independent owner-authentication mechanism.

## 1. Decision

Use **WebAuthn user verification** (Windows Hello, a platform passkey, or a roaming
FIDO2 security key) from the Operations Center. The owner performs one explicit
confirmation in the release card and completes the authenticator's user-verification
prompt. There is no per-release SSH command, private-key upload, or manual grant file
handling.

The authenticator's private credential never leaves the authenticator. The
Operations Center's existing SSH-signed grant format remains the gate transport;
a separate signer service issues that signature only after verifying the WebAuthn
assertion.

## 2. Trust boundaries

1. **Django web process**: displays the release summary, requests a challenge, relays
   the browser assertion, and records the existing approval/audit/job records. It
   never receives or reads either signing private key.
2. **Owner signer service**: a small, separately supervised service running as the
   dedicated non-login account `rastisi-owner-signer`, not as `rastisi`,
   `rastisi-ops`, or `rastisi-deploy`. It validates WebAuthn assertions and signs
   the exact grant with its service-only SSH signing key.
3. **Owner authenticator**: holds the owner's WebAuthn private credential. Only its
   public credential record is provisioned to the signer service.
4. **Deployment gate**: continues to verify the SSH signature, signer trust,
   repository, machine identity, exact run ID, operation, release ID, source/target
   SHAs, artifact digest, CI run, migration level and exact backup evidence while
   holding the existing deployment lock. It consumes the grant once in the
   deploy-owned ledger.

The signer's SSH key is a *service issuer key*, not the owner's credential. It is
readable only by the signer service. Its public key is provisioned in the
root-controlled `/etc/rastisi/owner_release_allowed_signers`. The signer's
credential database and pending challenge state are outside Django and outside the
worker's writable directories.

## 3. Request protocol

The browser uses the WebAuthn API; the application communicates with the signer
over a permission-restricted Unix-domain socket. The signer does not expose a
general-purpose TCP listener.

### Begin

Django first re-evaluates the live release gates. If backup evidence is missing or
stale, it queues the existing verified backup/restore job and does not request
authorization yet.

When all prerequisites pass, Django constructs the exact operation intent:
- operation (`activate` or `rollback`);
- exact staged release ID;
- current/source SHA and requested target SHA;
- artifact SHA-256;
- authoritative CI run ID and migration level (activation);
- verified backup-set ID, manifest SHA-256 and evidence SHA-256 (activation);
- a fresh single-use run ID and a short expiry.

The signer adds its local machine ID and authoritative issue/expiry timestamps,
canonicalizes the payload, creates a random challenge bound to that payload, and
returns only the challenge, RP ID, timeout, and allowed credential IDs.

### Complete

The browser calls `navigator.credentials.get()` with
`userVerification: "required"` and posts the assertion to the authenticated,
CSRF-protected completion endpoint.

The signer verifies:
- one pending, unexpired, unconsumed challenge;
- exact credential ID and registered public key;
- `clientDataJSON.type == "webauthn.get"`;
- exact configured HTTPS origin and RP ID hash;
- user-presence and user-verification flags;
- the signature over authenticator data plus the client-data hash;
- a valid, non-regressing authenticator counter when the authenticator supplies one;
- exact challenge-to-payload binding.

Only then does it create the existing SSH-signed grant envelope at
`/var/lib/rastisi-owner-grants/<run_id>.json`, with ownership and permissions
that let the deploy gate read it but do not let the web process or worker replace
the trusted signer key or alter a valid signature. The gate independently verifies
the grant again immediately before mutation.

Django then re-evaluates the gates and compares every signed field to the current
candidate and backup binding before it creates the immutable approval record and
queues activation. The worker must use the exact signed run ID; it must not generate
a replacement ID. Rollback uses the same ceremony and binds the exact current and
target releases.

## 4. Enrollment and recovery

Enrollment is a one-time, operator-controlled bootstrap operation:
- generate a short-lived, single-use enrollment code on the server as root;
- enroll the owner's authenticator through the trusted HTTPS origin with user
  verification required;
- store the credential ID, public key, and counter in signer-owned state;
- revoke the enrollment code immediately after success;
- verify that no web or worker account can modify the credential store.

Credential replacement/recovery requires a separate root-authorized recovery
procedure and must be audited. A Django superuser or database writer must not be
able to add, replace, or remove a trusted owner credential.

The configured origin and RP ID must be explicit deployment settings, not inferred
from an untrusted request Host header. Production must fail closed if either is
missing or mismatched.

## 5. UI and execution behavior

- Production mode with gate transport: the checkbox-only approval path is disabled.
  The only authorization path is the WebAuthn ceremony.
- Local preview: existing synthetic flows may remain for UI/regression tests, but
  preview credentials and grants must never be accepted by production.
- The release card shows the exact target/source SHAs, CI run, artifact digest,
  migration level, backup set and expected interruption before the owner confirms.
- A missing signer, missing credential, invalid assertion, stale challenge, changed
  candidate, changed CI run, changed backup evidence, replay, or signer outage
  blocks the operation and creates an auditable result. It never silently falls back
  to a checkbox, Django HMAC, SSH command entered by the owner, or direct deployment.
- No production worker is enabled until enrollment, positive and negative permission
  probes, and the complete acceptance suite pass.

## 6. Required security tests

At minimum:
- valid assertion issues one grant and the real gate accepts it;
- wrong credential, invalid signature, altered payload, wrong origin, wrong RP ID,
  missing user verification, and invalid client-data type are refused;
- expired, unknown, consumed, and replayed challenges are refused;
- authenticator counter rollback is refused when counters are supported;
- challenge cannot be reused for a different candidate, operation, host, CI run,
  artifact or backup evidence;
- a changed live candidate or backup between challenge and completion blocks
  approval/queueing;
- the signer service key, credential store and pending state are not writable by
  Django or the worker;
- the grant directory is not writable by Django or the worker, and the deploy gate
  can read only the required grant files;
- missing signer service or missing trusted public key fails closed;
- activation and rollback use the exact signed run ID across worker restart/recovery;
- local preview tests cannot create production-valid grants;
- existing seven release gates, backup/restore policy, migration guards, incident
  checks, rollback compatibility and tenant/storefront behavior remain unchanged.

## 7. Implementation order

1. **Source implemented:** the standalone WebAuthn verifier and signer service are present, with focused tests. GitHub CI has not yet executed these newly added tests.
2. **Installer source implemented:** the separate signer account is checked; the signer state directory, service unit and relying-party env template are installed transactionally. The unit is not enabled or started. The root-only `provision` command creates the signer service key, root-controlled trusted public key and isolated grant directory. Account provisioning and real-host acceptance remain pending.
3. Add the Django socket client and authenticated begin/complete endpoints.
4. Connect activation and rollback to the exact signed run IDs; remove the checkbox-only production authorization route while preserving preview tests.
5. Add browser WebAuthn code and clear enrollment/recovery UI.
6. Extend the production bootstrap/preflight to verify service identity, socket
   permissions, signer trust, credential enrollment, and negative access probes.
7. Run all existing CI tiers plus the new signer/gate integration tests. Then perform
   staged-host acceptance without touching live release state. Production enablement
   remains a separate explicit owner decision.

## 8. Non-goals and invariants

- No redesign or replacement of the existing RastiSi release engine.
- No restart of Django or any production service as part of this implementation.
- No production install, release, rollback, timer activation, backup deletion, or
  change to the current active release.
- No owner private key, WebAuthn private credential, or service signing key in
  Django, the worker, a database, chat, or CI artifacts.
- No weakening or bypass of existing security, CI, backup, restore, migration,
  tenant-isolation, or rollback checks.
