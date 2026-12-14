#!/usr/bin/env bash
# Provision or safely adopt the INDEPENDENT scratch PostgreSQL used by the isolated restore drill (Debian/Ubuntu postgresql-common).
#
#   provision_scratch_pg.sh                           # dry run: plan creating a new 16/scratch cluster, changes nothing (default)
#   provision_scratch_pg.sh --apply                   # creates the cluster, role, 0600 env file, and wires backup-v5.conf (as root)
#   provision_scratch_pg.sh --adopt-existing          # dry run: plan adopting/reconciling an existing 16/scratch cluster on 127.0.0.1:5433
#   provision_scratch_pg.sh --adopt-existing --apply  # adopts/reconciles existing 16/scratch without dropping or recreating it (as root)
#
# What it manages, and only this:
#   * a SECOND PostgreSQL cluster named "scratch" on 127.0.0.1:5433. The live cluster (5432/main) is never touched,
#     and an existing scratch cluster is NEVER dropped or recreated automatically.
#   * one role (default rastisi_drill): LOGIN CREATEDB NOSUPERUSER NOCREATEROLE NOREPLICATION. Not superuser, so a restore can
#     never reach anything outside its own scratch database.
#   * /etc/rastisi/backup/drill-scratch.env (or an existing configured drill_admin_env_file in [backup] of backup-v5.conf),
#     mode 0600, owner = the application user, with PGHOST/PGPORT/PGUSER/PGPASSWORD.
#     The password is generated here when missing, written straight into that file and NEVER printed or put on a command line.
#     An existing env file is NEVER overwritten.
#   * /etc/rastisi/backup-v5.conf [backup] section: sets drill_admin_env_file ONLY when the file exists and the key is missing/empty.
# It does not enable a timer and does not restart any production service.
set -euo pipefail

APPLY=0
ADOPT=0
APP_USER="rastisi"
CLUSTER="scratch"
VERSION="16"
PORT="5433"
ROLE="rastisi_drill"
ENV_FILE="/etc/rastisi/backup/drill-scratch.env"
ENV_FILE_EXPLICIT=0
BACKUP_CONF="/etc/rastisi/backup-v5.conf"
ROOT="${RASTISI_PROVISION_ROOT:-}"          # tests only: prefix for every path the script writes
FORCE_VERIFY="${RASTISI_FORCE_VERIFY:-0}"   # tests only: exercise the full runuser verification block under stubbed binaries

usage() { sed -n '2,21p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-2}"; }
while [ $# -gt 0 ]; do
  case "$1" in
    --apply) APPLY=1; shift ;;
    --adopt-existing|--reconcile) ADOPT=1; shift ;;
    --app-user) APP_USER="$2"; shift 2 ;;
    --port) PORT="$2"; shift 2 ;;
    --role) ROLE="$2"; shift 2 ;;
    --cluster) CLUSTER="$2"; shift 2 ;;
    --pg-version) VERSION="$2"; shift 2 ;;
    --env-file) ENV_FILE="$2"; ENV_FILE_EXPLICIT=1; shift 2 ;;
    --backup-conf) BACKUP_CONF="$2"; shift 2 ;;
    -h|--help) usage 0 ;;
    *) echo "unknown option: $1" >&2; usage ;;
  esac
done

[[ "$PORT" =~ ^[0-9]{4,5}$ && "$PORT" != "5432" ]] || { echo "the scratch port must be a different port than the live 5432" >&2; exit 2; }
[[ "$ROLE" =~ ^[a-z_][a-z0-9_]{0,40}$ && "$CLUSTER" =~ ^[a-z][a-z0-9_]{0,30}$ && "$VERSION" =~ ^[0-9]{2}$ ]] || { echo "invalid role, cluster or version name" >&2; exit 2; }
[[ "$APP_USER" =~ ^[a-z_][a-z0-9_-]{0,31}$ && "$APP_USER" != "root" ]] || { echo "invalid application user" >&2; exit 2; }
if [ "$APPLY" -eq 1 ] && [ -z "$ROOT" ] && [ "$(id -u)" -ne 0 ]; then echo "run as root (or without --apply)" >&2; exit 2; fi

