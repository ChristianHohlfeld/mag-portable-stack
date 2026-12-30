#!/usr/bin/env bash
# GitHub-hosted CI only. No calls to MAG, no routes, no real phone.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted && $EUID != 0 ]] || exit 77
if ! command -v nft >/dev/null; then
  sudo apt-get -y --no-install-recommends install nftables || {
    sudo apt-get update
    sudo apt-get -y --no-install-recommends install nftables
  }
fi
owner=$(id -u)
rules=$(mktemp)
trap 'rm -f "$rules"' EXIT
sed "s/@OWNER_UID@/$owner/g" ops/host/s23-local.nft.in > "$rules"
sudo unshare --net -- bash -seu -- "$rules" "$owner" <<'NET'
ip link set lo up
nft -c -f "$1"
nft -f "$1"
nft -f "$1"
python3 -I - "$2" <<'PY'
import os
import socket
import sys

owner = int(sys.argv[1])
# Only synthetic accept sockets inside this new network namespace.
for port in (5037, 8700, 8710, 8711, 8720, 18767, 27197, 27199, 29000):
    with socket.socket() as server:
        server.bind(('127.0.0.1', port))
        server.listen(4)
        for uid in (0, owner, 65534):
            os.seteuid(uid)
            try:
                with socket.socket() as client:
                    client.settimeout(2)
                    ok = client.connect_ex(server.getsockname()) == 0
            finally:
                os.seteuid(0)
            if ok != (uid in (0, owner) or port == 29000):
                sys.exit('Unexpected local S23 access decision')
print('Phone firewall: owner, root, unrelated account and independent port OK')
PY
NET
