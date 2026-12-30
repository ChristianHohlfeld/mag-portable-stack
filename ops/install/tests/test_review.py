"""Ordering, persistence and packaging contracts in the public installer."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

OPS = Path(__file__).resolve().parents[2]


class Review(unittest.TestCase):
    def test_08_interrupted_enable(self):
        script = (OPS/'install/kern.sh').read_text()
        self.assertIn('install-hold',script.split('mag-root-install.sh')[0])
        self.assertLess(script.index('resume-guard.sh'),script.index('rm -f "$install_hold"'))
        self.assertIn('verify-teacher',script.split('if systemctl is-active --quiet mag-lehrer.service')[0])

    def test_12_failed_retry(self):
        script = (OPS/'install/run.sh').read_text()
        loop = script[script.index('mode=all; target='):]
        with tempfile.TemporaryDirectory() as tmp:
            args = ['bash','-ec','''PHASES=(hardware peripherals check)
profile=epyc M10=4 PROBE=0 EPYC=1
log(){ :; }
p_hardware(){ test -z "$FAIL"; }
p_peripherals(){ :; }
p_check(){ :; }
''' + loop,'test']
            env = dict(os.environ, DONE=tmp, REPO=str(OPS.parent), FAIL='')
            subprocess.run(args,env=env,check=True)
            self.assertTrue((Path(tmp)/'peripherals').exists())
            env['FAIL']='yes'
            self.assertNotEqual(subprocess.run(args+['--from','hardware'],env=env).returncode,0)
            self.assertFalse((Path(tmp)/'peripherals').exists())

    def test_13_ports(self):
        rules = (OPS/'host/s23-local.nft.in').read_text()
        for port in ['8799','4844','2021']:
            self.assertIn(port,rules)
        self.assertNotIn('nft list table inet mag_s23 >/dev/null',(OPS/'host/install.sh').read_text())

    def test_14_process_arguments(self):
        script = (OPS/'gitea/install.sh').read_text()
        self.assertNotIn('python3 - "$sk"',script)
        self.assertNotIn('> /etc/gitea/app.ini',script)

    def test_15_no_vendor_context(self):
        folder = OPS/'network/ugreen'
        for patch in folder.glob('*.patch'):
            for line in patch.read_text().splitlines():
                self.assertFalse(line.startswith(" ") and line.strip(), 'Vendor context')
        self.assertTrue((folder/'COPYING').is_file())


if __name__ == '__main__':
    unittest.main()
