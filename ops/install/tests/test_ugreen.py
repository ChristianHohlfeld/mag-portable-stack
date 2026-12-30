"""Offline and failure paths. Never commit hardware vendor files."""
import hashlib
import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

OPS = Path(__file__).resolve().parents[2]
SCRIPT = OPS/'network/ugreen/archive.py'
spec = importlib.util.spec_from_file_location('archive',SCRIPT)
archive = importlib.util.module_from_spec(spec)
spec.loader.exec_module(archive)
PIN = archive.SHA


class Source(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.directory = self.root/'cache'
        self.cache = self.directory/'ugreen.zip'
        self.local = self.root/'private copy.zip'
        self.data = b'synthetic input only'
        self.local.write_bytes(self.data)
        self.enterContext(patch.multiple(archive, SIZE=len(self.data), SHA=hashlib.sha256(self.data).hexdigest()))

    def test_import_and_retry_without_any_download(self):
        with patch.object(archive,'download',side_effect=AssertionError):
            archive.stage(self.directory,self.local)
            self.local.unlink()
            archive.stage(self.directory)
        self.assertEqual(self.cache.read_bytes(), self.data)
        self.assertEqual(self.cache.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.directory.stat().st_mode & 0o777, 0o700)

    def test_bad_secret_input_or_cache_never_used(self):
        archive.stage(self.directory,self.local)
        for data in (b'', b'x'*len(self.data), self.data+b'x'):
            self.local.write_bytes(data)
            with self.assertRaises(ValueError):
                archive.stage(self.directory,self.local)
            self.assertEqual(self.cache.read_bytes(),self.data)
        self.cache.write_bytes(b'wrong')
        with self.assertRaises(ValueError):
            archive.stage(self.directory)
        self.local.write_bytes(self.data)
        archive.stage(self.directory,self.local)
        self.cache.unlink()
        self.cache.symlink_to(self.local)
        with self.assertRaises(ValueError):
            archive.stage(self.directory,self.local)

    def test_download_403_explains_private_recovery(self):
        curl = self.root/'curl'
        curl.write_text('#!/bin/sh\necho -n 403\nexit 22\n')
        curl.chmod(0o700)
        env = dict(PATH=str(self.root),MAG_UGREEN_URL='https://invalid.example/private-mirror')
        args = [sys.executable,'-I',SCRIPT,'--stage',self.directory]
        for reason in ('HTTP 403','ZIP-Datei fehlt'):
            if reason.startswith('ZIP'):
                env['MAG_UGREEN_ZIP'] = str(self.root/'missing')
            result = subprocess.run(args,capture_output=True,text=True,env=env)
            self.assertNotEqual(result.returncode,0)
            for message in (reason,archive.NAME,PIN,'MAG_UGREEN_ZIP'):
                self.assertIn(message,result.stderr)
            self.assertNotIn('private-mirror',result.stderr)
            self.assertFalse(self.cache.exists())

    def test_200_with_wrong_content_and_interrupted_download(self):
        with patch.object(archive,'download',lambda p:p.write_bytes(b'<html>')):
            with self.assertRaises(ValueError):
                archive.stage(self.directory)
        with patch.object(archive,'download',side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                archive.stage(self.directory)
        self.assertEqual(list(self.directory.iterdir()),[])
        with patch.object(archive,'download',lambda p:p.write_bytes(self.data)):
            archive.stage(self.directory)
        self.assertEqual(self.cache.read_bytes(),self.data)

    def test_early_epyc_only(self):
        entry = (OPS/'install/run.sh').read_text().split('p_preflight() {')[1].split('p_packages()')[0]
        self.assertIn('if (( EPYC )); then\n    python3 -I "$REPO/ops/network/ugreen/archive.py"',entry)
        self.assertIn(PIN,(SCRIPT.parent/'build.sh').read_text())


if __name__ == '__main__':
    unittest.main()
