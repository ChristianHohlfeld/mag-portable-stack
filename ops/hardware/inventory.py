"""Generate the same complete, deterministic inventory independently on both sides."""
import hashlib
import json
from pathlib import Path
import stat
import sys

def inventory(root, teacher):
    jobs = root/'var/lib/kern-lehrer/jobs'
    build = root/'opt/kern-lehrer-dienst/build-hip'
    if teacher:
        for path in (jobs/'current.json', build/'BUILD', build/'kern_lehrer'):
            if not path.is_file() or not path.stat().st_size:
                raise ValueError('incomplete teacher')
        if not (build/'kern_lehrer').stat().st_mode & 0o111:
            raise ValueError('trainer is not executable')
    def visit(path):
        st = path.lstat()
        if stat.S_ISDIR(st.st_mode):
            value = 'directory'
        elif stat.S_ISREG(st.st_mode) and st.st_nlink == 1:
            with path.open('rb') as f:
                value = hashlib.file_digest(f,'sha256').hexdigest()
        else:
            raise ValueError('links or special files in recovery set')
        print(json.dumps([str(path.relative_to(root)),st.st_mode,st.st_uid,st.st_gid,value]))
        if value == 'directory':
            for child in sorted(path.iterdir()):
                visit(child)
    for path in (jobs,build):
        if path.resolve() != path:
            raise ValueError('indirect path')
        if path.exists():
            visit(path)

if __name__ == '__main__':
    inventory(Path(sys.argv[1]),sys.argv[2]=='yes')
