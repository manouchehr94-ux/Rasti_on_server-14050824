# User access management — isolated development candidate

This is an additive security change on the RastiSi platform and merchant
administration panels. Production deployment and merge are not authorized.
Base: `366f705857f031ecf91f0e01ea071b800a8b1830`.

## Authority and identities

- Merchant identity remains Django User + active, tenant-scoped StoreMembership.
  An explicit `permission_snapshot` (including an empty list) overrides the
  legacy role. Null preserves the historical role. Owner-only permissions are
  not assignable. The platform owner remains a separate superuser identity.
- Merchant owners select coarse business permissions and can optionally set
  independent read/write operations per route. A nullable `operation_snapshot`
  preserves the reviewed historical route behavior for existing roles; an
  explicit list is an allowlist. Stable aliases share a canonical operation.
  Unclassified routes fail closed and CI checks the complete route inventory.
- Role templates are copy-on-assignment. Store presets are store-scoped;
  platform presets are global to the platform owner. Editing a preset does
  not silently change existing member grants.
- Staff provisioning is separately grantable. Delegates can register new
  identities only, with the subset of their own business and operation
  permissions, cannot delegate provisioning onward, and cannot alter any
  existing identity's credentials. Owner-level rights are never assignable.
- New merchant users use the existing verified-mobile OTP flow and must set
  a personal password at first privileged access. Existing shared identities
  are never forced to change credentials by another store owner.
- Platform team accounts are dedicated non-superuser identities. Temporary
  credentials are generated securely, returned once, never cached or audited,
  and require first-password setup. Platform owner can disable accounts,
  reset a dedicated platform user's password and revoke their sessions.
- Users can change their own password and revoke other tracked sessions.
  Session tracking stores only a SHA-256 digest, never the raw credential, and
  uses an opaque UUID for the revoke action. Password changes invalidate all
  other Django sessions, including pre-rollout sessions. Existing sessions
  appear in the management list once they visit an admin panel.
- Authorization is checked again on the server for every request. Hiding a
  navigation element is not an authorization control. Existing tenant,
  entitlement, OTP, payment and release-safety checks stay in effect.

## Operation registry

Merchant: `apps/dashboard/operation_registry.py` holds the frozen baseline
and explicit additions, with separate read/write operation keys. Coarse
permissions remain in `apps/stores/authorization.py`. New route names MUST
be registered in `NEW_ROUTES` with prerequisite(s), method class, canonical
identifier and owner-only policy. New operations do not appear in old saved
snapshots. Old roles do not implicitly gain new routes. Define semantic
permission keys when a route changes several independently controllable
things. Explicitly enforce them before side effects (including indirect
changes, aliases, imports and bulk operations).

Product prices/discount, status/publication, stock and variant purchase cost
have additional semantic controls. Combined imports and bulk variant writes
require every relevant privilege rather than silently ignoring changes.
The import intent check also prevents importing a product update when the
member lacks product edit, including for jobs previously uploaded by another
member. Cost-containing export/source/error files are denied if the member
lacks cost access. Storefront live publishing and editable settings sections
have separate controls.

Platform: `apps/portal/platform_access.py` is the route/method allowlist;
personal routes and consciously restricted owner routes are explicit. A managed
team profile cannot fall through to Django Admin or the specialized legacy
permission systems. Domain, notification, ordinary operational-monitoring
and finance-review paths have a secondary explicit capability where relevant.
Multi-action endpoints such as domain-center actions and payment decisions
require their own action key. Legacy specialized staff retain their existing
authorization path, not the managed-team grants.

Do not delegate independent security/owner operations (support impersonation,
credential and infrastructure configuration, platform master mutation,
backup restore, release staging/activation/rollback, owner authentication or
Django admin). Those retain existing owner/operational authorization and
authentication requirements. The access picker must not present an impossible
grant. New functionality is not implicitly available because its module
already has a broad permission.

## Migration and rollback

Additive migrations: stores 0036 (coarse snapshot and password marker), 0037
(operation snapshot and preset operations), 0038 (hashed session records),
portal 0021 (platform team profile), 0022 (platform access preset), 0023 (session epoch).
No existing credential or legacy member row is rewritten. Do not roll back
to application code that ignores saved allowlists while customized members
are active. Before rollback, explicitly disable/revoke affected accounts and
follow the repository migration/rollback rehearsal process. Never silently
fall back to broad legacy roles.

## Verification gates

Checkpoint `6220db4fb4ec58c7b537f0991a18f40c48e2603d`: 19 targeted tests
passing in SQLite and PostgreSQL 16.2, including route coverage, first-login
password setup, session revoke, platform provisioning and per-route denial.
Subsequent changes require newly executed tests on their exact source tree.
Explicit Chromium smoke script: `tools/access_qa/browser_smoke.py` (uses
an isolated test database and a supplied local Chromium executable).
Full GitHub CI and review, production-compatible PostgreSQL/Redis config,
migration upgrade and rollback policy, user acceptance and release approval
remain separate gates. Never present a partially run suite as complete.

Existing dedicated legacy platform staff appear separately and are not
silently converted. An owner can explicitly adopt such a user after selecting
the new grants and confirming, preserving the password while terminating
prior administrative sessions. Managed profiles remain incompatible with
merchant identities. The session generation check also prevents a suspended
account's pre-suspension login from becoming valid again after reactivation.

Multi-action endpoints have a second, explicit sub-action registry. Individual
bulk transitions, campaign confirmation, article publication and R4 commands
can be removed without removing unrelated actions on the same endpoint.
R4 batch authorization checks every constituent command; an allowed batch
does not grant permission to an otherwise forbidden action. New commands
must be registered with a stable ID, business grant, display label and tests;
existing custom snapshots do not automatically receive new grants.
The product-add GET is classified as a write because it creates a draft.
Platform multi-action pages use distinct action identifiers in addition to
the route and service-capability requirements.
