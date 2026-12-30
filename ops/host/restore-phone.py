"""Reproduce the reviewed MAG host changes on private, pinned sources.

Only local line changes are public. No source context, binaries, ADB targets
or credentials from the private checkout are included in this repository.
"""
from hashlib import sha256
import json
from pathlib import Path
import sys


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


def install(src, home, manifest):
    outputs = {}
    for name, spec in manifest.items():
        path = home/name
        data = render((src/path.name).read_bytes(), spec)
        if name.endswith('.py'):
            compile(data, name, 'exec')
        if path.is_symlink() or (path.exists() and path.read_bytes() != data):
            raise SystemExit('Preserve local changes in ' + name)
        outputs[path] = data
    for path, data in outputs.items():
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not path.exists():
            with path.open('xb') as f:
                f.write(data)
        path.chmod(0o700)


if __name__ == '__main__':
    install(Path(sys.argv[1]), Path.home(),
            json.loads(Path(__file__).with_name('s23-files.json').read_text()))
