"""Run generated recovery and locking shell with real host kernel flock semantics."""
from dataclasses import replace
import hashlib
import importlib.util
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

CODE = Path(__file__).resolve().parents[1] / 'research/qn90a-ssh-service'


def load_modules():
    modules = {}
    for name in ('ssh_profiles', 'lifecycle', 'manage', 'persistence'):
        spec = importlib.util.spec_from_file_location(name, CODE / (name + '.py'))
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {**modules, name: module}):
            spec.loader.exec_module(module)
        modules[name] = module
    return modules


def utilities(root):
    folder = root / 'bin'
    folder.mkdir()
    shim = folder / 'utility'
    shim.write_text(f'#!{sys.executable}\n' + '''import fcntl, hashlib, os, sys, time
from pathlib import Path
name = Path(sys.argv[0]).name
if name == 'flock':
    deadline=time.monotonic()+float(sys.argv[2]); fd=int(sys.argv[3])
    while True:
        try: fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB); break
        except BlockingIOError:
            if time.monotonic() >= deadline: sys.exit(1)
            time.sleep(.02)
elif name == 'sha256sum':
    p=Path(sys.argv[-1])
    known={
      '/opt/couchroot-hitcomp-agent/agent.awk':'a10c688b4b02fa5800287566f6672cd74d6f6c0e64e3ecd25ab89a9349f32f21',
      '/opt/couchroot-hitcomp-agent/Hitcomp_buffer.sh.orig':'f08197d2e90405b5a9d775ffcbb6c59c919114a6c5aee3f1be2c871363eaa679',
      '/opt/data/DeviceTracker/Dlog_buffer.sh':'80c00041929fbb37ea1ce31322b4f5143d8d9ab3678a9c09a6a99e05af4ea74e',
    }
    if str(p) in known: print(known[str(p)]+'  '+str(p))
    elif p.exists(): print(hashlib.sha256(p.read_bytes()).hexdigest()+'  '+str(p))
    else: sys.exit(1)
elif name == 'ps': print('1 /usr/bin/awk -f /opt/couchroot-hitcomp-agent/agent.awk')
elif name == 'stat': print('700:0:0' if sys.argv[2]=='%a:%u:%g' else '0')
''')
    shim.chmod(0o755)
    for name in ('flock', 'sha256sum', 'ps', 'stat', 'chown', 'chsmack', 'systemctl', 'netstat'):
        (folder / name).symlink_to(shim)
    return {**os.environ, 'PATH': str(folder) + os.pathsep + os.environ['PATH']}


class SshRecoveryTest(unittest.TestCase):
    def test_partial_install_rollback_and_drift_refusal(self):
        modules = load_modules()
        module, profiles = modules['persistence'], modules['ssh_profiles']
        for phase in ('payload', 'backup', 'runtime', 'activated', 'unknown-hook', 'unrelated-file'):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                remote, runtime, hook = root / 'payload', root / 'runtime', root / 'hook'
                remote.mkdir()
                (remote / 'SshService.dll').write_text('partial payload')
                hook.write_text(profiles.QN90A_BASELINE)
                backup = remote / 'Hitcomp_buffer.sh.pre-ssh'
                if phase != 'payload':
                    backup.write_text(profiles.QN90A_BASELINE)
                if phase in ('runtime', 'activated', 'unrelated-file'):
                    runtime.mkdir(mode=0o700)
                updated = profiles.QN90A_BASELINE.replace('exit int(status / 256)', 'exit status')
                if phase == 'activated':
                    hook.write_text(updated)
                if phase == 'unknown-hook':
                    hook.write_text('unrelated owner change')
                keeper = remote / 'unrelated.txt'
                if phase == 'unrelated-file':
                    keeper.write_text('keep')
                original = hook.read_bytes()
                manager = object.__new__(module.Persistence)
                manager.spec = replace(profiles.DEVICES['qn90a'], remote=str(remote), runtime=str(runtime))
                manager.device = 'qn90a'
                manager.guards = lambda **kw: 'set -eu\n'
                with patch.object(module, 'HOOK', str(hook)):
                    script = manager.rollback_script({'wrapper_hash': hashlib.sha256(updated.encode()).hexdigest()})
                result = subprocess.run(['/bin/sh', '-c', script], capture_output=True, text=True, timeout=10, env=utilities(root))
                if phase in ('unknown-hook', 'unrelated-file'):
                    self.assertNotEqual(result.returncode, 0)
                    if phase == 'unknown-hook':
                        self.assertEqual(hook.read_bytes(), original)
                        self.assertTrue((remote / 'SshService.dll').exists())
                    else:
                        self.assertEqual(keeper.read_text(), 'keep')
                else:
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertFalse(remote.exists())
                    self.assertEqual(list(runtime.iterdir()), [runtime / 'launch.flock'])
                    self.assertEqual(hook.read_text(), profiles.QN90A_BASELINE)

    def test_launch_lock_survives_holder_sigkill_without_child_inheritance(self):
        module = load_modules()['lifecycle']
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runtime = root / 'run'
            runtime.mkdir(mode=0o700)
            env = utilities(root)
            guard = 'set -eu\n' + module.launch_guard(str(runtime), timeout=1)
            marker = root / 'child'
            holder = subprocess.Popen(['/bin/sh', '-c', guard + f'sleep 30 9>&- </dev/null >/dev/null 2>&1 &\necho $! >{marker}\nwait\n'], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            child = None
            try:
                deadline = time.monotonic() + 3
                while not marker.exists():
                    self.assertIsNone(holder.poll())
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(.02)
                child = int(marker.read_text())
                blocked = subprocess.run(['/bin/sh', '-c', guard], env=env, capture_output=True, timeout=3)
                self.assertNotEqual(blocked.returncode, 0, 'Concurrent launcher acquired the lock')
                holder.kill()
                holder.communicate(timeout=3)
                os.kill(child, 0)  # The detached child is still alive.
                acquired = subprocess.run(['/bin/sh', '-c', guard + 'echo acquired'], env=env, capture_output=True, timeout=3)
                self.assertEqual(acquired.returncode, 0, acquired.stderr)
                self.assertEqual(acquired.stdout, b'acquired\n')
            finally:
                if holder.poll() is None:
                    holder.kill()
                holder.communicate(timeout=3)
                if child:
                    try:
                        os.kill(child, signal.SIGTERM)
                    except ProcessLookupError:
                        pass

    def test_legacy_directory_and_symlink_locks_are_not_removed(self):
        module = load_modules()['lifecycle']
        for kind in ('legacy-directory', 'symlink'):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                runtime = root / 'run'
                runtime.mkdir(mode=0o700)
                keeper = root / 'keep'
                keeper.write_text('unrelated')
                path = runtime / ('launch.lock' if kind == 'legacy-directory' else 'launch.flock')
                if kind == 'legacy-directory':
                    path.mkdir()
                else:
                    path.symlink_to(keeper)
                result = subprocess.run(['/bin/sh', '-c', 'set -eu\n' + module.launch_guard(str(runtime), 1)], capture_output=True, timeout=3, env=utilities(root))
                self.assertNotEqual(result.returncode, 0)
                self.assertTrue(path.exists())
                self.assertEqual(keeper.read_text(), 'unrelated')


if __name__ == '__main__':
    unittest.main()
