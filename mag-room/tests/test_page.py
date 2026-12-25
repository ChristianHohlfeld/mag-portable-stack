#!/usr/bin/env python3
"""The page in a real browser against a real room (scripted model): the header,
every setting, the bot's computer and a chat answer. Needs Chrome (CHROME_BIN)
and playwright-core (NODE_PATH); page.js does the clicking."""
import os
import pathlib
import subprocess
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from test_native import Room, text_of  # noqa: E402

room = Room(connect_events=False)
try:
    def reply(body):
        if "langsam" in text_of(body["messages"][-1]["content"]):
            time.sleep(8)
        return "Hallo Chris, **alles läuft**."
    room.lena.reply = reply
    code = subprocess.run(["node", str(HERE / "page.js"), room.url("/")], timeout=240).returncode
finally:
    room.close()
sys.exit(code)
