#!/bin/bash
cd "$HOME/s23ctl" || exit 1
exec /usr/bin/python3 -u reconnect.py
