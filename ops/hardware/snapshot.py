"""Transactional publication and validation of the host recovery set."""
import ctypes
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import time

LAN = '/etc/netplan/95-mag-lan.yaml'
DHCP = '/etc/netplan/90-mag-any-port.yaml'


def record(path):
    if path.is_symlink() or path.parent.resolve() != path.parent:
        raise ValueError(f'indirect path: {path.name}')
    if not path.exists():
        return None
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise ValueError(f'not a private file: {path.name}')
    with path.open('rb') as f:
        return [stat.S_IMODE(st.st_mode), st.st_uid, st.st_gid, hashlib.file_digest(f,'sha256').hexdigest()]


def read(path):
    if not record(path):
        raise ValueError(f'missing {path.name}')
    return path.read_text()


def write(path, data):
    pending = path.with_suffix('.next')
    pending.unlink(missing_ok=True)
    with pending.open('x') as out:
        os.chmod(pending,0o600)
        json.dump(data,out,sort_keys=True)
        out.flush()
        os.fsync(out.fileno())
    os.replace(pending,path)


def describe(base):
    if base.is_symlink() or not base.is_dir():
        raise ValueError('missing generation')
    files = read(base/'managed').splitlines()
    if not files or LAN not in files or DHCP not in files:
        raise ValueError('incomplete file list')
    saved = {}
    for name in files:
        if not name.startswith(('/etc/','/usr/local/lib/')) or '..' in Path(name).parts:
            raise ValueError('unexpected path')
        saved[name] = record(base/'files'/name[1:])
    required = ('managed','units','active','active.off','user-active','user-active.off',
                'origin.json','origin.sha256','generation.json','recovery.sha256',
                'packages.txt','nvidia-packages.txt','files/usr/local/lib/mag-models/models.json')
    metadata = {k:record(base/k) for k in required}
    if not all(metadata.values()) or not read(base/'units').strip():
        raise ValueError('Kern-Kopie fehlt oder Hostinventar fehlt')
    for k in ('teacher','numa.conf','no-numa','files/etc/mag-stack/hardware.json',
              'files/etc/mag-stack/hardware.env','runtime-bin/llama-server','lan-before'):
        metadata[k] = record(base/k)
    return dict(saved=saved,metadata=metadata)


def config(base):
    if base.is_symlink() or not base.is_dir():
        raise ValueError('missing config')
    data = {name:record(base/name) for name in ('models.json','hardware.json','hardware.env','numa.conf','no-numa')}
    if (not data['models.json'] or bool(data['numa.conf']) == bool(data['no-numa']) or
            bool(data['hardware.json']) != bool(data['hardware.env'])):
        raise ValueError('incomplete config')
    return data


def validate(base):
    data = describe(base)
    if data != json.loads(read(base/'manifest.json')):
        raise ValueError('Kern- oder Hostkopie unvollständig')
    return data


def publish(base):
    dest = base.parent/'before'
    write(base/'manifest.json',describe(base))
    validate(base)
    if dest.exists():
        # Exchange directories on the same filesystem. There is no instant
        # at which an interrupted replacement loses both generations.
        libc = ctypes.CDLL(None,use_errno=True)
        if libc.renameat2(-100,os.fsencode(base),-100,os.fsencode(dest),2):
            raise OSError(ctypes.get_errno(),'renameat2')
        base.rename(base.with_name('before.'+str(time.time_ns())))
    else:
        base.rename(dest)
    fd = os.open(dest.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def journal(root,base,mode):
    snapshot = validate(base)['saved']
    tag = record(base/'manifest.json')[-1]
    path = base.parent/('staged-'+tag+'.json')
    changed = json.loads(read(path)) if path.exists() else {}
    for name, old in snapshot.items():
        now = record(root/name[1:])
        if now == old:
            continue
        if mode == 'stage' and name != LAN or mode == 'lan' and name == LAN:
            if old is not None and name == DHCP:
                raise ValueError('pre-existing LAN config changed')
            if now is None:
                raise ValueError(f'missing staged input: {name}')
            if name in changed and changed[name] != now:
                raise ValueError(f'local drift: {name}')
            changed[name] = now
        elif changed.get(name) != now or name not in changed:
            raise ValueError(f'local drift: {name}')
    if mode in ('stage','lan'):
        write(path,changed)
    elif mode=='restored':
        if any(record(root/k[1:]) != v for k,v in snapshot.items()):
            raise ValueError('restore incomplete')


if __name__ == '__main__':
    mode, raw, target = sys.argv[1:]
    root, base = Path(raw), Path(target)
    try:
        if mode == 'seal-config':
            write(base/'config.json',config(base))
        elif mode == 'check-config':
            if config(base) != json.loads(read(base/'config.json')):
                raise ValueError('configuration changed')
        elif mode == 'publish':
            publish(base)
        elif mode == 'verify':
            validate(base)
        elif mode in ('stage','lan','pre-restore','restored'):
            journal(root,base,mode)
        else:
            raise ValueError('unknown operation')
    except (OSError,ValueError) as exc:
        sys.exit(f'Host: {exc}')
