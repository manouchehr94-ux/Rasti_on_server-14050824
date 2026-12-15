#!/usr/bin/env bash
# RastiSi edge domain agent: reproducible, idempotent install / upgrade / rollback / audit for ONE server.
#
#   install.sh --app-user USER --acme-email ADDR [--acme-server URL] [--app-group GROUP] [--enable]
#   install.sh --check    --app-user USER                    # read-only audit, exit 1 on any deviation
#   install.sh --rollback                                    # restore the previous agent code / units
#
# Properties (each one is asserted by the test-suite, see apps/stores/tests/test_edge_install.py):
#   * idempotent: a second run changes nothing and says so; it never rewrites a file whose bytes are already right;
#   * never overwrites /etc/rastisi-edge/agent.json once it exists (operator-owned), only audits it;
#   * never edits nginx.conf and never touches any file in /etc/nginx outside the managed include directory, so manually
#     provisioned domains (the ThermCo pattern) keep serving untouched; nothing is ever deleted;
#   * code and config are root-owned and not writable by the application user; the agent runs as root;
#   * trust boundary of the spool: the application may only WRITE requests (pending/, cancel/, fence/); results/ and the
#     heartbeat are written by the agent only and merely READ by the application through its group;
#   * does not enable or start anything unless --enable is given; does not restart or reload Nginx or any application service.
#
# --root DIR prefixes every path (for tests and for staging into an image). It also prefixes the paths written into a NEW config.
set -euo pipefail

ROOT=""
APP_USER=""
APP_GROUP=""
ACME_EMAIL=""
ACME_SERVER=""
CHECK=0
ROLLBACK=0
ENABLE=0
CREATE_APP_USER=0
SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

usage() { sed -n '2,19p' "$0" | sed 's/^# \{0,1\}//'; exit 2; }

while [ $# -gt 0 ]; do
  case "$1" in
    --root) ROOT="${2:?}"; shift 2 ;;
    --app-user) APP_USER="${2:?}"; shift 2 ;;
    --app-group) APP_GROUP="${2:?}"; shift 2 ;;
    --acme-email) ACME_EMAIL="${2:?}"; shift 2 ;;
    --acme-server) ACME_SERVER="${2:?}"; shift 2 ;;
    --create-app-user) CREATE_APP_USER=1; shift ;;
    --enable) ENABLE=1; shift ;;
    --check) CHECK=1; shift ;;
    --rollback) ROLLBACK=1; shift ;;
    -h|--help) usage ;;
    *) echo "unknown argument: $1" >&2; usage ;;
  esac
done

OPT="$ROOT/opt/rastisi-edge"
ETC="$ROOT/etc/rastisi-edge"
VAR="$ROOT/var/lib/rastisi-edge"
SPOOL="$VAR/spool"
STATE="$VAR/state"
NGINX_D="$ROOT/etc/nginx/rastisi-domains.d"
SNIPPETS="$ROOT/etc/nginx/snippets"
ACME_WEBROOT="$ROOT/var/www/rastisi-acme"
LE="$ROOT/etc/letsencrypt"
HOOK_DIR="$LE/renewal-hooks/deploy"
SYSTEMD="$ROOT/etc/systemd/system"
AGENT="$OPT/rastisi_domain_agent.py"
CONFIG="$ETC/agent.json"

CHANGED=0
PROBLEMS=()
say() { printf '%s\n' "$*"; }
problem() { PROBLEMS+=("$*"); say "PROBLEM: $*"; }

[ -n "$APP_USER" ] || [ "$ROLLBACK" = 1 ] || { echo "--app-user is required" >&2; exit 2; }
if [ "$CHECK" = 0 ] && [ "$(id -u)" != 0 ]; then echo "must run as root (use --check for a read-only audit)" >&2; exit 2; fi

# ---------------------------------------------------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------------------------------------------------
meta() { stat -c '%u:%g:%a' "$1" 2>/dev/null || echo "missing"; }

