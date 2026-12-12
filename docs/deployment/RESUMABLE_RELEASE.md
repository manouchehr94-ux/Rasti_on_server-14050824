# Resumable RastiSi releases

The existing manual workflow and Production environment reviewer are required.
The workflow verifies the artifact hash, runs CI against the exact commit, and
checks installed tool compatibility before transfer. Activation rechecks the
currently serving commit, preflight, migration plan and health. It uses the
same deployment lock, safety fence, supported migration classes and rollback
policy as earlier releases.

## Transfer and recovery

The restricted SSH gate accepts fixed verbs with commit and digest arguments.
One staging slot is shared by all callers. Each request is at most 2 MiB; the
partial checkpoint advances only after validation of the chunk hash and durable
write. The server checks the complete length and SHA256 before atomically
promoting the spool file. Stage also checks identity and contents within the
archive and publishes a complete release under the deployment lock. Stage and
activation have independent run IDs. A known-complete artifact can reuse a
matching release that is still retained on disk.

Use the reviewed SSH configuration with pinned host keys and the same artifact
from the original build on a replacement runner.

```sh
python deploy/release/remote_client.py stage --sha "$SHA" --sha256 "$DIGEST" --artifact "$ARTIFACT"
python deploy/release/remote_client.py follow --run "$RUN_ID"
python deploy/release/remote_client.py status
```

Re-run the failed deploy job in the same GitHub workflow to reuse its build and
activation ID. Preserve the run ID printed before an activation request. If a
runner stops before printing the ID, the ID for that workflow is
`19700101T000000Z-` followed by the first 32 hex digits of the SHA256 of
`GITHUB_REPOSITORY/GITHUB_RUN_ID` (without a newline). A different dispatch is
a new activation request and requires a fresh review of the serving commit.

The next distinct upload reclaims a finished slot or a partial slot untouched
for 24 hours. A corrupt checkpoint or an orphaned launch without a PID requires
operator action. Verify that neither the gate supervisor nor its Stage child
is running and that no release operation holds the deployment lock. Temporarily
quiesce deployment requests and move the entire `staging/resumable` directory
aside as the deploy account. Keep `state/runs` and `state/INCIDENT` for audit.
Restore it only with deployments quiesced and after identifying the cause.
A Stage rejected as busy may be retried with the same artifact after the
operation holding the deployment lock ends. Other terminal outcomes require
review before discarding the slot. Never bypass a migration incident with an
automatic re-run.

For a connectivity trial, upload a synthetic artifact on an isolated deployment
layout and interrupt the runner after several checkpoints. Resume with the same
build and inspect the reported byte offset. Interrupt the connection after the
Stage and Activate launch responses, then use their run IDs to obtain the
result. In GitHub, manual dispatch with `dry_run=true` can upload and Stage and
run preflight without activating. Run the rehearsal on an isolated target
first. A Production dry run writes staging and state and needs separate approval.

A local transport test sent 67 MiB (70,254,592 bytes) to the real gate over
subprocess pipes in 2.193 seconds, with three deliberately truncated requests
and a checkpoint query after each interruption. The saved bytes had the
expected SHA256. The same 67 MiB test through real OpenSSH on container
loopback took 12.545 seconds (5.34 MiB/s) with the same three interruptions.
Both measurements exclude WAN latency, extraction and virtualenv setup.
Measure those on the isolated remote SSH rehearsal before setting an SLA. The chunk retry timeout is 90 seconds and the deploy-job
budget is 90 minutes.

## Backup and approval

Read only the `backup_mode` setting from the root-owned deployment config
during the approved rollout. In `laptop` mode, retain the existing backup
and source/target-bound signed receipt process. Its freshness is verified on the
server before real activation, including a code-only release. A missing restic
tool is expected in this mode. If the config selects `restic`, use its
configured verification and restore procedure and retain the migration backup
gate. An unknown setting needs investigation.

Before a real workflow dispatch, restore the backup in an isolated PostgreSQL
instance, verify the expected database checks and validate the media manifest.
Keep the evidence with the backup. Supply a short opaque evidence reference
as `restore_drill_ref`, with no sensitive details. Before approving the
Production environment, the owner verifies that it names the drill for the
exact backup and commits. GitHub Actions cannot inspect a laptop's backup or
prove a restore. The owner's evidence check and the server's freshness and
signature check are separate. Coordinate backup timing with the build, test
and approval window. If expiry occurs, obtain and verify a fresh backup
before retrying, and use a new approved dispatch if the activation run already
ended.

## Versioned installed tools

