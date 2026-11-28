import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tvsetup import qn90a_dispatch as dispatch


class DispatchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.session = self.root / 'session'
        self.session.mkdir()
        self.identity = self.root / 'identity'
        self.identity.write_text('Model=T-NKM2AKUC;\nVersion=T-NKM2AKUC-2310.0;\n')
        self.boot = self.root / 'boot'
        self.boot.write_text('00000000-0000-4000-8000-000000000041\n')
        self.uptime = self.root / 'uptime'
        self.uptime.write_text('10.0 0\n')
        self.events = self.root / 'events'
        self.stub('uname', 'echo armv7l')
        self.stub('app_launcher', 'if [ "$1" = -r ]; then echo "result: not running"; exit 1; fi\necho submit >> "$EVENTS"')

    def stub(self, name, code):
        p = self.bin / name
        p.write_text('#!/bin/sh\n' + code + '\n')
        p.chmod(0o755)

    def run_script(self):
        script = dispatch.render_dispatch(dict(identity=self.identity, boot=self.boot,
                                               uptime=self.uptime, session=self.session, logdir=self.root / "log"))
        script = script.replace('PATH=/usr/bin:/bin', 'PATH=' + str(self.bin) + ':' + os.environ['PATH'])
        return subprocess.run(['/bin/sh'], input=script, text=True, capture_output=True,
                              env={**os.environ, 'EVENTS': str(self.events)}, timeout=12)

    def test_single_submission_and_wrong_identity(self):
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.events.read_text().splitlines(), ['submit'])
        (self.root / 'log/dispatch.log').unlink()
        (self.root / 'log').rmdir()
        self.identity.write_text('Model=wrong;\nVersion=T-NKM2AKUC-2310.0;\n')
        self.assertNotEqual(self.run_script().returncode, 0)
        self.assertEqual(self.events.read_text().splitlines(), ['submit'])

    def test_probe_crossing_deadline_refuses_submission(self):
        self.stub('app_launcher', 'echo "110 0" > "$UPFILE"\necho "result: not running"\nexit 1')
        os.environ['UPFILE'] = str(self.uptime)
        self.addCleanup(os.environ.pop, 'UPFILE', None)
        self.assertNotEqual(self.run_script().returncode, 0)
        self.assertFalse(self.events.exists())

    def test_failed_submission_is_uncertain_and_never_retried(self):
        self.stub('timeout', 'echo unexpected-timeout >> "$EVENTS"; exit 90')
        self.stub('app_launcher', 'if [ "$1" = -r ]; then echo "result: not running"; exit 1; fi\necho submit >> "$EVENTS"\nexit 42')
        result = self.run_script()
        self.assertEqual(result.returncode, 42)
        self.assertIn('uncertain-after-submission', (self.root / 'log/dispatch.log').read_text())
        self.assertEqual(self.events.read_text().splitlines(), ['submit'])

    def test_existing_log_directory_or_symlink_refuses_launch(self):
        target = self.root / 'other'
        target.mkdir()
        (self.root / 'log').symlink_to(target, target_is_directory=True)
        self.assertNotEqual(self.run_script().returncode, 0)
        self.assertFalse(self.events.exists())
        self.assertEqual(list(target.iterdir()), [])

    def test_successful_not_running_probe_is_accepted(self):
        self.stub('app_launcher', 'if [ "$1" = -r ]; then echo "result: not running"; exit 0; fi\necho submit >> "$EVENTS"')
        self.assertEqual(self.run_script().returncode, 0)
        self.assertEqual(self.events.read_text().splitlines(), ['submit'])

    def test_hook_invokes_vendor_before_single_unit_submission(self):
        vendor = self.root / 'vendor.sh'
        vendor.write_text('echo vendor >> "$EVENTS"\n')
        digest = hashlib.sha256(vendor.read_bytes()).hexdigest()
        payload = self.root / 'dispatcher'
        payload.write_text(dispatch.render_dispatch())
        self.stub('systemd-run', 'echo unit >> "$EVENTS"')
        with patch.object(dispatch, 'VENDOR_SHA256', digest):
            hook = dispatch.render_hook(str(vendor), str(self.root / 'dispatcher'))
        self.assertIn('TimeoutStartSec=115s', hook)
        self.assertIn('TimeoutStopSec=1s', hook)
        self.assertIn('KillMode=control-group', hook)
        self.assertNotIn('timeout 5', hook)
        env = {**os.environ, 'PATH': str(self.bin) + ':' + os.environ['PATH'], 'EVENTS': str(self.events)}
        subprocess.run(['awk', hook], env=env, check=True, timeout=10)
        self.assertEqual(self.events.read_text().splitlines(), ['vendor', 'unit'])
        vendor.write_text('echo tampered >> "$EVENTS"\n')
        result = subprocess.run(['awk', hook], env=env, timeout=10)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.events.read_text().splitlines(), ['vendor', 'unit'])

    def test_unit_exec_enforces_payload_hash(self):
        vendor = self.root / 'vendor.sh'
        vendor.write_text('exit 0\n')
        payload = self.root / 'dispatcher'
        payload.write_text('echo compromised >> "$EVENTS"\n')
        self.stub('systemd-run', 'for arg do a=$b; b=$c; c=$arg; done\n"$a" "$b" "$c"')
        with patch.object(dispatch, 'VENDOR_SHA256', hashlib.sha256(vendor.read_bytes()).hexdigest()):
            hook = dispatch.render_hook(str(vendor), str(payload))
        env = {**os.environ, 'PATH': str(self.bin) + ':' + os.environ['PATH'], 'EVENTS': str(self.events)}
        result = subprocess.run(['awk', hook], env=env, timeout=10)
        self.assertEqual(result.returncode, 0)  # submission failure does not undo vendor success
        self.assertFalse(self.events.exists())

    def test_unit_exec_reads_verified_script_from_stdin(self):
        vendor = self.root / 'vendor.sh'
        vendor.write_text('exit 0\n')
        payload = self.root / 'dispatcher'
        script = 'echo executed >> "$EVENTS"\n'
        payload.write_text(script)
        self.stub('systemd-run', 'for arg do a=$b; b=$c; c=$arg; done\n"$a" "$b" "$c"')
        with patch.object(dispatch, 'VENDOR_SHA256', hashlib.sha256(vendor.read_bytes()).hexdigest()), \
             patch.object(dispatch, 'render_dispatch', return_value=script):
            hook = dispatch.render_hook(str(vendor), str(payload))
        env = {**os.environ, 'PATH': str(self.bin) + ':' + os.environ['PATH'], 'EVENTS': str(self.events)}
        subprocess.run(['awk', hook], env=env, check=True, timeout=10)
        self.assertEqual(self.events.read_text().splitlines(), ['executed'])


if __name__ == '__main__':
    unittest.main()
