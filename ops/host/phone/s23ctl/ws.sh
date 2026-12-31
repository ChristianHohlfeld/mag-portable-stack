#!/bin/bash
umask 077
export WS_HOST=127.0.0.1
[[ -n $WS_HOST ]] || exit 1
export ADB_MDNS_AUTO_CONNECT=0
export PATH=~/node-v20.18.0-linux-x64/bin:~/platform-tools:$PATH
cd ~/ws-scrcpy/dist || exit 1; while true; do node index.js >>~/s23ctl/ws.log 2>&1; sleep 3; done
