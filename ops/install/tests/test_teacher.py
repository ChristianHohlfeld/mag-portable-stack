"""Contract test with the real pinned supervisor. No imports from a checkout
until its content hash is verified. No service, socket, trainer or GPU needed."""
import json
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
        self.job = object.__new__(ns['Job'])
        self.job.server = SimpleNamespace(workers=56)
        self.job.dir = Path(tmp.name)
        self.job.id = 'fixture'
        self.ckpt = self.job.dir/'learner.ckpt'
        (self.job.dir/'workers.json').write_text(json.dumps({'workers':56}))
        self.ckpt.write_bytes(struct.pack('<Ii', 0x4b4c4e33, 6500) +
            b''.join(struct.pack('<Q', len(x)) + x for x in
                     [b'KERNPPO3', b'physics', b'', b'onnx', b'{"iteration":6500}']))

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

    def test_unreviewed_version(self):
        with self.assertRaises(ValueError):
            adapter['adapt'](source.read_bytes()+b'\n')


if __name__ == '__main__':
    unittest.main()