say() { printf '%s\n' "$*"; }
run() { if [ "$APPLY" -eq 1 ]; then "$@"; else printf 'DRY  '; printf '%q ' "$@"; printf '\n'; fi; }

[ -d "${ROOT}/usr/lib/postgresql/${VERSION}/bin" ] || { echo "PostgreSQL ${VERSION} server binaries not found" >&2; exit 2; }

# ---- helpers for [backup] section parsing, loopback listener verification, and scratch conf safety -------------------
read_backup_conf_drill_env() {
  local conf_path="${ROOT}${BACKUP_CONF}"
  if [ ! -f "$conf_path" ] || [ -L "$conf_path" ]; then
    return 0
  fi
  python3 - "$conf_path" << 'PYEOF'
import configparser, sys
cp = configparser.ConfigParser(interpolation=None)
try:
    cp.read(sys.argv[1], encoding="utf-8")
except configparser.Error:
    sys.exit(2)
if cp.has_section("backup"):
    val = cp.get("backup", "drill_admin_env_file", fallback="").strip()
    if val:
        print(val)
PYEOF
}

check_loopback_listeners() {
  local phase="$1"
  if command -v ss >/dev/null 2>&1; then
    local bad_bind
    bad_bind="$(ss -ltn 2>/dev/null | awk '{print $4}' | grep -E "[:.]${PORT}\$" | grep -Ev '^(127\.0\.0\.1|\[::1\]):' || true)"
    if [ -n "$bad_bind" ]; then
      echo "refused (${phase}): port ${PORT} has a non-loopback listener (${bad_bind}); scratch must bind 127.0.0.1 only" >&2
      exit 2
    fi
  fi
}

check_existing_scratch_conf_safe() {
  local cluster_etc="${ROOT}/etc/postgresql/${VERSION}/${CLUSTER}"
  local scratch_conf="${cluster_etc}/conf.d/rastisi-scratch.conf"
  if [ -e "$scratch_conf" ]; then
    if [ -L "$scratch_conf" ] || [ ! -f "$scratch_conf" ]; then
      echo "cannot adopt: ${scratch_conf} is not a regular file" >&2; exit 2
    fi
    if ! python3 - "$scratch_conf" << 'PYEOF'
import re, sys
from pathlib import Path
text = Path(sys.argv[1]).read_text(encoding="utf-8")
vals = []
for raw in text.splitlines():
    line = raw.split("#", 1)[0].strip()
    m = re.match(r"^listen_addresses\s*=\s*['\"]?([^'\"]+)['\"]?\s*$", line, re.IGNORECASE)
    if m:
        vals.append(m.group(1).strip())
if not vals or any(v != "127.0.0.1" for v in vals):
    sys.exit(1)
PYEOF
    then
      echo "cannot adopt: existing ${scratch_conf} does not strictly restrict listen_addresses to '127.0.0.1'" >&2
      exit 2
    fi
  fi
  # Also refuse if any other conf.d/*.conf file overrides listen_addresses to a non-loopback value
  if [ -d "${cluster_etc}/conf.d" ]; then
    if ! python3 - "${cluster_etc}/conf.d" << 'PYEOF'
import re, sys
from pathlib import Path
conf_dir = Path(sys.argv[1])
for f in sorted(conf_dir.glob("*.conf")):
    if f.is_symlink() or not f.is_file():
        continue
    for raw in f.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.split("#", 1)[0].strip()
        m = re.match(r"^listen_addresses\s*=\s*['\"]?([^'\"]+)['\"]?\s*$", line, re.IGNORECASE)
        if m and m.group(1).strip() != "127.0.0.1":
            print(f"{f.name}: listen_addresses={m.group(1).strip()}", file=sys.stderr)
            sys.exit(1)
PYEOF
    then
      echo "cannot adopt: unsafe listen_addresses override found in ${cluster_etc}/conf.d" >&2
      exit 2
    fi
  fi
}

