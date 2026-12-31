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


class Tailnet(unittest.TestCase):
    NAME = 'node.tail0.ts.net'

    def run_tool(self, *args, stdin='', **env):
        base = {k: v for k, v in os.environ.items() if not k.startswith('MAG_')}
        base.update(MAG_TS_NAME=self.NAME, MAG_TAILNET_IP='100.64.0.9', MAG_HOST_ENV='/dev/null', MAG_HARDWARE_ENV='/dev/null', **env)
        return subprocess.run(args, env=base, input=stdin, capture_output=True, text=True)

    def merge(self, cfg, **env):
        return self.run_tool('python3', str(OPS/'tailscale/merge-gitea-funnel.py'), 'merge', stdin=json.dumps(cfg), **env)

    def test_a_foreign_serve_on_the_models_port_stays(self):
        foreign = {'TCP': {'8447': {'HTTPS': True}},
                   'Web': {self.NAME+':8447': {'Handlers': {'/': {'Proxy': 'http://127.0.0.1:4844'}}}}}
        r = self.merge(foreign, MAG_LLM_PORT='8449', MAG_TS_ROOM_PORT='8444')
        self.assertEqual(r.returncode, 0, r.stderr)
        cfg = json.loads(r.stdout)
        proxy = lambda port: cfg['Web'][f'{self.NAME}:{port}']['Handlers']['/']['Proxy']
        self.assertEqual((proxy(8447), proxy(8449)), ('http://127.0.0.1:4844', 'http://127.0.0.1:18790'))
        self.assertEqual(cfg['TCP']['8444'], {'TCPForward': '127.0.0.1:4444', 'ProxyProtocol': 2})
        self.assertNotIn(self.NAME+':8444', cfg['Web'])
        self.assertEqual(cfg['AllowFunnel'], {self.NAME+':443': True})
        # The reference host: the models on 8447, no door by name.
        cfg = json.loads(self.merge({}).stdout)
        self.assertEqual(cfg['Web'][self.NAME+':8447']['Handlers']['/']['Proxy'], 'http://127.0.0.1:18790')
        self.assertNotIn('8444', cfg['TCP'])
        for bad in (dict(MAG_LLM_PORT='8443'), dict(MAG_TS_ROOM_PORT='443'), dict(MAG_LLM_PORT='8444', MAG_TS_ROOM_PORT='8444'),
                    dict(MAG_TS_ROOM_PORT='x')):
            self.assertNotEqual(self.merge({}, **bad).returncode, 0, bad)

    def test_a_renamed_node_takes_its_serves_along(self):
        was = 'old.tail0.ts.net'
        proxy = lambda to: {'Handlers': {'/': {'Proxy': to}}}
        before = {'TCP': {p: {'HTTPS': True} for p in ('8443', '8445', '8446', '8447', '8449')},
                  'Web': {was+':8443': proxy('http://127.0.0.1:18767'), was+':8445': proxy('http://127.0.0.1:3000'),
                          was+':8446': proxy('http://127.0.0.1:8766'), was+':8447': proxy('http://127.0.0.1:4844'),
                          was+':8449': proxy('http://127.0.0.1:18790')},
                  'AllowFunnel': {was+':443': True}}
        r = self.merge(before, MAG_LLM_PORT='8449', MAG_TS_ROOM_PORT='8444')
        self.assertEqual(r.returncode, 0, r.stderr)
        cfg = json.loads(r.stdout)
        self.assertEqual(sorted(cfg['Web']), [f'{self.NAME}:{p}' for p in (8443, 8445, 8446, 8447, 8449)])
        self.assertEqual(cfg['Web'][self.NAME+':8447'], proxy('http://127.0.0.1:4844'))
        self.assertEqual(cfg['AllowFunnel'], {self.NAME+':443': True})
        # Done once, it stays as it is; a serve already under the new name wins.
        self.assertEqual(json.loads(self.merge(cfg, MAG_LLM_PORT='8449', MAG_TS_ROOM_PORT='8444').stdout), cfg)
        both = {'TCP': {'8447': {'HTTPS': True}}, 'Web': {was+':8447': proxy('http://127.0.0.1:1'), self.NAME+':8447': proxy('http://127.0.0.1:4844')}}
        cfg = json.loads(self.merge(both, MAG_LLM_PORT='8449').stdout)
        self.assertEqual(cfg['Web'][self.NAME+':8447'], proxy('http://127.0.0.1:4844'))
        self.assertNotIn(was+':8447', cfg['Web'])

    def test_the_room_by_name_is_the_rooms_own_vhost(self):
        r = self.run_tool('bash', str(OPS/'tailscale/room-by-name.sh'), str(OPS/'private-access/mag-room.nginx.conf'))
        self.assertEqual(r.returncode, 0, r.stderr)
        for want in ('listen 127.0.0.1:4444 ssl http2 proxy_protocol;', f'server_name {self.NAME};',
                     f'/etc/mag-nginx/tls/tailscale/{self.NAME}.crt;', 'auth_request /_mag_whois;', 'deny all;',
                     'proxy_set_header X-Mag-Auth-Proof $mag_proof;'):
            self.assertIn(want, r.stdout)
        active = '\n'.join(line for line in r.stdout.splitlines() if not line.lstrip().startswith('#'))
        for never in ('4443', 'mag_tailnet_ok', 'cert.pem', 'stardenburg'):
            self.assertNotIn(never, active)
        self.assertEqual(r.stdout.count('server {'), 1)


