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
    # Only a newly admitted ordinary POST can set pending-first. Absence of
    # a checkpoint alone never authorises a fresh start, including old jobs.
    start = source.index('        if ckpt.is_file() and ckpt.stat().st_size:')
    end = source.index('        self.state, self.message = "waiting", "Continuing',start)
    source = source[:start] + """
        pending = self.dir/"pending-first.json"
        shape = self.dir/"workers.json"
        resume = self.dir/"resume.ckpt"
        fresh = pending.exists()
        if fresh:
            if (self.resume_digest or any(os.path.lexists(p) for p in (shape,ckpt,resume))
                    or json.loads(pending.read_bytes()) != {"id":self.id,"workers":self.server.workers}):
                raise ValueError("MAG: inconsistent first start")
        else:
            workers = json.loads(shape.read_bytes())["workers"]
            if type(workers) is not int or workers != self.server.workers:
                raise ValueError("MAG: saved affinity required")
            if not 0 < ckpt.stat().st_size <= MAX_CHECKPOINT:
                raise ValueError("MAG: missing checkpoint")
            data = ckpt.read_bytes()
            if not 0 < native_checkpoint_iteration(data) <= self.config["iterations"]:
                raise ValueError("MAG: no saved progress")
            native_checkpoint_progress(data)
        if getattr(self,"mag_lease",None) is None:
            self.mag_lease = Lease(self.server.root)
        if not fresh:
            atomic_bytes(resume, data)
        self.mag_required_workers = None if fresh else workers
""" + source[end:]
    source = once(source, 'if resume.is_file() and saved == threads:',
                  '''required = getattr(self, "mag_required_workers", None)
                            if required is not None and (saved != required or not resume.is_file()
                                    or json.loads(shape.read_bytes())["workers"] != required):
                                raise ValueError("MAG: refusing a different worker count or missing resume")
                            if 0 < threads < server.workers:
                                raise HandOver("MAG: waiting for all saved workers")
                            if threads != server.workers:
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
    source = once(source, 'job=Job(server,data["id"],cfg)', '''job=Job(server,data["id"],cfg)
                        atomic_json(job.dir/"pending-first.json",{"id":job.id,"workers":server.workers})''')
    source = once(source, 'atomic_json(shape,{"workers":threads})', '''atomic_json(shape,{"workers":threads})
                                            (self.dir/"pending-first.json").unlink(missing_ok=True)''')
    # Both POST routes must respect reservations during HandOver and after
    # recovery. Explicit stop is the only cancellation of a waiting job.
    source = once(source, 'if job and job.state not in TERMINAL:\n                            self.reply',
                  'if job and (job.interrupted or job.state not in TERMINAL):\n                            self.reply')
    source = once(source, 'job.id==data["id"] or job.state not in TERMINAL',
                  'job.id==data["id"] or job.interrupted or job.state not in TERMINAL')
    source = once(source, 'if self.state in TERMINAL:\n                return', '''if self.state in TERMINAL:
                if action == "stop" and not by_service and self.interrupted:
                    self.interrupted = False
                    self.persist()
                return''')
    source = once(source, 'job.control(self.path[len(prefix):]);self.reply(200,job.public());return',
                  '''with server.job_lock:
                        job.control(self.path[len(prefix):])
                        self.reply(200,job.public())
                        return''')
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
                  '''if type(meta["workers"]) is not int or it <= 0:
                            raise ValueError("MAG: invalid upload")
                        atomic_json(job.dir/"workers.json",{"workers":server.workers})
                        job.mag_required_workers=server.workers
                        job.resume_digest=digest''')
    start = source.index('elif isinstance(cfg.get("goOnFrom"),str):')
    end = source.index('if cfg.get("startFrom"):',start)
    source = source[:start] + """elif "goOnFrom" in cfg: raise ValueError("MAG: unsafe carry")
                            """ + source[end:]
    return compile(source, 'lehrer_remote.py', 'exec')


if __name__ == '__main__':
    sys.argv.pop(0)
    remote = Path(sys.argv[0])
    exec(adapt(remote.read_bytes()), {'__name__': '__main__', '__file__': str(remote)})
