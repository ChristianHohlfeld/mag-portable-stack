"""Run unprivileged. Never replace local changes or expose a partial script."""
from pathlib import Path
import os
import stat
import sys
import tempfile


def install(source, dest):
    if dest.is_symlink() or dest.resolve() != dest:
        raise ValueError('unexpected link')
    data = source.read_bytes()
    if dest.exists():
        st = dest.lstat()
        if (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_uid != os.getuid()
                or stat.S_IMODE(st.st_mode) != 0o700 or dest.read_bytes() != data):
            raise ValueError('local changes at '+str(dest))
        return
    with tempfile.NamedTemporaryFile(dir=dest.parent) as tmp:
        tmp.write(data)
        tmp.flush()
        os.fchmod(tmp.fileno(),0o700)
        os.fsync(tmp.fileno())
        os.link(tmp.name,dest)


if __name__ == '__main__':
    install(*map(Path,sys.argv[1:]))
