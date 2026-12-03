# Staged Lelefi REVIEW campaign

This workflow uses the existing production environment and concurrency group. It has no upload, build, target selector or automatic trigger. It uses the official offline activator, which continues to verify the inventory, migration plan, exact receipt and root approval. The normal workflow continues rejecting REVIEW.

The new SSH verbs accept no arguments and can only request a fixed detached service or read its root-owned status. Installation accepts only the dedicated RastiSi deployment configuration. Standard activation and rollback are serialized against arming the campaign through the normal deploy lock. The armed marker survives failure and must remain until recovery is reviewed. Never delete or replace the deploy lock.

## Safety boundary

Failure preserves the one-shot marker and does not roll back schema automatically. Always inspect the canonical activation receipt, journal and live gate before recovery.

## Executable host and laptop integration

The merged checkout must contain the concrete hook module and its install-time control files. From the exact reviewed checkout, with the run-bound, reviewed evidence directory already on the host:

```bash
sudo bash deploy/release/install_review_campaign.sh /root/lelefi-reviewed-evidence
```

The evidence directory contains inventory.json, evidence/{ingress,payment,media,scheduler}.json and the private source files under evidence/sources/. It is tied to the exact run, exact installed probe digests and the verified ingress and writer inventory. A new review of the control code can reuse existing evidence sources when still applicable; do not generate placeholder evidence or extend an expired attestation without review. If the VPS already has a partial install, reconcile it instead of overwriting it.

Run the GitHub workflow through the production environment in one session. Separately, with the VPN off, run the private laptop participant once, keeping the terminal open:

```powershell
python .\deploy\release\review_laptop.py --checkout . --signing-key "PATH-TO-EXISTING-SIGNER" --backup "NEW-PRIVATE-BACKUP-DIRECTORY"
```

The participant waits for confirmed fencing, downloads the private backup directly, runs the isolated Docker restore, and delivers a short signed metadata witness directly to the host. It does not send the dump, media, private key or customer data to Actions. If the witness, activation, or reopen fails, the host campaign stops and does not retry or discard the arm marker.
