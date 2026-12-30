#!/home/chris/s23venv/bin/python
"""s23pub: authenticated public gateway to s23fast (127.0.0.1:8710) for remote agents.
Listens 127.0.0.1:8720 (local only). Auth: 'Authorization: Bearer <token>'.
Only whitelisted endpoints; /shell, /stop, /move etc. of s23fast are NOT reachable.
Heavy lifting (pointer glide, settle-on-change, post-check, downscale, UI dump) runs here on mag.
Every action returns result + fresh small frame + compact UI list in ONE response."""
import os, io, json, time, base64, hmac, threading, urllib.request, urllib.parse, re
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from PIL import Image
HOME = os.path.expanduser("~"); D = HOME + "/s23pub"
TOKEN = open(D + "/token").read().strip()
if len(TOKEN) < 32: raise RuntimeError("Invalid token")
UP = "http://127.0.0.1:8710"; PORT = 8720
ACT = {"point", "tap", "swipe", "key", "text", "calib", "batch"}
ALLOWED = ACT | {"frame", "ui", "status", "", "help"}
LOCK = threading.Lock(); LOGL = threading.Lock()
# token bucket: 8 req/s, burst 20; plus 20 failed-auth per minute per IP
RATE, BURST = 8.0, 20.0; bucket = [BURST, time.time()]; fails = {}
_u2 = [None]

def up(path, params, timeout=20):
    url = UP + "/" + path + ("?" + urllib.parse.urlencode(params) if params else "")
    r = urllib.request.urlopen(url, timeout=timeout)
    return r.read(), dict(r.headers)

def small(jpg, w=360, q=40, gray=False):
    im = Image.open(io.BytesIO(jpg)); w = max(120, min(1080, int(w)))
    if im.width != w: im = im.resize((w, round(im.height * w / im.width)), Image.BILINEAR)
    im = im.convert("L" if gray else "RGB"); b = io.BytesIO(); im.save(b, "JPEG", quality=max(10, min(95, int(q)))); return b.getvalue()

def u2():
    if _u2[0] is None:
        import uiautomator2 as U
        _u2[0] = U.connect(open(HOME + "/s23ctl/serial").read().strip())
    return _u2[0]