# Respect an already configured drill_admin_env_file in [backup] of backup-v5.conf
CONFIGURED_ENV_FILE=""
if [ -f "${ROOT}${BACKUP_CONF}" ] && [ ! -L "${ROOT}${BACKUP_CONF}" ]; then
  CONFIGURED_ENV_FILE="$(read_backup_conf_drill_env)" || { echo "failed to parse ${BACKUP_CONF}" >&2; exit 2; }
  if [ -n "$CONFIGURED_ENV_FILE" ]; then
    if [ "$ENV_FILE_EXPLICIT" -eq 0 ]; then
      ENV_FILE="$CONFIGURED_ENV_FILE"
    fi
  fi
fi

CLUSTERS_OUT="$(pg_lsclusters --no-header 2>/dev/null || true)"
CONF_DIR="${ROOT}/etc/postgresql/${VERSION}/${CLUSTER}/conf.d"
SETTINGS=$'listen_addresses = \'127.0.0.1\'\nshared_buffers = 64MB\nmax_connections = 10\nfsync = off\nsynchronous_commit = off\nfull_page_writes = off\n'

configure_backup_conf() {
  local conf_path="${ROOT}${BACKUP_CONF}"
  if [ ! -f "$conf_path" ] || [ -L "$conf_path" ]; then
    return 0
  fi
  local existing
  existing="$(read_backup_conf_drill_env)" || { echo "failed to parse ${BACKUP_CONF}" >&2; exit 2; }
  if [ -n "$existing" ]; then
    say "keep ${BACKUP_CONF}: [backup] drill_admin_env_file is already configured (${existing})"
    return 0
  fi
  if [ "$APPLY" -eq 1 ]; then
    python3 - "$conf_path" "$ENV_FILE" << 'PYEOF'
import re, sys
from pathlib import Path

conf_path = Path(sys.argv[1])
env_file = sys.argv[2]
lines = conf_path.read_text(encoding="utf-8").splitlines()
out = []
in_backup = False
replaced = False
saw_backup = False
insert_idx = None

for line in lines:
    stripped = line.strip()
    if stripped.startswith("[") and stripped.endswith("]"):
        if in_backup and not replaced and insert_idx is None:
            insert_idx = len(out)
        in_backup = (stripped == "[backup]")
        if in_backup:
            saw_backup = True
        out.append(line)
        continue
    if in_backup and not replaced and re.match(r"^\s*#?\s*drill_admin_env_file\s*=", line):
        out.append(f"drill_admin_env_file = {env_file}")
        replaced = True
    else:
        out.append(line)

if not replaced:
    if saw_backup:
        if insert_idx is not None:
            out.insert(insert_idx, f"drill_admin_env_file = {env_file}")
        else:
            out.append(f"drill_admin_env_file = {env_file}")
    else:
        out.append("[backup]")
        out.append(f"drill_admin_env_file = {env_file}")

conf_path.write_text("\n".join(out) + "\n", encoding="utf-8")
PYEOF
    say "configured [backup] drill_admin_env_file = ${ENV_FILE} in ${BACKUP_CONF}"
  else
    say "DRY  set [backup] drill_admin_env_file = ${ENV_FILE} in ${BACKUP_CONF} (currently unset)"
  fi
}

