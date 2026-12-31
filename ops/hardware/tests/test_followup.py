"""Reproduce the second review against the real CLI and throwaway roots."""
import fcntl
import os
from pathlib import Path
import subprocess
import unittest
import test_migrate as base

OPS = Path(__file__).resolve().parents[2]


class Followup(unittest.TestCase):
    migrate = base.Migration.migrate
    run_ = base.Migration.run_
    teacher = base.Migration.teacher
    ready_to_configure = base.Migration.ready_to_configure
    to_the_new_board = base.Migration.to_the_new_board
    flag = base.Migration.flag

    def setUp(self):
        base.Migration.setUp(self)
        self.root = self.h.root
        self.state = self.root/'var/lib/mag-hardware'
        self.before = self.state/'before'

    def test_m1_native_hardlink(self):
        job = self.teacher()
        source = job/'learner.ckpt'
        alias = job/'network_it06500.ckpt'
        os.link(source,alias)
        self.migrate('backup','--local-only')
        copied = self.before/'recovery'/source.relative_to(self.root)
        self.assertTrue(copied.samefile(copied.with_name(alias.name)))
        self.assertFalse(copied.samefile(source))
        alias.unlink()
        alias.write_bytes(source.read_bytes())
        self.migrate('hold','--yes',fails='Kern')

    def test_fable_external_checkpoint(self):
        job = self.teacher()
        source = job/'network_it05000.ckpt'
        source.write_bytes((job/'learner.ckpt').read_bytes())
        backup = self.root/'outside'
        os.link(source, backup)
        self.migrate('backup','--local-only')
        copied = self.before/'recovery'/source.relative_to(self.root)
        self.assertEqual(source.stat().st_nlink,2)
        self.assertEqual(copied.stat().st_nlink,1)
        self.assertFalse(backup.samefile(copied))
        backup.write_bytes(b'changed via alias')
        self.assertNotEqual(copied.read_bytes(),source.read_bytes())
        self.migrate('hold','--yes',fails='Kern')

    def test_fable_ubuntu_fstab(self):
        fstab = self.root/'etc/fstab'
        text = ("# / was on /dev/sda2 during installation\n"
                "/dev/disk/by-uuid/12ab-45cd / ext4 defaults 0 1\n"
                "  # /boot/efi was on /dev/sda1 during installation\n"
                "/dev/disk/by-uuid/EF09-A317 /boot/efi vfat umask=0077 0 1\n")
        fstab.write_text(text)
        self.migrate('check','--local-only')
        fstab.write_text(text.replace('by-uuid','by-partuuid'))
        self.migrate('check','--local-only')
        for invalid in [text+text,text.replace('by-uuid','by-id'),text.replace('by-uuid','by-uuid/..')]:
            fstab.write_text(invalid)
            self.migrate('check','--local-only',fails='FAIL')

    def test_m2_lost_marker(self):
        self.teacher()
        self.migrate('prepare','--yes')
        self.migrate('release')
        (self.before/'teacher').unlink()
        self.migrate('kern','--yes',fails='Kern')
        (self.before/'recovery.sha256').unlink()
        self.migrate('abort','--yes',fails='Kern')
        self.assertTrue((self.root/'etc/mag-stack/kern-hold').exists())

    def test_m3_unknown_board(self):
        self.h.new_board(m10=1)
        (self.root/'sys/class/dmi/id/board_name').write_text('unknown')
        for args in [('check','--m10','4'),('plan','--write')]:
            with self.subTest(args=args):
                r = subprocess.run(['python3',OPS/'hardware/mag_hw.py',*args],env=self.h.env(),capture_output=True)
                self.assertNotEqual(r.returncode,0)

    def test_m4_missing_owner_unit(self):
        (self.root/'fake/active/s23-frames.service').touch()
        self.ready_to_configure(m10=1)
        self.migrate('configure')
        self.flag('start-s23-frames.service')
        self.migrate('start',fails='s23-frames')

    def test_m5_no_abort_after_conversion(self):
        self.teacher()
        self.ready_to_configure(m10=1)
        for verb in ['configure','start','accept']:
            self.migrate(verb)
        self.h.new_board(4,name='xeon',m10=1,nvidia=False,nvme=0)
        for verb in ['abort','release','start','kern']:
            self.migrate(verb,'--yes',fails='rollback')
        self.assertTrue((self.root/'etc/mag-stack/kern-hold').exists())

    def test_m6_concurrent_job(self):
        self.ready_to_configure(m10=1)
        self.migrate('configure')
        self.migrate('configure')
        configs = sorted((self.state/'configs').iterdir())
        saved = configs[-1]/'models.json'
        data = saved.read_bytes()
        saved.unlink()
        self.run_('rollback.sh','last',fails='incomplete config')
        saved.write_bytes(data)
        fd = os.open(self.root/'var/lib/kern-lehrer/jobs',os.O_DIRECTORY)
        try:
            fcntl.flock(fd,fcntl.LOCK_EX)
            self.run_('rollback.sh','last',fails='Kern')
            self.migrate('runtime',fails='Kern')
        finally:
            os.close(fd)

    def test_m1_other_worker_return(self):
        job = self.teacher()
        self.migrate('prepare','--yes')
        self.h.new_board(m10=1)
        (job/'workers.json').write_text('{"workers":96}')
        self.run_('rollback.sh','old','--yes')
        generation = self.state/(self.state/'latest').read_text().strip()
        self.assertEqual((generation/'recovery'/job.relative_to(self.root)/'workers.json').read_bytes(),
                         (job/'workers.json').read_bytes())
        self.h.new_board(4,name='xeon',m10=1,nvidia=False,nvme=0)
        self.migrate('release')
        self.migrate('kern','--yes',fails='Kern-Stand prüfen')

    def test_m1_reject_external_alias_on_live_input(self):
        job = self.teacher()
        os.link(job/'workers.json',self.root/'external')
        self.migrate('backup','--local-only',fails='Kern')

    def hw(self,*args):
        return subprocess.run(['python3','-I',OPS/'hardware/mag_hw.py',*args],
                              env=self.h.env(),text=True,capture_output=True)

    def test_m3_disabled_channels(self):
        self.h.new_board(mi50=0,m10=0,nvme=1,ram=16)
        for raw in self.root.glob('sys/firmware/dmi/entries/17-*/raw'):
            data = bytearray(raw.read_bytes())
            data[12:14] = (8192 if bytes(data[-4:-2]) in (b'C1',b'H1') else 0).to_bytes(2,'little')
            raw.write_bytes(data)
        r = self.hw('check','--profile','epyc','--mi50','0','--m10','0','--nvme','1',
                    '--ram-gib','32','--ram-slots','H1,C1,G1,D1')
        self.assertNotEqual(r.returncode,0)
        self.assertIn('D1, G1',r.stdout)
        self.assertIn('C1, H1',r.stdout)

    def test_m3_boot_binding(self):
        self.teacher()
        self.ready_to_configure(m10=1)
        self.migrate('configure')
        drop = self.root/'etc/systemd/system.control/mag-lehrer.service.d/80-mag-hardware.conf'
        for part in ('Requires=mag-hw.service','After=mag-hw.service','teacher-check'):
            self.assertIn(part,drop.read_text())
        self.assertEqual(self.hw('boot').returncode,0)
        self.assertEqual(self.hw('teacher-check').returncode,0)
        boot = self.root/'proc/sys/kernel/random/boot_id'
        old = boot.read_bytes()
        boot.write_text('other')
        self.assertNotEqual(self.hw('teacher-check').returncode,0)
        boot.write_bytes(old)
        plan = self.root/'etc/mag-stack/hardware.json'
        plan.write_bytes(plan.read_bytes()+b' ')
        self.assertNotEqual(self.hw('teacher-check').returncode,0)
        self.run_('rollback.sh','old','--yes')
        self.assertFalse(drop.exists())

    def test_m4_every_restored_unit_and_health(self):
        active = self.root/'fake/active'
        user = ['bambu-gateway.service','s23-frames.service','s23-vision-model.service','s23-watch.service']
        system = ['s23-adb-watch.timer','mag-hw-wacht.timer','mag-absturz-bericht.timer','mag-s23-local.service']
        for u in user+system:
            (active/u).touch()
        self.migrate('prepare','--yes')
        self.assertFalse((active/user[2]).exists())
        # What live.sh move reads: a unit that did not run is named as off.
        self.assertIn('s23-public.service',(self.before/'active.off').read_text().splitlines())
        self.assertNotIn('s23-public.service',(self.before/'active').read_text().splitlines())
        self.migrate('release')
        for u in user+system:
            with self.subTest(unit=u):
                self.assertIn(u,(self.before/('user-active' if u in user else 'active')).read_text().splitlines())
                (active/u).unlink()
                self.prior_fails(u)
                (active/u).touch()
        self.flag('gateway-health')
        self.prior_fails('Healthcheck')

    def prior_fails(self,what):
        cmd = 'set -eu; stop() { echo "$*"; exit 1; }; source "$1"; R=$2; STATE=$3; prior_services check'
        r = subprocess.run(['bash','-c',cmd,'test',OPS/'hardware/services.sh',self.root,self.state],
                           env=self.h.env(),text=True,capture_output=True)
        self.assertNotEqual(r.returncode,0)
        self.assertIn(what,r.stdout)

    def test_m5_missing_source_before_restore(self):
        path = self.root/'etc/udev/rules.d/99-mag-bambu-ap.rules'
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text('original')
        self.migrate('prepare','--yes')
        (self.before/'files'/path.relative_to(self.root)).unlink()
        path.write_text('local')
        self.run_('restore-host.sh',fails='Host')
        self.assertEqual(path.read_text(),'local')
        self.migrate('release',fails='Host')

    def test_m5_lost_compatibility_copy(self):
        self.teacher()
        self.migrate('prepare','--yes')
        (self.state/'origin.sha256').unlink()
        self.migrate('recover-id','--yes')
        self.migrate('abort','--yes')
        self.assertFalse((self.root/'etc/mag-stack/kern-hold').exists())

    def test_m6_recheck_with_job_and_nested_lock(self):
        job = self.teacher()
        saved = {p:p.read_bytes() for p in job.iterdir() if p.is_file()}
        root = self.root
        done = root/'installer'
        done.mkdir()
        (done/'hardware').touch()
        (done/'kern').touch()
        version = subprocess.check_output(['git','-C',OPS.parent,'rev-parse','HEAD'],text=True).strip()
        (done/'binding').write_text('epyc:4:'+version+':v2')
        loop = (OPS/'install/run.sh').read_text().split('mode=all; target=')[1]
        script = '''set -euo pipefail
source "$REPO/ops/install/epyc.sh"
source "$REPO/ops/maintenance.sh"
mag_job_lock "$ROOT"
mag_job_lock() { bash -ec 'source "$REPO/ops/maintenance.sh"; mag_job_lock "$ROOT"'; }
fresh_memory() { echo memory; }
verify_installed_teacher() { echo lease; }
stop() { exit 3; }
p_gpu() {
  [[ $1 == existing ]]
  if flock -n "$ROOT/var/lib/kern-lehrer/jobs" true; then exit 19; fi
  echo gpu
}
p_validate() { echo validate; }
EPYC=1 M10=4 mode=all; target='''+loop
        r = subprocess.run(['bash','-c',script,'test','--epyc','--recheck'],capture_output=True,text=True,
                           env=dict(os.environ,ROOT=str(root),DONE=str(done),REPO=str(OPS.parent)))
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertEqual(r.stdout.splitlines()[:4],['memory','lease','gpu','validate'])
        self.assertTrue((done/'check').exists())
        self.assertEqual(saved,{p:p.read_bytes() for p in job.iterdir() if p.is_file()})

    def test_m7_original_static_rule(self):
        lan = self.root/'etc/netplan/95-mag-lan.yaml'
        lan.write_text('old port')
        self.migrate('prepare','--yes')
        pending = lan.with_suffix('.next')
        pending.write_text('new port')
        subprocess.run(['python3','-I',OPS/'hardware/snapshot.py','lan',self.root,self.before,pending],check=True)
        pending.replace(lan)
        self.migrate('release')
        self.assertEqual(lan.read_text(),'old port')

    def test_m7_rollback_and_drift(self):
        lan = self.root/'etc/netplan/95-mag-lan.yaml'
        self.migrate('prepare','--yes')
        pending = lan.with_suffix('.next')
        pending.write_text('staged')
        subprocess.run(['python3','-I',OPS/'hardware/snapshot.py','lan',self.root,self.before,pending],check=True)
        pending.replace(lan)
        lan.write_text('changed')
        self.migrate('release',fails='local drift')
        self.assertEqual(lan.read_text(),'changed')
        lan.write_text('staged')
        self.migrate('release')
        self.assertFalse(lan.exists())
        self.assertFalse((lan.parent/'90-mag-any-port.yaml').exists())

    def test_m7_lan(self):
        self.assertIn('iputils-ping',(OPS/'install/run.sh').read_text())
        self.assertIn('/etc/netplan/95-mag-lan.yaml',(OPS/'hardware/proof.sh').read_text())

    def test_m8_no_vendor_diff(self):
        folder = OPS/'network/ugreen'
        self.assertFalse(list(folder.glob('*.patch')))
        self.assertIn('adapt.py',(folder/'build.sh').read_text())


if __name__ == '__main__':
    unittest.main()
