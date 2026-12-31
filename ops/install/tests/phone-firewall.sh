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
for port in (4844, 8799, 5037, 8700, 8710, 8711, 8720, 18767, 27197, 27199, 29000):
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
sudo unshare --mount --net bash -seu -- "$rules" <<'NET'
ip link set lo up
mount --make-rprivate /
mkdir -p /run/netns
mount -t tmpfs tmpfs /run/netns
ip netns add peer
ip link add guest type veth peer name client
ip link set client netns peer
ip addr add 192.0.2.1/24 dev guest
ip link set guest up
ip -n peer addr add 192.0.2.2/24 dev client
ip -n peer link set client up
nft -f "$1"
expected=$(nft -ns list table inet mag_s23)
nft flush chain inet mag_s23 input
[[ $(nft -ns list table inet mag_s23) != "$expected" ]]
nft -f "$1"
[[ $(nft -ns list table inet mag_s23) == "$expected" ]]
python3 -I - <<'PY'
import socket,subprocess
for port in (4844,8799,8700,29000):
    with socket.socket() as server:
        server.bind(('0.0.0.0',port))
        server.listen(1)
        program = f"""import socket
with socket.socket() as s:
    s.settimeout(1)
    if (s.connect_ex(('192.0.2.1',{port}))==0) != {port==29000}: raise SystemExit(1)
"""
        subprocess.run(['ip','netns','exec','peer','python3','-I','-c',program],check=True)
with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as receiver:
    receiver.bind(('0.0.0.0',2021))
    receiver.settimeout(1)
    subprocess.run(['ip','netns','exec','peer','python3','-I','-c',
        "import socket; socket.socket(socket.AF_INET,socket.SOCK_DGRAM).sendto(b'x',('192.0.2.1',2021))"],check=True)
    try: receiver.recv(1)
    except socket.timeout: pass
    else: raise SystemExit('unexpected UDP access')
PY
ip netns del peer
NET