def ui_list():
    try: xml = u2().dump_hierarchy(compressed=True)
    except Exception:
        _u2[0] = None; xml = u2().dump_hierarchy(compressed=True)
    out = []; seen = set()
    for n in ET.fromstring(xml).iter("node"):
        t = (n.get("text") or "").strip(); d = (n.get("content-desc") or "").strip()
        clk = n.get("clickable") == "true" or n.get("long-clickable") == "true"
        scr = n.get("scrollable") == "true"
        if not (t or d or clk or scr) or n.get("visible-to-user") == "false": continue
        m = re.findall(r"\d+", n.get("bounds") or "")
        if len(m) != 4: continue
        x1, y1, x2, y2 = map(int, m)
        if x2 <= x1 or y2 <= y1: continue
        if not (t or d) and not scr: continue  # unlabeled clickables are noise
        fl = "".join(c for c, on in (("C", clk), ("S", scr), ("X", n.get("checked") == "true"),
                                       ("F", n.get("focused") == "true"), ("P", n.get("password") == "true")) if on)
        lab = t if t else d
        if t and d and d != t: lab = t + " / " + d
        lab = re.sub(r"[\u200b-\u200f\u2060\ufeff]", "", lab).strip()
        if not lab and not scr: continue
        key = (lab, (x1 + x2) // 20, (y1 + y2) // 20)
        if lab and key in seen: continue
        seen.add(key)
        rid = (n.get("resource-id") or "").split("/")[-1]
        out.append({"t": lab[:80], "x": (x1 + x2) // 2, "y": (y1 + y2) // 2, "f": fl, "id": rid,
                    "b": [x1, y1, x2, y2]})
    return out

def ui_text(items):
    return "\n".join("%d|%s|%d,%d|%s|%s" % (i, e["t"].replace("\n", " "), e["x"], e["y"], e["f"], e["id"]) for i, e in enumerate(items))

def do_action(cmd, q):
    p = {k: v for k, v in q.items() if k in ("x", "y", "dx", "dy", "ms", "name", "text", "tol", "click", "wait", "pointer")}
    p["img"] = "1"; p["q"] = "85"
    if cmd == "text": cmd = "type"
    if cmd == "point" and "click" not in p: p["click"] = "1"   # agents: /point clicks by default
    body, h = up(cmd, p)
    return body, json.loads(h.get("X-Info", "{}"))

def run_batch(spec):
    # steps separated by ';' e.g. tap:540,1200;key:back;swipe:540,1500,0,-900;text:hello;sleep:0.5
    res = []; body = None
    for st in [s for s in spec.split(";") if s.strip()][:10]:
        k, _, a = st.strip().partition(":"); a = a.split(",") if a else []
        if k in ("tap", "point"): body, i = do_action("tap", {"x": a[0], "y": a[1]})
        elif k == "swipe": body, i = do_action("swipe", dict(zip(("x", "y", "dx", "dy", "ms"), a)))
        elif k == "key": body, i = do_action("key", {"name": a[0]})
        elif k == "text": body, i = do_action("text", {"text": st.split(":", 1)[1]})
        elif k == "sleep": time.sleep(min(3.0, float(a[0]))); i = {"ok": "sleep"}
        else: raise ValueError("bad step " + st)
        res.append(i)
    if body is None: body, _ = up("frame", {"q": "85"})
    elif res and res[-1].get("ok") == "sleep": body, _ = up("frame", {"q": "85"})
    return body, {"ok": "batch", "steps": res}

HELP = b"""s23pub endpoints (coords = real px 1080x2340; auth Bearer):
/status  /ui  /frame?w=360&q=40&gray=0
/point?x=&y=[&click=1 default]  /tap?x=&y=  /swipe?x=&y=&dx=&dy=&ms=  /key?name=back|home|enter|recents|...  /text?text=
/batch?steps=tap:540,1200;key:back;swipe:540,1500,0,-900;text:hi;sleep:0.5   /calib
Actions return JSON {info, ui:[{t,x,y,f,id}], frame_b64(jpeg)}. Options: fmt=jpeg (raw image, info in X-Info), ui=0, img=0, w, q, gray=1.
"""

class Hd(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"; server_version = "s23pub"; sys_version = ""
    def log_message(self, *a): pass
    def _send(self, code, body, ct, hdr={}):
        if isinstance(body, str): body = body.encode()
        self.send_response(code); self.send_header("Content-Type", ct); self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in hdr.items(): self.send_header(k, v)
        self.end_headers(); self.wfile.write(body); self._code = code
    def _log(self, path, ms):
        ip = self.headers.get("X-Forwarded-For") or self.headers.get("Tailscale-Funnel-Request") or self.client_address[0]
        with LOGL, open(D + "/access.log", "a") as f:
            f.write("%s %s %s %s %dms\n" % (time.strftime("%Y-%m-%dT%H:%M:%S%z"), ip, getattr(self, "_code", 0), path, ms))
    def do_POST(self): self.do_GET()
    def do_GET(self):
        t0 = time.time(); u = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        tok = None; safe = u.path
        if self.command == "POST":
            n = int(self.headers.get("Content-Length") or 0)
            if 0 < n < 20000:
                try: q.update({k: str(v) for k, v in json.loads(self.rfile.read(n)).items()})
                except Exception: pass
        try:
            ip = self.headers.get("X-Forwarded-For") or self.client_address[0]
            a = self.headers.get("Authorization", "")
            if a.startswith("Bearer "): tok = a[7:].strip()
            if not tok or not hmac.compare_digest(tok.encode(), TOKEN.encode()):
                fl = [t for t in fails.get(ip, []) if t > time.time() - 60]; fl.append(time.time()); fails[ip] = fl
                if len(fl) > 20: time.sleep(2)
                return self._send(401, '{"error":"unauthorized"}', "application/json", {"WWW-Authenticate": "Bearer"})
            now = time.time(); bucket[0] = min(BURST, bucket[0] + (now - bucket[1]) * RATE); bucket[1] = now
            if bucket[0] < 1: return self._send(429, '{"error":"rate limited"}', "application/json", {"Retry-After": "1"})
            bucket[0] -= 1
            cmd = u.path.strip("/")
            if cmd not in ALLOWED: return self._send(404, '{"error":"not allowed"}', "application/json")
            if cmd in ("", "help"): return self._send(200, HELP, "text/plain")
            if cmd == "status":
                b, _ = up("status", None, 5); return self._send(200, b, "application/json")
            w, qq, gray = q.get("w", 360), q.get("q", 40), q.get("gray") == "1"
            with LOCK:
                if cmd == "ui":
                    it = ui_list()
                    if q.get("fmt") == "json": return self._send(200, json.dumps(it, ensure_ascii=False), "application/json")
                    return self._send(200, "#i|label|cx,cy|flags(C=click S=scroll X=checked F=focus)|id\n" + ui_text(it), "text/plain; charset=utf-8")
                if cmd == "frame":
                    b, _ = up("frame", {"q": "85"}); return self._send(200, small(b, w, qq, gray), "image/jpeg")
                if cmd == "batch": b, info = run_batch(q.get("steps", ""))
                else: b, info = do_action(cmd, q)
                fr = small(b, w, qq, gray) if q.get("img", "1") == "1" else None
                if q.get("fmt") == "jpeg" and fr:
                    return self._send(200, fr, "image/jpeg", {"X-Info": json.dumps(info)})
                out = {"info": info}
                if q.get("ui", "1") == "1":
                    try: out["ui"] = ui_text(ui_list())
                    except Exception as e: out["ui_error"] = str(e)
                if fr: out["frame_b64"] = base64.b64encode(fr).decode(); out["frame_w"] = int(w)
                out["ms"] = int((time.time() - t0) * 1000)
                return self._send(200, json.dumps(out, ensure_ascii=False), "application/json")
        except Exception as e:
            return self._send(400, json.dumps({"error": str(e)[:300]}), "application/json")
        finally:
            self._log(safe, int((time.time() - t0) * 1000))

if __name__ == "__main__":
    open(D + "/s23pub.pid", "w").write(str(os.getpid()))
    print("s23pub on 127.0.0.1:%d" % PORT, flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), Hd).serve_forever()
