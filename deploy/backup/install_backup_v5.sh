#!/usr/bin/env bash
# Non-destructive, atomic installer/stager (with --rollback) for RastiSi Package B backup tooling on v5 layout.
# Never overwrites existing /etc/rastisi/backup-v5.conf, never touches deploy.lock or existing backups/repository,
# never weakens systemd sandboxing, and never enables/starts timers unless --enable-timers is explicitly passed.
#
#   sudo ./install_backup_v5.sh [--app-user rastisi] [--v5-base /var/lib/rastisi-backup-v5] [--dry-run] [--enable-timers]
#   sudo ./install_backup_v5.sh --rollback [--dry-run]
#
# DESTDIR=/tmp/stage installs into a staging tree for testing without root.
set -euo pipefail

APP_USER="rastisi"
V5_BASE="/var/lib/rastisi-backup-v5"
CONF_PATH="/etc/rastisi/backup-v5.conf"
DRY=0
ENABLE_TIMERS=0
ROLLBACK=0
DESTDIR="${DESTDIR:-}"
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

while [ $# -gt 0 ]; do
  case "$1" in
    --app-user) APP_USER="$2"; shift 2 ;;
    --v5-base) V5_BASE="$2"; shift 2 ;;
    --conf) CONF_PATH="$2"; shift 2 ;;
    --dry-run) DRY=1; shift ;;
    --enable-timers) ENABLE_TIMERS=1; shift ;;
    --rollback) ROLLBACK=1; shift ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

[[ "$APP_USER" =~ ^[a-z_][a-z0-9_-]{0,31}$ && "$APP_USER" != "root" ]] || { echo "invalid --app-user" >&2; exit 2; }
[[ "$V5_BASE" == /* && "$CONF_PATH" == /* ]] || { echo "paths must be absolute" >&2; exit 2; }
if [ -z "$DESTDIR" ] && [ "$(id -u)" -ne 0 ] && [ "$DRY" -eq 0 ]; then
  echo "run as root (or use --dry-run / DESTDIR)" >&2
  exit 2
fi

dest() { printf '%s%s' "$DESTDIR" "$1"; }
run() { if [ "$DRY" -eq 1 ]; then printf 'DRY  %q' "$1"; shift; printf ' %q' "$@"; printf '\n'; else "$@"; fi; }
chown_safe() { if [ -n "$DESTDIR" ]; then return 0; fi; run chown "$@"; }

LIB_DIR="$(dest /usr/local/lib/rastisi-backup)"
TARGET_SCRIPT="$LIB_DIR/rastisi_backup.py"
PREV_SCRIPT="$LIB_DIR/rastisi_backup.py.prev"

if [ "$ROLLBACK" -eq 1 ]; then
  echo "== atomic rollback of backup script in $LIB_DIR"
  if [ "$DRY" -eq 0 ]; then
    [ -f "$PREV_SCRIPT" ] || { echo "rollback failed: previous script not found: $PREV_SCRIPT" >&2; exit 2; }
    python3 -m py_compile "$PREV_SCRIPT"
    TMP_RB="$LIB_DIR/.rastisi_backup.py.rollback.$$"
    install -m 0644 "$PREV_SCRIPT" "$TMP_RB"
    mv -f "$TMP_RB" "$TARGET_SCRIPT"
    chown_safe root:root "$TARGET_SCRIPT"
  else
    echo "DRY  atomic restore $PREV_SCRIPT -> $TARGET_SCRIPT"
  fi
  echo "Rollback complete (existing config, locks, repository, and timer state untouched)."
  exit 0
fi

echo "== atomic install backup script (root-owned, 0644) -> $LIB_DIR"
run install -d -m 0755 "$LIB_DIR"
if [ "$DRY" -eq 0 ]; then
  TMP_NEW="$LIB_DIR/.rastisi_backup.py.new.$$"
  trap 'rm -f "$TMP_NEW"' EXIT
  install -m 0644 "$SRC/rastisi_backup.py" "$TMP_NEW"
  python3 -m py_compile "$TMP_NEW"
  if [ -f "$TARGET_SCRIPT" ]; then
    install -m 0644 "$TARGET_SCRIPT" "$PREV_SCRIPT"
  fi
  mv -f "$TMP_NEW" "$TARGET_SCRIPT"
  trap - EXIT
else
  echo "DRY  stage + py_compile + atomic mv $SRC/rastisi_backup.py -> $TARGET_SCRIPT (saving .prev)"
fi
chown_safe -R root:root /usr/local/lib/rastisi-backup

echo "== prepare non-destructive v5 directories under $(dest "$V5_BASE")"
run install -d -m 0755 "$(dest "$V5_BASE")" "$(dest "$V5_BASE/state")" "$(dest "$V5_BASE/state/manifests")"
run install -d -m 0700 "$(dest "$V5_BASE/state/private")" "$(dest "$V5_BASE/state/private/manifests")" "$(dest "$V5_BASE/tmp")"
chown_safe "$APP_USER:$APP_USER" "$V5_BASE" "$V5_BASE/state" "$V5_BASE/state/manifests" "$V5_BASE/state/private" "$V5_BASE/state/private/manifests" "$V5_BASE/tmp"

echo "== config template -> $(dest "$CONF_PATH") (never overwritten if present)"
run install -d -m 0755 "$(dest "$(dirname "$CONF_PATH")")"
if [ -e "$(dest "$CONF_PATH")" ]; then
  echo "exists, NOT overwritten: $(dest "$CONF_PATH")"
else
  run install -m 0640 "$SRC/examples/backup-v5.conf.example" "$(dest "$CONF_PATH")"
  chown_safe "root:$APP_USER" "$CONF_PATH"
fi

echo "== install systemd unit files (timers disabled by default)"
run install -d -m 0755 "$(dest /etc/systemd/system)"
for unit in rastisi-backup.service rastisi-backup.timer rastisi-backup-monitor.service rastisi-backup-monitor.timer rastisi-backup-verify.service rastisi-backup-verify.timer rastisi-restore-drill.service rastisi-restore-drill.timer; do
  run install -m 0644 "$SRC/examples/$unit" "$(dest "/etc/systemd/system/$unit")"
done

if [ -z "$DESTDIR" ] && [ "$DRY" -eq 0 ]; then
  run systemctl daemon-reload
  if [ "$ENABLE_TIMERS" -eq 1 ]; then
    run systemctl enable --now rastisi-backup.timer rastisi-backup-monitor.timer
  else
    echo "Timers installed but NOT enabled/started (pass --enable-timers only after staging proof & owner approval)."
  fi
fi
