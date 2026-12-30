"""Counterexamples from the independent review. Use the actual migration CLI."""
import unittest
import json
import test_migrate as base


class Review(unittest.TestCase):
    setUp = base.Migration.setUp
    migrate = base.Migration.migrate
    run_ = base.Migration.run_
    teacher = base.Migration.teacher
    ready_to_configure = base.Migration.ready_to_configure
    to_the_new_board = base.Migration.to_the_new_board
    flag = base.Migration.flag

    def test_01_unknown(self):
        self.teacher()
        self.migrate('prepare', '--yes')
        self.h.new_board(m10=1)
        file = self.h.root/'var/lib/mag-hardware/before/hardware.json'
        file.unlink()
        for content in [None, '', '{', '{}', '{"cpu":{"vendor":"GenuineIntel"}}']:
            if content is not None:
                file.write_text(content)
            for verb in ['release','kern','updates']:
                with self.subTest(content=content, verb=verb):
                    self.migrate(verb, '--yes', fails='Identität')

    def test_02_stale(self):
        self.ready_to_configure(m10=1)
        for verb in ['configure','start','accept']:
            self.migrate(verb)
        self.flag('start-mag-hw.service')
        with self.subTest('restart'):
            self.migrate('start', fails='mag-hw')
        self.migrate('preflight','--bus-only')
        self.assertFalse(self.h.exists('/var/lib/mag-hardware/done/accept'))
        self.migrate('accept', fails='preflight')

    def test_02_ecc_after_acceptance(self):
        self.teacher()
        self.ready_to_configure(m10=1)
        self.migrate('configure')
        self.migrate('start')
        self.migrate('accept')
        path = self.h.root/'sys/devices/system/edac/mc/mc0/ue_count'
        path.write_text('1')
        self.migrate('kern','--yes',fails='ECC')
        self.assertTrue(self.h.exists('/etc/mag-stack/kern-hold'))
        self.assertFalse(self.h.exists('/var/lib/mag-hardware/done/accept'))
        path.write_text('0')
        self.migrate('accept')
        self.flag('card-hip')
        self.migrate('runtime',fails='Speichertest')
        self.migrate('kern','--yes',fails='erst accept')
        self.assertTrue(self.h.exists('/etc/mag-stack/kern-hold'))

    def test_02_memory_receipt(self):
        self.to_the_new_board(m10=1)
        self.h.driver()
        self.migrate('preflight')
        self.migrate('runtime',fails='Speichertest')
        self.migrate('memory','--passed',fails='bestätigen')
        self.migrate('runtime',fails='Speichertest')

    def test_05_abort_and_foreign_lock(self):
        self.teacher()
        self.flag('dpkg-query')
        self.migrate('backup','--local-only',fails='dpkg-query')
        self.assertTrue(self.h.exists('/etc/mag-stack/kern-hold'))
        self.migrate('abort','--yes')
        self.assertFalse(self.h.exists('/etc/mag-stack/kern-hold'))
        path = self.h.root/'etc/mag-stack/kern-hold'
        path.write_text('foreign')
        self.migrate('backup','--local-only',fails='Fremde')
        self.assertEqual(path.read_text(),'foreign')

    def test_11_return_generation(self):
        job = self.teacher()
        self.migrate('prepare','--yes')
        self.h.new_board(m10=1)
        state = self.h.root/'var/lib/mag-hardware'
        old = (state/'before/recovery.sha256').read_bytes()
        (job/'training.log').write_text('additional progress')
        self.run_('rollback.sh','old','--yes')
        self.assertEqual(old,(state/'before/recovery.sha256').read_bytes())
        self.assertNotEqual(old,(state/(state/'latest').read_text().strip()/'recovery.sha256').read_bytes())
        self.h.new_board(4,name='xeon',m10=1,nvidia=False,nvme=0)
        self.migrate('release')
        self.migrate('kern','--yes')

    def test_03_required(self):
        self.ready_to_configure(m10=1)
        self.migrate('configure')
        self.flag('start-mag-idol.service')
        with self.subTest('start'):
            self.migrate('start', fails='mag-idol')
        self.flag('start-mag-idol.service',False)
        self.migrate('start')
        (self.h.root/'fake/active/mag-idol.service').unlink(missing_ok=True)
        self.migrate('accept', fails='mag-idol')
        (self.h.root/'fake/active/mag-idol.service').touch()
        status = self.h.root/'run/mag-models/status.json'
        status.write_text(json.dumps(dict(json.loads(status.read_text()),updated=1)))
        self.migrate('accept',fails='Modellstatus')

    def test_04_extras(self):
        job = self.teacher()
        self.migrate('backup','--local-only')
        (job/'unlisted').touch()
        self.migrate('hold','--yes',fails='Kern')
        (job/'unlisted').unlink()
        (self.h.root/'var/lib/mag-hardware/before/recovery.sha256').write_bytes(b'')
        self.migrate('hold','--yes',fails='Kern')

    def test_05_each_partial_guard_aborts(self):
        # Reconstruct each persistent boundary of guard_kern, including
        # marker-only states before systemd has been asked to reload.
        self.teacher()
        self.flag('dpkg-query')
        self.migrate('backup','--local-only',fails='dpkg-query')
        root = self.h.root
        files = [root/'var/lib/mag-hardware/guard.owner',root/'etc/mag-stack/kern-hold',
                 root/'etc/mag-stack/update-hold']
        files += [root/('etc/systemd/system.control/'+name+'.d/95-mag-move.conf')
                  for name in ('mag-lehrer.service','mag-lehrer-update.service','mag-lehrer-update.timer')]
        boundaries = [(f,f.read_bytes()) for f in files]
        self.migrate('abort','--yes')
        for n in range(1,len(files)+1):
            (root/"var/lib/mag-hardware/guard.pending").write_bytes(boundaries[0][1])
            with self.subTest(writes=n):
                for f,body in boundaries[:n]:
                    f.write_bytes(body)
                self.migrate('abort','--yes')
                self.assertFalse(any(f.exists() for f in files))

    def test_01_checked_identity_recovery(self):
        self.migrate('backup','--local-only')
        base_dir = self.h.root/'var/lib/mag-hardware'
        old = base_dir/'before/hardware.json'
        content = old.read_bytes()
        old.unlink()
        self.migrate('recover-id','--yes')
        self.assertEqual(old.read_bytes(),content)
        old.unlink()
        (base_dir/'origin.json').write_bytes(content+b' ')
        self.migrate('recover-id','--yes',fails='origin.json')
        self.assertFalse(old.exists())

    def test_05_timer(self):
        self.teacher()
        (self.h.root/'fake/active/mag-lehrer-update.timer').touch()
        self.migrate('backup','--local-only',fails='Update-Timer')
        self.assertFalse(self.h.exists('/etc/mag-stack/kern-hold'))

    def test_06_exclusive(self):
        self.teacher()
        self.migrate('backup','--local-only')
        (self.h.root/'etc/mag-stack/kern-hold').unlink()
        (self.h.root/'run/mag-lehrer-exclusive.json').touch()
        self.migrate('updates','--yes',fails='Training')

    def test_09_boot(self):
        (self.h.root/'etc/fstab').unlink()
        (self.h.root/'boot/efi/EFI/BOOT/BOOTX64.EFI').write_bytes(b'x')
        self.migrate('check','--local-only',fails='FAIL')

    def test_10_ap(self):
        for name in ['etc/mag-bambu/wifi-password','etc/credstore/mag-bambu.psk']:
            (self.h.root/name).unlink(missing_ok=True)
        self.migrate('prepare','--yes',fails='MAG-BAMBU')
        self.assertFalse(self.h.exists('/etc/mag-stack/hardware-hold'))

    def test_11_rollback(self):
        self.ready_to_configure(m10=1)
        self.migrate('configure')
        self.migrate('configure')
        d = self.h.root/'var/lib/mag-hardware/configs'
        old = sorted(d.iterdir())
        self.flag('start-mag-modeld.service')
        self.run_('rollback.sh','last',fails='mag-modeld')
        self.assertEqual(sorted(d.iterdir()),old)


if __name__ == '__main__':
    unittest.main()
