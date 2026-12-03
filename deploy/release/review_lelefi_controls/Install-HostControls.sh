#!/usr/bin/env bash
set -euo pipefail
[[ $(id -u) == 0 && ${1:-} == --owner-approved ]]
action=${2:-}
root=/etc/rastisi/lelefi-fence
web=rastisi-rc-20261111.service
worker=rastisi-inbox-delivery.service
kit=$(cd -- "$(dirname -- "$0")" && pwd)
target=174fc61665cd441d15bead71a391a6da5e5cb0c5
/usr/bin/python3 - <<'PY'
import configparser
from pathlib import Path
import stat
p=Path('/etc/rastisi/deploy.conf')
for q in (p,*p.parents):
    s=q.lstat()
    assert s.st_uid==0 and not s.st_mode & 0o022 and not stat.S_ISLNK(s.st_mode)
c=configparser.ConfigParser(interpolation=None)
with p.open() as f: c.read_file(f)
r=c['rastisi']
assert (r['base_dir'],r['service'],r['backup_database'],r['port']) == ('/srv/rastisi','rastisi-rc-20261111.service','rastisi_rc_20261111','18082')
PY
case "$action" in
  install)
    [[ $# == 2 && ! -e "$root" && ! -L "$root" ]]
    [[ ! -e /etc/sudoers.d/rastisi-lelefi-fence && ! -L /etc/sudoers.d/rastisi-lelefi-fence ]]
    install -d -o root -g root -m 0755 "$root" "$root/probes" "$root/evidence" "$root/evidence/sources"
    install -o root -g root -m 0755 "$kit/check-writer-controls" "$kit/web-start-gate" "$root/"
    for name in alternate_ingress_blocked payment_callbacks_fenced media_writers_fenced scheduler_writers_fenced web_start_control_verified; do
      install -o root -g root -m 0755 "$kit/probes/$name" "$root/probes/$name"
    done
    tmp=$(mktemp)
    trap 'rm -f -- "$tmp"' EXIT
    printf '%s\n' 'rastisi-deploy ALL=(root) NOPASSWD: /etc/rastisi/lelefi-fence/check-writer-controls' > "$tmp"
    visudo -cf "$tmp"
    install -o root -g root -m 0440 "$tmp" /etc/sudoers.d/rastisi-lelefi-fence
    ;;
  close)
    [[ $# == 3 && $3 =~ ^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}$ ]]
    [[ -d "$root" && ! -L "$root" && -f "$root/inventory.json" ]]
    [[ ! -e "$root/closed.json" && ! -L "$root/closed.json" ]]
    for unit in "$web" "$worker"; do
      dir="/etc/systemd/system/$unit.d"
      [[ ! -L "$dir" && ! -e "$dir/98-lelefi-fence.conf" && ! -L "$dir/98-lelefi-fence.conf" ]]
    done
    (umask 022; set -o noclobber; printf '{"run_id":"%s","target":"%s"}\n' "$3" "$target" > "$root/closed.json")
    for unit in "$web" "$worker"; do
      dir="/etc/systemd/system/$unit.d"
      install -d -m 0755 "$dir"
      (umask 022; set -o noclobber; printf '[Service]\nExecCondition=%s/web-start-gate %s\n' "$root" "$unit" > "$dir/98-lelefi-fence.conf")
    done
    systemctl daemon-reload
    systemctl stop "$worker" "$web"
    ;;
  *) exit 2 ;;
esac
