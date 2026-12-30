"""Check the service's persisted pointer and trainer identity without starting a job."""
import json
from pathlib import Path
import sys
import uuid


def check(root):
    jobs = root / 'var/lib/kern-lehrer/jobs'
    pointer = jobs / 'current.json'
    if not pointer.exists():
        return
    jid = json.loads(pointer.read_text())['id']
    if str(uuid.UUID(jid)) != jid:
        raise ValueError('invalid current job')
    job = jobs / jid
    meta = json.loads((job / 'job.json').read_text())['public']
    if meta['id'] != jid or meta['state'] not in ('done', 'error', 'stopped'):
        raise ValueError('job is not safely stopped')
    if not meta.get('interrupted'):
        print('Kein automatisches Resume für diesen beendeten Job.')
        return
    build = (root / 'opt/kern-lehrer/build-hip/BUILD').read_text().strip()
    if not build or meta['build'] != build or not (job / 'learner.ckpt').stat().st_size:
        raise ValueError('trainer BUILD or checkpoint mismatch')
    workers = json.loads((job / 'workers.json').read_text())['workers']
    if not isinstance(workers, int) or workers < 1:
        raise ValueError('invalid saved worker count')
    print(f'Fortsetzung vorgesehen. Gespeicherte Worker: {workers}. Resume im neuen Log prüfen.')


if __name__ == '__main__':
    try:
        check(Path(sys.argv[1]))
    except (OSError, KeyError, ValueError, TypeError, AttributeError) as error:
        sys.exit(f'Kern: {type(error).__name__}. Checkpoint, Job, Worker und BUILD prüfen.')
