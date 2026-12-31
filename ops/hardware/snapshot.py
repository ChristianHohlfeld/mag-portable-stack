"""Transactional publication and validation of the host recovery set."""
import ctypes
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import stat
import sys
import time

LAN = '/etc/netplan/95-mag-lan.yaml'
DHCP = '/etc/netplan/90-mag-any-port.yaml'
# The installer's own file on the old host: the old board's port with the
# productive address and the default route. Beside the new LAN file it is a
# second rule for the same address, so lan.sh sets it aside with the switch;
# the copy in files/ is what the way back restores.
LEGACY = '/etc/netplan/50-cloud-init.yaml'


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
    for k in ('teacher','guard.owner','numa.conf','no-numa','files/etc/mag-stack/hardware.json',
              'files/etc/mag-stack/hardware.env','runtime-bin/llama-server','lan-before'):
        metadata[k] = record(base/k)
    planned = {name:record(base/'desired'/name[1:]) for name in files}
    if not planned[DHCP] or saved[DHCP]:
        raise ValueError('unexpected DHCP file')
    if planned.get(LEGACY):
        raise ValueError('unexpected replacement of the old LAN file')
    return dict(saved=saved,metadata=metadata,planned=planned)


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


def replace(source,dest):
    dest.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp = tempfile.mkstemp(dir=dest.parent)
    try:
        shutil.copy2(source,tmp)
        os.fsync(fd)
        os.replace(tmp,dest)
    finally:
        os.close(fd)
        Path(tmp).unlink(missing_ok=True)


def journal(root,base,mode,candidate=None):
    data = validate(base)
    planned = data['planned']
    receipt = base/'lan.json'
    switched = receipt.exists()
    if switched:
        planned[LAN] = json.loads(read(receipt))
    # Validate the whole set before the first change. Never learn a digest
    # from a live file after installation.
    pending = []
    for name, old in data['saved'].items():
        now = record(root/name[1:])
        # Absent is the one planned state of the old LAN file, and only once
        # the switch is recorded. Any other content is drift as everywhere.
        aside = name == LEGACY and switched and now is None
        if now != old and not aside and (not planned[name] or now != planned[name]):
            raise ValueError(f'local drift: {name}')
        if mode == 'restored' and now != old:
            raise ValueError(f'restore incomplete: {name}')
        if mode == 'check-lan' and name == LAN and (not now or now != planned[name]):
            raise ValueError('LAN outside journal')
        if mode == 'check-lan' and name == LEGACY and now:
            raise ValueError('old LAN file still in force')
        if name != LAN and planned[name] and now != planned[name]:
            pending.append(name)
    if mode == 'lan':
        new = record(Path(candidate))
        if not new or planned[LAN] and planned[LAN] != new:
            raise ValueError('different LAN candidate')
        write(receipt,new)
    elif mode == 'stage':
        for name in pending:
            replace(base/'desired'/name[1:],root/name[1:])
            if planned[name] != record(root/name[1:]):
                raise ValueError(f'installation failed: {name}')


if __name__ == '__main__':
    mode, raw, target, *args = sys.argv[1:]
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
        elif mode in ('stage','lan','check-lan','pre-restore','restored'):
            journal(root,base,mode,*args)
        else:
            raise ValueError('unknown operation')
    except (OSError,ValueError) as exc:
        sys.exit(f'Host: {exc}')
