"""Read-only native verification. Run as the service user, never as root."""
import json
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import uuid


def load(root, binary):
    jobs = root/'var/lib/kern-lehrer/jobs'
    job = jobs/str(uuid.UUID(json.loads((jobs/'current.json').read_text())['id']))
    cfg = json.loads((job/'job.json').read_text())['config']
    workers = json.loads((job/'workers.json').read_text())['workers']
    if workers != 56 or type(workers) is not int:
        raise ValueError('worker mismatch')
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp)
        resume = path/'input.ckpt'
        shutil.copyfile(job/'learner.ckpt',resume)
        with resume.open('rb') as f:
            magic, iteration = struct.unpack('<Ii',f.read(8))
        if magic != 0x4b4c4e33 or not 0 < iteration <= cfg['iterations']:
            raise ValueError('iteration')
        # --iterations equal to the saved iteration: full native restore, no next step.
        cmd = [binary,'--full-checkpoint','--progress-json','--threads',str(workers),
               '--task',cfg['task'],'--envs',str(cfg.get('envsTotal',workers*cfg['envs'])),
               '--seed',str(cfg['seed']),'--iterations',str(iteration),'--resume',str(resume),
               '--out','probe.onnx','--checkpoint','probe.ckpt']
        for field,flag in dict(initStd='init-std',learningRate='lr',servo='profil',robotMass='masse',
                               robotToes='zehen',robotHead='kopf',curriculumFrom='lehrplan-ab',
                               cleanShare='sauber-anteil',robotHeadForward='kopf-vor',robotHeadUp='kopf-hoch').items():
            if field in cfg:
                value = cfg[field]
                if field in ('robotHeadForward','robotHeadUp'):
                    value *= 1000
                if field == 'servo' and (job/'robot.json').is_file():
                    value = shutil.copyfile(job/'robot.json',path/'robot.json')
                cmd += ['--'+flag,str(value)]
        for filename,flag in [('lehrer_stand.onnx','lehrer-stand'),('lehrer_lauf.onnx','lehrer-lauf'),
                              ('warmstart.ckpt','warmstart-von'),('warmstart.onnx','warmstart-von')]:
            if (job/filename).is_file() and '--'+flag not in cmd:
                cmd += ['--'+flag,str(shutil.copyfile(job/filename,path/filename))]
        out = subprocess.run(cmd,cwd=tmp,capture_output=True,timeout=300)
        if out.returncode or not re.search(rb'(?m)^resumed at iteration %d ' % iteration,out.stdout):
            raise ValueError('native restore refused')
        print('Native Wiederaufnahme bestätigt, Iteration',iteration)


if __name__ == '__main__':
    try:
        load(Path(sys.argv[1]),str(Path(sys.argv[2]).resolve()))
    except (ValueError,TypeError,KeyError,OSError,struct.error,subprocess.TimeoutExpired):
        sys.exit('Nativer Ladeversuch fehlgeschlagen')
