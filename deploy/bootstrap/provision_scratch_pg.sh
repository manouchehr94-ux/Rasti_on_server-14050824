#!/usr/bin/env bash
# Provision the INDEPENDENT scratch PostgreSQL used by the isolated restore drill (Debian/Ubuntu postgresql-common).
#
#   provision_scratch_pg.sh                 # dry run: prints what it would do, changes nothing (default)
#   provision_scratch_pg.sh --apply         # creates the cluster, the role and the 0600 env file (as root)
#
# What it creates, and only this:
#   * a SECOND PostgreSQL cluster named "scratch" on 127.0.0.1:5433 (pg_createcluster). The live cluster is never touched:
#     the script refuses to run if a cluster of that name or a listener on that port already exists.
#   * one role (default rastisi_drill): LOGIN CREATEDB NOSUPERUSER NOCREATEROLE NOREPLICATION. Not superuser, so a restore can
#     never reach anything outside its own scratch database.
#   * /etc/rastisi/backup/drill-scratch.env (mode 0600, owner = the application user) with PGHOST/PGPORT/PGUSER/PGPASSWORD.
#     The password is generated here, written straight into that file and NEVER printed or put on a command line.
# It does not restore anything, does not enable a timer and does not restart any service.
#
# Cost of the scratch cluster: a few small processes and ~64 MB of shared memory while it runs, plus disk for the restored data
# while a drill runs (the drill drops its database afterwards). fsync is off on this cluster ONLY: it holds disposable data.
set -euo pipefail

APPLY=0
APP_USER="rastisi"
CLUSTER="scratch"
VERSION="16"
PORT="5433"
ROLE="rastisi_drill"
ENV_FILE="/etc/rastisi/backup/drill-scratch.env"
ROOT="${RASTISI_PROVISION_ROOT:-}"          # tests only: prefix for every path the script writes

usage() { sed -n '2,19p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-2}"; }
while [ $# -gt 0 ]; do
  case "$1" in
    --apply) APPLY=1; shift ;;
    --app-user) APP_USER="$2"; shift 2 ;;
    --port) PORT="$2"; shift 2 ;;
    --role) ROLE="$2"; shift 2 ;;
    --cluster) CLUSTER="$2"; shift 2 ;;
    --pg-version) VERSION="$2"; shift 2 ;;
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

# ---- refuse anything that could be the live cluster -------------------------------------------------------------------
if pg_lsclusters --no-header 2>/dev/null | awk '{print $1" "$2" "$3}' | grep -q "^${VERSION} ${CLUSTER} "; then
  echo "a cluster ${VERSION}/${CLUSTER} already exists: inspect it, this script will not touch it" >&2; exit 2
fi
if pg_lsclusters --no-header 2>/dev/null | awk '{print $3}' | grep -qx "$PORT"; then
  echo "port ${PORT} is already used by a PostgreSQL cluster" >&2; exit 2
fi
if command -v ss >/dev/null 2>&1 && ss -ltn 2>/dev/null | awk '{print $4}' | grep -Eq "[:.]${PORT}\$"; then
  echo "something already listens on port ${PORT}" >&2; exit 2
fi
if [ -e "${ROOT}${ENV_FILE}" ]; then
  echo "${ENV_FILE} already exists: it is never overwritten (remove it by hand if it is stale)" >&2; exit 2
fi
[ -d "${ROOT}/usr/lib/postgresql/${VERSION}/bin" ] || { echo "PostgreSQL ${VERSION} server binaries not found" >&2; exit 2; }

say "plan: cluster ${VERSION}/${CLUSTER} on 127.0.0.1:${PORT}, role ${ROLE} (no superuser), env file ${ENV_FILE} (0600 ${APP_USER})"

run pg_createcluster "$VERSION" "$CLUSTER" --port "$PORT" --start-conf=auto -- --auth-local=peer --auth-host=scram-sha-256

CONF_DIR="${ROOT}/etc/postgresql/${VERSION}/${CLUSTER}/conf.d"
SETTINGS=$'listen_addresses = \'127.0.0.1\'\nshared_buffers = 64MB\nmax_connections = 10\nfsync = off\nsynchronous_commit = off\nfull_page_writes = off\n'
if [ "$APPLY" -eq 1 ]; then
  install -d -m 0755 "$CONF_DIR"
  printf '# managed by provision_scratch_pg.sh: disposable restore-drill data only\n%s' "$SETTINGS" > "${CONF_DIR}/rastisi-scratch.conf"
  chmod 0644 "${CONF_DIR}/rastisi-scratch.conf"
else
  say "DRY  write ${CONF_DIR}/rastisi-scratch.conf: listen 127.0.0.1, shared_buffers 64MB, max_connections 10, fsync off (scratch only)"
fi
run pg_ctlcluster "$VERSION" "$CLUSTER" restart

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

# ---- verify independence as the application user, only values that are not secret are printed -------------------------
if [ "$APPLY" -eq 1 ] && [ -z "$ROOT" ]; then
  out="$(runuser -u "$APP_USER" -- bash -c 'set -a; . '"$ENV_FILE"'; set +a; psql -X -A -t -d postgres -c "select inet_server_port() || \"|\" || (select rolsuper::text from pg_roles where rolname = current_user)"' 2>&1 || true)"
  case "$out" in
    "${PORT}|false") say "verified as ${APP_USER}: connects to port ${PORT}, role is not a superuser" ;;
    *) echo "verification failed (${out:-no output}); the cluster and role exist, fix before relying on them" >&2; exit 1 ;;
  esac
fi
say "next: run deploy/bootstrap/preflight.py again; scratch.* checks must pass"