if [ "$ADOPT" -eq 0 ]; then
  # ---- fresh creation mode: refuse anything that could already exist or be the live cluster ---------------------------
  if printf '%s\n' "$CLUSTERS_OUT" | awk '{print $1" "$2" "$3}' | grep -q "^${VERSION} ${CLUSTER} "; then
    echo "a cluster ${VERSION}/${CLUSTER} already exists: inspect it or use --adopt-existing (this script never drops an existing cluster)" >&2; exit 2
  fi
  if printf '%s\n' "$CLUSTERS_OUT" | awk '{print $3}' | grep -qx "$PORT"; then
    echo "port ${PORT} is already used by a PostgreSQL cluster" >&2; exit 2
  fi
  if command -v ss >/dev/null 2>&1 && ss -ltn 2>/dev/null | awk '{print $4}' | grep -Eq "[:.]${PORT}\$"; then
    echo "something already listens on port ${PORT}" >&2; exit 2
  fi
  if [ -e "${ROOT}${ENV_FILE}" ]; then
    echo "${ENV_FILE} already exists: it is never overwritten (remove it by hand if it is stale)" >&2; exit 2
  fi

  say "plan: cluster ${VERSION}/${CLUSTER} on 127.0.0.1:${PORT}, role ${ROLE} (no superuser), env file ${ENV_FILE} (0600 ${APP_USER})"

  run pg_createcluster "$VERSION" "$CLUSTER" --port "$PORT" --start-conf=auto -- --auth-local=peer --auth-host=scram-sha-256

  if [ "$APPLY" -eq 1 ]; then
    install -d -m 0755 "$CONF_DIR"
    printf '# managed by provision_scratch_pg.sh: disposable restore-drill data only\n%s' "$SETTINGS" > "${CONF_DIR}/rastisi-scratch.conf"
    chmod 0644 "${CONF_DIR}/rastisi-scratch.conf"
  else
    say "DRY  write ${CONF_DIR}/rastisi-scratch.conf: listen 127.0.0.1, shared_buffers 64MB, max_connections 10, fsync off (scratch only)"
  fi
  run pg_ctlcluster "$VERSION" "$CLUSTER" restart
  if [ "$APPLY" -eq 1 ]; then
    check_loopback_listeners "post-start"
  fi

  if [ "$APPLY" -eq 1 ]; then
    command -v openssl >/dev/null 2>&1 || { echo "openssl is required to generate the password" >&2; exit 2; }
    umask 077
    install -d -m 0755 "$(dirname "${ROOT}${ENV_FILE}")"
    PASSWORD="$(openssl rand -hex 24)"
    # the role is created through psql reading the statement from STDIN: the password is on no command line and in no log
    printf "CREATE ROLE %s LOGIN PASSWORD '%s' CREATEDB NOSUPERUSER NOCREATEROLE NOREPLICATION;\n" "$ROLE" "$PASSWORD" \
      | runuser -u postgres -- psql -X -p "$PORT" -v ON_ERROR_STOP=1 -q postgres >/dev/null
    {
      printf 'PGHOST=127.0.0.1\n'
      printf 'PGPORT=%s\n' "$PORT"
      printf 'PGUSER=%s\n' "$ROLE"
      printf 'PGPASSWORD=%s\n' "$PASSWORD"
    } > "${ROOT}${ENV_FILE}"
    unset PASSWORD
    chmod 0600 "${ROOT}${ENV_FILE}"
    [ -n "$ROOT" ] || chown "${APP_USER}:${APP_USER}" "${ENV_FILE}"
    say "created ${ENV_FILE} (0600 ${APP_USER}); the password is stored there and nowhere else"
  else
    say "DRY  generate a random password, CREATE ROLE ${ROLE} via stdin, write ${ENV_FILE} 0600 ${APP_USER}"
  fi
