#!/usr/bin/env bash
# Run only from a reviewed checkout, with the dedicated root-owned hooks provisioned.
set -euo pipefail
[[ $(id -u) == 0 && $# == 0 ]]
src=$(cd -- "$(dirname -- "$0")" && pwd)
lib=/usr/local/lib/rastisi
policy=/etc/rastisi/review-lelefi
unit=rastisi-review-lelefi.service
for step in preflight fence backup restore approve accept reopen; do
    [[ -x "$policy/$step" && -f "$policy/$step" && ! -L "$policy/$step" ]]
done
/usr/bin/python3 - "$src" <<'PY'
import runpy
import sys
from pathlib import Path
verify = runpy.run_path(str(Path(sys.argv[1]) / "review_campaign.py"))
for step in ("preflight", "fence", "backup", "restore", "approve", "accept", "reopen"):
    verify["trusted"](verify["POLICY"] / step, executable=True)
verify["check_scope"]()
PY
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
install -d -o root -g root -m 0755 /var/lib/rastisi-review-lelefi
for name in review_campaign.py rastisi_release.py rastisi_gate.py; do
    candidate=$(mktemp "$lib/.$name.XXXXXXXX")
    install -o root -g root -m 0644 "$src/$name" "$candidate"
    mv -T -- "$candidate" "$lib/$name"
done
install -o root -g root -m 0644 "$src/$unit" "/etc/systemd/system/$unit"
systemctl daemon-reload
install -o root -g root -m 0440 "$tmp" /etc/sudoers.d/rastisi-review-lelefi
