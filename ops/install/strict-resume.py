"""Small launch adapter for kernengine.de 50b1651a. Never modify the trainer
checkout or its units. An unreviewed supervisor revision must not run a job."""
from pathlib import Path
import hashlib
import sys

REMOTE = '1b2720595942557e94a2eca5f449db49d25ca040f95cd9f45ae86119d12b7146'


def once(source, old, new):
    if source.count(old) != 1:
        raise ValueError('unexpected teacher revision')
    return source.replace(old, new)


def adapt(data):
    if hashlib.sha256(data).hexdigest() != REMOTE:
        raise ValueError('changed supervisor, review strict resume before updating')
    source = data.decode()
    # Validate BEFORE publishing "waiting", touching workers.json or copying
    # learner.ckpt. The native --resume validates the physics and PPO state.
    source = once(source, 'if ckpt.is_file() and ckpt.stat().st_size:',
                  '''self.mag_required_workers = json.loads((self.dir/"workers.json").read_text())["workers"]
        if type(self.mag_required_workers) is not int or self.mag_required_workers != self.server.workers:
            raise ValueError("MAG: saved affinity required")
        if not 0 < ckpt.stat().st_size <= MAX_CHECKPOINT:
            raise ValueError("MAG: missing checkpoint")
        if native_checkpoint_iteration(ckpt.read_bytes()) > 0:''')
    source = once(source, 'self.state, self.message = "waiting", "Continuing',
                  '''else:
            raise ValueError("MAG: no saved progress")
        self.state, self.message = "waiting", "Continuing''')
    source = once(source, 'if resume.is_file() and saved == threads:',
                  '''required = getattr(self, "mag_required_workers", None)
                            if required is not None and (threads != required or saved != required or not resume.is_file()):
                                raise ValueError("MAG: refusing a different worker count or missing resume")
                            if resume.is_file() and saved == threads:''')
    source = once(source, 'elif resume.is_file():cmd += ["--weiter-von",str(resume)]',
                  'elif resume.is_file():raise ValueError("MAG: checkpoint worker mismatch")')
    # No retry with fresh environments or a randomly initialised learner.
    start = source.index('if code != 0 and refused and "--resume" in cmd')
    end = source.index('self.snapshot()', start)
    source = source[:start] + source[end:]
    return compile(source, 'lehrer_remote.py', 'exec')


if __name__ == '__main__':
    sys.argv.pop(0)
    remote = Path(sys.argv[0])
    exec(adapt(remote.read_bytes()), {'__name__': '__main__', '__file__': str(remote)})
