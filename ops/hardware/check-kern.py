"""Check the service's persisted pointer and trainer identity without starting a job."""
import json
from pathlib import Path
import sys
import uuid
import struct


def check(root, archive=False):
    jobs = root / 'var/lib/kern-lehrer/jobs'
    pointer = jobs / 'current.json'
    if not pointer.exists():
        return
    jid = json.loads(pointer.read_text())['id']
    if str(uuid.UUID(jid)) != jid:
        raise ValueError('invalid current job')
    job = jobs / jid
    record = json.loads((job / 'job.json').read_text())
    meta, cfg = record['public'],record['config']
    if (not isinstance(cfg['task'],str) or not cfg['task'] or
            any(type(cfg[k]) is not int for k in ('iterations','envs','seed')) or
            cfg['iterations'] <= 0 or cfg['envs'] <= 0 or meta.get('config',cfg) != cfg):
        raise ValueError('incomplete job configuration')
    if meta['id'] != jid or meta['state'] not in ('done', 'error', 'stopped'):
        raise ValueError('job is not safely stopped')
    build = (root / 'opt/kern-lehrer-dienst/build-hip/BUILD').read_text().strip()
    if not build or meta['build'] != build or not (job / 'learner.ckpt').stat().st_size:
        raise ValueError('trainer BUILD or checkpoint mismatch')
    workers = json.loads((job / 'workers.json').read_text())['workers']
    if type(workers) is not int or workers <= 0 or (not archive and workers != 56):
        raise ValueError('invalid saved worker count')
    path = job / 'learner.ckpt'
    size = path.stat().st_size
    with path.open('rb') as f:
        magic, iteration = struct.unpack('<Ii', f.read(8))
        if magic != 0x4b4c4e33 or not 0 < iteration <= min(100000,cfg["iterations"]) or size > 512*1024*1024:
            raise ValueError('invalid native checkpoint')
        for index in range(5):
            n, = struct.unpack('<Q', f.read(8))
            if n > size-f.tell() or (index != 2 and not n):
                raise ValueError('missing checkpoint section')
            if index == 0:
                if n < 8 or f.read(8) not in (b'KERNPPO2', b'KERNPPO3'):
                    raise ValueError('invalid learner')
                n -= 8
            if index == 4:
                if n > 65536 or json.loads(f.read(n))['iteration'] != iteration:
                    raise ValueError('progress mismatch')
            else:
                f.seek(n, 1)
        if f.tell() != size:
            raise ValueError('unexpected checkpoint bytes')
    if not meta.get('interrupted'):
        print('Kein automatisches Resume für diesen beendeten Job.')
        return
    print(f'Iteration {iteration}')
    print(f'Fortsetzung vorgesehen. Gespeicherte Worker: {workers}. Resume im neuen Log prüfen.')


if __name__ == '__main__':
    try:
        check(Path(sys.argv[1]),sys.argv[2:]==['--archive'])
    except (OSError, KeyError, ValueError, TypeError, struct.error, AttributeError) as error:
        sys.exit(f'Kern: {type(error).__name__}. Checkpoint, Job, Worker und BUILD prüfen.')
