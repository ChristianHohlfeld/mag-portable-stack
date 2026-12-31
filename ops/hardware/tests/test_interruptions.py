"""Inject SIGKILL into a disposable copy. The shipping scripts have no test hooks."""
from pathlib import Path
import os
import runpy
import shutil
import signal
import subprocess
import unittest
from unittest.mock import patch

import test_recovery as base


class Interruptions(unittest.TestCase):
    migrate = base.Recovery.migrate
    run_ = base.Recovery.run_
    teacher = base.Recovery.teacher
    locked = base.Recovery.locked

    def setUp(self):
        base.Recovery.setUp(self)
        self.copy = Path(self.tmp.name)/'checkout/ops'
        shutil.copytree(base.OPS,self.copy,ignore=shutil.ignore_patterns('__pycache__'))
        self.teacher()

    def interrupt(self, command, line, source='migrate.sh', script='migrate.sh'):
        target = self.copy/'hardware'/source
        text = target.read_text()
        self.assertEqual(text.count(line+'\n'),1,line)
        # Emulate a kill after publishing just the first file of the plan.
        cut = '  rm -f "$R/etc/mag-stack/hardware.json"\n' if command == 'configure' else ''
        target.write_text(text.replace(line+'\n',line+'\n'+cut+'  kill -KILL "$$"\n'))
        args = command.split()
        proc = subprocess.run(['bash',self.copy/'hardware'/script,*args],env=self.h.env(),
                              capture_output=True,text=True,timeout=180)
        target.write_text(text)
        self.assertEqual(proc.returncode,-signal.SIGKILL,command+'\n'+proc.stdout+proc.stderr)
        for _ in range(2):
            self.run_(script,*args)

    def test_prepare_hold_abort(self):
        self.interrupt('prepare --yes','  save_host "$new"')
        digest = (self.before/'manifest.json').read_bytes()
        self.interrupt('hold --yes','  apply_hold')
        self.assertEqual((self.before/'manifest.json').read_bytes(),digest)
        self.interrupt('abort --yes','  drop_hold','migrate-lib.sh')
        self.assertFalse(self.hold.exists())
        self.assertFalse(self.dhcp.exists())
        self.assertFalse((self.locks/'kern-hold').exists())
        self.interrupt('prepare --yes','  snapshot stage')
        self.interrupt('abort --yes','  if [[ -e $R$KLOCK ]]; then unlock "$KLOCK" mag-lehrer.service; fi','proof.sh')

    def test_epyc_and_both_return_paths(self):
        self.migrate('prepare','--yes')
        self.h.new_board(nvidia=False,m10=1)
        self.interrupt('preflight','  keep_counts "$@"')
        self.interrupt('drivers --yes','  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "${want[@]}" "${remove[@]}"')
        self.h.boot(3)
        self.h.driver()
        self.interrupt('preflight','  boot_id > "$STATE/preflight.boot"')
        compiler = self.root/os.path.expanduser('~').lstrip('/')/'idol-mi50/rocm-6.3.4/current/lib/llvm/bin/clang++'
        compiler.parent.mkdir(parents=True)
        compiler.touch(mode=0o755)
        self.interrupt('toolchain --yes','  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends --no-remove "${packages[@]}"')
        self.interrupt('memory --passed --yes','  rm -f "$STATE/memtest.json"','proof.sh')
        self.interrupt('runtime','  build ops/models/build-runtime.sh')
        self.interrupt('configure','  hw plan --models "$LIB/models.json" --write "$@" >/dev/null')
        self.interrupt('start','  drop_hold')
        self.interrupt('accept','  boot_id | atomic "$STATE/accept.boot"')
        self.migrate('configure','--backend','hip')
        self.interrupt('last','  put_config "$from"','rollback.sh','rollback.sh')
        self.migrate('accept')
        self.locked()
        self.interrupt('old --yes','  put_config "$was"','rollback.sh','rollback.sh')
        self.h.new_board(4,name='xeon',m10=1,nvidia=False,nvme=0)
        self.interrupt('release','  restore_host','migrate-lib.sh')
        self.interrupt('old --yes','  packages "$before"','rollback.sh','rollback.sh')
        self.locked()
        self.assertFalse(self.hold.exists())
        self.assertFalse(self.dhcp.exists())
        self.assertEqual((self.before/'phase').read_text().strip(),'released')

    def test_every_staged_file(self):
        # Stop just after each atomic exchange, verify both directions, then
        # retry. Include both paths using inherited credentials and old rules.
        old = self.root/'etc/mag-bambu'
        old.mkdir()
        (self.locks/'printer.mac').unlink()
        (old/'dnsmasq.conf').write_text('dhcp-host=02:00:00:00:00:01,192.168.237.10\n')
        (self.root/'etc/credstore/mag-bambu.psk').rename(old/'wifi-password')
        self.migrate('backup','--local-only')
        mod = runpy.run_path(str(self.copy/'hardware/snapshot.py'))
        journal = mod['journal']
        real = mod['replace']
        pending = [k for k,v in mod['validate'](self.before)['planned'].items() if v]
        def cut(source,dest):
            real(source,dest)
            pending.remove('/'+str(dest.relative_to(self.root)))
            raise InterruptedError()
        with patch.dict(journal.__globals__,replace=cut):
            while pending:
                with self.assertRaises(InterruptedError):
                    journal(self.root,self.before,'stage')
                journal(self.root,self.before,'pre-restore')
        self.migrate('hold','--yes')
        self.migrate('abort','--yes')
        journal(self.root,self.before,'restored')

    # Not Chris's file, which only root reads: the same kind of rule, the old
    # board's port with the productive address, route and other name servers.
    OLD_LAN = """network:
  version: 2
  ethernets:
    eno1:
      dhcp4: false
      addresses: [192.168.0.65/24]
      routes:
        - {to: default, via: 192.168.0.1}
      nameservers: {addresses: [192.168.0.1, 9.9.9.9]}
"""

    def lan_trial(self, old='eno1 192.0.2.1 192.0.2.71', held='enp2s0 192.0.2.1 192.0.2.47', legacy=None):
        """lan.sh in a disposable root. `old` is the old host's port, gateway
        and address, `held` what the new board has after the hold, before the
        switch; its port keeps the name. netplan get is imitated (files in
        order, lists appended), so nothing here says how netplan itself merges."""
        root=self.root
        self.legacy=root/'etc/netplan/50-cloud-init.yaml'
        if legacy:
            self.legacy.write_text(legacy)
            self.legacy.chmod(0o600)
        self.migrate('prepare','--yes')
        state=root/'var/lib/mag-hardware/before'
        d=root/'trial-bin'
        d.mkdir()
        (state/'lan-before').write_text(old+'/24\n')
        (root/'old').write_text(old+'\n')
        (root/'held').write_text(held+'\n')
        snap=base.OPS/'hardware/snapshot.py'
        # Attach a synthetic, known-good initial route to this disposable fixture.
        m=runpy.run_path(str(snap))
        m['write'](state/'manifest.json',m['describe'](state))
        subprocess.run(['python3',snap,'stage',root,state],check=True)
        (root/'sys/class/net'/held.split()[0]/'device').mkdir(parents=True,exist_ok=True)
        script=(base.OPS/'network/lan.sh').read_text()
        script=script.replace('/etc/netplan','etc/netplan').replace('$state/files$','$state/files/$')
        script=script.replace('state=/var/lib/mag-hardware/before','state='+str(state))
        script=script.replace('/sys/class/net','sys/class/net').replace('[[ $EUID == 0 ]]','true').replace('[[ -t 0 ]]','true')
        script=script.replace('journal lan "$tmp/static"','journal lan "$PWD/$tmp/static"')
        script=script.replace('$here/lan-check.py',str(base.OPS/'network/lan-check.py'))
        script=script.replace('$here/../hardware/snapshot.py',str(snap)).replace('"$1" / "$state"','"$1" "$PWD" "$state"')
        self.assertNotIn('/etc/netplan',script)
        for name in ['ping','arping','getent','curl','ip']:
            p=d/name
            p.write_text("""#!/bin/bash
case ${0##*/} in
  ip)
    if [[ -e etc/netplan/95-mag-lan.yaml ]]; then read -r dev _ < held; ip=192.168.0.65; gw=192.168.0.1
    elif [[ -e etc/netplan/90-mag-any-port.yaml ]]; then read -r dev gw ip < held
    else read -r dev gw ip < old; fi
    if [[ $3 == route ]]; then
      printf '[{"dev":"%s","gateway":"%s"}]' "$dev" "$gw"
    else printf '[{"addr_info":[{"local":"%s","scope":"global","prefixlen":24}]}]' "$ip"; fi ;;
  getent) [[ ! -e nodns ]] ;;
esac
""")
            p.chmod(0o755)
        (d/'netplan').write_text("""#!/usr/bin/python3 -I
import glob, os, sys, yaml
def merge(a,b):
    for k,v in b.items():
        if isinstance(v,dict) and isinstance(a.get(k),dict): merge(a[k],v)
        elif isinstance(v,list) and isinstance(a.get(k),list): a[k] = a[k]+v
        else: a[k] = v
if sys.argv[1] == 'get':
    out = {}
    for name in sorted(glob.glob('etc/netplan/*.yaml')):
        merge(out,yaml.safe_load(open(name)) or {})
    print(yaml.safe_dump(out))
elif sys.argv[1] == 'try' and os.path.exists('fail'):
    sys.exit(1)
""")
        (d/'netplan').chmod(0o755)
        def run(*args,ok=True,cut=''):
            body = script
            if cut:
                self.assertEqual(body.count(cut+'\n'),1)
                body = body.replace(cut+'\n',cut+'\n  kill -KILL "$$"\n')
            (root/'trial.sh').write_text(body)
            r=subprocess.run(['bash','trial.sh',*args],cwd=root,env=dict(os.environ,PATH=str(d)+':'+os.environ['PATH']),text=True,capture_output=True)
            if cut:
                self.assertEqual(r.returncode,-signal.SIGKILL,r.stderr)
            else:
                self.assertEqual(r.returncode==0,ok,r.stderr)
            return r.stderr
        return run, state, snap

    STEPS = ['  mv "$tmp/static" "$file"','  rm -f "$dhcp"','  if [[ ${#paths[@]} == 3 ]]; then rm -f "$legacy"; fi']

    def old_lan_file(self, held):
        """The move with the old host's LAN file on the disk: a2 of the third review."""
        old = 'eno1 192.168.0.1 192.168.0.65'
        run, state, snap = self.lan_trial(old=old,held=held,legacy=self.OLD_LAN)
        root = self.root
        legacy = self.legacy
        lan = root/'etc/netplan/95-mag-lan.yaml'
        dhcp = root/'etc/netplan/90-mag-any-port.yaml'
        saved = state/'files/etc/netplan/50-cloud-init.yaml'
        self.assertIn('/etc/netplan/50-cloud-init.yaml',(state/'managed').read_text().splitlines())
        self.assertEqual(saved.read_text(),self.OLD_LAN)
        def as_before():
            self.assertEqual(legacy.read_text(),self.OLD_LAN)
            self.assertEqual(legacy.stat().st_mode & 0o777,0o600)
        # The hold leaves the old file where it is: the old board still needs it.
        as_before()
        self.assertTrue(dhcp.exists())
        # A refused netplan try puts all three files back.
        (root/'fail').touch()
        run('--console',ok=False)
        as_before()
        self.assertTrue(dhcp.exists() and not lan.exists())
        (root/'fail').unlink()
        # A change made by hand is never thrown away with the switch.
        legacy.write_text(self.OLD_LAN+'# local\n')
        self.assertIn('local drift',run('--console',ok=False))
        self.assertTrue(dhcp.exists() and not lan.exists())
        legacy.write_text(self.OLD_LAN)
        for step in self.STEPS:
            run('--console',cut=step)
            for _ in range(2):
                run('--console')
                run('--check')
                self.assertTrue(lan.exists() and not dhcp.exists() and not legacy.exists())
            # Beside the new file the old one is a second rule for the address:
            # the check that used to end the move here stays as strict as it was.
            shutil.copy2(saved,legacy)
            merged = subprocess.run(['netplan','get'],cwd=root,capture_output=True,text=True,check=True,
                                    env=dict(os.environ,PATH=str(root/'trial-bin')+':'+os.environ['PATH'])).stdout
            r = subprocess.run(['python3','-I',base.OPS/'network/lan-check.py',held.split()[0]],input=merged,text=True,capture_output=True)
            self.assertNotEqual(r.returncode,0)
            self.assertIn('old LAN file still in force',run('--check',ok=False))
            run('--console')
            run('--check')
            self.assertFalse(legacy.exists())
            run('--restore',str(state),cut='netplan generate')
            for _ in range(2):
                run('--restore',str(state))
                as_before()
                self.assertFalse(lan.exists() or dhcp.exists())
                subprocess.run(['python3',snap,'pre-restore',root,state],check=True)
            subprocess.run(['python3',snap,'stage',root,state],check=True)
        # Back on the old board with the switch still in place.
        run('--console')
        (root/'fail').touch()
        run('--restore',str(state),ok=False)
        self.assertTrue(lan.exists() and not legacy.exists())
        (root/'fail').unlink()
        run('--restore',str(state))
        as_before()
        subprocess.run(['python3',snap,'pre-restore',root,state],check=True)

    def test_old_lan_file_and_a_port_of_another_name(self):
        self.old_lan_file('enp2s0 192.0.2.1 192.0.2.47')

    def test_old_lan_file_and_a_port_of_the_same_name(self):
        # The old rule fits the new port: it has the fixed address at once.
        self.old_lan_file('eno1 192.168.0.1 192.168.0.65')

    def test_a_host_without_the_old_lan_file(self):
        self.legacy = self.root/'etc/netplan/50-cloud-init.yaml'
        self.legacy.unlink()
        run, state, snap = self.lan_trial()
        run('--console')
        run('--check')
        self.assertFalse(self.legacy.exists())
        # One that appears later was never part of this host.
        self.legacy.write_text(self.OLD_LAN)
        self.assertIn('local drift',run('--check',ok=False))
        self.legacy.unlink()
        run('--restore',str(state))
        self.assertFalse(self.legacy.exists())

    def test_lan_exchanges_and_retry(self):
        run, state, snap = self.lan_trial()
        root=self.root
        lan=root/'etc/netplan/95-mag-lan.yaml'
        dhcp=root/'etc/netplan/90-mag-any-port.yaml'
        (root/'fail').touch()
        run('--console',ok=False)
        assert not lan.exists() and dhcp.exists()
        (root/'fail').unlink()
        for step in self.STEPS:
            run('--console',cut=step)
            for _ in range(2):
                run('--console')
                run('--check')
            lan.write_bytes(lan.read_bytes()+b'# drift')
            run('--check',ok=False)
            lan.write_bytes(lan.read_bytes().removesuffix(b'# drift'))
            run('--restore',str(state),cut='netplan generate')
            for _ in range(2):
                run('--restore',str(state))
            subprocess.run(['python3',snap,'stage',root,state],check=True)
        run('--console')
        assert lan.exists() and not dhcp.exists()
        run('--check')
        (root/'nodns').touch()
        run('--check',ok=False)
        (root/'nodns').unlink()
        (root/'fail').touch()
        run('--restore',str(state),ok=False)
        assert lan.exists()
        (root/'fail').unlink()
        run('--restore',str(state))
        assert not lan.exists() and not dhcp.exists()


if __name__ == '__main__':
    unittest.main()
