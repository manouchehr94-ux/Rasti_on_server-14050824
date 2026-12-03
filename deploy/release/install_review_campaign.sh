#!/usr/bin/env bash
# Run only from a reviewed checkout, with the dedicated root-owned hooks provisioned.
set -euo pipefail
[[ $(id -u) == 0 && $# == 1 ]]
src=$(cd -- "$(dirname -- "$0")" && pwd)
lib=/usr/local/lib/rastisi
policy=/etc/rastisi/review-lelefi
unit=rastisi-review-lelefi.service
evidence=$(realpath -e -- "$1")
controls="$src/review_lelefi_controls"
inv=/etc/rastisi/lelefi-fence
[[ ! -e "$policy" && ! -L "$policy" && ! -e "$inv" && ! -L "$inv" ]]
# Validate supplied evidence before installing any host component.
/usr/bin/python3 - "$src" "$evidence" <<'PYTHON'
import hashlib
import json
from pathlib import Path
import runpy
import sys
import time
src, bundle = map(Path, sys.argv[1:])
sys.path.insert(0, str(src))
c = runpy.run_path(str(src / "review_campaign.py"))
c["check_scope"]()
inventory = json.loads((bundle/"inventory.json").read_bytes())
assert (inventory["run_id"],inventory["database"],inventory["base_dir"],inventory["target"]) == (
    c["RUN"],"rastisi_rc_20261111","/srv/rastisi",c["TARGET"])
dig = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
control = src/"review_lelefi_controls"
assert dig(control/"web-start-gate")==inventory["web_gate_sha256"]
for p in (control/"probes").iterdir():
    assert dig(p)==inventory["live_probes"][p.name]["sha256"]
for name in ("ingress","payment","media","scheduler"):
    entry = inventory["external_evidence"][name]
    assert entry["expires_epoch"] > time.time()+1800
    assert dig(bundle/"evidence"/(name+".json")) == entry["sha256"]
for p in bundle.rglob("*"):
    assert not p.is_symlink() and (p.is_dir() or p.is_file())
PYTHON
for file in "$lib/rastisi_gate.py" "$lib/rastisi_release.py" "$lib/TOOLING_VERSION"; do
    [[ -f "$file" && ! -L "$file" && $(stat -c %u "$file") == 0 ]]
done
[[ "$(cat "$lib/TOOLING_VERSION")" == 4-resumable-offline-review ]]
lock=/srv/rastisi/state/deploy.lock
[[ -f "$lock" && ! -L "$lock" ]]
exec 9<"$lock"
flock -xn 9
[[ $(stat -Lc '%d:%i' "/proc/$$/fd/9") == "$(stat -c '%d:%i' "$lock")" ]]
[[ ! -e "/etc/systemd/system/$unit" && ! -L "/etc/systemd/system/$unit" ]]
[[ ! -e /etc/sudoers.d/rastisi-review-lelefi && ! -L /etc/sudoers.d/rastisi-review-lelefi ]]
[[ ! -e /var/lib/rastisi-review-lelefi && ! -L /var/lib/rastisi-review-lelefi ]]
tmp=$(mktemp)
trap 'rm -f -- "$tmp"' EXIT
printf '%s\n' 'rastisi-deploy ALL=(root) NOPASSWD: /usr/bin/systemctl --no-block start rastisi-review-lelefi.service' > "$tmp"
visudo -cf "$tmp"
/usr/bin/bash "$controls/Install-HostControls.sh" --owner-approved install
install -o root -g root -m 0644 "$evidence/inventory.json" "$inv/inventory.json"
for section in ingress payment media scheduler; do
    install -o root -g root -m 0600 "$evidence/evidence/$section.json" "$inv/evidence/$section.json"
done
find "$evidence/evidence/sources" -maxdepth 1 -type f -exec install -o root -g root -m 0600 -t "$inv/evidence/sources" {} +
install -d -o root -g root -m 0755 "$policy"
install -o root -g root -m 0755 "$controls/Install-HostControls.sh" "$policy/Install-HostControls.sh"
install -o root -g root -m 0644 "$controls/Restrict-LelefiDatabase.sql" "$policy/Restrict-LelefiDatabase.sql"
for step in preflight fence backup restore approve accept reopen recover; do
    printf '#!/bin/sh\nexec /usr/bin/python3 /usr/local/lib/rastisi/review_lelefi_hooks.py %s "$@"\n' "$step" > "$tmp.hook"
    install -o root -g root -m 0755 "$tmp.hook" "$policy/$step"
done
rm -f -- "$tmp.hook"
install -o root -g root -m 0755 "$controls/verify-offline-fence" "$lib/verify-offline-fence"
install -d -o root -g root -m 0755 /var/lib/rastisi-review-lelefi
for name in review_campaign.py review_lelefi_hooks.py review_diagnostics.py rastisi_release.py rastisi_gate.py; do
    candidate=$(mktemp "$lib/.$name.XXXXXXXX")
    install -o root -g root -m 0644 "$src/$name" "$candidate"
    mv -T -- "$candidate" "$lib/$name"
done
install -o root -g root -m 0644 "$src/$unit" "/etc/systemd/system/$unit"
systemctl daemon-reload
install -o root -g root -m 0440 "$tmp" /etc/sudoers.d/rastisi-review-lelefi
