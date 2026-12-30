#!/bin/bash
umask 077
export ADB_MDNS_AUTO_CONNECT=0
cd ~/s23ctl || exit 1
while true; do ~/s23venv/bin/uvicorn s23d:app --host 127.0.0.1 --port 8700 --no-access-log --timeout-keep-alive 900 >>s23d.log 2>&1; sleep 3; done