class Phone(unittest.TestCase):
    def test_phone_profile_private_route(self):
        verify = module(OPS/'host/check-phone.py').check
        dns = 'fixture.example.invalid'
        host = dns + ':8443'
        config = f'S23_PHONE_SERIAL=unit-test\nS23_ADB_ADDRESS=100.64.0.7:1234\nS23_WEB_ORIGIN=https://{host}\n'
        web = {host: {'Handlers': {'/': {'Proxy': 'http://127.0.0.1:18767'}}}}
        serve = {'TCP': {'8443': {'HTTPS': True}}, 'Web': web, 'AllowFunnel': {dns+':443': True}}
        verify(config, dns+'.', serve)
        for change in (dict(AllowFunnel={host: True}), dict(Web={}), dict(TCP={}),
                       dict(Web={host: {'Handlers': {'/': {'Proxy': 'http://localhost:1234'}}}})):
            with self.assertRaises(ValueError):
                verify(config, dns, dict(serve, **change))
        for bad in (config.replace('100.64.0.7', '192.0.2.1'), config.replace('1234', '99999'),
                    config+'S23_PHONE_SERIAL=duplicate', config+'UNEXPECTED=1', config.replace(dns,'other.invalid')):
            with self.assertRaises(ValueError):
                verify(bad, dns, serve)

    def test_owner_http_guard(self):
        from email.message import Message
        adapter = module(OPS/'host/restore-phone.py')
        headers = Message()
        headers['Host'] = '127.0.0.1:8710'
        self.assertTrue(adapter.local_client(headers, 8710))
        self.assertFalse(adapter.local_client(headers, 8720))
        self.assertFalse(adapter.local_client({'host':'example.invalid:8710'}, 8710))
        for k in ('Origin','Sec-Fetch-Site','Referer','Forwarded','X-Forwarded-For','X-Forwarded-Host'):
            headers[k] = 'external'
            self.assertFalse(adapter.local_client(headers, 8710))
            del headers[k]
        fake = b'#!/usr/bin/python3\ndef serve():\n    class Handler:\n        def do_GET(self):\n            pass\n'
        data = adapter.private_runtime('s23hid/s23fast.py', fake)
        compile(data, 'fake', 'exec')
        self.assertIn(b'self.send_error(403)', data)
        with self.assertRaises(ValueError):
            adapter.private_runtime('s23hid/s23fast.py', b'#\npass\n')

    def test_private_artifacts_and_logs(self):
        phone = OPS/'host/phone'
        reconnect = (phone/'s23ctl/reconnect.py').read_text()
        for line in reconnect.splitlines():
            if 'print(' in line:
                self.assertNotRegex(line, r'TAILNET|PHONE|chosen|,ep,|repr\(exc\)')
        watcher = (phone/'s23ctl/webrtc-watch.sh').read_text()
        for line in watcher.splitlines():
            if '>>"$LOG"' in line:
                self.assertNotRegex(line, r'[$][{]?(have|want)')
        for path in ('s23-vision/s23watch.py','s23hid/s23frames.py'):
            text = (phone/path).read_text()
            self.assertNotIn('/tmp/', text)
            self.assertIn('os.umask(0o077)', text)
        self.assertIn('WS_HOST=127.0.0.1', (phone/'s23ctl/ws.sh').read_text())
        self.assertIn('Requires=mag-s23-local.service', (OPS/'host/install.sh').read_text())
        self.assertIn('s23-acl-reviewed', RUN[RUN.index('p_funnel()'):].split('\n}',1)[0])
        assets = json.loads((OPS/'host/s23-files.json').read_text())
        self.assertEqual(len([s for s in assets.values() if s.get('installed')]), 5)

    def test_exact_model_pair(self):
        manifest = json.loads((INSTALL/'templates/s23-vision.json').read_text())
        self.assertEqual({name: (v['bytes'],v['sha256']) for name,v in manifest.items()}, {
            'model.gguf': (2497281664, '66358cb18bb6b3b1b6675aa412c7a88ef01d228f481184d13668e5201c730a0a'),
            'mmproj.gguf': (836180256, '256f3a43bd4205ffef48d6b92715e1e70b5b0e9aef06522584967513a9985331')})
        for item in manifest.values():
            self.assertIn('/resolve/1cd86afb9a95c410a6038ab3b40d8b578c892266/', item['url'])
        unit = (OPS/'host/user/s23-vision-model.service').read_text()
        self.assertIn(json.loads((OPS/'models/models.json').read_text())['runtime']['rev']+'/hip-gfx906/bin/llama-server', unit)
        self.assertIn('ROCR_VISIBLE_DEVICES=2', unit)
        self.assertIn('HIP_VISIBLE_DEVICES=0', unit)

    def test_download_both_or_neither(self):
        from hashlib import sha256
        from unittest.mock import patch
        vision = module(OPS/'host/vision.py')
        data = json.loads((INSTALL/'templates/s23-vision.json').read_text())
        for info in data.values():
            info.update(bytes=2, sha256=sha256(b'ok').hexdigest())
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            for bad in (b'no', b'short', b'ok'):
                def download(args, check):
                    p = Path(args[-2])
                    p.write_bytes(bad if p.name=='mmproj.gguf' else b'ok')
                with patch.object(vision.subprocess, 'run', side_effect=download):
                    if bad == b'ok':
                        vision.install(data, folder)
                    else:
                        with self.assertRaises(SystemExit):
                            vision.install(data, folder)
                        self.assertFalse(list(folder.iterdir()))
            with patch.object(vision.subprocess, 'run', side_effect=AssertionError):
                vision.install(data, folder)
                (folder/'model.gguf').write_bytes(b'NO')
                with self.assertRaises(SystemExit):
                    vision.install(data, folder)
                self.assertEqual((folder/'model.gguf').read_bytes(), b'NO')

    def test_private_source_and_result_checked(self):
        from hashlib import sha256
        adapter = module(OPS/'host/restore-phone.py')
        spec = {'source':sha256(b'a\nb\n').hexdigest(), 'result':sha256(b'a\nc\n').hexdigest(),
                'edits':[[1,2,['c\n']]]}
        with tempfile.TemporaryDirectory() as root:
            src = Path(root)/'original'
            src.mkdir()
            (src/'tool.py').write_bytes(b'a\nb\n')
            dest = Path(root)/'home'
            for _ in range(2):
                adapter.install(src, dest, {'scripts/tool.py':spec})
            path = dest/'scripts/tool.py'
            self.assertEqual(path.read_bytes(), b'a\nc\n')
            self.assertEqual(path.stat().st_mode & 0o777, 0o700)
            path.write_bytes(b'custom')
            with self.assertRaises(SystemExit):
                adapter.install(src, dest, {'scripts/tool.py':spec})
            with self.assertRaises(ValueError):
                adapter.render(b'changed', spec)
            with self.assertRaises(ValueError):
                adapter.render(b'a\nb\n', dict(spec, edits=[]))
            self.assertEqual(path.read_bytes(), b'custom')

    def test_original_manual_controller_and_native_watch(self):
        host = OPS/'host'
        install = (host/'install.sh').read_text()
        assets = json.loads((host/'s23-files.json').read_text())
        self.assertEqual(assets['s23hid/s23fast.py']['result'], '9c092905a5461daf72d620acb2e90c389b5ba9590854b7c48c0ac117d49717c0')
        self.assertIn('82d1506f41b968ff3840c68054fadbe19ebfb6f1', install)
        self.assertIn('4ebcbd8d149b6de86ebbf8642ab06dbaff264d11', install)
        self.assertNotRegex(install, r's23-frame-api|8710/status|s23ctl\.sh start|s23-ws\.service')
        self.assertIn('av==19.0.1 Pillow==12.3.0', install)
        self.assertIn('gateway-firewall-reviewed', install)
        self.assertIn('webrtc-watch.sh', (host/'system/s23-native-udp.service').read_text())
        build = (host/'s23-build.sh').read_text()
        self.assertIn('server 4.1 ', build)
        self.assertIn('server 5.0.1 ', build)
        self.assertIn('native/s23udp.c', build)
        self.assertIn('aarch64-linux-android28-clang', build)
        self.assertIn('native/integration_test.py', build)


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
                    self.assertEqual(bambu.device(root, root/'no-mac'), name)
            with self.assertRaises(ValueError):
                bambu.device(root, root/'no-mac')
        # The layout of the real stick: the network device hangs on the USB
        # device, the driver is bound to the interface below it.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            usb = root/'usb3/3-2.1'
            (usb/'3-2.1:1.0/driver').mkdir(parents=True)
            (usb/'3-2.1:1.0/driver/module').symlink_to(root/'aic8800_fdrv')
            (usb/'driver').mkdir()
            (usb/'idVendor').write_text('368b')
            (usb/'idProduct').write_text('8d85')
            (root/'net/wlx0').mkdir(parents=True)
            (root/'net/wlx0/device').symlink_to(usb)
            (root/'net/eno1/device/driver').mkdir(parents=True)
            (root/'net/eno1/device/driver/module').symlink_to(root/'igb')
            self.assertEqual(bambu.device(root/'net', root/'no-mac'), 'wlx0')
            (usb/'idProduct').write_text('8d86')
            with self.assertRaises(ValueError):
                bambu.device(root/'net', root/'no-mac')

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
        self.assertEqual(config, ['SERVER_HOST=0.0.0.0', 'SERVER_PORT=4844'])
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
                                      env=dict(os.environ, DONE=tmp, REPO=str(OPS.parent), FAIL=fail), text=True, capture_output=True)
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
