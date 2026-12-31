"""Ordering, persistence and packaging contracts in the public installer."""
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest

OPS = Path(__file__).resolve().parents[2]


class Review(unittest.TestCase):
    def test_lab_guards(self):
        script = (OPS/'install/lab.sh').read_text().split('[[ $EUID')[0]
        with tempfile.TemporaryDirectory() as tmp:
            script = script[script.index('refuse()'):].replace('/etc/',tmp+'/etc/').replace('/var/',tmp+'/var/')
            setup = '''set -eu
hostname() { echo "$NAME"; }
findmnt() { echo /dev/root; }
lsblk() { echo "$DISK"; }
ip() { echo "2: test inet $IP/24"; }
systemctl() { [[ $1 == list-units || $3 == "$ACTIVE" ]]; }
'''
            def run(**env):
                values = dict(NAME='mag-lab',IP='192.0.2.2',DISK='nvme0n1',ACTIVE='')
                values.update(env)
                return subprocess.run(['bash','-c',setup+script+'safe\n'],env=values,capture_output=True).returncode
            self.assertEqual(run(),0)
            for args in [dict(NAME='mag'),dict(IP='192.168.0.65'),dict(DISK='sda'),
                         dict(ACTIVE='mag-lehrer.service'),dict(ACTIVE='tailscaled.service'),
                         dict(ACTIVE='mag-bambu.service')]:
                self.assertNotEqual(run(**args),0)
            (Path(tmp)/'var/lib/tailscale').mkdir(parents=True)
            (Path(tmp)/'var/lib/tailscale/tailscaled.state').touch()
            self.assertNotEqual(run(),0)

    def test_move_checks_s23_public_only_where_it_ran(self):
        # The reference host never ran s23-public: a move must not ask for it,
        # and must still ask where the old host did run it.
        script = (OPS/'install/live.sh').read_text()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = script.replace('/var/lib/mag-hardware/',tmp+'/').replace('/run/mag-models/',tmp+'/')
            self.assertNotIn('/var/lib/mag-hardware',script)
            (root/'before').mkdir()
            setup = '''bash() { :; }
systemctl() { local u=${3%.service}; [[ " $DOWN " != *" $u "* ]]; }
curl() {
  if [[ $* == *:8720/* ]]; then
    if [[ $PORT == 401 ]]; then printf 401; return 0; fi
    printf 000; return 7
  fi
  echo '{"ok":true,"resumable":true,"engine":"fixture"}'
}
'''
            def run(profile,active,off,down='',port='closed'):
                (root/'status.json').write_text('{"updated":%d}' % time.time())
                for name,units in (('active',active),('active.off',off)):
                    path = root/'before'/name
                    path.unlink(missing_ok=True)
                    if units is not None:
                        path.write_text(''.join(u+'.service\n' for u in units))
                r = subprocess.run(['bash','-c',setup+script,'live.sh',profile],capture_output=True,text=True,
                                   env=dict(os.environ,DOWN=down,PORT=port))
                return r.returncode, r.stdout+r.stderr
            ran, never = ['s23-api','s23-public'], ['s23-api']
            # As on the reference host: disabled, never started, nothing on 8720.
            self.assertEqual(run('move',never,['s23-public'],down='s23-public'),(0,''))
            self.assertEqual(run('move',ran,[],port='401'),(0,''))
            for why,args in (('s23-public inactive',dict(active=ran,off=[],down='s23-public',port='401')),
                             ('401',dict(active=ran,off=[],down='s23-public')),
                             ('401',dict(active=ran,off=[])),
                             ('401',dict(active=ran,off=['s23-public'])),
                             ('Dienstinventar',dict(active=never,off=[])),
                             ('Dienstinventar fehlt',dict(active=None,off=['s23-public'])),
                             ('Dienstinventar fehlt',dict(active=never,off=None)),
                             ('s23-api inactive',dict(active=never,off=['s23-public'],down='s23-api s23-public')),
                             ('mag-bambu inactive',dict(active=never,off=['s23-public'],down='mag-bambu'))):
                with self.subTest(args=args):
                    code,out = run('move',**args)
                    self.assertNotEqual(code,0)
                    self.assertIn(why,out)
            # A rebuild enables it and keeps asking, whatever an inventory says.
            for args in (dict(down='s23-public',port='401'),dict()):
                code,out = run('epyc',never,['s23-public'],**args)
                self.assertNotEqual(code,0)
                self.assertRegex(out,'s23-public inactive|401')

    def test_lab_dispatch(self):
        script = (OPS/'install/run.sh').read_text()
        phases = script[script.index('PHASES=('):script.index('p_preflight()')]
        loop = script[script.index('mode=all; target='):]
        with tempfile.TemporaryDirectory() as tmp:
            stub = '''set -eu
PROBE=1 EPYC=0 profile=probe
log() { :; }
note() { :; }
'''
            for phase in phases.split('(')[1].split(')')[0].split():
                stub += 'p_'+phase+'() { echo "$phase"; }\n'
            result = subprocess.run(['bash','-c',phases+stub+loop,'test','--probe'],capture_output=True,
                                    text=True,env=dict(os.environ,DONE=tmp,REPO=str(OPS.parent)))
            self.assertEqual(result.returncode,0,result.stderr)
            actual = set(result.stdout.split())
            self.assertTrue({'packages','deploy','check','build','libvirt'} <= actual)
            self.assertFalse(actual & {'kern','network','tailscale','gpu','peripherals','hardware','funnel','bots','idol','backup'})

    def test_02_fresh_memory_proof(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = (OPS/'install/epyc.sh').read_text()
            script = script.replace('/etc/mag-stack/',tmp+'/').replace('/proc/sys/kernel/random/boot_id',tmp+'/boot')
            script = script.replace('== 0:600','== '+str(os.getuid())+':600')
            (root/'epyc.sh').write_text(script)
            for name in ['binding','hardware.json','probe-hip.jsonl','probe-cuda.jsonl','gpu','boot','memory-passed']:
                (root/name).write_text('first')
                (root/name).chmod(0o600)
            def run(command):
                return subprocess.run(['bash','-euc',
                    'set -o pipefail; source "$DONE/epyc.sh"; stop(){ exit 3; }; python3(){ :; }; '+command],
                    env=dict(os.environ,DONE=tmp,REPO=tmp,M10='4')).returncode
            self.assertEqual(run('fresh_evidence > "$DONE/gpu.sha256"; fresh_verify'),0)
            for name in ['boot','memory-passed','hardware.json','probe-hip.jsonl','probe-cuda.jsonl','binding']:
                with self.subTest(name=name):
                    (root/name).write_text('changed')
                    self.assertNotEqual(run('fresh_verify'),0)
                    (root/name).write_text('first')
            (root/'gpu').unlink()
            self.assertNotEqual(run('fresh_verify'),0)
            self.assertIn('fresh_verify',script.split('p_kern() {')[1].split('p_network()')[0])
            self.assertIn('fresh_verify',script.split('p_validate() {')[1])

    def test_08_interrupted_enable(self):
        script = (OPS/'install/kern.sh').read_text()
        self.assertIn('install-hold',script.split('mag-root-install.sh')[0])
        self.assertLess(script.index('resume-guard.sh'),script.index('rm -f "$install_hold"'))
        self.assertIn('verify-teacher',script.split('if systemctl is-active --quiet mag-lehrer.service')[0])

    def test_08_boot_conditions_after_enable(self):
        # Execute the install barrier, then simulate losing the installer right
        # after upstream enable. No unit manager or host directory is used.
        script = (OPS/'install/kern.sh').read_text()
        barrier = script[script.index('install_hold='):script.index('# No automatic fetches')]
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(['bash','-ec','systemctl(){ :; }\n' + barrier.replace('/etc/',tmp+'/etc/')],check=True)
            marker = Path(tmp)/'etc/mag-stack/teacher-install-hold'
            self.assertTrue(marker.exists())
            for unit in ('mag-lehrer.service','mag-lehrer-update.service','mag-lehrer-update.timer'):
                drop = Path(tmp)/'etc/systemd/system'/(unit+'.d')/'70-install.conf'
                condition = drop.read_text().splitlines()[1]
                self.assertEqual(condition, 'ConditionPathExists=!'+str(marker))
                import shutil
                if shutil.which('systemd-analyze'):
                    check = subprocess.run(['systemd-analyze','condition',condition],capture_output=True)
                    self.assertNotEqual(check.returncode,0)
            marker.unlink()
            if shutil.which('systemd-analyze'):
                subprocess.run(['systemd-analyze','condition',condition],capture_output=True,check=True)

    def test_12_retry_after_checkout_and_pip(self):
        script = (OPS/'idol/env/setup.sh').read_text()
        part = script[script.index('# pip is'):script.index('# 4. Weights')]
        with tempfile.TemporaryDirectory() as tmp:
            # Empty venv left by a half-complete pip. Both Git pins present.
            root = Path(tmp)
            for path in ('venv/bin/python','idol-sdk/.git/config','triposg/src/.git/config'):
                (root/path).parent.mkdir(parents=True,exist_ok=True)
                (root/path).touch()
            runner = r'''
wheels=() here=. IDOL_SDK_COMMIT=pin TRIPOSG_COMMIT=pin
install(){ :; }
as(){
  case "$*" in
    *"rev-parse"*) echo pin ;;
    *"apply -R"*) test -e "$BASE/patched" ;;
    *" apply "*) touch "$BASE/patched" ;;
    *"pip install"*) echo pip >> "$BASE/pip"; test "$FAIL" = 0 ;;
  esac
}
'''
            for fail in ['1','0','0']:
                result = subprocess.run(['bash','-ec',runner+part],env=dict(os.environ,BASE=tmp,FAIL=fail))
                self.assertEqual(result.returncode,int(fail))
            self.assertTrue((root/'patched').exists())
            self.assertEqual(len((root/'pip').read_text().splitlines()),7)

    def test_12_recheck_even_if_all_peripherals_marked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stub = root/'ops/host/install.sh'
            stub.parent.mkdir(parents=True)
            stub.write_text('echo "$1"; [[ $1 != "$FAIL" ]]\n')
            for part in ('gateway','phone','video','vision'):
                (root/('peripheral-'+part)).touch()
            for fail in ('video','', ''):
                result = subprocess.run(['bash','-ec','source "$1"; p_peripherals','test',str(OPS/'install/epyc.sh')],
                    env=dict(os.environ,EPYC='1',REPO=tmp,DONE=tmp,FAIL=fail),text=True,capture_output=True)
                self.assertEqual(result.returncode,int(bool(fail)))
                self.assertEqual(result.stdout.split(),['gateway','phone','video']+([] if fail else ['vision']))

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
        self.assertIn("make -C drivers/aic8800 KVER=", (folder/"dkms.conf").read_text())
        self.assertNotIn("exit 0", (OPS/"install/tests/driver.sh").read_text())


if __name__ == '__main__':
    unittest.main()
