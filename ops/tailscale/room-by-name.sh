#!/usr/bin/env bash
# The room's vhost for this node's MagicDNS name, from the room's own template:
#   room-by-name.sh ops/private-access/mag-room.nginx.conf > conf.d/mag-room-ts.conf
# For a host whose domain has no DNS or certificate yet (MAG_TS_ROOM_PORT in
# /etc/mag-stack/host.env, docs/REBUILD.md "Zwischenstand"). tailscaled forwards
# that tailnet-only port as raw TLS with PROXY v2 to 127.0.0.1:4444, so the
# whois of the room names the device that asks, exactly as on 443. The
# certificate is the node's own (issue-tailscale-cert.sh). The port is never
# funneled, so the geo of the shared 443 listener is not needed here.
set -euo pipefail
here=$(cd -- "$(dirname -- "$0")" && pwd)
# shellcheck source=../host.sh
source "$here/../host.sh"
[[ $MAG_TS_NAME =~ ^[a-z0-9-]+\.[a-z0-9-]+\.ts\.net$ ]] || { echo 'room by name: MagicDNS name unknown' >&2; exit 1; }
tls=/etc/mag-nginx/tls/tailscale/$MAG_TS_NAME
out=$(mag_render "$1" | sed -n '/^server {/,$p' | sed \
  -e 's#^    listen 127\.0\.0\.1:4443 ssl http2 proxy_protocol;#    listen 127.0.0.1:4444 ssl http2 proxy_protocol;#' \
  -e "s#^    server_name .*;#    server_name $MAG_TS_NAME;#" \
  -e "s#^    ssl_certificate  .*;#    ssl_certificate     $tls.crt;#" \
  -e "s#^    ssl_certificate_key .*;#    ssl_certificate_key $tls.key;#" \
  -e '/^    if (\$mag_tailnet_ok = 0) { return 403; }$/d' \
  -e 's/\$mag_connection_upgrade/$mag_ts_connection_upgrade/g')
for want in 'listen 127.0.0.1:4444 ssl http2 proxy_protocol;' "server_name $MAG_TS_NAME;" "ssl_certificate     $tls.crt;" \
            "ssl_certificate_key $tls.key;" 'auth_request /_mag_whois;' 'deny all;'; do
  grep -Fq -- "$want" <<<"$out" || { echo "room by name: the room's template changed ($want)" >&2; exit 1; }
done
if grep -Eq '4443|mag_tailnet_ok|ssl_certificate[^;]*cert\.pem' <<<"$out"; then
  echo "room by name: the room's template changed" >&2
  exit 1
fi
cat <<'EOF'
# Written by ops/tailscale/room-by-name.sh from mag-room.nginx.conf. Do not edit.
map $http_upgrade $mag_ts_connection_upgrade {
    default upgrade;
    ''      close;
}
EOF
printf '%s\n' "$out"
