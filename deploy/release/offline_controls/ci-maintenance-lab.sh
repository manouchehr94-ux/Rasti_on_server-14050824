#!/usr/bin/env bash
# Synthetic data only. This script refuses to run on the production server.
set -euo pipefail
[[ "${GITHUB_ACTIONS:-}" == true && "${RUNNER_ENVIRONMENT:-}" == github-hosted && "${GITHUB_REF:-}" == refs/heads/ops/maintenance-lab-* ]]
[[ "$(id -u)" != 0 && "$(hostname)" != vm33648-48852 ]]
[[ ! -e /srv/rastisi/state/active.json && ! -e /etc/rastisi/deploy.conf ]]
D=$(mktemp -d)
PG="rastisi-lab-${GITHUB_RUN_ID}"
UNIT="rastisi-maintenance-lab-${GITHUB_RUN_ID}.service"
ROOT="$(cd "$(dirname "$0")" && pwd)"
cleanup() {
  sudo systemctl stop "$UNIT" >/dev/null 2>&1 || true
  sudo rm -f "/run/systemd/system/$UNIT"
  sudo systemctl daemon-reload || true
  docker rm -f "$PG" >/dev/null 2>&1 || true
  sudo rm -rf -- "$D"
}
trap cleanup EXIT
echo '=== POSTGRESQL: close and restore exact reviewed ACL on synthetic DB ==='
docker run -d --network none --name "$PG" -e POSTGRES_HOST_AUTH_METHOD=trust postgres:16 >/dev/null
for i in {1..60}; do
  if docker exec "$PG" pg_isready -h 127.0.0.1 -U postgres >/dev/null 2>&1; then break; fi
  sleep 1
done
# No ports are published; only this ephemeral container uses trust.
docker exec -i "$PG" psql -X -v ON_ERROR_STOP=1 -U postgres -d postgres <<'SQL'
CREATE ROLE rastisi_rc_20261111 LOGIN;
CREATE ROLE lab_other LOGIN;
CREATE DATABASE rastisi_rc_20261111 OWNER rastisi_rc_20261111;
SQL
docker exec -i "$PG" psql -X -v ON_ERROR_STOP=1 -U postgres -d rastisi_rc_20261111 <<'SQL'
CREATE TABLE lab_data (id int PRIMARY KEY, label text);
INSERT INTO lab_data VALUES (1,'synthetic');
SQL
docker exec -i "$PG" psql -X -v ON_ERROR_STOP=1 -U postgres -d rastisi_rc_20261111 < "$ROOT/close_database.sql"
if docker exec "$PG" psql -X -v ON_ERROR_STOP=1 -U lab_other -d rastisi_rc_20261111 -c 'SELECT 1'; then
  echo 'unexpected access from other role' >&2; exit 1
fi
docker exec "$PG" psql -X -v ON_ERROR_STOP=1 -U rastisi_rc_20261111 -d rastisi_rc_20261111 -c 'SELECT 1'
docker exec -i "$PG" psql -X -v ON_ERROR_STOP=1 -U postgres -d rastisi_rc_20261111 < "$ROOT/restore_database.sql"
docker exec "$PG" psql -X -v ON_ERROR_STOP=1 -U lab_other -d rastisi_rc_20261111 -c 'SELECT 1'
test "$(docker exec "$PG" psql -XAt -U postgres -d rastisi_rc_20261111 -c 'SELECT label FROM lab_data WHERE id=1')" = synthetic
echo 'POSTGRESQL_ACL_REHEARSAL_OK'
echo '=== SYSTEMD Type=exec: wait for actual backup and restore, reject failing job ==='
# The lab uses a real tar backup/restore and a PostgreSQL dump in an isolated
# temporary folder, not a production restic repository or the production unit.
docker exec "$PG" pg_dump -U postgres -d rastisi_rc_20261111 -Fc > "$D/db.dump"
mkdir "$D/data" "$D/restored"
printf '%s\n' synthetic > "$D/data/canary"
cat > "$D/backup.sh" <<EOF
#!/bin/bash
set -euo pipefail
sleep 3
tar -czf "$D/backup.tar.gz" -C "$D" data db.dump
tar -xzf "$D/backup.tar.gz" -C "$D/restored"
cmp "$D/data/canary" "$D/restored/data/canary"
cmp "$D/db.dump" "$D/restored/db.dump"
EOF
printf '[Service]\nType=exec\nExecStart=/bin/bash %s/backup.sh\n' "$D" | sudo tee "/run/systemd/system/$UNIT" >/dev/null
sudo systemctl daemon-reload
# Exercise actual controller wait logic, adapting only the unit name and
# privileges for this disposable VM. All systemctl results are real.
sudo env LAB_ROOT="$ROOT" LAB_UNIT="$UNIT" /usr/bin/python3 - <<'PY'
import os, sys, subprocess
from pathlib import Path
sys.path.insert(0, os.environ["LAB_ROOT"])
import maintenance_controller as m
m.BACKUP_UNIT = os.environ["LAB_UNIT"]
m.BACKUP_TIMEOUT = 120
def actual(*args, timeout=120, data=None):
    if args[0] != "/usr/bin/systemctl":
        raise RuntimeError("only systemctl lab calls allowed")
    return subprocess.run(["sudo", *args], input=data, capture_output=True,
                          timeout=timeout, check=True).stdout
m.command = actual
original_snapshot = m.backup_unit_snapshot
def traced_snapshot():
    result = original_snapshot()
    print("BACKUP_SNAPSHOT:", result, flush=True)
    return result
m.backup_unit_snapshot = traced_snapshot
m.run_backup_service()
print("SYSTEMD_WAIT_REHEARSAL_OK")
PY
test -s "$D/restored/db.dump"
docker exec "$PG" createdb -U postgres rastisi_lab_restore
docker exec -i "$PG" pg_restore -U postgres --exit-on-error -d rastisi_lab_restore < "$D/restored/db.dump"
test "$(docker exec "$PG" psql -XAt -U postgres -d rastisi_lab_restore -c 'SELECT label FROM lab_data WHERE id=1')" = synthetic
echo 'SYNTHETIC_RESTORE_OK'
# Confirm failed Type=exec job is not accepted as a successful backup.
printf '[Service]\nType=exec\nExecStart=/bin/false\n' | sudo tee "/run/systemd/system/$UNIT" >/dev/null
sudo systemctl daemon-reload
sudo env LAB_ROOT="$ROOT" LAB_UNIT="$UNIT" /usr/bin/python3 - <<'PY'
import os, sys, subprocess
sys.path.insert(0, os.environ["LAB_ROOT"])
import maintenance_controller as m
m.BACKUP_UNIT = os.environ["LAB_UNIT"]
m.BACKUP_TIMEOUT = 120
m.command = lambda *args, timeout=120, data=None: subprocess.run(
    ["sudo", *args], input=data, capture_output=True, timeout=timeout, check=True).stdout
try:
    m.run_backup_service()
except (ValueError, subprocess.CalledProcessError):
    print("FAILED_BACKUP_REFUSED")
else:
    raise SystemExit("failed backup accepted")
PY
echo 'MAINTENANCE_PRIMITIVES_LAB_OK'
bash "$ROOT/ci-extended-maintenance-lab.sh" "$D" "$PG"
