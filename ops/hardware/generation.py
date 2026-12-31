"""Bind a recovery set to its role, teacher requirement and inventory."""
import hashlib
import json
from pathlib import Path
import sys


def digest(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError('missing or indirect manifest input')
    return hashlib.sha256(path.read_bytes()).hexdigest()


def manifest(root, teacher):
    required = teacher == 'yes'
    flag = root/'teacher'
    if flag.is_symlink() or flag.exists() != required:
        raise ValueError('inconsistent teacher marker')
    return dict(generation='before' if root.name == 'before.next' else root.name,
                teacher=required, flag=digest(flag) if required else None,
                inventory=digest(root/'recovery.sha256'))


if __name__ == '__main__':
    path = Path(sys.argv[1])
    if path.is_symlink():
        sys.exit('Kern: generation link')
    expected = manifest(path,sys.argv[2])
    if len(sys.argv)==4 and sys.argv[3]=='create':
        print(json.dumps(expected,sort_keys=True))
    else:
        stored = path/'generation.json'
        digest(stored)
        if expected != json.loads(stored.read_bytes()):
            sys.exit('Kern: generation mismatch')
