#!/usr/bin/env python3
"""The page in a real browser against a real room (scripted model): the header,
every setting, the bot's computer, a chat answer and the sheets of a video. Needs Chrome (CHROME_BIN)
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
    room.api("POST", "/api/message", {"text": "Ein Fuchs läuft. Er sagt: „Kalt!“", "mode": "video"})
    code = subprocess.run(["node", str(HERE / "page.js"), room.url("/"), *sys.argv[1:]], timeout=240).returncode
finally:
    room.close()
sys.exit(code)
