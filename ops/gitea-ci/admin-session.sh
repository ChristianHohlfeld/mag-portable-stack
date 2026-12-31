# Sourced only by root-owned provisioning helpers. No token/password in argv/logs.
set +x
set -euo pipefail
[[ $EUID == 0 ]] || exit 1
run=${MAG_RUN_DIR:-/run}
cli() { runuser -u git -- /usr/local/bin/gitea --config /etc/gitea/app.ini admin user "$@"; }
# One session at a time. So whatever is there under this name now was left by a
# session that was killed (a restart in the middle), and goes before the next
# one is made: a temporary administrator never stays.
exec {admin_lock}> "$run/mag-gitea-admin.lock"
flock -w 180 "$admin_lock"
sweep_admins() {
 local name
 while read -r name; do cli delete --username "$name" --purge >/dev/null; done \
  < <(cli list --admin 2>/dev/null | awk '$2 ~ /^mag-ci-setup-[0-9a-f]+$/ {print $2}')
 rm -rf -- "$run"/mag-gitea-admin.????????
}
# Gitea never deletes its last administrator. A fresh installation has none,
# so the first temporary one could not be taken away again and every later
# session stopped at the sweep. One standing administrator of the host is made
# then: its random password is not kept anywhere. The owner sets one with
# "gitea admin user change-password --username mag-admin" to use the account.
if ! cli list --admin 2>/dev/null | awk 'NR>1 && $2 !~ /^mag-ci-setup-[0-9a-f]+$/ {found=1} END {exit !found}'; then
 cli create --username mag-admin --email mag-admin@mag.local --random-password --random-password-length 48 --admin --must-change-password=true >/dev/null
fi
sweep_admins
session=$(mktemp -d "$run/mag-gitea-admin.XXXXXXXX");chmod 700 "$session"
admin="mag-ci-setup-$(od -An -N6 -tx1 /dev/urandom | tr -d ' \n')"
cleanup_admin() { cli delete --username "$admin" --purge >/dev/null 2>&1 || true;rm -rf "$session"; }
trap cleanup_admin EXIT
# Gitea forbids administrator Bot accounts. Reuse the existing root-only
# throw-away regular-admin pattern; no password is disclosed or web session
# created, global human 2FA is never disabled, and all credentials are purged.
cli create --username "$admin" --email "$admin@mag.local" --random-password --random-password-length 32 --admin --must-change-password=false >/dev/null
cli generate-access-token --username "$admin" --token-name setup --scopes write:admin,write:repository,write:organization,read:user --raw > "$session/token"
printf 'Authorization: token %s\n' "$(tr -d '\r\n' < "$session/token")" > "$session/header"
api() {
 local method=$1 path=$2 body=${3:-}
 api_status=""
 local args=(-sS --max-time 30 -o "$session/reply" -w '%{http_code}' -X "$method" -H @"$session/header" -H 'Content-Type: application/json')
 [[ -z $body ]] || args+=(--data-binary @"$body")
 api_status=$(curl "${args[@]}" "http://127.0.0.1:3000/api/v1$path") || { api_status=""; return 1; }
 [[ $api_status =~ ^2[0-9][0-9]$ ]] || { echo "Gitea setup API failed: HTTP $api_status" >&2;return 1; }
}
