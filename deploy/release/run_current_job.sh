#!/usr/bin/env bash
# Install root-owned. Pin code + venv to one release while holding a shared
# deployment lock. Deploy/rollback's exclusive lock cannot overlap these jobs.
set -euo pipefail
base="${RASTISI_RELEASE_BASE:-/srv/rastisi-releases}"
exec 9<"$base/state/deploy.lock"
flock -s -n 9 || { echo 'deployment in progress; job not started' >&2; exit 75; }
# Check the persistent root gate after taking the shared lock.
/usr/bin/python3 "$(dirname -- "$0")/offline_maintenance_guard.py" "$base" || exit 75
# An interrupted offline run must not let cron resume after flock is released.
if [[ -f "$base/state/in_progress.json" ]] &&
   /usr/bin/grep -Eq '"phase"[[:space:]]*:[[:space:]]*"offline-' "$base/state/in_progress.json"; then
    echo 'offline release requires operator reconciliation; job not started' >&2
    exit 75
fi
release="$(readlink -e "$base/current")"
case "$release" in "$base"/releases/*) ;; *) echo 'invalid current release' >&2; exit 96 ;; esac
export RASTISI_APP_DIR="$release/app"
export RASTISI_VENV="$release/venv"
exec /bin/bash "$release/app/deploy/cron/run_job.sh" "$@"
