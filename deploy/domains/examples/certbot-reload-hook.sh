#!/bin/sh
# /etc/letsencrypt/renewal-hooks/deploy/rastisi-reload.sh (mode 0755, root). certbot's own timer renews certificates too; this makes
# sure Nginx actually starts serving a renewed certificate. Validates before reloading; never restarts.
set -eu
/usr/sbin/nginx -t >/dev/null 2>&1 && /usr/sbin/nginx -s reload
