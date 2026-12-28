# ساخت بسته انتشار ویژه در GitHub (بدون آپلود از لپ‌تاپ)

This is the preparation-only alternative to the existing draft-asset input
described in [OFFLINE_REVIEW_RELEASE.md](OFFLINE_REVIEW_RELEASE.md). It does not
change the online release workflow, installed engine, database, or approval
contract. The ordinary online path remains for NONE/ADDITIVE. REVIEW/DESTRUCTIVE
remain offline maintenance only. Neither passing CI nor downloading this package
is authorization to stage, migrate, activate, or reopen Production.

## 1. Dispatch the reviewed workflow on main

Read the exact active SHA from the server's canonical active.json/status and
the latest reviewed main SHA from GitHub. Both must be full commit IDs. Dispatch
[offline-cloud-candidate.yml](../../.github/workflows/offline-cloud-candidate.yml)
on main with `sha` and `from_sha`. Example (no local archive or upload):

```powershell
gh workflow run offline-cloud-candidate.yml --repo OWNER/REPO --ref main `
    -f "sha=$target" -f "from_sha=$source"
```

Record the exact run ID. The workflow refuses non-main dispatch, a SHA other
than the workflow checkout, a source not ancestral to the target, and online
migration levels. It generates an immutable production export, a hash-pinned
offline wheelhouse, the migration report and manifest using the existing
builder; independently verifies the same package using the existing exact
artifact verifier; and executes full reusable CI with mandatory release
rehearsal against the verified dependencies. No deployment job, production
credentials, database, media, or GitHub Releases write access is used.

Wait for the whole run, including required migration, rehearsal and CI Policy
Gate jobs, to succeed. The tarball and candidate record are stored together as
an Actions artifact named `offline-cloud-release-<target>-<attempt>`. A failed
run is not usable. If rerunning, rerun **all** jobs, not failed jobs only:
records/artifacts from an earlier attempt are deliberately refused. Artifacts
expire after 30 days; repeat the full build+CI if expired. Never mix outcomes
or bytes from different attempts.

## 2. Fetch directly on the deployment host (preparation only)

Use the standalone reviewed
`deploy/release/fetch_offline_cloud_candidate.py` from the exact merged commit.
The small script can be transferred as text from the independently reviewed
checkout; verify its SHA256 against that checkout before use. It does not
need installation into the release engine. Run as the RastiSi application
account with the existing **read-only** GitHub Actions/Contents credential
in its environment; do not copy any token into the shell command, logs or chat.
For the named RastiSi host, the existing owner-controlled environment file
is `/etc/rastisi/ops-center.env`; confirm it is scoped to this repository.
An example using root's existing systemd environment-file mechanism (replace
placeholders with independently checked IDs/paths):

```bash
systemd-run --wait --pipe --collect \
  --property=User=rastisi \
  --property=EnvironmentFile=/etc/rastisi/ops-center.env \
  /usr/bin/python3 /PATH/TO/REVIEWED/fetch_offline_cloud_candidate.py fetch \
  --repo OWNER/REPO --run-id RUN_ID --from-sha SOURCE_SHA --sha TARGET_SHA \
  --output /var/tmp/rastisi-offline-cloud-RUN_ID
```

This command only downloads into a fresh output directory (must not exist);
it does not touch the live deployment layout. The helper requires a successful
main workflow dispatch matching the requested repository, run, attempt and
target; accepts only the exact static workflow name or the exact run-name containing
that same target SHA (the live API can report either), while requiring the exact
workflow path and display title; checks the required CI jobs, artifact ID,
expiry, SHA256 of the GitHub
ZIP and of the exact tarball, and the record/manifest binding. It rechecks
active SHA and main before returning, does not overwrite previous downloads,
and does not forward the API credential to artifact storage. If anything
differs, stop. The resulting `candidate.json` contains the exact CI reference
and manifest, lock, tree and archive digests. It is not owner approval.

## 3. Continue the existing offline procedure

Independently verify the downloaded evidence and the active deployment status.
Follow [OFFLINE_REVIEW_RELEASE.md](OFFLINE_REVIEW_RELEASE.md) and
[OPS_CENTER_BOOTSTRAP.md](OPS_CENTER_BOOTSTRAP.md): install the separately
reviewed matching tooling when necessary, use the normal stage command, audit
all writers, establish a persistent maintenance fence, create a fresh verified
recovery point/isolated restore, obtain the exact separate owner approval,
execute the controlled migration and activation, reconcile domain/payment/media
evidence, obtain independent approval to reopen. No changes were made to these
gates by the cloud candidate workflow. In particular, do not use code-only
rollback for REVIEW or DESTRUCTIVE.

This removes the **laptop upload**; server download of the one verified software
package is still needed. The package never contains runtime customer data.
Database/media backup and restoration are separate, host-local recovery
operations. Cache/delta optimization and Ops Center UI integration are later
work; do not replace the hash-pinned package or skip evidence to save bandwidth.
