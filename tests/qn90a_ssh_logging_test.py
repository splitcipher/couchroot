"""Exercise log creation against the actual generated rollback cleanup."""
from dataclasses import replace
import hashlib
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import qn90a_ssh_original_test as original_fixture


class SshLoggingTest(TestCase):
    def wait(self, predicate):
        deadline = time.monotonic() + 5
        while not predicate():
            self.assertLess(time.monotonic(), deadline, 'Scheduling barrier timed out')
            time.sleep(.02)

    def fixture(self, root, status=0):
        fixture = original_fixture.SshOriginalTest()
        modules, manager, env, hook, original = fixture.fixture(root, status)
        # Unlike the old lifetime fixture, let the real worker pass its host
        # guard and reach flock, so moving a redirection before flock also fails.
        manager.spec = replace(manager.spec, host_sha256=hashlib.sha256(Path('/bin/sh').read_bytes()).hexdigest())
        self.assertEqual(fixture.publish(manager, env).returncode, 0)
        return modules, manager, env, hook, original

    def test_delayed_wrapper_does_not_recreate_log_between_unlink_and_rmdir(self):
        for status in (0, 37):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                modules, manager, env, hook, original = self.fixture(root, status)
                entered, release = root/'entered', root/'release'
                deleted, finish, done = root/'deleted', root/'finish', root/'worker-done'
                attempts = root/'lock-attempts'
                utility = root/'bin/utility'
                utility.write_text(utility.read_text().replace("if name == 'flock':", "if name == 'flock':\n    with open("+repr(str(attempts))+", 'a') as output: output.write('attempt\\n')"))
                real_launch = modules['persistence'].launch_script

                def observed_launch(*args, **kwargs):
                    return real_launch(*args, **kwargs).replace('set -eu\n', f"set -eu\ntrap 'touch {done}' EXIT\n", 1)

                with patch.object(modules['persistence'], 'launch_script', observed_launch):
                    wrapper = manager.wrapper().replace('/opt/usr/share/HitComp/Hitcomp_buffer.sh', str(hook)).replace('/usr/bin/dotnet', '/bin/sh')
                barrier = f'touch {entered}; while ! test -e {release}; do sleep .02; done'
                wrapper = wrapper.replace('    system(', '    system('+json.dumps(barrier)+')\n    system(', 1)
                hook.write_text(wrapper)
                log = Path(manager.spec.remote)/'service.log'
                log.write_text('existing service log\n')
                rm = root/'bin/rm'
                rm.write_text(f'''#!{sys.executable}
import subprocess, sys, time
from pathlib import Path
code = subprocess.call(['/bin/rm', *sys.argv[1:]])
if sys.argv[-1] == {str(log)!r}:
    Path({str(deleted)!r}).touch()
    while not Path({str(finish)!r}).exists(): time.sleep(.02)
sys.exit(code)
''')
                rm.chmod(0o755)
                worker = subprocess.Popen(['/usr/bin/awk', '-f', str(hook)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                rollback = None
                try:
                    self.wait(entered.exists)
                    with patch.object(modules['persistence'], 'HOOK', str(hook)):
                        script = manager.rollback_script({'wrapper_hash': hashlib.sha256(wrapper.encode()).hexdigest()})
                    rollback = subprocess.Popen(['/bin/sh', '-c', script], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                    self.wait(deleted.exists)
                    self.assertEqual(hook.read_text(), original)
                    self.assertFalse(log.exists())
                    release.touch()
                    stdout, stderr = worker.communicate(timeout=5)
                    self.assertEqual(worker.returncode, status, stdout+stderr)
                    self.assertTrue((root/'original-called').exists())
                    self.wait(lambda: attempts.exists() and len(attempts.read_text().splitlines()) >= 2)
                    self.assertFalse(log.exists(), 'Delayed worker recreated a payload file while rollback held the lock')
                    finish.touch()
                    stdout, stderr = rollback.communicate(timeout=5)
                    self.assertEqual(rollback.returncode, 0, stdout+stderr)
                    self.wait(done.exists)
                    self.assertFalse(Path(manager.spec.remote).exists())
                    self.assertEqual(Path(manager.spec.retained_original).read_text(), original)
                    self.assertFalse((Path(manager.spec.runtime)/'launch.pid').exists())
                finally:
                    release.touch()
                    finish.touch()
                    for process in (worker, rollback):
                        if process is not None:
                            if process.poll() is None:
                                process.kill()
                            process.communicate(timeout=3)

    def test_restored_hook_refuses_log_creation_for_direct_and_systemd_launch(self):
        for systemd in (False, True):
            with self.subTest(systemd=systemd), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                modules, manager, env, hook, original = self.fixture(root)
                hook.write_text(original)
                script = modules['lifecycle'].launch_script(manager.spec, '192.0.2.20', 'a'*64, systemd=systemd)
                script = script.replace('/usr/bin/dotnet', '/bin/sh').replace('/opt/usr/share/HitComp/Hitcomp_buffer.sh', str(hook))
                result = subprocess.run(['/bin/sh', '-c', script], env=env, capture_output=True, timeout=5)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse((Path(manager.spec.remote)/'service.log').exists())
