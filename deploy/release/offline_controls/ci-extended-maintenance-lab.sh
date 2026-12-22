#!/usr/bin/env bash
set -euo pipefail
[[ "${GITHUB_ACTIONS:-}" == true && "${RUNNER_ENVIRONMENT:-}" == github-hosted && "${GITHUB_REF:-}" == refs/heads/ops/maintenance-lab-* ]]
[[ "$(id -u)" != 0 && "$(hostname)" != vm33648-48852 ]]
[[ ! -e /srv/rastisi/state/active.json && ! -e /etc/rastisi/deploy.conf ]]
D=$1
PG=$2
[[ "$PG" == "rastisi-lab-${GITHUB_RUN_ID}" && -s "$D/db.dump" && -f "$D/data/canary" ]]
ROOT="$(cd "$(dirname "$0")" && pwd)"
E=$(mktemp -d "$D/extended.XXXXXXXX")
NPID=
cleanup() {
  if [[ -n "$NPID" ]]; then kill -QUIT "$NPID" 2>/dev/null || true; wait "$NPID" || true; fi
}
trap cleanup EXIT
sudo apt-get update -qq
sudo apt-get install -y --no-install-recommends nginx restic
# Fresh local repository: only synthetic data from the preceding lab.
export RESTIC_REPOSITORY="$E/repository" RESTIC_PASSWORD_FILE="$E/password"
umask 077
openssl rand -hex 32 > "$RESTIC_PASSWORD_FILE"
restic init
restic backup "$D/db.dump" "$D/data"
restic check --read-data
restic restore latest --target "$E/restored"
cmp "$D/db.dump" "$E/restored$D/db.dump"
cmp "$D/data/canary" "$E/restored$D/data/canary"
docker exec "$PG" createdb -U postgres rastisi_restic_restore
docker exec -i "$PG" pg_restore -U postgres --exit-on-error -d rastisi_restic_restore < "$E/restored$D/db.dump"
test "$(docker exec "$PG" psql -XAt -U postgres -d rastisi_restic_restore -c 'SELECT label FROM lab_data WHERE id=1')" = synthetic
echo RESTIC_SYNTHETIC_RESTORE_OK
# Dedicated, unprivileged Nginx instance on high loopback ports; no host config changes.
cd "$E"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=rastisi.ir \
  -addext 'subjectAltName=DNS:rastisi.ir,DNS:*.rastisi.ir,DNS:thermco.ir,DNS:rastiservice.ir' \
  -keyout key.pem -out cert.pem 2>/dev/null
cat > nginx.conf <<'NGINX'
worker_processes 1;
pid nginx.pid;
error_log error.log;
events { worker_connections 64; }
http {
  access_log off;
  client_body_temp_path body;
  proxy_temp_path proxy;
  fastcgi_temp_path fastcgi;
  uwsgi_temp_path uwsgi;
  scgi_temp_path scgi;
  ssl_certificate cert.pem;
  ssl_certificate_key key.pem;
  map "$remote_addr|$request_method|$host|$request_uri" $blocked {
    default 1;
    "~^127[.]0[.]0[.]1[|]GET[|]rastisi[.]ir[|](/|/login/|/robots[.]txt)$" 0;
  }
  server {
    listen 127.0.0.1:18091;
    location / { return 200 "synthetic backend"; }
  }
  server {
    listen 127.0.0.1:18443 ssl;
    server_name rastisi.ir *.rastisi.ir thermco.ir;
    location / {
      include gate.conf;
      proxy_pass http://127.0.0.1:18091;
    }
  }
  server {
    listen 127.0.0.1:18443 ssl;
    server_name rastiservice.ir;
    location / { return 200 "unrelated site"; }
  }
}
NGINX
: > gate.conf
nginx -p "$E/" -c nginx.conf -e "$E/error.log" -g 'daemon off;' &
NPID=$!
for i in {1..50}; do [[ -s nginx.pid ]] && break; sleep .1; done
LAB_ROOT="$ROOT" python3 "$ROOT/extended-nginx-lab.py" "$E"
kill -QUIT "$NPID"
wait "$NPID"
NPID=
sudo /usr/bin/python3 "$ROOT/extended-recovery-lab.py" "$ROOT" "$PG" "$GITHUB_RUN_ID"
echo EXTENDED_MAINTENANCE_LAB_OK
