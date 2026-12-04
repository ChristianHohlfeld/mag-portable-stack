#!/usr/bin/env bash
# forma layer of a deploy: installs the forma binaries ops/forma/bootstrap.sh
# built from the pinned source under /opt/mag-forma and the bridge's unit
# (mag-forma.service, forma's MCP server over HTTP on 127.0.0.1:8797 for the
# room's plugins), and restarts the bridge only when its code, unit or forma
# changed. Optional: without a build the bridge stays off and the plugin is
# simply not connectable.
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo 'root required' >&2; exit 1; }
SOURCE="$(cd -- "$(dirname -- "$(readlink -f "$0")")/../.." && pwd)"
owner=$(stat -c %U "$SOURCE")
home=$(getent passwd "$owner" | cut -d: -f6)
read -r VERSION COMMIT SHA256 _ RUST < "$SOURCE/ops/forma/forma.lock"
NAME="forma-$VERSION-${COMMIT:0:12}"
CACHED="${MAG_FORMA_CACHE:-$home/.cache/mag-stack}/forma/$NAME"
UNIT=/etc/systemd/system/mag-forma.service
if [[ "$(cat "/opt/mag-forma/$NAME/.mag-verified" 2>/dev/null)" != "$SHA256 rust-$RUST" ]]; then
  if [[ ! -x $CACHED/bin/forma-mcp || "$(cat "$CACHED/.mag-verified" 2>/dev/null)" != "$SHA256 rust-$RUST" ]]; then
    echo 'forma: not built; the forma plugin stays off (run ops/forma/bootstrap.sh)' >&2
    exit 0
  fi
  # A copy of its own, root's and read-only for the bridge: put in place complete.
  install -d -m 0755 /opt/mag-forma
  rm -rf -- "/opt/mag-forma/.$NAME.next"
  cp -a --no-preserve=ownership "$CACHED" "/opt/mag-forma/.$NAME.next"
  chown -R root:root "/opt/mag-forma/.$NAME.next"
  chmod -R go-w,a+rX "/opt/mag-forma/.$NAME.next"
  rm -rf -- "/opt/mag-forma/$NAME"
  mv "/opt/mag-forma/.$NAME.next" "/opt/mag-forma/$NAME"
fi
ln -sfn "$NAME" /opt/mag-forma/current
changed=0
if ! cmp -s "$SOURCE/ops/forma/mag-forma.service" "$UNIT"; then
  install -m 0644 "$SOURCE/ops/forma/mag-forma.service" "$UNIT"
  systemctl daemon-reload
  changed=1
fi
systemctl enable mag-forma.service >/dev/null 2>&1 || :
# Sessions (a bot's forma scene) live in the bridge: only a changed bridge,
# unit or forma build is worth ending them.
rev=$(cat "$SOURCE/ops/forma/bridge.py" "$UNIT" "/opt/mag-forma/$NAME/.mag-verified" | sha256sum | cut -d' ' -f1)
if (( changed )) || [[ $(cat /run/mag-forma.rev 2>/dev/null) != "$rev" ]] || ! systemctl is-active --quiet mag-forma.service; then
  systemctl restart mag-forma.service
  printf '%s\n' "$rev" > /run/mag-forma.rev
fi
for _ in $(seq 1 40); do
  if curl --noproxy '*' -fsS --max-time 5 http://127.0.0.1:8797/api/forma/health 2>/dev/null | grep -q '"ok": true'; then
    echo "forma: mag-forma is ready (forma $VERSION, MCP at http://127.0.0.1:8797/mcp)"
    exit 0
  fi
  sleep 0.5
done
echo 'forma: mag-forma does not answer (journalctl -u mag-forma)' >&2
exit 1
