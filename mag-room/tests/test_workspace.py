#!/usr/bin/env python3
"""The computer beside the chat in a real browser: bots, browser, terminal,
files, its care and the steps, against a real room with a scripted model and a
fake VM (workspace.js does the clicking). WebRTC runs between two peers of the
page itself, so the channel protocol is real and the VM is not. Needs Chrome
(CHROME_BIN) and playwright-core (NODE_PATH). Never against the live room."""
import base64
import os
import pathlib
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_native as fixture  # noqa: E402

# A picture that a browser can decode (144 x 90, blue).
fixture.JPEG = base64.b64decode("/9j/4AAQSkZJRgABAgAAAQABAAD//gAQTGF2YzYwLjMxLjEwMgD/2wBDAAgoKC8oLzc3Nzc3N0E8QUNDQ0FBQUFDQ0NISEhVVVVISEhDQ0hIUFBVVVxfXFdXVVdfX2RkZHh4c3OMjJGsrM//xABNAAEBAAAAAAAAAAAAAAAAAAAABgEBAQEAAAAAAAAAAAAAAAAAAAUHEAEAAAAAAAAAAAAAAAAAAAAAEQEAAAAAAAAAAAAAAAAAAAAA/8AAEQgAWgCQAwEiAAIRAAMRAP/aAAwDAQACEQMRAD8AlwGhooAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAD/9k=")
ORDERS = {
    "lange": {"name": "shell", "arguments": {"command": "echo anfang; sleep 1; echo mitte; sleep 20"}},
    "falsch": {"name": "shell", "arguments": {"command": "echo ausgabe; exit 3"}},
    "gut": {"name": "shell", "arguments": {"command": "echo gelungen"}},
    "kaufen": {"name": "consent", "arguments": {"action": "buy", "what": "Test", "amount_eur": 1}},
    "browser": {"name": "browser_look", "arguments": {}},
}


def reply(body):
    last = body["messages"][-1]
    text = fixture.text_of(last["content"]) if last["role"] == "user" else ""
    for word, call in ORDERS.items():
        if "Bitte " + word in text:
            return {"content": "", "tool_calls": [call]}
    return "Fertig."


guest = fixture.FakeBrowser()
room = fixture.Room(connect_events=False, vms=True, MAG_ROOM_BROWSER_ADDR="127.0.0.1:%d" % guest.port)
try:
    home = pathlib.Path(room.env["MAG_ROOM_GUEST_HOME"])
    home.mkdir(parents=True, exist_ok=True)
    (home / "notiz.txt").write_text("Testinhalt")
    room.lena.reply = reply
    code = subprocess.run(["node", str(HERE / "workspace.js"), room.url("/"), *sys.argv[1:]], timeout=400).returncode
finally:
    room.close()
    guest.close()
sys.exit(code)
