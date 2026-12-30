"""Contract test with the real pinned supervisor. No imports from a checkout
until its content hash is verified. No service, socket, trainer or GPU needed."""
import io
import os
import subprocess
import threading
import json
from unittest.mock import patch
from pathlib import Path
import runpy
import struct
import sys
import tempfile
from types import SimpleNamespace
import unittest

adapter = runpy.run_path(str(Path(__file__).resolve().parents[1]/'strict-resume.py'))
source = Path(sys.argv.pop(1))
ns = dict(__name__='upstream', __file__=str(source))
exec(adapter['adapt'](source.read_bytes()), ns)


class Supervisor(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        server = SimpleNamespace(job_lock=threading.RLock(),job=None,workers=56, root=Path(tmp.name), build="original",
                                 binary="/nonexistent/mag-test", hook=[], gate=[], fit=True, gpu_lock=None)
        self.job = ns['Job'](server, 'fixture', dict(envs=2, seed=3, task="fixture", iterations=10000))
        self.ckpt = self.job.dir/'learner.ckpt'
        (self.job.dir/'workers.json').write_text(json.dumps({'workers':56}))
        self.ckpt.write_bytes(struct.pack('<Ii', 0x4b4c4e33, 6500) +
            b''.join(struct.pack('<Q', len(x)) + x for x in
                     [b'KERNPPO3', b'physics', b'', b'onnx', b'{"iteration":6500}']))

    def test_07_requested_carry_is_never_optional(self):
        with self.assertRaises(ValueError):
            ns['carry_from'](self.job.server, ['11111111-2222-3333-4444-555555555555'], self.job.config)
        self.assertIsNone(ns['carry_from'](self.job.server, [], self.job.config))

    def test_06_lease(self):
        # The same directory inode used by the deploy and update commands.
        with self.assertRaises(ValueError):
            ns['Lease'](self.job.server.root)
        self.job.mag_lease.close()
        maintenance = ns['Lease'](self.job.server.root)
        with self.assertRaises(ValueError):
            ns['Job'](self.job.server,'another',self.job.config)
        self.assertFalse((self.job.server.root/'another').exists())
        maintenance.close()

    def test_07_no_follow_up_directory(self):
        saved = self.ckpt.read_bytes()
        self.job.mag_lease.close()
        for source in (None, '', ['missing'], 'damaged'):
            cfg = dict(self.job.config,goOnFrom=source)
            with self.assertRaises(ValueError):
                ns['Job'](self.job.server,'follow',cfg)
            self.assertFalse((self.job.server.root/'follow').exists())
            self.assertEqual(saved,self.ckpt.read_bytes())

    def test_07_original_http_validation(self):
        import uuid
        for source in (None, '', [], str(uuid.uuid4())):
            request = dict(id=str(uuid.uuid4()),build='original',task='stand',iterations=10000,
                           seed=3,envs=1,goOnFrom=source)
            with self.assertRaisesRegex(ValueError,'goOnFrom disabled'):
                ns['validate'](request,'original',56)

    def test_strict_resume(self):
        self.job.restart()
        self.assertEqual(self.job.mag_required_workers, 56)
        self.assertEqual((self.job.dir/'resume.ckpt').read_bytes(), self.ckpt.read_bytes())
        self.assertFalse(self.job.thread.is_alive())

    def test_stale_workers(self):
        for count in (48, 96):
            self.job.server.workers = count
            with self.assertRaises(ValueError):
                self.job.restart()
        self.assertFalse((self.job.dir/'resume.ckpt').exists())

    def test_corrupt_never_uses_an_older_file(self):
        resume = self.job.dir/'resume.ckpt'
        resume.write_bytes(b'old')
        for bad in (b'', b'bad header', self.ckpt.read_bytes()[:-1]):
            self.ckpt.write_bytes(bad)
            with self.assertRaises(ValueError):
                self.job.restart()
            self.assertEqual(self.ckpt.read_bytes(), bad)
            self.assertEqual(resume.read_bytes(), b'old')

    def try_native(self, fit):
        self.job.restart()
        with patch.dict(ns, fit=lambda *_: (fit, "")), \
             patch.object(ns['subprocess'], 'run', return_value=SimpleNamespace(stdout="HIP devices: 2")), \
             patch.object(ns['subprocess'], 'Popen') as launch:
            launch.return_value.stdout = io.StringIO("cannot resume from fixture\n")
            launch.return_value.wait.return_value = 1
            launch.return_value.poll.return_value = 1
            saved = self.ckpt.read_bytes()
            self.job.run()
            self.assertEqual(self.ckpt.read_bytes(), saved)
            self.assertEqual(self.job.state, "stopped" if fit < 56 else "error")
            return launch

    def test_fit_cannot_shrink_a_resume(self):
        self.try_native(55).assert_not_called()
        self.assertEqual(json.loads((self.job.dir/"workers.json").read_text())["workers"], 56)

    def test_fit_retries_the_same_checkpoint(self):
        saved = self.ckpt.read_bytes()
        self.try_native(40).assert_not_called()
        self.assertTrue(self.job.continues())
        self.assertTrue(json.loads((self.job.dir/'job.json').read_text())['public']['interrupted'])
        server = self.job.server
        server.job,server.closing = self.job,False
        lock = ns['Lease'](server.root)
        ns['Server'].retry(server)
        self.assertTrue(self.job.continues())
        self.assertEqual(self.ckpt.read_bytes(),saved)
        lock.close()
        def publish(job):
            job.run()
        server.publish = publish
        with patch.dict(ns, fit=lambda *_: (56, "")), \
             patch.object(ns['subprocess'], 'run', return_value=SimpleNamespace(stdout="HIP devices: 2")), \
             patch.object(ns['subprocess'], 'Popen') as launch:
            launch.return_value.stdout = io.StringIO("")
            launch.return_value.wait.return_value = launch.return_value.poll.return_value = 0
            ns['Server'].retry(server)
            launch.assert_called_once()
            cmd = launch.call_args.args[0]
            self.assertEqual(cmd[cmd.index('--threads')+1],'56')
            self.assertEqual(Path(cmd[cmd.index('--resume')+1]).read_bytes(),saved)
            self.assertNotIn('--weiter-von',cmd)
            self.assertFalse(self.job.interrupted)

    def test_native_refusal_is_final(self):
        launch = self.try_native(56)
        launch.assert_called_once()
        cmd = launch.call_args.args[0]
        self.assertIn('--resume', cmd)
        self.assertNotIn('--weiter-von', cmd)
        self.assertEqual(cmd[cmd.index('--threads')+1], "56")

    def post(self,path,data):
        h = object.__new__(ns['Handler'])
        h.server,h.path = self.job.server,path
        h.authorized = lambda: True
        h.connection = SimpleNamespace(settimeout=lambda _: None)
        h.headers,h.rfile = {'Content-Length':str(len(data))},io.BytesIO(data)
        replies = []
        h.reply = lambda code,*_: replies.append(code)
        h.do_POST()
        return replies[0]

    def exercise_publication(self,upload,abandon=False):
        self.job.mag_lease.close()
        server = self.job.server
        server.closing = False
        server.current_file = server.root/'current.json'
        server.same_trainer = lambda x: x==server.build
        server.publish = lambda j: ns['Server'].publish(server,j)
        jid,other = '11111111-2222-3333-4444-555555555555','22222222-3333-4444-5555-666666666666'
        cfg = dict(task='stand',iterations=10000,seed=1,envs=1)
        def new(name):
            return json.dumps(dict(cfg,id=name,build=server.build)).encode()
        row = dict(iteration=6500,steps=1,episodes=1,meanReturn=1,meanLength=1,meanStd=1,
                   collectSeconds=1,learnSeconds=1,sps=1)
        payload = self.ckpt.read_bytes().split(b'{"iteration"')[0][:-8]
        metrics = json.dumps(row).encode()
        payload += struct.pack('<Q',len(metrics))+metrics
        # Optional integration run with an unmodified local CPU build.
        if upload and (binary := os.getenv('MAG_TEST_CPU_TRAINER')):
            subprocess.run([Path(binary).resolve(),'--task','stand','--threads','56','--envs','56',
                            '--iterations','1','--seed','1','--full-checkpoint','--checkpoint',self.ckpt,
                            '--out','network.onnx','--save-every','1','--keep-every','1'],check=True,
                           cwd=self.job.dir,timeout=180,stdout=subprocess.DEVNULL)
            payload = self.ckpt.read_bytes()
            row = ns['native_checkpoint_progress'](payload)
        archive = ns['encode_archive'](dict(schema=1,backend='mag',build=server.build,config=cfg,
                                workers=56,iteration=row['iteration'],rows=[row]),payload)
        count = 40 if upload else 0
        with patch.dict(ns, fit=lambda *_: (count,"busy")), \
             patch.object(ns['subprocess'],'run',return_value=SimpleNamespace(stdout='HIP devices: 2')), \
             patch.object(ns['subprocess'],'Popen') as launch:
            launch.return_value.stdout = io.StringIO('')
            launch.return_value.wait.return_value = launch.return_value.poll.return_value = 0
            status = self.post('/v1/checkpoints/'+jid,archive) if upload else self.post('/v1/jobs',new(jid))
            self.assertEqual(status,200)
            server.job.thread.join(5)
            self.assertTrue(server.job.continues())
            launch.assert_not_called()
            jobdir = server.root/jid
            if upload:
                self.assertEqual((jobdir/'learner.ckpt').read_bytes(),payload)
                self.assertEqual(json.loads((jobdir/'workers.json').read_text()),{'workers':56})
            # Reconstruct from exactly what a new process would read.
            saved = json.loads((jobdir/'job.json').read_text())
            server.job = ns['Job'](server,jid,saved['config'],recovered=saved['public'])
            self.assertEqual(self.post('/v1/jobs',new(other)),409)
            self.assertEqual(self.post('/v1/checkpoints/'+other,archive),409)
            self.assertEqual(json.loads(server.current_file.read_text())['id'],jid)
            if abandon:
                self.assertEqual(self.post('/v1/jobs/'+jid+'/stop',b'{}'),200)
                self.assertFalse(server.job.interrupted)
                self.assertEqual(self.post('/v1/jobs',new(other)),200)
                server.job.thread.join(5)
                return
            if not upload:
                marker = jobdir/'pending-first.json'
                value = marker.read_bytes()
                marker.unlink()
                with self.assertRaises((OSError,ValueError)):
                    ns['Server'].retry(server)
                launch.assert_not_called()
                marker.write_bytes(value)
                count = 40
                ns['Server'].retry(server)
                server.job.thread.join(5)
                launch.assert_not_called()
            count = 56
            ns['Server'].retry(server)
            server.job.thread.join(5)
            ns['Server'].retry(server)
            launch.assert_called_once()
            cmd = launch.call_args.args[0]
            self.assertNotIn('--weiter-von',cmd)
            self.assertEqual(cmd[cmd.index('--threads')+1],'56')
            if upload:
                self.assertEqual(Path(cmd[cmd.index('--resume')+1]).read_bytes(),payload)
            else:
                self.assertNotIn('--resume',cmd)

    def test_a6_upload_retry_after_restart(self):
        self.exercise_publication(True)

    def test_a6_fresh_retry_after_restart(self):
        self.exercise_publication(False)

    def test_a6_explicit_stop(self):
        self.exercise_publication(False,abandon=True)

    def test_unreviewed_version(self):
        with self.assertRaises(ValueError):
            adapter['adapt'](source.read_bytes()+b'\n')


if __name__ == '__main__':
    unittest.main()
