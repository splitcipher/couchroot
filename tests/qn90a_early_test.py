"""Shared AWK hook rendering and the QN90A pre-systemd saved-source entry. No TV access."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / 'research/qn90a-ssh-service'))
from tvsetup import early_hook, qn90a_dispatch, qn90a_early  # noqa: E402

HUB = '[system] db/was/isp_app_id = String: MiniHub001.Hub'
FAKE_CTL = '''#!/bin/sh
# Minimal buxton2ctl: one file per key under $STORE.
key=$(printf %s "$3" | tr / _)
case "$1" in
 get) test -f "$STORE/$key" || { echo "Error: not found"; exit 1; }; echo "[system] $3 = String: $(cat "$STORE/$key")";;
 set-string) test ! -e "$STORE/deny" || { echo denied; exit 1; }; printf %s "$4" >"$STORE/$key"; echo x >>"$STORE/writes";;
esac
'''


class SharedHook(unittest.TestCase):
    def test_installed_dispatcher_hook_bytes_are_unchanged(self):
        self.assertEqual(early_hook.digest(qn90a_dispatch.render_hook()),
                         '2778f43b65c24db9c6029db3cae2aa1126a6d744baab4cbaa6ff429dacc54922')

    def test_ssh_wrappers_match_their_previous_construction(self):
        import ssh_profiles as profiles
        worker = '(set -eu\necho "$x" \'y\'\n) </dev/null >>/opt/log 2>&1 &'
        statement = '    system(' + json.dumps(worker, ensure_ascii=True) + ')\n'
        old = profiles.QN90A_BASELINE.replace('    status = system(', statement + '    status = system(', 1).replace('exit int(status / 256)', 'exit status')
        self.assertEqual(early_hook.render([profiles.QN90A_AGENT, worker], profiles.QN90A_ORIGINAL), old)
        original = "'/opt/x.hitcomp-original-abc'"
        self.assertEqual(early_hook.render([worker], original),
                         '#!/usr/bin/awk -f\nBEGIN {\n' + statement + '    status = system(' + json.dumps(original) + ')\n    exit status\n}\n')

    def test_quoting_refuses_text_awk_cannot_carry(self):
        for bad in ('café', 'a\x00b', 'a\rb'):
            with self.assertRaises(ValueError):
                early_hook.awk_string(bad)
        with self.assertRaises(ValueError):
            early_hook.verified_stdin('/x', 'not-a-digest')

    def test_original_status_is_propagated(self):
        with tempfile.TemporaryDirectory() as d:
            marker = Path(d) / 'ran'
            entry = Path(d) / 'entry'
            entry.write_text(early_hook.render(['touch ' + str(marker)], 'exit 7'))
            self.assertEqual(subprocess.run(['awk', '-f', str(entry)]).returncode, 7)
            self.assertTrue(marker.exists())


class EarlyEntry(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='qn90a-early-'))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.store = self.dir / 'store'; self.store.mkdir()
        self.markers = self.dir / 'tmp'; self.markers.mkdir()
        self.log = self.dir / 'log'
        bin_dir = self.dir / 'bin'; bin_dir.mkdir()
        (bin_dir / 'buxton2ctl').write_text(FAKE_CTL); (bin_dir / 'buxton2ctl').chmod(0o755)
        uptime = self.dir / 'uptime'; uptime.write_text('1.23 0\n')
        self.worker = self.dir / 'source.sh'
        self.worker.write_text(qn90a_early.render_worker(dict(
            path=str(bin_dir) + ':/usr/bin:/bin', log=self.log, markers=self.markers, uptime=uptime)))
        self.env = dict(os.environ, STORE=str(self.store))
        (self.markers / 'vconf_ready').touch(); (self.markers / 'init_mode_normal').touch()

    def set(self, owner, source):
        for key, value in (('db_was_isp_app_id', owner), ('db_boot_last_service', source)):
            if value is not None:
                (self.store / key).write_text(value)

    def run_worker(self, mode='boot'):
        return subprocess.run(['/bin/sh', '-s', mode], stdin=self.worker.open(), env=self.env,
                              capture_output=True, text=True, timeout=30)

    def source(self):
        return (self.store / 'db_boot_last_service').read_text()

    def writes(self):
        path = self.store / 'writes'
        return len(path.read_text().split()) if path.exists() else 0

    def test_restores_only_a_hub_owned_tv_source(self):
        for owner, source, expected, writes in (
                ('MiniHub001.Hub', 'vc-service', 'isp-service', 1), ('MiniHub001.Hub', 'tv-service', 'isp-service', 1),
                ('MiniHub001.Hub', 'isp-service', 'isp-service', 0), ('MiniHub001.Hub', 'hybridtv-service', 'hybridtv-service', 0),
                ('Other.App', 'vc-service', 'vc-service', 0), ('', 'vc-service', 'vc-service', 0), (None, 'vc-service', 'vc-service', 0)):
            with self.subTest(owner=owner, source=source):
                shutil.rmtree(self.log, True); shutil.rmtree(self.store); self.store.mkdir()
                self.set(owner, source)
                self.assertEqual(self.run_worker().returncode, 0)
                self.assertEqual((self.source(), self.writes()), (expected, writes))
                record = (self.log / 'log').read_text()
                self.assertIn('1.23 entered mode=boot', record)
                self.assertIn('mode-observed', record)

    def test_one_record_per_boot_and_existing_state_is_left_alone(self):
        self.set('MiniHub001.Hub', 'vc-service')
        self.run_worker()
        (self.store / 'db_boot_last_service').write_text('vc-service')
        self.run_worker()
        self.assertEqual((self.source(), self.writes()), ('vc-service', 1))
        shutil.rmtree(self.log); target = self.dir / 'elsewhere'; target.mkdir(); self.log.symlink_to(target)
        self.run_worker()
        self.assertEqual((self.writes(), list(target.iterdir())), (1, []))

    def test_probe_reports_without_writing_or_recording(self):
        self.set('MiniHub001.Hub', 'vc-service')
        result = self.run_worker('probe')
        self.assertIn('write-skipped probe', result.stdout)
        self.assertEqual((self.source(), self.writes(), self.log.exists()), ('vc-service', 0, False))

    def test_refused_write_is_recorded(self):
        self.set('MiniHub001.Hub', 'vc-service'); (self.store / 'deny').touch()
        self.run_worker()
        record = (self.log / 'log').read_text()
        self.assertIn('write rc=1 [denied]', record)
        self.assertIn('readback [[system] db/boot/last_service = String: vc-service]', record)

    def test_waits_for_the_settings_daemon_before_reading(self):
        self.set('MiniHub001.Hub', 'vc-service'); (self.markers / 'vconf_ready').unlink()
        process = subprocess.Popen(['/bin/sh', '-s', 'boot'], stdin=self.worker.open(), env=self.env)
        time.sleep(0.4)
        self.assertEqual(self.writes(), 0)
        (self.markers / 'vconf_ready').touch()
        self.assertEqual(process.wait(timeout=30), 0)
        self.assertEqual(self.source(), 'isp-service')

    def test_entry_starts_vendor_and_verified_worker_without_blocking(self):
        self.set('MiniHub001.Hub', 'vc-service')
        vendor = self.dir / 'vendor'; vendor.write_text('#!/bin/sh\nsleep 1\ntouch "$0.ran"\n'); vendor.chmod(0o755)
        for tampered in (False, True):
            with self.subTest(tampered=tampered):
                shutil.rmtree(self.log, True); (self.store / 'db_boot_last_service').write_text('vc-service')
                Path(str(vendor) + '.ran').unlink(missing_ok=True)
                digest = early_hook.digest(self.worker.read_bytes())
                if tampered:
                    digest = '0' * 64
                entry = self.dir / 'entry'; entry.write_text(qn90a_early.render_entry(str(vendor), str(self.worker), digest)); entry.chmod(0o755)
                started = time.monotonic()
                self.assertEqual(subprocess.run([str(entry)], env=self.env, stdin=subprocess.DEVNULL).returncode, 0)
                self.assertLess(time.monotonic() - started, 0.9)
                time.sleep(2)
                self.assertTrue(Path(str(vendor) + '.ran').exists())
                self.assertEqual(self.source(), 'vc-service' if tampered else 'isp-service')

    def test_entry_also_starts_the_verified_launch_worker_when_opted_in(self):
        default_entry = qn90a_early.render_entry()
        self.assertNotIn('/opt/couchroot-early/launch.sh', default_entry)
        self.assertIn('rm -f /opt/couchroot-early/launch.sh', qn90a_early.install_script())

        entry = qn90a_early.render_entry(include_launch=True)
        launch = qn90a_early.render_launch()
        self.assertIn(early_hook.digest(launch) + ' && exec /bin/sh -s boot < /opt/couchroot-early/launch.sh', entry)
        self.assertNotRegex(launch, '@[A-Z]+@')
        self.assertIn('app_launcher -s MiniHubBoot.Start', launch)
        self.assertIn('User=5001', launch)
        subprocess.run(['/bin/sh', '-n'], input=launch, text=True, check=True)
        self.assertIn('/opt/couchroot-early/launch.sh', qn90a_early.install_script(include_launch=True))
        self.assertIn('rm -f /opt/couchroot-early/source.sh /opt/couchroot-early/launch.sh', qn90a_early.restore_script())

    def test_scripts_guard_firmware_vendor_bytes_and_prior_entries(self):
        install, restore = qn90a_early.install_script({'a' * 64}), qn90a_early.restore_script({'a' * 64})
        for script in (install, restore):
            self.assertTrue(script.startswith('set -eu\ngrep -qx \'Version=T-NKM2AKUC-2310.0;\' /etc/prd_info.ini\n'))
            self.assertIn(qn90a_early.VENDOR_SHA256, script)
            self.assertIn('a' * 64, script)
            subprocess.run(['/bin/sh', '-n'], input=script, text=True, check=True)
        self.assertIn('a' * 64, install)
        self.assertLess(install.index('libavePreload.vendor'), install.index("mv -f /opt/usr/apps/libave/libavePreload.couchroot-new"))
        self.assertNotIn('rm -f /opt/couchroot-early/libavePreload.vendor', restore)
        self.assertNotIn('set-string', qn90a_early.status_script())


if __name__ == '__main__':
    unittest.main()
