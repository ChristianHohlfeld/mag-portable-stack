"""Generate secrets over anonymous pipes. Publish only a complete configuration."""
import grp
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

KEYS = ('SECRET_KEY','INTERNAL_TOKEN','JWT_SECRET','LFS_JWT_SECRET')


def validate(text):
    if 'CHANGE_ME' in text or any(len(re.findall(
            rf'(?m)^[ \t]*{key}[ \t]*=[ \t]*[^ \t\r\n]{{24,}}[ \t]*$',text)) != 1 for key in KEYS):
        raise ValueError('incomplete app.ini')


def configure(path, template, gid, generate):
    if path.is_symlink() or path.exists():
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid()
                or info.st_gid != gid or stat.S_IMODE(info.st_mode) != 0o640):
            raise ValueError('unsafe app.ini')
        validate(path.read_text())
        return
    for key in KEYS:
        value = generate(key)
        if not value.isprintable() or not value.strip():
            raise ValueError('generator failed')
        template = re.sub(rf'(?m)^{key} = CHANGE_ME$',lambda _:key+' = '+value,template)
    validate(template)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd,'w') as f:
            f.write(template)
            f.flush()
            os.fchown(fd,-1,gid)
            os.fchmod(fd,0o640)
            os.fsync(fd)
        os.link(tmp,path)
    finally:
        os.unlink(tmp)


def generate(name):
    return subprocess.check_output(['/usr/local/bin/gitea','generate','secret',name],
                                   text=True,stderr=subprocess.DEVNULL).strip()


if __name__ == '__main__':
    configure(Path('/etc/gitea/app.ini'),sys.stdin.read(),grp.getgrnam('git').gr_gid,generate)
