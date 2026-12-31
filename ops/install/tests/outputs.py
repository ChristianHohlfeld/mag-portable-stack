"""Behavioural tests for secret handling, file integrity, DHCP and repeat installs."""
import os
from pathlib import Path
import runpy
import secrets
import tempfile
import unittest

OPS = Path(__file__).resolve().parents[2]


class Outputs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def test_atomic_gitea(self):
        configure = runpy.run_path(OPS/'gitea/config.py')['configure']
        path = self.root/'app.ini'
        template = (OPS/'gitea/app.ini.example').read_text()

        def interrupted(name):
            if name == 'LFS_JWT_SECRET':
                raise InterruptedError
            return secrets.token_hex(24)
        with self.assertRaises(InterruptedError):
            configure(path,template,os.getgid(),interrupted)
        self.assertFalse(path.exists())
        for _ in range(2):
            configure(path,template,os.getgid(),lambda _:secrets.token_hex(24))
        self.assertNotIn('CHANGE_ME',path.read_text())
        path.write_text(template)
        with self.assertRaises(ValueError):
            configure(path,template,os.getgid(),interrupted)
        path.unlink()
        path.symlink_to(self.root/'missing')
        with self.assertRaises(ValueError):
            configure(path,template,os.getgid(),interrupted)

    def test_existing_input(self):
        check = runpy.run_path(OPS/'install/inputs.py')['check']
        p = self.root/'input'
        p.write_bytes(os.urandom(16))
        p.chmod(0o600)
        check(p,{os.getuid()},{0o600})
        for kind in ('permissions','link','hardlink'):
            bad = self.root/kind
            if kind == 'permissions':
                bad.write_bytes(b'x')
                bad.chmod(0o644)
            elif kind == 'link':
                bad.symlink_to(p)
            else:
                os.link(p,bad)
            with self.assertRaises(ValueError):
                check(bad,{os.getuid()},{0o600})

    def test_script_drift(self):
        install = runpy.run_path(OPS/'host/copy-local.py')['install']
        src,dest = self.root/'s',self.root/'d'
        src.write_text('reviewed')
        install(src,dest)
        install(src,dest)
        dest.write_text('local')
        with self.assertRaises(ValueError):
            install(src,dest)
        self.assertEqual(dest.read_text(),'local')

    def test_probe_coverage(self):
        verify = runpy.run_path(OPS/'hardware/probe-proof.py')['verify']
        pci = ['0000:01:00.0','0000:02:00.0']
        rows = [dict(pci=p,device=i,ok=True,wrong_words=0,tested_mib=256) for i,p in enumerate(pci)]
        verify(pci,rows)
        for override in [dict(pci=pci[0]),dict(wrong_words=1),dict(tested_mib=0),dict(device=0),dict(ok=False)]:
            with self.assertRaises(ValueError):
                verify(pci,[rows[0],dict(rows[1],**override)])

    def test_lease(self):
        check = runpy.run_path(OPS/'network/bambu.py')['lease_ok']
        mac = '02:00:00:00:00:01'
        lease = f'0 {mac} 192.168.237.10 printer *'
        self.assertTrue(check(lease,mac,100))
        self.assertFalse(check('9'+lease,mac,100))
        self.assertFalse(check(lease,mac[:-1]+'2',100))
        self.assertFalse(check(lease.replace('.10 ','.11 '),mac,100))


if __name__ == '__main__':
    unittest.main()
