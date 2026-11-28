"""Keep original HitComp behavior available to wrappers that outlive rollback."""
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from qn90a_ssh_recovery_test import load_modules, utilities


class SshOriginalTest(unittest.TestCase):
    def fixture(self, root, status=0):
        modules = load_modules()
        remote, runtime, hook = root/'payload', root/'runtime', root/'hook'
        remote.mkdir(mode=0o700)
        runtime.mkdir(mode=0o700)
        original = f'#!/bin/sh\nprintf original-ran >{root}/original-called\nexit {status}\n'
        backup = remote/'Hitcomp_buffer.sh.pre-ssh'
        backup.write_text(original)
        backup.chmod(0o755)
        manager = object.__new__(modules['persistence'].Persistence)
        manager.device, manager.profile = 's90d', {'host': '192.0.2.20'}
        manager.spec = replace(modules['ssh_profiles'].DEVICES['s90d'], remote=str(remote), runtime=str(runtime),
                               unit='offline-no-unit', host_sha256='0'*64,
                               baseline_sha256=hashlib.sha256(original.encode()).hexdigest())
        manager.guards = lambda **kw: 'set -eu\n'
        env = utilities(root)
        # The host owns these files; only the TV uid/gid and Smack APIs are adapted.
        for name, body in {
            'stat': "p=Path(sys.argv[-1]); print(str(oct(p.stat().st_mode & 0o777)[2:])+':0:0')\n",
            'chsmack': "if len(sys.argv)==2: print(sys.argv[1]+' access=\"_\"')\n",
        }.items():
            path = root/'bin'/name
            path.unlink()
            path.write_text(f'#!{os.sys.executable}\nimport sys\nfrom pathlib import Path\n'+body)
            path.chmod(0o755)
        return modules, manager, env, hook, original

    def publish(self, manager, env):
        return subprocess.run(['/bin/sh', '-c', 'set -eu\n'+manager.retain_original()],
                              env=env, capture_output=True, text=True, timeout=5)

    def test_original_survives_rollback_at_both_wrapper_scheduling_boundaries(self):
        for boundary in ('before-launch', 'before-original'):
            for status in (0, 37):
                with self.subTest(boundary=boundary, status=status), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    modules, manager, env, hook, original = self.fixture(root, status)
                    result = self.publish(manager, env)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    retained = Path(manager.spec.retained_original)
                    inode = retained.stat().st_ino
                    entered, release = root/'entered', root/'release'
                    wrapper = manager.wrapper().replace('/opt/usr/share/HitComp/Hitcomp_buffer.sh', str(hook))
                    barrier = f'touch {entered}; while ! test -e {release}; do sleep .02; done'
                    needle = '    system(' if boundary == 'before-launch' else '    status = system('
                    # A scheduling barrier models a parsed AWK process being
                    # descheduled here; production operations/order are unchanged.
                    wrapper = wrapper.replace(needle, '    system('+json.dumps(barrier)+')\n'+needle, 1)
                    hook.write_text(wrapper)
                    process = subprocess.Popen(['/usr/bin/awk', '-f', str(hook)], env=env,
                                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                    try:
                        deadline = time.monotonic()+5
                        while not entered.exists():
                            self.assertIsNone(process.poll())
                            self.assertLess(time.monotonic(), deadline)
                            time.sleep(.02)
                        with patch.object(modules['persistence'], 'HOOK', str(hook)):
                            rollback = manager.rollback_script({'wrapper_hash': hashlib.sha256(wrapper.encode()).hexdigest()})
                        result = subprocess.run(['/bin/sh', '-c', rollback], env=env, capture_output=True, text=True, timeout=10)
                        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
                        self.assertEqual(hook.read_text(), original)
                        self.assertFalse(Path(manager.spec.remote).exists())
                        self.assertEqual(retained.stat().st_ino, inode)
                        self.assertEqual(retained.read_text(), original)
                        self.assertFalse((root/'original-called').exists())
                        release.touch()
                        stdout, stderr = process.communicate(timeout=5)
                        self.assertEqual(process.returncode, status, stdout+stderr)
                        self.assertEqual((root/'original-called').read_text(), 'original-ran')
                        self.assertFalse(Path(manager.spec.remote).exists(), 'Late wrapper recreated the SSH payload')
                        self.assertFalse((Path(manager.spec.runtime)/'service.pid').exists())
                    finally:
                        release.touch()
                        if process.poll() is None:
                            process.kill()
                        process.communicate(timeout=3)

    def test_verified_original_is_reused_without_replacing_its_inode(self):
        with tempfile.TemporaryDirectory() as directory:
            _, manager, env, _, original = self.fixture(Path(directory))
            self.assertEqual(self.publish(manager, env).returncode, 0)
            retained = Path(manager.spec.retained_original)
            inode = retained.stat().st_ino
            Path(manager.spec.backup).unlink()
            self.assertEqual(self.publish(manager, env).returncode, 0)
            self.assertEqual(retained.stat().st_ino, inode)
            self.assertEqual(retained.read_text(), original)

    def test_existing_drift_and_symlinks_are_never_overwritten(self):
        for kind in ('content', 'symlink', 'directory', 'permissions', 'temporary'):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                _, manager, env, _, original = self.fixture(root)
                retained = Path(manager.spec.retained_original)
                keeper = root/'keep'
                keeper.write_text('unrelated')
                if kind == 'content':
                    retained.write_text('unrelated')
                    retained.chmod(0o755)
                elif kind == 'symlink':
                    retained.symlink_to(keeper)
                elif kind == 'directory':
                    retained.mkdir()
                elif kind == 'permissions':
                    retained.write_text(original)
                    retained.chmod(0o777)
                else:
                    Path(str(retained)+'.new').symlink_to(keeper)
                result = self.publish(manager, env)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(keeper.read_text(), 'unrelated')
                if kind == 'content':
                    self.assertEqual(retained.read_text(), 'unrelated')
                elif kind == 'symlink':
                    self.assertTrue(retained.is_symlink())
                elif kind == 'permissions':
                    self.assertEqual(retained.stat().st_mode & 0o777, 0o777)

    def test_qn90a_original_chain_and_retention_are_unchanged(self):
        modules = load_modules()
        manager = object.__new__(modules['persistence'].Persistence)
        manager.device = 'qn90a'
        manager.spec = modules['ssh_profiles'].DEVICES['qn90a']
        manager.profile = {'host': '192.0.2.10'}
        self.assertEqual(manager.retain_original(), '')
        self.assertIn('/opt/couchroot-hitcomp-agent/Hitcomp_buffer.sh.orig', manager.wrapper())
        self.assertNotIn('.hitcomp-original-', manager.wrapper())
