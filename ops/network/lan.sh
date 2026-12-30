#!/usr/bin/env bash
# Apply only from a local console. Keep both inputs until the live route works.
set -euo pipefail
here=$(cd -- "$(dirname -- "$0")" && pwd)
state=/var/lib/mag-hardware/before
file=/etc/netplan/95-mag-lan.yaml
dhcp=/etc/netplan/90-mag-any-port.yaml
for tool in netplan ip arping ping jq curl getent python3; do
  command -v "$tool" >/dev/null || { echo "LAN: $tool fehlt" >&2; exit 1; }
done
/usr/bin/python3 -I -c 'import yaml' || { echo 'LAN: python3-yaml fehlt' >&2; exit 1; }
journal() { python3 -I "$here/../hardware/snapshot.py" "$1" / "$state" "${@:2}"; }
route() {
  ip -j -4 route show default | jq -er 'select(length==1)|.[0]|select((.dev|test("^en[a-zA-Z0-9_.-]+$")) and .gateway)|[.dev,.gateway]|join(" ")'
}
address() {
  ip -j -4 addr show dev "$1" | jq -er '.[0].addr_info | map(select(.scope=="global")) | select(length==1) | .[0] | .local+"/"+(.prefixlen|tostring)'
}
check() {
  local dev=${1%% *}
  [[ $(route) == "$1" && $(address "$dev") == "$2" ]] &&
    ping -c 1 -W 3 -I "$dev" "${1#* }" >/dev/null &&
    getent ahostsv4 github.com >/dev/null &&
    curl --noproxy '*' -fsS --max-time 10 -o /dev/null https://github.com/
}
static() {
  [[ -f $file && ! -L $file && ! -e $dhcp ]] &&
    { [[ ! -d $state ]] || journal check-lan; } &&
    netplan get | /usr/bin/python3 -I "$here/lan-check.py" "$1" &&
    check "$1 192.168.0.1" 192.168.0.65/24
}
case ${1:-} in
  --tools) exit 0 ;;
  --check) current=$(route); static "${current%% *}"; exit ;;
  --console|--snapshot|--restore) [[ $EUID == 0 ]] ;;
  *) exit 2 ;;
esac
umask 077
if [[ $1 == --restore ]]; then
  [[ ${2:-} == "$state" ]]
  journal pre-restore
  read -r old gateway oldip < "$state/lan-before"
  expected="$old $gateway"
  if [[ ! -e $dhcp ]] && { { [[ ! -e $file && ! -e $state/files$file ]]; } ||
       cmp -s "$file" "$state/files$file"; } && check "$expected" "$oldip"; then exit 0; fi
elif [[ $1 == --console && -d $state ]]; then
  journal pre-restore
fi
if [[ $1 != --snapshot ]]; then
  [[ -t 0 ]] || { echo 'Lokale Konsole erforderlich' >&2; exit 2; }
fi
original=$(route || :)
dev=${original%% *}
ip0=
if [[ -n $original ]]; then ip0=$(address "$dev" || :); fi
if [[ $1 != --restore ]]; then
  [[ -n $ip0 && -e /sys/class/net/$dev/device ]]
  check "$original" "$ip0"
  if [[ $1 == --snapshot ]]; then
    [[ ! -e $dhcp && ! -L $dhcp ]] || { echo "LAN: $dhcp schon vorhanden" >&2; exit 1; }
    echo "$original $ip0"
    exit
  fi
fi
tmp=$(mktemp -d /etc/netplan/.mag.XXXXXXXX)
trap 'rm -rf -- "$tmp"' EXIT
for path in "$file" "$dhcp"; do
  [[ ! -L $path ]]
  if [[ -e $path ]]; then cp -a "$path" "$tmp/"; fi
done
replace() {
  cp -aT "$1" "$tmp/replacement"
  mv -T "$tmp/replacement" "$2"
}
rollback() {
  trap - EXIT
  for path in "$file" "$dhcp"; do
    if [[ -f $tmp/${path##*/} ]]; then replace "$tmp/${path##*/}" "$path"; else rm -f "$path"; fi
  done
  netplan generate && netplan apply && [[ -n $ip0 ]] && check "$original" "$ip0" ||
    { echo "LAN-Rückfall prüfen, Kopien in $tmp" >&2; exit 3; }
  rm -rf -- "$tmp"
  exit 1
}
if [[ $1 == --restore ]]; then
  trap rollback EXIT
  for path in "$file" "$dhcp"; do
    if [[ -f $state/files$path ]]; then replace "$state/files$path" "$path"; else rm -f "$path"; fi
  done
else
  cat > "$tmp/static" <<YAML
network:
  version: 2
  ethernets:
    $dev:
      dhcp4: false
      addresses: [192.168.0.65/24]
      routes:
        - {to: default, via: 192.168.0.1}
      nameservers: {addresses: [192.168.0.1, 1.1.1.1]}
YAML
  if [[ -d $state ]]; then journal lan "$tmp/static"; fi
  if [[ -e $file ]]; then
    if cmp -s "$file" "$tmp/static"; then
      if [[ ! -e $dhcp ]] && static "$dev"; then exit 0; fi
    else
      [[ -d $state && -f $state/files$file ]] && cmp -s "$file" "$state/files$file" || exit 1
    fi
  fi
  if [[ -e $dhcp ]]; then [[ -d $state && ! -e $state/files$dhcp ]]; fi
  if [[ $ip0 != 192.168.0.65/24 ]]; then arping -D -c 3 -I "$dev" 192.168.0.65; fi
  trap rollback EXIT
  mv "$tmp/static" "$file"
  rm -f "$dhcp"
fi
netplan generate
netplan try --timeout 120
if [[ $1 == --restore ]]; then
  check "$expected" "$oldip"
else
  static "$dev"
fi
trap - EXIT
rm -rf -- "$tmp"