else
  # ---- safe adoption / reconciliation mode for an existing 16/scratch cluster -----------------------------------------
  MATCH_LINE="$(printf '%s\n' "$CLUSTERS_OUT" | awk -v v="$VERSION" -v c="$CLUSTER" '$1 == v && $2 == c {print $0; exit}')"
  if [ -z "$MATCH_LINE" ]; then
    echo "cannot adopt: cluster ${VERSION}/${CLUSTER} does not exist (omit --adopt-existing to create it)" >&2; exit 2
  fi
  CLUSTER_PORT="$(printf '%s\n' "$MATCH_LINE" | awk '{print $3}')"
  CLUSTER_STATUS="$(printf '%s\n' "$MATCH_LINE" | awk '{print $4}')"
  if [ "$CLUSTER_PORT" != "$PORT" ]; then
    echo "cannot adopt: cluster ${VERSION}/${CLUSTER} is on port ${CLUSTER_PORT}, expected ${PORT}" >&2; exit 2
  fi
  # Refuse if any OTHER cluster claims the scratch port
  if printf '%s\n' "$CLUSTERS_OUT" | awk -v v="$VERSION" -v c="$CLUSTER" -v p="$PORT" '$3 == p && !($1 == v && $2 == c) {found=1} END {exit !found}'; then
    echo "cannot adopt: another PostgreSQL cluster also claims port ${PORT}" >&2; exit 2
  fi
  check_loopback_listeners "pre-start"
  check_existing_scratch_conf_safe

  say "plan (adopt-existing): reconcile ${VERSION}/${CLUSTER} (status=${CLUSTER_STATUS}) on 127.0.0.1:${PORT}, role ${ROLE}, env file ${ENV_FILE}"

  if [ ! -f "${CONF_DIR}/rastisi-scratch.conf" ]; then
    if [ "$APPLY" -eq 1 ]; then
      install -d -m 0755 "$CONF_DIR"
      printf '# managed by provision_scratch_pg.sh: disposable restore-drill data only\n%s' "$SETTINGS" > "${CONF_DIR}/rastisi-scratch.conf"
      chmod 0644 "${CONF_DIR}/rastisi-scratch.conf"
    else
      say "DRY  write ${CONF_DIR}/rastisi-scratch.conf: listen 127.0.0.1, shared_buffers 64MB, max_connections 10, fsync off (scratch only)"
    fi
  else
    say "keep ${CONF_DIR}/rastisi-scratch.conf (verified loopback-only)"
  fi

  if [ "$CLUSTER_STATUS" != "online" ]; then
    run pg_ctlcluster "$VERSION" "$CLUSTER" start
    if [ "$APPLY" -eq 1 ]; then
      # Recheck actual listeners AFTER starting an adopted stopped cluster
      check_loopback_listeners "post-start"
    fi
  else
    say "keep ${VERSION}/${CLUSTER} running (already online; never dropped or recreated)"
  fi

  if [ -e "${ROOT}${ENV_FILE}" ]; then
    if [ -L "${ROOT}${ENV_FILE}" ] || [ ! -f "${ROOT}${ENV_FILE}" ]; then
      echo "${ENV_FILE} must be a regular file, not a symlink" >&2; exit 2
    fi
    say "keep existing ${ENV_FILE} (never overwritten)"
  else
    if [ "$APPLY" -eq 1 ]; then
      command -v openssl >/dev/null 2>&1 || { echo "openssl is required to generate the password" >&2; exit 2; }
      umask 077
      install -d -m 0755 "$(dirname "${ROOT}${ENV_FILE}")"
      PASSWORD="$(openssl rand -hex 24)"
      # Idempotently create or update non-superuser role via STDIN; refuses if existing role is a superuser
      cat << SQLEOF | runuser -u postgres -- psql -X -p "$PORT" -v ON_ERROR_STOP=1 -q postgres >/dev/null
DO \$\$
DECLARE
  v_super boolean;
BEGIN
  SELECT rolsuper INTO v_super FROM pg_roles WHERE rolname = '${ROLE}';
  IF NOT FOUND THEN
    EXECUTE format('CREATE ROLE %I LOGIN PASSWORD %L CREATEDB NOSUPERUSER NOCREATEROLE NOREPLICATION', '${ROLE}', '${PASSWORD}');
  ELSIF v_super THEN
    RAISE EXCEPTION 'role % is a superuser; refusing to adopt as scratch drill role', '${ROLE}';
  ELSE
    EXECUTE format('ALTER ROLE %I WITH LOGIN PASSWORD %L CREATEDB NOSUPERUSER NOCREATEROLE NOREPLICATION', '${ROLE}', '${PASSWORD}');
  END IF;
END
\$\$;
SQLEOF
      {
        printf 'PGHOST=127.0.0.1\n'
        printf 'PGPORT=%s\n' "$PORT"
        printf 'PGUSER=%s\n' "$ROLE"
        printf 'PGPASSWORD=%s\n' "$PASSWORD"
      } > "${ROOT}${ENV_FILE}"
      unset PASSWORD
      chmod 0600 "${ROOT}${ENV_FILE}"
      [ -n "$ROOT" ] || chown "${APP_USER}:${APP_USER}" "${ENV_FILE}"
      say "created ${ENV_FILE} (0600 ${APP_USER}) and reconciled role ${ROLE}; the password is stored there and nowhere else"
    else
      say "DRY  reconcile non-superuser role ${ROLE} via stdin, write ${ENV_FILE} 0600 ${APP_USER}"
    fi
  fi
fi

