"""Integration with an unmodified CPU kern_lehrer. No service or live data."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid

binary = str(Path(sys.argv[1]).resolve())
loader = Path(__file__).resolve().parents[2]/'hardware/load-test.py'
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    jobs = root/'var/lib/kern-lehrer/jobs'
    jid = str(uuid.uuid4())
    job = jobs/jid
    job.mkdir(parents=True)
    (jobs/'current.json').write_text(json.dumps(dict(id=jid)))
    (job/'workers.json').write_text(json.dumps(dict(workers=56)))
    (job/'job.json').write_text(json.dumps(dict(config=dict(task='stand',iterations=3,seed=1,envs=1))))
    ckpt = job/'learner.ckpt'

    def probe(expect):
        saved = ckpt.read_bytes()
        result = subprocess.run([sys.executable,'-I',loader,root,binary],timeout=150,capture_output=True)
        if saved != ckpt.read_bytes() or (result.returncode == 0) != expect:
            sys.exit('Native restore contract failed')

    for count in (2,56):
        subprocess.run([binary,'--task','stand','--threads',str(count),'--envs',str(count),
                        '--iterations','1','--seed','1','--full-checkpoint','--checkpoint',ckpt,
                        '--out','network.onnx','--save-every','1','--keep-every','1'],check=True,cwd=job,timeout=180,
                       stdout=subprocess.DEVNULL)
        probe(count==56)
    if not any(p.samefile(ckpt) for p in job.glob('network_it*.ckpt')):
        sys.exit('Expected native retained hardlink')
    subprocess.run([sys.executable,'-I',loader.with_name('inventory.py'),root,'no'],
                   check=True,stdout=subprocess.DEVNULL)
    damaged = bytearray(ckpt.read_bytes())
    damaged[24:32] = b'\xff'*8
    ckpt.write_bytes(damaged)
    probe(False)
    print('Native CPU restore accepted 56, refused 2 with 56 metadata and invalid learner')
