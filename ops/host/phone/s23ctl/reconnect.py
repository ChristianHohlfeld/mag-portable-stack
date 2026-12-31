#!/usr/bin/python3
"""Reconnect only the configured paired S23; prefer USB, otherwise discover TLS ADB.

CRITICAL: never call "adb tcpip" on a live wireless session — it restarts adbd
and drops every open socket (scrcpy video → EOF / "video ended").
Also never disconnect the endpoint written in serial while it is still "device".
"""
import fcntl, os, subprocess, time
from pathlib import Path
os.umask(0o077)
ROOT=Path.home()/"s23ctl"
ADB="/usr/bin/adb"
PHONE=os.environ["S23_PHONE_SERIAL"]
TAILNET=os.environ["S23_ADB_ADDRESS"]
SERIAL=ROOT/"serial"
lock=open(ROOT/"reconnect.lock","w")
try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
except BlockingIOError: raise SystemExit(0)
os.environ["ADB_MDNS_AUTO_CONNECT"]="0"
def adb(*args):
    try:
        p=subprocess.run([ADB,*args],capture_output=True,text=True,timeout=8)
        return p.stdout.strip() if p.returncode==0 else ""
    except subprocess.TimeoutExpired: return ""
def devices():
    return [line.split()[:2] for line in adb("devices").splitlines()[1:] if len(line.split())>=2]
def ours(endpoint):
    return adb("-s",endpoint,"shell","getprop","ro.serialno")==PHONE
def tick():
    rows=devices()
    good=[ep for ep,state in rows if state=="device" and ours(ep)]
    previous=SERIAL.read_text().strip() if SERIAL.exists() else ""
    # DUAL-ADB FIX: Tailnet is always preferred. If Tailnet is not up yet, try it.
    if TAILNET not in good:
        adb("connect",TAILNET)
        if ours(TAILNET): good.append(TAILNET)
    if TAILNET in good:
        if previous!=TAILNET:
            SERIAL.with_suffix(".tmp").write_text(TAILNET+"\n"); SERIAL.with_suffix(".tmp").replace(SERIAL)
            print(time.strftime("%F %T"),"S23 connected",flush=True)
        # drop every other wireless endpoint (LAN :5555, mdns TLS) -> no dual adb
        for ep,state in rows:
            if ep in good and ep!=TAILNET and ep!=PHONE and (":" in ep or "_adb-tls" in ep):
                adb("disconnect",ep)
                print(time.strftime("%F %T"),"disconnected duplicate",flush=True)
        return
    # If current serial still good, keep it — do not flap to Tailnet/TLS.
    if previous and previous in good:
        chosen=previous
    else:
        if PHONE not in good and TAILNET not in good:
            adb("connect",TAILNET)
            if ours(TAILNET): good.append(TAILNET)
        if not good:
            for line in adb("mdns","services").splitlines():
                if PHONE not in line or "_adb-tls-connect._tcp" not in line: continue
                ep=line.split()[-1]
                adb("connect",ep)
                if ours(ep):
                    good=[ep]
                    break
        if not good: return
        # Prefer USB, then any already-open :5555, then Tailnet, then TLS
        def rank(ep):
            if ep==PHONE: return (0,ep)
            if ep.endswith(":5555"): return (1,ep)
            if ep==TAILNET: return (2,ep)
            return (3,ep)
        good.sort(key=rank)
        chosen=good[0]
        # Only from USB: enable tcp mode once. Never on host:port (restarts adbd).
        if ":" not in chosen:
            pass  # DISABLED tcpip — restarts adbd / kills scrcpy
            # adb("-s",chosen,"tcpip","5555")
            time.sleep(3)
            adb("connect",TAILNET)
            if ours(TAILNET):
                chosen=TAILNET
                good=[TAILNET]
        elif TAILNET not in good:
            # wireless already in tcp mode — connect Tailnet without restarting adbd
            adb("connect",TAILNET)
            if ours(TAILNET):
                # keep previous/LAN if set; only adopt Tailnet when nothing else
                if not previous:
                    chosen=TAILNET
    if chosen!=previous:
        temp=SERIAL.with_suffix(".tmp")
        temp.write_text(chosen+"\n")
        temp.replace(SERIAL)
        print(time.strftime("%F %T"),"S23 connected",flush=True)
    # Do NOT disconnect other endpoints of the same phone — that kills scrcpy
    # on the endpoint s23fast is using. Only drop true offline ghosts.
    for ep,state in rows:
        if state=="offline" and ep!=chosen and (ep==previous or ep.startswith(TAILNET.rsplit(":",1)[0]+":") or PHONE in ep):
            adb("disconnect",ep)
if __name__=="__main__":
    while True:
        try: tick()
        except Exception as exc: print("reconnect:",type(exc).__name__,flush=True)
        time.sleep(10)
