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

    def test_lan_exchanges_and_retry(self):
        self.migrate('prepare','--yes')
        root=self.root
        state=root/'var/lib/mag-hardware/before'
        d=root/'trial-bin'
        d.mkdir()
        (state/'lan-before').write_text('eno1 192.0.2.1 192.0.2.71/24\n')
        snap=base.OPS/'hardware/snapshot.py'
        # Attach a synthetic, known-good initial route to this disposable fixture.
        m=runpy.run_path(str(snap))
        m['write'](state/'manifest.json',m['describe'](state))
        subprocess.run(['python3',snap,'stage',root,state],check=True)
        (root/'sys/class/net/enp2s0/device').mkdir(parents=True,exist_ok=True)
        script=(base.OPS/'network/lan.sh').read_text()
        script=script.replace('/etc/netplan','etc/netplan').replace('$state/files$','$state/files/$')
        script=script.replace('state=/var/lib/mag-hardware/before','state='+str(state))
        script=script.replace('/sys/class/net','sys/class/net').replace('[[ $EUID == 0 ]]','true').replace('[[ -t 0 ]]','true')
        script=script.replace('journal lan "$tmp/static"','journal lan "$PWD/$tmp/static"')
        script=script.replace('$here/lan-check.py',str(base.OPS/'network/lan-check.py'))
        script=script.replace('$here/../hardware/snapshot.py',str(snap)).replace('"$1" / "$state"','"$1" "$PWD" "$state"')
        self.assertNotIn('/etc/netplan',script)
        for name in ['ping','arping','getent','curl','netplan','ip']:
            p=d/name
            p.write_text("""#!/bin/bash
case ${0##*/} in
  netplan)
    if [[ $1 == get ]]; then cat etc/netplan/95-mag-lan.yaml; fi
    if [[ $1 == try && -e fail ]]; then exit 1; fi ;;
  ip)
    if [[ -e etc/netplan/95-mag-lan.yaml ]]; then dev=enp2s0; ip=192.168.0.65; gw=192.168.0.1
    elif [[ -e etc/netplan/90-mag-any-port.yaml ]]; then dev=enp2s0; ip=192.0.2.47; gw=192.0.2.1
    else dev=eno1; ip=192.0.2.71; gw=192.0.2.1; fi
    if [[ $3 == route ]]; then
      printf '[{"dev":"%s","gateway":"%s"}]' "$dev" "$gw"
    else printf '[{"addr_info":[{"local":"%s","scope":"global","prefixlen":24}]}]' "$ip"; fi ;;
  getent) [[ ! -e nodns ]] ;;
esac
""")
            p.chmod(0o755)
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
        lan=root/'etc/netplan/95-mag-lan.yaml'
        dhcp=root/'etc/netplan/90-mag-any-port.yaml'
        (root/'fail').touch()
        run('--console',ok=False)
        assert not lan.exists() and dhcp.exists()
        (root/'fail').unlink()
        for step in ['  mv "$tmp/static" "$file"','  rm -f "$dhcp"']:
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
