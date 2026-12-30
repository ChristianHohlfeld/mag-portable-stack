"""No sudo, real interface, VM, training job or network. CI tests installer boundaries."""
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import tempfile
import unittest

OPS = Path(__file__).resolve().parents[2]
INSTALL = OPS/'install'
RUN = (INSTALL/'run.sh').read_text()


def module(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


bambu = module(OPS/'network/bambu.py')
teacher = module(INSTALL/'teacher-serve.py')
inventory = module(INSTALL/'inventory.py')


class Network(unittest.TestCase):
    def setUp(self):
        self.p = json.loads((OPS/'network/bambu.json').read_text())
        self.secret = secrets.token_hex(16)

    def test_scoped_profile(self):
        files = bambu.render(self.p, 'wlx001122', self.secret, 'enx42')
        self.assertIn('ssid=MAG-BAMBU\n', files['ap.conf'])
        self.assertIn('driver=nl80211', files['ap.conf'])
        self.assertIn('rsn_pairwise=CCMP', files['ap.conf'])
        self.assertIn('interface=wlx001122', files['dhcp.conf'])
        self.assertIn('dhcp-range=' + ','.join(self.p['pool']), files['dhcp.conf'])
        self.assertIn('192.168.237.50,192.168.237.99,255.255.255.0,24h', files['dhcp.conf'])
        self.assertIn('enx42', files['filter.nft'])
        self.assertIn('masquerade', files['filter.nft'])
        for net in ('100.64.0.0/10','10.0.0.0/8','192.168.0.0/16'):
            self.assertIn(net, files['filter.nft'])
        self.assertNotIn('flush ruleset', files['filter.nft'])
        for name, body in files.items():
            self.assertEqual(self.secret in body, name == 'ap.conf')

    def test_reject_unsafe_input(self):
        for value in ('', 'x', self.secret + '\nchannel=5'):
            with self.assertRaises(ValueError):
                bambu.render(self.p, 'wl0', value, 'ens4')
        with self.assertRaises(ValueError):
            bambu.render(self.p, 'bad\ninterface', self.secret, 'enx42')
        for pool in (['192.168.237.1', '192.168.237.5'], ['192.0.2.1', '192.0.2.9']):
            with self.assertRaises(ValueError):
                bambu.render(dict(self.p, pool=pool), 'wl0', self.secret, 'enx42')

    def test_reservations(self):
        fixed = {'02:00:00:00:00:01': '192.168.237.21'}
        self.p['reservations'] = fixed
        self.assertIn('dhcp-host=02:00:00:00:00:01,192.168.237.21',
                      bambu.render(self.p, 'wl0', self.secret, 'enx42')['dhcp.conf'])
        fixed['02:00:00:00:00:02'] = '192.168.237.21'
        with self.assertRaises(ValueError):
            bambu.render(self.p, 'wl0', self.secret, 'enx42')

    def test_wan_and_usb(self):
        for name in ('ens5','eno2','enx1a','enp4s0'):
            self.assertEqual(name, bambu.uplink([dict(dst='default', dev=name)]))
        for ports in ([], ['ens1','ens2'], ['tailscale0'], ['en*']):
            with self.assertRaises(ValueError):
                bambu.uplink([dict(dst='default',dev=p) for p in ports])
        rules = ''.join(p.read_text() for p in (OPS/'network').glob('*.rules'))
        self.assertNotIn('3-2', rules)
        for code in ('5721','5723','5724','8d85'):
            self.assertIn(code, rules)

    def test_device_renumbering_and_ambiguity(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ('ens5', 'wlan0', 'wlxabc'):
                d = root/name/'device/driver'
                d.mkdir(parents=True)
                (d/'module').symlink_to(root/('igb' if name == 'ens5' else 'aic8800_fdrv'))
                (root/name/'idVendor').write_text('368b')
                (root/name/'idProduct').write_text('8d85')
                if name == 'wlan0':
                    self.assertEqual(bambu.device(root), name)
            with self.assertRaises(ValueError):
                bambu.device(root)

    def test_teacher_cannot_replace_or_publish_a_listener(self):
        cfg = {'TCP': {'8443': {'HTTPS': True}}, 'Web': {}}
        self.assertFalse(teacher.present(cfg, 'test'))
        cfg['TCP'][teacher.PORT] = {'HTTPS': True}
        with self.assertRaises(ValueError):
            teacher.present(cfg, 'test')
        name = 'test:' + teacher.PORT
        cfg['Web'][name] = {'Handlers': {'/': {'Proxy': teacher.TARGET}}}
        self.assertTrue(teacher.present(cfg, 'test'))
        cfg['AllowFunnel'] = {name: True}
        with self.assertRaises(ValueError):
            teacher.present(cfg, 'test')


class Install(unittest.TestCase):
    def test_gateway_matches_health_probe_and_printer(self):
        config = (INSTALL/'templates/bambu-gateway.env').read_text().splitlines()
        self.assertEqual(config, ['SERVER_HOST=127.0.0.1', 'SERVER_PORT=4844'])
        printer, = json.loads((INSTALL/'templates/printers.json').read_text())
        self.assertEqual(printer['ip'], '192.168.237.10')
        self.assertFalse(printer['access_code'] or printer['serial'])
        self.assertIn('127.0.0.1:4844/api/health', (OPS/'host/install.sh').read_text())

    def test_inventory_reads_names_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)/'etc/systemd/system/private.service'
            p.parent.mkdir(parents=True)
            p.write_text(secrets.token_hex())
            self.assertEqual(inventory.inventory(Path(tmp)), ['/etc/systemd/system/private.service'])

    def test_tailscale_wrong_ip_stops_without_changing_node(self):
        func = RUN[RUN.index('p_tailscale()'):RUN.index('p_trust()')]
        # No credentials. Forbid calling the real Tailscale installer or API.
        harness = '''
set -eu
REPO=/missing
bash() { :; }
stop() { exit 3; }
tailscale() { echo 100.64.0.3; }
grep() { echo MAG_TAILNET_IP=100.64.0.2; }
curl() { exit 42; }
'''
        r = subprocess.run(['bash', '-c', harness + func + '\np_tailscale'])
        self.assertEqual(r.returncode, 3)
        self.assertNotIn('tailnet_take_address', RUN)
        self.assertNotIn('tailscale-api.key', RUN)

    def test_install_phases_resume_and_recheck(self):
        # Exercise the actual dispatch loop with inert phase implementations.
        phases = re.search(r'^PHASES=\((.+)\)', RUN, re.M)[1].split()
        loop = RUN[RUN.index('mode=all; target='):]
        for first, last in [('secrets', 'network'), ('hardware', 'deploy'), ('deploy', 'kern'), ('kern', 'check')]:
            self.assertLess(phases.index(first), phases.index(last))
        script = 'set -eu\nPROBE=0 profile=epyc\nlog() { :; }\nPHASES=(' + ' '.join(phases) + ')\n'
        for name in phases:
            script += 'p_' + name + '() { echo "$phase"; [[ $phase != "$FAIL" ]]; }\n'
        with tempfile.TemporaryDirectory() as tmp:
            def trial(fail=''):
                return subprocess.run(['bash', '-c', script + loop, 'test', '--epyc'],
                                      env=dict(os.environ, DONE=tmp, FAIL=fail), text=True, capture_output=True)
            first = trial('network')
            self.assertNotEqual(first.returncode, 0)
            self.assertFalse((Path(tmp)/'network').exists())
            second = trial()
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertEqual(second.stdout.split(), phases[phases.index('network'):])
            self.assertEqual(trial().stdout.split(), ['check'])
            self.assertNotEqual(trial('check').returncode, 0)
            self.assertFalse((Path(tmp)/'check').exists())

    def test_full_check_propagates_health_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            health = Path(tmp)/'ops/health.sh'
            health.parent.mkdir()
            health.write_text('exit 45\n')
            script = 'set -eu\nsource "$1"\np_validate'
            result = subprocess.run(['bash', '-c', script, 'test', str(INSTALL/'epyc.sh')],
                                    env=dict(os.environ, REPO=tmp))
            self.assertEqual(result.returncode, 45)

    def test_secret_values_not_in_argv(self):
        setup = (OPS/'idol/env/setup.sh').read_text()
        self.assertNotIn('-H "Authorization:', setup)
        self.assertIn('-H @-', setup)
        self.assertIn('LoadCredential=', (OPS/'network/mag-bambu.service').read_text())
        self.assertNotIn('wpa_passphrase', (OPS/'network/bambu.json').read_text())


if __name__ == '__main__':
    unittest.main()
