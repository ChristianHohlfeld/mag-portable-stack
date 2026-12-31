"""List links by their canonical path, never by the inode of the original SSD."""
import hashlib
import json
import os
from pathlib import Path
import stat
import re
import sys


def inventory(root, teacher, copy=False):
    jobs = root/'var/lib/kern-lehrer/jobs'
    build = root/'opt/kern-lehrer-dienst/build-hip'
    if teacher:
        for path in (jobs/'current.json', build/'BUILD', build/'kern_lehrer'):
            if not path.is_file() or not path.stat().st_size:
                raise ValueError('incomplete teacher')
        if not (build/'kern_lehrer').stat().st_mode & 0o111:
            raise ValueError('trainer is not executable')
    groups = {}
    records = []

    def visit(path):
        st = path.lstat()
        rel = str(path.relative_to(root))
        common = [rel, st.st_mode, st.st_uid, st.st_gid]
        if stat.S_ISDIR(st.st_mode):
            records.append(common + ['directory'])
            for child in sorted(path.iterdir()):
                visit(child)
        elif stat.S_ISREG(st.st_mode):
            group = groups.setdefault((st.st_dev, st.st_ino), [st.st_nlink, rel, [], None])
            if group[0] != st.st_nlink:
                raise ValueError('link count changed')
            group[2].append(rel)
            if group[3] is None:
                with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as f:
                    if not os.path.samestat(st,os.fstat(f.fileno())):
                        raise ValueError('file replaced')
                    group[3] = hashlib.file_digest(f,'sha256').hexdigest()
            records.append(common + [group[3],group[1]])
        else:
            raise ValueError('symlink or special file in recovery set')

    for path in (jobs,build):
        if path.resolve() != path or path.is_symlink():
            raise ValueError('indirect path')
        if path.exists():
            visit(path)
    for links, _, names, _ in groups.values():
        if links != len(names):
            # Retained iteration snapshots may have additional names outside
            # jobs. Never traverse them. Recovery must be completely detached.
            if copy or links < len(names) or not any(
                    re.fullmatch(r'var/lib/kern-lehrer/jobs/[^/]+/network_it[0-9]+[.]ckpt', name)
                    for name in names):
                raise ValueError('unexpected external hardlink')
    for record in records:
        print(json.dumps(record))


if __name__ == '__main__':
    inventory(Path(sys.argv[1]),sys.argv[2]=='yes',sys.argv[3:]==['copy'])
