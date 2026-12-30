"""Contract test with the real pinned supervisor. No imports from a checkout
until its content hash is verified. No service, socket, trainer or GPU needed."""
import io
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

    def test_unreviewed_version(self):
        with self.assertRaises(ValueError):
            adapter['adapt'](source.read_bytes()+b'\n')


if __name__ == '__main__':
    unittest.main()
