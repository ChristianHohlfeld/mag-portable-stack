import io, os, time, subprocess, threading
import uiautomator2 as u2
from fastapi import FastAPI, Response
ADB=os.path.expanduser("/usr/bin/adb"); SER=os.environ["S23_ADB_ADDRESS"]
os.environ["ADBUTILS_ADB_PATH"]=ADB
app=FastAPI(); lock=threading.Lock(); D={"d":None}
def sync_serial():
    global SER
    try:
        current=open(os.path.expanduser("~/s23ctl/serial")).read().strip()
    except OSError:
        return
    if current and current != SER:
        SER=current
        D["d"]=None
        p=SH.get("p")
        if p is not None:
            try: p.kill()
            except OSError: pass
        SH["p"]=None
def dev():
    sync_serial()
    if D["d"] is None: D["d"]=u2.connect(SER)
    return D["d"]

# ---- persistent adb shell for input ----
KEYS={"home":3,"back":4,"recent":187,"enter":66,"menu":82,"power":26,"volume_up":24,"volume_down":25,"delete":67,"del":67,"up":19,"down":20,"left":21,"right":22,"search":84,"camera":27}
SH={"p":None}; shlock=threading.Lock()
def _sh():
    p=SH["p"]
    if p is None or p.poll() is not None:
        p=subprocess.Popen([ADB,"-s",SER,"shell"],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,bufsize=1)
        SH["p"]=p
    return p
def sh(cmd,wait=True):
    with shlock:
        sync_serial()
        for attempt in (0,1):
            p=_sh()
            try:
                if not wait:
                    p.stdin.write(cmd+"\n"); p.stdin.flush(); return "ok"
                m="__D%d__"%time.time_ns()
                p.stdin.write(cmd+"; echo "+m+"\n"); p.stdin.flush()
                t=time.time()
                while time.time()-t<10:
                    l=p.stdout.readline()
                    if not l: raise IOError("shell closed")
                    if m in l: return "ok"
                raise IOError("timeout")
            except Exception as e:
                try: p.kill()
                except Exception: pass
                SH["p"]=None
                if attempt: return "error: %s"%e
def kc(k):
    key = str(KEYS.get(str(k).lower(), k))
    if not key.isascii() or not key.isdigit():
        raise ValueError("Invalid key")
    return key
def _drain():
    # background reader not needed for wait=False writes beyond pipe buffer; keep stdout drained
    pass
import queue
Q=queue.Queue()
def _w():
    while True:
        f=Q.get()
        try: run(f)
        except Exception as e: print("async err",e)
threading.Thread(target=_w,daemon=True).start()
def fire(f,wait):
    if wait: run(f)
    else: Q.put(f)
def run(f):
    with lock:
        try: return f(dev())
        except Exception:
            D["d"]=None; return f(dev())
@app.get("/health")
def health(): return {"ok":True,"info":run(lambda d:d.info)}
@app.get("/shot")
def shot(scale:float=0.5,q:int=60):
    img=run(lambda d:d.screenshot())
    if scale!=1: img=img.resize((int(img.width*scale),int(img.height*scale)))
    b=io.BytesIO(); img.convert("RGB").save(b,"JPEG",quality=q); return Response(b.getvalue(),media_type="image/jpeg")
@app.get("/tap")
def tap(x:int,y:int,wait:int=0): return {"ok":True,"r":sh(f"input tap {x} {y}",True)}
@app.get("/swipe")
def swipe(x1:int,y1:int,x2:int,y2:int,dur:float=0.2,wait:int=0): return {"ok":True,"r":sh(f"input swipe {x1} {y1} {x2} {y2} {int(dur*1000)}",True)}
@app.get("/text")
def text(t:str): run(lambda d:d.send_keys(t)); return {"ok":True}
@app.get("/key")
def key(k:str,wait:int=0): return {"ok":True,"r":sh("input keyevent "+kc(k),True)}
@app.get("/dump")
def dump(): return Response(run(lambda d:d.dump_hierarchy()),media_type="text/xml")
# Reconnection is managed by s23ctl/reconnect.py.

# ---- batch ----
import base64
from fastapi import Body
def _step(d,s):
    a=s.get("a") or s.get("action")
    if a=="tap": return sh("input tap %d %d"%(s["x"],s["y"]))
    elif a=="swipe": return sh("input swipe %d %d %d %d %d"%(s["x1"],s["y1"],s["x2"],s["y2"],int(s.get("dur",0.2)*1000)))
    elif a=="text": d.send_keys(s["t"])
    elif a=="key": return sh("input keyevent "+kc(s["k"]))
    elif a=="click_text":
        sel=d(**s["sel"]) if "sel" in s else d(text=s["t"])
        if not sel.click_exists(timeout=s.get("timeout",3)): return "not_found"
    elif a=="wait_text":
        sel=d(**s["sel"]) if "sel" in s else d(text=s["t"])
        if not sel.wait(timeout=s.get("timeout",5)): return "timeout"
    elif a=="sleep_ms": time.sleep(min(s["ms"],10000)/1000)
    else: return "unknown_action"
    return "ok"
@app.post("/batch")
def batch(body:dict=Body(...)):
    steps=body.get("steps",[]); res=[]; t0=time.time()
    def go(d):
        for i,s in enumerate(steps):
            t=time.time()
            try: st=_step(d,s)
            except Exception as e: st="error: %s"%e
            res.append({"i":i,"a":s.get("a") or s.get("action"),"status":st,"ms":int((time.time()-t)*1000)})
            if st!="ok" and body.get("stop_on_error",True): break
    go(None) if all((x.get('a') or x.get('action')) in ('tap','swipe','key','sleep_ms') for x in steps) else run(go)
    out={"ok":all(r["status"]=="ok" for r in res),"steps":res,"ms":int((time.time()-t0)*1000)}
    if body.get("shot"):
        img=run(lambda d:d.screenshot()); sc=body.get("scale",0.5)
        img=img.resize((int(img.width*sc),int(img.height*sc))); b=io.BytesIO()
        img.convert("RGB").save(b,"JPEG",quality=body.get("q",60)); out["shot"]=base64.b64encode(b.getvalue()).decode()
    return out
