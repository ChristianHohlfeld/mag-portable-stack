"""Loopback replacement for the missing :8710 HTTP adapter. No public listener."""
import io
import json
from urllib.parse import urlencode
from urllib.request import build_opener, ProxyHandler
from fastapi import FastAPI, Response, HTTPException
from PIL import Image

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
client = build_opener(ProxyHandler({}))


def local(endpoint, **args):
    with client.open("http://127.0.0.1:8700/" + endpoint + "?" + urlencode(args), timeout=12) as res:
        return res.read()


@app.get('/status')
def status():
    return Response(local('health'), media_type='application/json')


@app.get('/{action}')
def operation(action: str, x: int = 0, y: int = 0, dx: int = 0, dy: int = 0,
              ms: int = 250, click: int = 1, text: str = '', name: str = '', q: int = 85):
    if action == 'tap' or (action == 'point' and click):
        local('tap', x=x, y=y)
    elif action == 'swipe':
        local('swipe', x1=x, y1=y, x2=x+dx, y2=y+dy, dur=max(1, min(5000, ms))/1000)
    elif action == 'type':
        local('text', t=text)
    elif action == 'key':
        local('key', k='recent' if name == 'recents' else name)
    elif action not in ('frame', 'calib', 'point'):
        raise HTTPException(404)
    with Image.open(io.BytesIO(local('shot', scale=1, q=90))) as im:
        out = io.BytesIO()
        im.thumbnail((368, 800))
        im.convert('RGB').save(out, 'JPEG', quality=max(20, min(q, 95)))
    return Response(out.getvalue(), media_type='image/jpeg', headers={'X-Info': json.dumps({'ok': action})})
