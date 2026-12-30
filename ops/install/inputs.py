"""Check existing privileged inputs before following, chmod or chown."""
from pathlib import Path
import os
import pwd
import stat
import sys


def check(path, owners, modes):
    if path.is_symlink() or path.resolve() != path:
        raise ValueError('indirect input')
    if not path.exists():
        return
    st = path.lstat()
    if (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_uid not in owners or
            stat.S_IMODE(st.st_mode) not in modes or not st.st_size):
        raise ValueError('unsafe input')


if __name__ == '__main__':
    for name in ('/etc/mag-stack/hf-token','/etc/credstore/tailscale.authkey',
                 '/etc/credstore/mag-bambu.psk','/etc/mag-stack/s23.env','/etc/kern-lehrer.env',
                 '/etc/mag-acme/acme-dns.json','/etc/mag-stack/printer.mac','/etc/default/mag-room',
                 '/etc/mag-acme/lego.env','/var/lib/magbot/room/access.json','/etc/mag-stack/host.env'):
        path = Path(name)
        modes = {0o400,0o600}
        owners = {os.geteuid()}
        if path.name in ('host.env','lego.env'):
            modes.add(0o644)
        if path.name in ('mag-room','access.json'):
            modes.add(0o640)
        if path.name == 'access.json' and path.exists():
            owners.add(pwd.getpwnam('magbot').pw_uid)
        try:
            check(path,owners,modes)
        except ValueError:
            sys.exit('Check type, owner, links and permissions of '+name)
