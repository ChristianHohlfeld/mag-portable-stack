#!/usr/bin/env bash
# Writes ops/promptgraph/promptgraph.lock from a promptgraph.de checkout at the
# commit that https://promptgraph.de serves (its main):
#   bash ops/promptgraph/update-lock.sh /path/to/promptgraph.de
set -euo pipefail
src=${1:?path to a promptgraph.de checkout}
here=$(cd -- "$(dirname -- "$0")" && pwd)
commit=$(git -C "$src" rev-parse HEAD)
{
  echo "# Promptgraph's MCP server for Grok and other cloud AIs: the files ops/promptgraph/install.sh"
  echo "# fetches from https://promptgraph.de (GitHub Pages of promptgraph.de main) and checks."
  echo "# commit $commit"
  for f in abo.js cli.js mcp.js src/apps.js src/files.js src/flow.js src/format.js src/headless.js src/llm.js src/protocol.js src/run.js; do
    printf '%s  %s\n' "$(git -C "$src" show "HEAD:$f" | sha256sum | cut -d' ' -f1)" "$f"
  done
} > "$here/promptgraph.lock"
