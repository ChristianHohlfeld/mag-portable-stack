"""Reproduce the reviewed MAG host changes on private, pinned sources.

Only local line changes are public. No source context, binaries, ADB targets
or credentials from the private checkout are included in this repository.
"""
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
import os


def render(data, spec):
    if sha256(data).hexdigest() != spec['source']:
        raise ValueError('Unexpected private S23 revision')
    lines = data.decode().splitlines(True)
    for start, end, replacement in reversed(spec['edits']):
        lines[start:end] = replacement
    result = ''.join(lines).encode()
    if sha256(result).hexdigest() != spec['result']:
        raise ValueError('Wrong S23 result')
    return result


def local_client(headers, port):
    # The control APIs are for the owner's local clients, not browser requests.
    allowed = (f'127.0.0.1:{port}', f'localhost:{port}')
    return headers.get('host') in allowed and not any(
        k in headers for k in ('origin', 'referer', 'sec-fetch-site', 'forwarded',
                               'x-forwarded-for', 'x-forwarded-host'))


def private_runtime(name, data):
    """Apply local access restrictions only after checking the exact host version."""
    if name not in ('s23hid/s23ctl.sh', 's23hid/s23fast.py', 's23hid/s23hid.py',
                    's23pub/s23pub.py', 's23ctl/s23d.py'):
        return data
    text = data.decode()
    if name.endswith('.sh'):
        # Keep the original manual start/stop interface.
        header, body = text.split('\n', 1)
        body = body.replace('/tmp/s23fast.out', '"$HOME/s23hid/s23fast.out"')
        body = body.replace('/tmp/s23frames/', '"$HOME/s23hid/frames"/')
        return (header + '\numask 077\nexport NO_PROXY=127.0.0.1,localhost no_proxy=127.0.0.1,localhost\n'
                'if [[ $1 == start ]]; then systemctl is-active --quiet mag-s23-local.service || exit 1; fi\n' + body).encode()

    import inspect
    header, body = text.split('\n', 1)
    # Insert the guard before the entry point.
    if name.endswith('/s23d.py'):
        body += '''
@app.middleware("http")
async def local_only(request, call_next):
    if not local_client(request.headers, 8700):
        return Response(status_code=403)
    return await call_next(request)
'''
        body = body.replace('print("async err",e)', 'print("async err", type(e).__name__)')
    else:
        marker = 'def do_GET(self):\n'
        if body.count(marker) != 1:
            raise ValueError('Unexpected HTTP handler')
        indent = ' ' * (8 if name.endswith('/s23pub.py') else 12)
        body = body.replace(marker, marker + indent +
            'if not local_client(self.headers, self.server.server_port):\n' +
            indent + '    self.send_error(403); return\n')
        if name.endswith('/s23pub.py'):
            # No client address or request path in the access log.
            body = body.replace('), ip, getattr(', '), "-", getattr(')
            body = body.replace('self._log(safe,', 'self._log("local",')
        else:
            body = body.replace('open("/tmp/s23', 'open(os.path.expanduser("~/s23hid/s23')
            body = body.replace('-server.log", "w")', '-server.log"), "w")')
            body = body.replace('/tmp/s23hid-server.log', '~/s23hid/s23hid-server.log')
            body = ''.join('    print("S23 service ready", flush=True)\n'
                           if line.startswith('    print(') and 'device=%s' in line else line
                           for line in body.splitlines(True))
    guard = inspect.getsource(local_client)
    return (header + '\n' + guard + '\n' + body).encode()


def install(src, home, manifest):
    outputs = {}
    for name, spec in manifest.items():
        path = home/name
        data = render((src/path.name).read_bytes(), spec)
        data = private_runtime(name, data)
        if sha256(data).hexdigest() != spec.get('installed', spec['result']):
            raise ValueError('Unexpected protected S23 file: ' + name)
        if name.endswith('.py'):
            compile(data, name, 'exec')
        if path.is_symlink() or (path.exists() and path.read_bytes() != data):
            raise SystemExit('Preserve local changes in ' + name)
        outputs[path] = data
    for path, data in outputs.items():
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not path.exists():
            with tempfile.NamedTemporaryFile(dir=path.parent) as f:
                f.write(data)
                f.flush()
                os.fchmod(f.fileno(),0o700)
                os.fsync(f.fileno())
                os.link(f.name,path)
        path.chmod(0o700)


if __name__ == '__main__':
    install(Path(sys.argv[1]), Path.home(),
            json.loads(Path(__file__).with_name('s23-files.json').read_text()))
