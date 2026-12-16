#!/usr/bin/env bash
# Promptgraph layer of a deploy: Promptgraph's MCP server over HTTP on
# 127.0.0.1:18791, public through the Gitea Funnel as
#   https://<tailnet name>/promptgraph/mcp
# (ops/gitea-ci/public.nginx.in), so Grok (Grokbot, grok.com Connectors) can
# use it. Grok needs a public HTTPS address; the key keeps everyone else out.
# The files come from https://promptgraph.de and must match
# ops/promptgraph/promptgraph.lock; a verified copy stays in /opt/mag-promptgraph.
# When the site has moved on, the last verified copy keeps running: update the
# lock (ops/promptgraph/update-lock.sh) to take the new one.
# Never prints the key. Read it with: sudo cat /etc/mag-stack/promptgraph-mcp.env
#   sudo bash ops/promptgraph/install.sh
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo 'root required' >&2; exit 1; }
SOURCE="$(cd -- "$(dirname -- "$(readlink -f "$0")")/../.." && pwd)"
LOCK=$SOURCE/ops/promptgraph/promptgraph.lock
SITE=${MAG_PROMPTGRAPH_SITE:-https://promptgraph.de}
BASE=${MAG_PROMPTGRAPH_BASE:-/opt/mag-promptgraph}
ENVFILE=${MAG_PROMPTGRAPH_ENV:-/etc/mag-stack/promptgraph-mcp.env}
UNIT=/etc/systemd/system/mag-promptgraph-mcp.service
PORT=18791

command -v node >/dev/null || { echo 'promptgraph: node missing (apt-get install nodejs); Promptgraph for Grok stays off' >&2; exit 0; }
commit=$(sed -n 's/^# commit \([0-9a-f]\{40\}\)$/\1/p' "$LOCK")
[[ -n $commit ]] || { echo "promptgraph: no commit in $LOCK" >&2; exit 1; }
NAME=promptgraph-${commit:0:12}
sum=$(grep -v '^#' "$LOCK" | sha256sum | cut -d' ' -f1)

if [[ "$(cat "$BASE/$NAME/.mag-verified" 2>/dev/null)" != "$sum" ]]; then
  tmp=$(mktemp -d)
  trap 'rm -rf -- "$tmp"' EXIT
  while read -r hash file; do
    [[ -n $hash && $hash != \#* ]] || continue
    [[ $file =~ ^[a-z]+(/[a-z]+)?\.js$ ]] || { echo "promptgraph: bad path in lock: $file" >&2; exit 1; }
    mkdir -p "$tmp/$(dirname "$file")"
    curl --proto '=https' --tlsv1.2 -fsSL --max-time 30 -o "$tmp/$file" "$SITE/$file" || {
      echo "promptgraph: cannot fetch $SITE/$file; the last verified copy keeps running" >&2; exit 0; }
    if [[ "$(sha256sum "$tmp/$file" | cut -d' ' -f1)" != "$hash" ]]; then
      echo "promptgraph: $file on $SITE differs from the lock (the site moved on: ops/promptgraph/update-lock.sh); the last verified copy keeps running" >&2
      exit 0
    fi
  done < "$LOCK"
  node "$tmp/cli.js" guide >/dev/null
  printf '%s\n' "$sum" > "$tmp/.mag-verified"
  install -d -m 0755 "$BASE"
  rm -rf -- "$BASE/.$NAME.next" "$BASE/$NAME"
  cp -a --no-preserve=ownership "$tmp" "$BASE/.$NAME.next"
  chown -R root:root "$BASE/.$NAME.next"
  chmod -R go-w,a+rX "$BASE/.$NAME.next"
  mv "$BASE/.$NAME.next" "$BASE/$NAME"
fi
ln -sfn "$NAME" "$BASE/current"

if [[ ! -s $ENVFILE ]]; then
  install -d -m 0755 "$(dirname "$ENVFILE")"
  ( umask 077; printf 'PROMPTGRAPH_MCP_KEY=%s\n' "$(openssl rand -hex 32)" > "$ENVFILE" )
  echo "promptgraph: new key in $ENVFILE (sudo cat it once for Grok)"
fi
chmod 0600 "$ENVFILE"

changed=0
if ! cmp -s "$SOURCE/ops/promptgraph/mag-promptgraph-mcp.service" "$UNIT"; then
  install -m 0644 "$SOURCE/ops/promptgraph/mag-promptgraph-mcp.service" "$UNIT"
  systemctl daemon-reload
  changed=1
fi
systemctl enable mag-promptgraph-mcp.service >/dev/null 2>&1 || :
# Runs live in memory: restart only for a new copy, unit or key.
rev=$(cat "$BASE/$NAME/.mag-verified" "$UNIT" "$ENVFILE" | sha256sum | cut -d' ' -f1)
if (( changed )) || [[ $(cat /run/mag-promptgraph-mcp.rev 2>/dev/null) != "$rev" ]] || ! systemctl is-active --quiet mag-promptgraph-mcp.service; then
  systemctl restart mag-promptgraph-mcp.service
  printf '%s\n' "$rev" > /run/mag-promptgraph-mcp.rev
fi
# Without a key it must say 401: then it is up and closed.
for _ in $(seq 1 40); do
  code=$(curl --noproxy '*' -s -o /dev/null -w '%{http_code}' --max-time 5 -X POST -H 'Content-Type: application/json' -d '{"jsonrpc":"2.0","id":1,"method":"ping"}' "http://127.0.0.1:$PORT/mcp" || true)
  if [[ $code == 401 ]]; then
    echo "promptgraph: ready ($NAME), MCP for Grok at https://<tailnet name>/promptgraph/mcp with the key"
    exit 0
  fi
  sleep 0.5
done
echo 'promptgraph: mag-promptgraph-mcp does not answer (journalctl -u mag-promptgraph-mcp)' >&2
exit 1
