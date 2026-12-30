#!/usr/bin/env bash
# Install pinned Gitea 28.1.0. Secrets are generated on the host only.
# Does not print them. Does not restart a matching running binary unless --restart.
set -euo pipefail
[[ $EUID == 0 ]] || { echo 'root required' >&2; exit 1; }
restart=0
[[ "${1:-}" == --restart ]] && restart=1
[[ "${1:-}" == "" || "${1:-}" == --restart ]] || { echo 'Usage: install.sh [--restart]' >&2; exit 2; }
here=$(cd -- "$(dirname -- "$0")" && pwd)
ver=28.1.0
sha=ea93cfa4a300564ac457d3903469fea49ec5a4da37d0cebaa435f8e329ea64d0
artifact="gitea-${ver}-linux-amd64"
url="https://github.com/go-gitea/gitea/releases/download/v${ver}/${artifact}"
have=0
if [[ -x /usr/local/bin/gitea ]] && /usr/local/bin/gitea --version 2>/dev/null | grep -F "$ver" >/dev/null; then
  have=1
  echo "Gitea ${ver} already installed"
fi
if [[ $have == 0 ]]; then
  for cmd in curl sha256sum install; do command -v "$cmd" >/dev/null; done
  tmp=$(mktemp -d /var/tmp/mag-gitea.XXXXXXXX)
  trap 'rm -rf -- "$tmp"' EXIT
  curl --proto '=https' --tlsv1.2 -fSL --retry 3 --max-time 180 "$url" -o "$tmp/$artifact"
  printf '%s  %s\n' "$sha" "$tmp/$artifact" | sha256sum -c -
  install -m 0755 -o root -g root "$tmp/$artifact" /usr/local/bin/.gitea-next
  mv -f /usr/local/bin/.gitea-next /usr/local/bin/gitea
  /usr/local/bin/gitea --version | grep -F "$ver" >/dev/null
  rm -rf -- "$tmp"
  trap - EXIT
fi
if ! id git >/dev/null 2>&1; then
  useradd --system --create-home --home-dir /var/lib/gitea --shell /bin/bash --comment 'Gitea' git
fi
install -d -o git -g git -m 0750 /var/lib/gitea /var/lib/gitea/data /var/lib/gitea/data/lfs
[[ ! -L /etc/gitea ]]
install -d -o root -g git -m 0750 /etc/gitea
# Default repository root (APP_DATA_PATH/gitea-repositories): Gitea creates it
# only with the first repo, but the backup needs it on a blank host too.
install -d -o git -g git -m 0750 /var/lib/gitea/data/gitea-repositories
install -d -o git -g git -m 0750 /var/log/gitea
source "$here/../host.sh"
mag_render "$here/app.ini.example" | python3 -I "$here/config.py"
install -m 0644 "$here/gitea.service" /etc/systemd/system/gitea.service
systemctl daemon-reload
systemctl enable gitea.service
if systemctl is-active --quiet gitea.service; then
  if [[ $restart == 1 ]]; then
    systemctl restart gitea.service
    echo 'Restarted gitea because --restart was passed'
  else
    echo 'gitea is already running; binary on disk updates on the next restart'
  fi
else
  systemctl start gitea.service
  echo 'Started gitea'
fi