configure_backup_conf

# ---- verify independence & full create/write/read/drop round-trip strictly inside ONE runuser session ----------------
if [ "$APPLY" -eq 1 ] && { [ -z "$ROOT" ] || [ "$FORCE_VERIFY" = "1" ]; }; then
  VERIFY_ENV_FILE="${ROOT}${ENV_FILE}"
  live_fp=""
  if [ -z "$ROOT" ]; then
    live_fp="$(runuser -u postgres -- psql -X -p 5432 -A -t -d postgres -c "select pg_postmaster_start_time()::text || '|' || inet_server_port()::text" 2>/dev/null || true)"
  fi
  probe_db="rastisi_scratch_probe_$$"

  # Execute the ENTIRE verification and create/write/read/drop round-trip inside ONE runuser -u "$APP_USER" bash session
  runuser -u "$APP_USER" -- bash -s -- "$VERIFY_ENV_FILE" "$PORT" "$probe_db" "$live_fp" << 'VERIFYEOF'
set -euo pipefail
env_path="$1"
expected_port="$2"
probe_db="$3"
live_fp="$4"

if [ ! -f "$env_path" ] || [ -L "$env_path" ]; then
  echo "verification failed: credentials file ${env_path} missing or symlinked" >&2
  exit 1
fi

set -a
# shellcheck disable=SC1090
. "$env_path"
set +a

info="$(psql -X -A -t -v ON_ERROR_STOP=1 -d postgres -c "select pg_postmaster_start_time()::text || '|' || inet_server_port()::text || '|' || coalesce(host(inet_server_addr()), '') || '|' || current_setting('listen_addresses') || '|' || (select rolsuper::text || ',' || rolcreatedb::text from pg_roles where rolname = current_user)")"
IFS='|' read -r s_start s_port s_addr s_listen s_flags <<< "$info"

if [ "$s_port" != "$expected_port" ]; then
  echo "verification failed: expected port ${expected_port}, got ${s_port:-empty}" >&2
  exit 1
fi
case "$s_addr" in
  127.0.0.1|::1) ;;
  *) echo "verification failed: inet_server_addr() must be loopback, got ${s_addr:-empty}" >&2; exit 1 ;;
esac
if [ "$s_listen" != "127.0.0.1" ]; then
  echo "verification failed: listen_addresses must be strictly '127.0.0.1', got '${s_listen:-empty}'" >&2
  exit 1
fi
if [ "$s_flags" != "false,true" ]; then
  echo "verification failed: role flags must be rolsuper=false,rolcreatedb=true, got ${s_flags:-empty}" >&2
  exit 1
fi
if [ -n "$live_fp" ] && [ "${s_start}|${s_port}" = "$live_fp" ]; then
  echo "verification failed: scratch server fingerprint matches live cluster 5432" >&2
  exit 1
fi

created=0
cleanup() {
  if [ "$created" -eq 1 ]; then
    psql -X -v ON_ERROR_STOP=1 -q -d postgres -c "DROP DATABASE IF EXISTS \"${probe_db}\";" >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

psql -X -v ON_ERROR_STOP=1 -q -d postgres -c "CREATE DATABASE \"${probe_db}\";"
created=1
psql -X -v ON_ERROR_STOP=1 -q -d "${probe_db}" -c "CREATE TABLE _probe(id int); INSERT INTO _probe VALUES (42);"
readback="$(psql -X -A -t -v ON_ERROR_STOP=1 -d "${probe_db}" -c "SELECT id FROM _probe;")"
if [ "$readback" != "42" ]; then
  echo "verification failed: probe table readback expected 42, got '${readback:-empty}'" >&2
  exit 1
fi
psql -X -v ON_ERROR_STOP=1 -q -d postgres -c "DROP DATABASE \"${probe_db}\";"
created=0
VERIFYEOF

  say "verified as ${APP_USER}: independent PG ${VERSION} on 127.0.0.1:${PORT} (loopback-only), role ${ROLE} (NOSUPERUSER, CREATEDB), scratch DB create/write/read/drop succeeded"
fi
say "next: run deploy/bootstrap/preflight.py again; scratch.* checks must pass"