After explicit approval, update tools before enabling the new workflow. Review
PR #7 and confirm the staged bundle contains its binary static response fix
and the exact GitHub `migration_guard.py` with the four reviewed SHA256
entries. In a clean worktree at the approved commit, collect the files named
in the tooling copy section of `deploy/release/install.sh`, including
`smoke.d`, `run_current_job.sh` and `TOOLING_VERSION`. Compute a SHA256
manifest from that checkout and verify all files against it after transporting
the bundle. Review the manifest independently of the transfer. Keep the
backup mode, service unit, SSH restrictions, sudo policy and deploy config
in place.

On an isolated replica, place the verified files in a versioned root-owned
directory beside `/usr/local/lib/rastisi`. Make directories mode 0755,
tools mode 0644 and the job wrapper mode 0755. Verify no group/world-writable
parents and check the exact configured application service and deployment
account. Run the release tooling suite, the edge probe TLS/binary tests, the
migration classification tests and a complete Stage/Activate/rollback
rehearsal against synthetic data before scheduling a Production change.

During an approved tools maintenance window with deployment requests
quiesced and no live runs, retain the installed directory as a rollback
bundle. Point the existing entry path at the new versioned directory. A legacy
physical directory needs a one-time move aside before placing the symlink.
Later upgrades can atomically rename a prepared symlink over the existing
one. Verify the gate's `version` against the workflow, run `status`, and
review the read-only configuration check. Restoring the previous tooling
bundle or pointer requires the same quiescence. Preserve the existing binary
probe fix when selecting a rollback bundle.

### Abandoned Lelefi campaign: tooling v5 rollout

This is a separate, owner-approved tooling maintenance operation, not a release
of the application on main. The production-only image hotfix remains on its
approved release branch. Do not retry the abandoned Lelefi campaign.

For the v4-to-v5 transition use the reviewed `exchange_tooling.py` atomic
directory exchange, not the older symlink procedure above. Use a clean,
independently verified checkout of the merged tooling commit, a fresh
root-owned sibling directory, and a SHA256 manifest of the reviewed installed
file set. The file set is **all** entries in `deploy/release/tooling-files.txt`
**plus** `deploy/release/smoke.d/*.py`, as in the actual installer. The latter
are version-adaptive smoke probes used even for older application artifacts;
omitting them silently reduces verification. The job wrapper
`run_current_job.sh` must be mode 0755, all other installed tools and smoke
plugins mode 0644, and directories mode 0755. Compare the candidate file
inventory and hashes with the reviewed manifest; reject missing, extra,
symlinked or writable entries. Do not copy arbitrary files from the live
application or use a pre-existing, potentially stale staging directory.

Before exchange, quiesce deployment requests, confirm there are no running
release/gate/campaign processes, record the installed version and deployment
lock inode, and use the existing campaign and deployment locks in that order.
Never replace the lock files. Keep them held during the exchange; do not
invoke a helper which recursively acquires them. Keep the previous tooling
bundle after exchange. An exchange error (including directory fsync failure)
requires checking which version is actually installed before retrying; do not
blindly repeat the exchange. Release the locks before invoking the ordinary
status helper or the cancellation command, which acquires its own locks.

Verify installed version `5-resumable-offline-review-cancel`, unchanged
deployment lock inode, manifest, and read-only status under the actual deploy
account. Rehearse the same installed layout and permissions on an isolated
replica first. Do not use a tooling downgrade to circumvent cancellation
protection. After the new guard is installed, any recovery involving the old
guard requires separately reviewed recovery with deployment requests fenced.

The abandoned campaign cancellation is separately approved and first run with
`--dry-run` against its exact campaign run ID. Review the real dry-run result
before invoking the mutating command; never chain the two as an unconditional
operation. Keep the failed journal and started marker. Do not remove markers
by hand. Verify the canonical cancellation records, service health, active SHA,
and unprivileged release guard after cancellation. A failed or interrupted
operation requires inspecting the recorded state and following the reviewed
recovery protocol, not starting a new deployment.

Dispatch the official release workflow from main (the reviewed orchestration
ref), with the independently approved application SHA on the release branch.
The workflow exports that exact application commit and checks that its own
tooling version matches the host; it must not deploy main's application tree.
Retain all existing backup, isolated restore, migration, CI and owner approval
requirements.

For a failed activation, first inspect `follow`, `status` and any incident
record. If automatic rollback succeeded, verify the previous release is
healthy. If the state machine fenced the deployment, verify the database and
migration state before resolving the incident. A manually authorized code
rollback uses `remote_client.py rollback --to previous` only after verifying
the previous release and schema compatibility. See
[Release pipeline](RELEASE_PIPELINE.md) for the operator incident procedure.
