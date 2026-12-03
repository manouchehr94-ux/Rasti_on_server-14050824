# Staged Lelefi REVIEW campaign

This workflow uses the existing production environment and concurrency group. It has no upload, build, target selector or automatic trigger. It uses the official offline activator, which continues to verify the inventory, migration plan, exact receipt and root approval. The normal workflow continues rejecting REVIEW.

The new SSH verbs accept no arguments and can only request a fixed detached service or read its root-owned status. Installation accepts only the dedicated RastiSi deployment configuration. Standard activation and rollback are serialized against arming the campaign through the normal deploy lock. The armed marker survives failure and must remain until recovery is reviewed. Never delete or replace the deploy lock.

## Supplied by the host operator before installation

Place the following reviewed executables under the root-owned non-writable directory `/etc/rastisi/review-lelefi`. Hooks take the fixed run and release IDs. Exit nonzero on any missing or unverified control. Dry-run against an isolated copy before any production run. Keep credentials, dumps and receipt signing keys off GitHub.

| Hook | Required behavior |
| --- | --- |
| preflight | Read-only checks of staged metadata, exact artifact CI, nginx candidate isolated scope and syntax, current app and direct/public ingress, payment drain and backup availability. No changes. |
| fence | Apply the dedicated vhost and start gates, stop only dedicated web and inbox workers, restrict the dedicated database, verify alternate ingress and all writer controls. Preserve original vhost, ACL and rollback inputs locally. |
| backup | After confirmed fence, run the configured private backup path and import a fresh signed receipt through the existing contract. |
| restore | Perform a private isolated restore of that exact backup and retain its evidence. |
| approve | Write the existing root approval for the exact run, inventory and completed backup/restore. Prepare the dedicated environment with `RASTISI_ENABLE_CRAFT_TEMPLATE=1`. |
| accept | Verify live local health, the feature flag and release acceptance; no public reopening. |
| reopen | Recheck the fence and canonical release, restore the verified dedicated ACL and worker gates, reopen public ingress last. Report success only after public acceptance. |

The hooks depend on the actual VPS origin configuration and private laptop backup path. Missing hooks prevent installation. This repository change does not install a laptop signer or switch the private backup mode. Do not copy the existing private key to the VPS or add it to GitHub secrets to satisfy the requirement.

Once those bindings are ready, install from the exact reviewed checkout on the VPS:

```bash
sudo bash deploy/release/install_review_campaign.sh
```

Dispatch `release-review.yml` on main and follow the existing `production` environment gate. The host service continues independently if Actions disconnects. A refused or failed run does not retry and does not roll back schema automatically. Always inspect the canonical activation receipt, the journal and the live gate before recovery.
