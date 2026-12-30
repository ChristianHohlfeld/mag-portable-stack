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
                            if required is not None and (saved != required or not resume.is_file()):
                                raise ValueError("MAG: refusing a different worker count or missing resume")
                            if required is not None and 0 < threads < required:
                                raise HandOver("MAG: waiting for all saved workers")
                            if required is not None and threads != required:
                                raise ValueError("MAG: unexpected worker count")
                            if resume.is_file() and saved == threads:''')
    source = once(source, 'elif resume.is_file():cmd += ["--weiter-von",str(resume)]',
                  'elif resume.is_file():raise ValueError("MAG: checkpoint worker mismatch")')
    # No retry with fresh environments or a randomly initialised learner.
    start = source.index('if code != 0 and refused and "--resume" in cmd')
    end = source.index('self.snapshot()', start)
    source = source[:start] + source[end:]
    # Upstream accepts an unreadable --weiter-von and trains from zero even
    # with exit status 0. No safe native contract for this mode exists.
    source = once(source, 'origin = data.get("goOnFrom")',
                  'if "goOnFrom" in data: raise ValueError("MAG: goOnFrom disabled, use exact resume")\n    origin = None')
    source = source[:source.index('    best = None',source.index('def carry_from('))] + """
    if candidates: raise ValueError("MAG: unsafe carry")
    return None

import fcntl

class MaintenanceBusy(ValueError):
    pass

class Lease:
    def __init__(self, path):
        fd = os.open(path, os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            raise MaintenanceBusy("MAG: maintenance in progress")
        self.fd = fd

    def close(self):
        if getattr(self,"fd",None) is not None:
            os.close(self.fd)
            self.fd = None

    __del__ = close

""" + source[source.index('class Job:'):]
    source = once(source, 'self.dir.mkdir(mode=0o700,exist_ok=False)',
                  """if "goOnFrom" in config: raise ValueError("MAG: carry disabled")
            self.mag_lease = Lease(server.root)
            self.dir.mkdir(mode=0o700,exist_ok=False)""")
    source = once(source, 'atomic_bytes(self.dir/"resume.ckpt", ckpt.read_bytes())',
                  """if getattr(self,"mag_lease",None) is None:
                self.mag_lease = Lease(self.server.root)
            atomic_bytes(self.dir/"resume.ckpt", ckpt.read_bytes())""")
    source = once(source, '    def run(self):', """    def run(self):
        try:
            self.mag_run()
        finally:
            self.mag_lease.close()
            self.mag_lease = None

    def mag_run(self):""")
    # A maintenance lease must not make service startup permanently fail.
    source = once(source, '                self.job.restart()', '''                try:
                    self.job.restart()
                except MaintenanceBusy:
                    return''')
    source = once(source, 'job.resume_digest=digest',
                  'job.mag_required_workers=server.workers\n                        job.resume_digest=digest')
    start = source.index('elif isinstance(cfg.get("goOnFrom"),str):')
    end = source.index('if cfg.get("startFrom"):',start)
    source = source[:start] + """elif "goOnFrom" in cfg: raise ValueError("MAG: unsafe carry")
                            """ + source[end:]
    return compile(source, 'lehrer_remote.py', 'exec')


if __name__ == '__main__':
    sys.argv.pop(0)
    remote = Path(sys.argv[0])
    exec(adapt(remote.read_bytes()), {'__name__': '__main__', '__file__': str(remote)})