# ensure_dir PATH OWNER GROUP MODE  (creates and repairs; never removes)
ensure_dir() {
  local path="$1" owner="$2" group="$3" mode="$4" want have
  want="$(id -u "$owner"):$(getent group "$group" | cut -d: -f3):$(printf '%o' "$((8#$mode))")"
  if [ "$CHECK" = 1 ]; then
    [ -d "$path" ] && [ ! -L "$path" ] || { problem "$path is not a real directory"; return; }
    have="$(meta "$path")"
    [ "$have" = "$want" ] || problem "$path has owner:group:mode $have, expected $want"
    return
  fi
  if [ -L "$path" ]; then say "refusing: $path is a symlink" >&2; exit 3; fi
  if [ ! -d "$path" ]; then install -d -o "$owner" -g "$group" -m "$mode" "$path"; say "created $path"; CHANGED=1; return; fi
  have="$(meta "$path")"
  if [ "$have" != "$want" ]; then chown "$owner:$group" "$path"; chmod "$mode" "$path"; say "repaired $path ($have -> $want)"; CHANGED=1; fi
}

# ensure_file SRC DST OWNER GROUP MODE [keep-previous]  (atomic; skips when bytes and metadata already match)
ensure_file() {
  local src="$1" dst="$2" owner="$3" group="$4" mode="$5" keep="${6:-}" want have tmp
  want="$(id -u "$owner"):$(getent group "$group" | cut -d: -f3):$(printf '%o' "$((8#$mode))")"
  if [ "$CHECK" = 1 ]; then
    [ -f "$dst" ] && [ ! -L "$dst" ] || { problem "$dst is missing or a symlink"; return; }
    cmp -s "$src" "$dst" || problem "$dst differs from the shipped file"
    have="$(meta "$dst")"; [ "$have" = "$want" ] || problem "$dst has owner:group:mode $have, expected $want"
    return
  fi
  if [ -f "$dst" ] && [ ! -L "$dst" ] && cmp -s "$src" "$dst" && [ "$(meta "$dst")" = "$want" ]; then return; fi
  [ ! -L "$dst" ] || { say "refusing: $dst is a symlink" >&2; exit 3; }
  if [ -n "$keep" ] && [ -f "$dst" ]; then cp -p "$dst" "$dst.prev"; fi
  tmp="$(mktemp "$dst.XXXXXX")"
  cat "$src" > "$tmp"; chown "$owner:$group" "$tmp"; chmod "$mode" "$tmp"
  mv -f "$tmp" "$dst"
  say "installed $dst"; CHANGED=1
}

render() { # rewrite the example paths to the (possibly prefixed) real ones
  sed -e "s#/opt/rastisi-edge#$OPT#g" -e "s#/etc/rastisi-edge#$ETC#g" -e "s#/var/lib/rastisi-edge#$VAR#g" \
      -e "s#/etc/nginx/rastisi-domains.d#$NGINX_D#g" -e "s#/var/www/rastisi-acme#$ACME_WEBROOT#g" \
      -e "s#/etc/letsencrypt#$LE#g" -e "s#/etc/systemd/system#$SYSTEMD#g" "$1"
}

# ---------------------------------------------------------------------------------------------------------------------
# rollback: swap back the previous agent code and unit files (config and spool are never touched)
# ---------------------------------------------------------------------------------------------------------------------
if [ "$ROLLBACK" = 1 ]; then
  restored=0
  for f in "$AGENT" "$SYSTEMD/rastisi-domain-agent.service" "$SYSTEMD/rastisi-domain-agent.timer"; do
    if [ -f "$f.prev" ]; then mv -f "$f.prev" "$f"; say "restored $f"; restored=1; fi
  done
  if [ "$restored" = 0 ]; then say "nothing to roll back"; exit 0; fi
  if [ -z "$ROOT" ] && command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then systemctl daemon-reload; fi
  exit 0
fi

# ---------------------------------------------------------------------------------------------------------------------
# identities
# ---------------------------------------------------------------------------------------------------------------------
if ! id "$APP_USER" >/dev/null 2>&1; then
  if [ "$CREATE_APP_USER" = 1 ] && [ "$CHECK" = 0 ]; then
    useradd --system --no-create-home --shell /usr/sbin/nologin "$APP_USER"; say "created system user $APP_USER"; CHANGED=1
  else
    echo "application user '$APP_USER' does not exist (pass --create-app-user only for a new staging host)" >&2; exit 2
  fi
fi
[ "$(id -u "$APP_USER")" != 0 ] || { echo "the application user must not be root" >&2; exit 2; }
APP_GROUP="${APP_GROUP:-$(id -gn "$APP_USER")}"
getent group "$APP_GROUP" >/dev/null || { echo "group '$APP_GROUP' does not exist" >&2; exit 2; }
APP_UID="$(id -u "$APP_USER")"

# ---------------------------------------------------------------------------------------------------------------------
# layout. The spool root is root-owned: the application cannot rename or replace results/ with its own directory.
# ---------------------------------------------------------------------------------------------------------------------
for d in "$OPT" "$ETC" "$VAR" "$SPOOL"; do ensure_dir "$d" root root 0755; done
ensure_dir "$SPOOL/pending" "$APP_USER" root 0750
ensure_dir "$SPOOL/cancel" "$APP_USER" root 0750
ensure_dir "$SPOOL/fence" "$APP_USER" root 0750
ensure_dir "$SPOOL/processing" root root 0700
ensure_dir "$SPOOL/results" root "$APP_GROUP" 0750
ensure_dir "$STATE" root root 0750
ensure_dir "$STATE/last-good" root root 0750
ensure_dir "$NGINX_D" root root 0755
ensure_dir "$SNIPPETS" root root 0755
ensure_dir "$ACME_WEBROOT" root root 0755
ensure_dir "$HOOK_DIR" root root 0755

# ---------------------------------------------------------------------------------------------------------------------
# code (root-owned, not writable by the application). The previous version is kept as *.prev for --rollback.
# ---------------------------------------------------------------------------------------------------------------------
[ -f "$SRC_DIR/rastisi_domain_agent.py" ] || { echo "rastisi_domain_agent.py is missing next to install.sh" >&2; exit 2; }
if [ "$CHECK" = 0 ]; then python3 -c "import ast,sys; ast.parse(open(sys.argv[1]).read())" "$SRC_DIR/rastisi_domain_agent.py"; fi
ensure_file "$SRC_DIR/rastisi_domain_agent.py" "$AGENT" root root 0644 keep

# ---------------------------------------------------------------------------------------------------------------------
# configuration (operator-owned: created once, afterwards audited only)
# ---------------------------------------------------------------------------------------------------------------------
if [ ! -e "$CONFIG" ] && [ "$CHECK" = 0 ]; then
  case "$ACME_EMAIL" in ""|*CHANGE_ME*|*" "*) echo "--acme-email is required for a new config" >&2; exit 2 ;; esac
  case "$ACME_SERVER" in ""|https://*) ;; *) echo "--acme-server must be an https URL" >&2; exit 2 ;; esac
  python3 - "$SRC_DIR/examples/agent.json.example" "$CONFIG" "$APP_UID" "$APP_GROUP" "$ACME_EMAIL" "$ACME_SERVER" \
           "$SPOOL" "$STATE" "$NGINX_D" "$ACME_WEBROOT" "$LE" "$SNIPPETS" <<'PY'
import json, os, sys
src, dst, uid, group, email, server, spool, state, nginx_d, webroot, le, snippets = sys.argv[1:]
cfg = json.load(open(src))
cfg.update({"spool_dir": spool, "state_dir": state, "nginx_conf_dir": nginx_d, "acme_webroot": webroot, "letsencrypt_dir": le,
            "app_snippet": os.path.join(snippets, "rastisi-app-locations.conf"), "ssl_snippet": os.path.join(snippets, "rastisi-ssl.conf"),
            "acme_email": email, "acme_server": server, "allowed_job_uids": [int(uid)], "agent_uid": 0, "results_group": group})
tmp = dst + ".new"
fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
with os.fdopen(fd, "w") as handle:
    json.dump(cfg, handle, indent=2, sort_keys=True); handle.write("\n")
os.replace(tmp, dst)
PY
  chown root:root "$CONFIG"; chmod 0644 "$CONFIG"; say "created $CONFIG (operator-owned from now on; never overwritten)"; CHANGED=1
fi
if [ -e "$CONFIG" ]; then
  [ "$(stat -c '%u' "$CONFIG")" = 0 ] && [ -z "$(find "$CONFIG" -perm /022 2>/dev/null)" ] || problem "$CONFIG must be root-owned and not group/world-writable"
  python3 - "$CONFIG" "$APP_UID" "$APP_GROUP" <<'PY' || problem "config audit failed (see lines above)"
import json, sys
cfg = json.load(open(sys.argv[1])); uid, group = int(sys.argv[2]), sys.argv[3]
bad = []
if uid not in cfg.get("allowed_job_uids", []): bad.append(f"allowed_job_uids does not contain the application uid {uid}")
if 0 in cfg.get("allowed_job_uids", []) and uid != 0: bad.append("allowed_job_uids contains root; only the application user may submit jobs")
if cfg.get("results_group") != group: bad.append(f"results_group is {cfg.get('results_group')!r}, expected {group!r}")
if "CHANGE_ME" in str(cfg.get("acme_email", "")): bad.append("acme_email is still the placeholder")
for line in bad: print("config:", line)
sys.exit(1 if bad else 0)
PY
else
  problem "$CONFIG does not exist"
fi

# ---------------------------------------------------------------------------------------------------------------------
# systemd units, certbot deploy hook. Rendered from the reviewed examples; enabling is a separate, explicit decision.
# ---------------------------------------------------------------------------------------------------------------------
ensure_dir "$SYSTEMD" root root 0755
work="$(mktemp -d)"; trap 'rm -rf "$work"' EXIT
for unit in rastisi-domain-agent.service rastisi-domain-agent.timer; do
  render "$SRC_DIR/examples/$unit" > "$work/$unit"
  ensure_file "$work/$unit" "$SYSTEMD/$unit" root root 0644 keep
done
render "$SRC_DIR/examples/certbot-reload-hook.sh" > "$work/hook.sh"
ensure_file "$work/hook.sh" "$HOOK_DIR/rastisi-reload.sh" root root 0755

if [ "$CHECK" = 0 ] && [ -z "$ROOT" ] && command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
  if [ "$CHANGED" = 1 ]; then systemctl daemon-reload; fi
  if [ "$ENABLE" = 1 ]; then systemctl enable --now rastisi-domain-agent.timer; say "enabled rastisi-domain-agent.timer"; fi
fi

# ---------------------------------------------------------------------------------------------------------------------
# result
# ---------------------------------------------------------------------------------------------------------------------
if [ "${#PROBLEMS[@]}" -gt 0 ]; then say "FAILED: ${#PROBLEMS[@]} problem(s)"; exit 1; fi
if [ "$CHECK" = 1 ]; then say "OK: layout, ownership, code, config, units and hook match"; exit 0; fi
if [ "$CHANGED" = 1 ]; then say "OK: installed/updated. Next: nginx include line (reviewed, manual), agent check, then --enable"; else say "OK: unchanged (already installed)"; fi
