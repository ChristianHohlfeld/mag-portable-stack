"""Third review. Run real scripts under disposable roots, never change the host."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest

import test_migrate as base

OPS = Path(__file__).resolve().parents[2]


class Recovery(unittest.TestCase):
    migrate = base.Migration.migrate
    run_ = base.Migration.run_
    teacher = base.Migration.teacher
    ready_to_configure = base.Migration.ready_to_configure
    to_the_new_board = base.Migration.to_the_new_board
    flag = base.Migration.flag
    calls = base.Migration.calls

    def setUp(self):
        base.Migration.setUp(self)
        self.root = self.h.root
        self.state = self.root/'var/lib/mag-hardware'
        self.before = self.state/'before'
        self.locks = self.root/'etc/mag-stack'
        self.hold = self.locks/'hardware-hold'
        self.dhcp = self.root/'etc/netplan/90-mag-any-port.yaml'
        self.gateway = self.root/'fake/active/bambu-gateway.service'

    def locked(self):
        for name in ['kern-hold','update-hold']:
            self.assertTrue((self.locks/name).is_file(),name)

    def test_a1_missing_marker(self):
        self.teacher()
        self.migrate('prepare','--yes')
        self.hold.unlink()
        self.migrate('abort','--yes',fails='Sperre')
        self.locked()
        self.assertTrue(self.dhcp.exists())

    def test_a1_gateway_retry(self):
        self.teacher()
        self.gateway.touch()
        self.migrate('prepare','--yes')
        self.gateway.unlink()
        self.flag('start-bambu-gateway.service')
        self.migrate('release',fails='bambu-gateway')
        self.migrate('abort','--yes',fails='bambu-gateway')
        self.locked()
        self.flag('start-bambu-gateway.service',False)
        self.migrate('abort','--yes')
        self.migrate('abort','--yes')
        self.assertTrue(self.gateway.exists())
        self.assertFalse((self.locks/'kern-hold').exists())

    def test_a2_no_guests_or_chat_required(self):
        self.flag('virsh')
        self.flag('managed-save')
        (self.root/'usr/local/bin/magbot').unlink()
        chat = self.root/'var/lib/magbot/room/chat.json'
        chat.write_text('broken')
        vms = self.root/'fake/vms'
        data = vms.read_bytes()
        self.migrate('prepare','--yes')
        for path in ('vm-autostart','vm-running'):
            self.assertFalse((self.state/path).exists())
            (self.state/path).touch()
        self.assertFalse(list(self.before.glob('magbot-*.xml')))
        self.migrate('release')
        (self.state/'vm-autostart').unlink()
        self.migrate('hold','--yes')
        self.run_('rollback.sh','old','--yes')
        self.assertEqual(vms.read_bytes(),data)
        self.assertEqual(chat.read_text(),'broken')
        self.assertNotIn('virsh',self.calls())
        self.assertNotIn('pin-all',self.calls())

    def test_a3_own_interrupted_write(self):
        self.teacher()
        self.migrate('prepare','--yes')
        cfg = self.locks/'bambu.json'
        shutil.copyfile(OPS/'network/bambu.json',cfg)
        cfg.chmod(0o644)
        self.migrate('hold','--yes')
        self.migrate('prepare','--yes')
        self.migrate('abort','--yes')
        self.assertFalse(cfg.exists())
        self.assertFalse(self.dhcp.exists())

    def test_a4_foreign_guards_before_any_changes(self):
        self.teacher()
        self.migrate('prepare','--yes')
        drop = self.root/'etc/systemd/system.control'
        for f in [self.hold, self.locks/'update-hold',drop/'mag-lehrer.service.d/95-mag-move.conf',
                  drop/'mag-120.service.d/10-mag-hold.conf',
                  self.root/'etc/systemd/user/s23-watch.service.d/95-mag-move.conf']:
            saved = f.read_bytes()
            f.write_bytes(saved+b'foreign')
            for script,args in [('migrate.sh',['release']),('migrate.sh',['abort','--yes']),
                                ('rollback.sh',['old','--yes'])]:
                with self.subTest(path=f.name,verb=args[0]):
                    self.calls(clear=True)
                    self.run_(script,*args,fails='Sperre')
                    self.assertTrue(self.dhcp.exists())
                    self.assertEqual(f.read_bytes(),saved+b'foreign')
                    self.assertNotRegex(self.calls(),r'systemctl (stop|restart|start|disable|enable|daemon-reload)')
            f.write_bytes(saved)
        self.migrate('abort','--yes')

    def test_a5_netplan_effective_configuration(self):
        # Keep live probes healthy. Feed the actual --check merged netplan
        # output, including healthy runtime with broken persistent input.
        bindir = self.root/'tools'
        bindir.mkdir()
        def tool(name,body):
            path = bindir/name
            path.write_text('#!/bin/bash\n'+body+'\n')
            path.chmod(0o755)
        for name in ['ping','getent','curl','arping']:
            tool(name,'exit 0')
        tool('ip','''if [[ $3 == route ]]; then echo '[{"dev":"eno1","gateway":"192.168.0.1"}]'
else echo '[{"addr_info":[{"scope":"global","local":"192.168.0.65","prefixlen":24}]}]'; fi''')
        tool('netplan','if [[ $* == *dhcp4* ]]; then echo false; else echo "$CONFIG"; fi')
        lan = OPS/'network/lan.sh'
        text = lan.read_text().replace('/etc/netplan/',str(self.root)+'/etc/netplan/').replace(
            'state=/var/lib/', 'state='+str(self.root)+'/var/lib/').replace(
            'here=$(cd -- "$(dirname -- "$0")" && pwd)', 'here='+str(lan.parent))
        (self.dhcp.parent/'95-mag-lan.yaml').touch()
        good = dict(dhcp4=False,addresses=['192.168.0.65/24'],
                    routes=[dict(to='default',via='192.168.0.1')],
                    nameservers=dict(addresses=['192.168.0.1','1.1.1.1']))
        for ok,opts,other in [(True,good,{}),(False,dict(dhcp4=False),{}),
              (False,dict(good,addresses=['192.168.0.12/24'],routes=[dict(to='default',via='192.168.0.2')]),{}),
              (False,dict(good,addresses=['192.168.0.65/16']),{}),(False,dict(good,nameservers={}),{}),
              (False,good,{'conflict':{'match':{'name':'en*'},'dhcp4':True}})]:
            config = {'network':{'version':2,'ethernets':dict(other,eno1=opts)}}
            r = subprocess.run(['bash','-c',text,'test','--check'],env=dict(os.environ,
                  PATH=str(bindir)+':'+os.environ['PATH'],CONFIG=json.dumps(config)),capture_output=True)
            with self.subTest(opts=opts,other=other):
                self.assertEqual(r.returncode==0,ok,r.stderr)

    def test_a7_dmi_without_module(self):
        self.h.new_board(m10=1)
        dmi = self.root/'sys/firmware/dmi'
        raw = b''.join(p.read_bytes() for p in (dmi/'entries').glob('17-*/raw'))
        shutil.rmtree(dmi/'entries')
        def check(*args):
            return subprocess.run(['python3','-I',OPS/'hardware/mag_hw.py',*args],
                env=self.h.env(),text=True,capture_output=True)
        self.assertIn('dmi_sysfs',check('check').stdout)
        self.assertNotEqual(check('plan','--write').returncode,0)
        (dmi/'tables').mkdir()
        table = dmi/'tables/DMI'
        table.write_bytes(raw)
        r = check('check')
        self.assertEqual(r.returncode,0,r.stdout+r.stderr)
        self.assertEqual(check('plan','--write').returncode,0)
        self.assertEqual(check('boot').returncode,0)
        self.assertEqual(check('teacher-check').returncode,0)
        table.write_bytes(raw[:-2])
        for cmd in ('check','boot','teacher-check'):
            self.assertNotEqual(check(cmd).returncode,0)


if __name__ == '__main__':
    unittest.main()
