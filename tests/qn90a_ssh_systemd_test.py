"""Real ExecStart parsing regression; explicit disposable systemd container only."""
from dataclasses import replace
import hashlib
import os
from pathlib import Path
import select
import subprocess
import tempfile
import time
import unittest
import uuid

from qn90a_ssh_recovery_test import load_modules


@unittest.skipUnless(os.environ.get('COUCHROOT_SYSTEMD_CONTAINER') == '1',
                     'Explicit disposable systemd container required')
class SshSystemdTest(unittest.TestCase):
    def test_manager_submission_releases_callback_before_delayed_readiness(self):
        self.assertEqual(Path('/proc/1/comm').read_text().strip(), 'systemd')
        modules = load_modules()
        persistence = modules['persistence']
        with tempfile.TemporaryDirectory(prefix='ssh-manager-') as directory:
            root = Path(directory)
            remote, runtime, hook = root/'payload', root/'runtime', root/'hook'
            remote.mkdir(mode=0o700)
            runtime.mkdir(mode=0o700)
            hook.write_text('isolated manager marker\n')
            hook_hash = hashlib.sha256(hook.read_bytes()).hexdigest()
            host_hash = hashlib.sha256(Path('/bin/sh').read_bytes()).hexdigest()
            payload = remote/'SshService.dll'
            payload.write_text('''set -eu
while test "$#" -gt 0; do
 case "$1" in
  --pid-file) pid=$2;;
  --ready-file) ready=$2;;
  --startup-token) token=$2;;
 esac
 shift 2
done
printf '%s\\n' "$$" >"$pid"
trap 'rm -f "$ready"; exit 0' TERM
sleep 3
printf '%s %s\\n' "$$" "$token" >"$ready"
while :; do sleep .1; done
''')

            def adapt(script):
                return script.replace('/opt/usr/share/HitComp/Hitcomp_buffer.sh', str(hook)).replace('/usr/bin/dotnet', '/bin/sh').replace(f'chsmack -a _ {runtime}', ':').replace('"$attempt" -ge 1300', '"$attempt" -ge 40')

            case = self
            callback_times, submitted, saved = [], [], []

            class CallbackTransport:
                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    pass

                def root(self, script):
                    submitted.append(script)
                    read, write = os.pipe()
                    # Like the SDK callback, this descriptor is unrelated to
                    # stdout/stderr and is inherited by the operation shell.
                    started = time.monotonic()
                    worker = subprocess.Popen(['sh', '-c', adapt(script)], pass_fds=(write,), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                    os.close(write)
                    try:
                        stdout, stderr = worker.communicate(timeout=2)
                        case.assertEqual(worker.returncode, 0, stdout.decode() + stderr.decode())
                        available, _, _ = select.select([read], [], [], 1)
                        case.assertTrue(available, 'Readiness worker retained the SDK callback beyond its deadline')
                        case.assertEqual(os.read(read, 1), b'')
                        callback_times.append(time.monotonic() - started)
                        case.assertFalse((runtime/'service.ready').exists(), 'Fixture must still be waiting when submission returns')
                    finally:
                        os.close(read)
                        if worker.poll() is None:
                            worker.kill()
                            worker.communicate(timeout=2)

            # Call the actual manager method, including submission, readiness
            # polling and the running-state transition. Only the TV/SSH edges
            # and managed host are replaced; systemd and generated shell are real.
            for device in ('qn90a', 's90d'):
                with self.subTest(device=device):
                    unit = 'ssh-manager-' + uuid.uuid4().hex
                    manager = object.__new__(persistence.Persistence)
                    manager.spec = replace(modules['ssh_profiles'].DEVICES[device], remote=str(remote), runtime=str(runtime), unit=unit, host_sha256=host_hash)
                    manager.profile = {'host': '127.0.0.1'}
                    manager.require_remote = lambda: None
                    manager.ledger = lambda: {'wrapper_hash': hook_hash, 'artifacts': {'SshService.dll': hashlib.sha256(payload.read_bytes()).hexdigest()}}
                    manager.guards = lambda **kw: 'set -eu\n'
                    manager.transport = lambda label: CallbackTransport()
                    manager.ssh = lambda command, **kw: subprocess.run(['sh', '-c', adapt(command)], capture_output=True, text=True, timeout=kw['timeout'])
                    manager.save = lambda **kw: saved.append(kw)
                    try:
                        started = time.monotonic()
                        manager.start()
                        self.assertGreaterEqual(time.monotonic() - started, 3)
                        self.assertEqual(saved[-1], {'phase': 'running'})
                        self.assertEqual(len(submitted), len(saved))
                        self.assertLess(callback_times[-1], 2)
                    finally:
                        subprocess.run(['systemctl', 'stop', unit], capture_output=True, timeout=10)
                        subprocess.run(['systemctl', 'reset-failed', unit], capture_output=True, timeout=5)
                        for name in ('launch.pid', 'service.pid', 'service.ready'):
                            (runtime/name).unlink(missing_ok=True)

    def test_generated_launch_preserves_shell_parameters_and_exec_pid(self):
        self.assertEqual(Path('/proc/1/comm').read_text().strip(), 'systemd')
        modules = load_modules()
        lifecycle = modules['lifecycle']
        with tempfile.TemporaryDirectory(prefix='ssh-systemd-') as directory:
            root = Path(directory)
            remote, runtime, hook = root/'payload', root/'runtime', root/'hook'
            remote.mkdir(mode=0o700)
            runtime.mkdir(mode=0o700)
            hook.write_text('isolated test activation marker\n')
            hook_hash = hashlib.sha256(hook.read_bytes()).hexdigest()
            host_hash = hashlib.sha256(Path('/bin/sh').read_bytes()).hexdigest()
            # Only the vendor managed host is replaced. The systemd command,
            # child shell, lock, /proc identity, PID and token guards are real.
            (remote/'SshService.dll').write_text('''set -eu
while test "$#" -gt 0; do
 case "$1" in
  --pid-file) pid=$2;;
  --ready-file) ready=$2;;
  --startup-token) token=$2;;
 esac
 shift 2
done
printf '%s\\n' "$$" >"$pid"
printf '%s %s\\n' "$$" "$token" >"$ready"
trap 'rm -f "$ready"; exit 0' TERM
while :; do sleep .1; done
''')
            for device in ('qn90a', 's90d'):
                with self.subTest(device=device):
                    unit = 'ssh-regression-' + uuid.uuid4().hex
                    spec = replace(modules['ssh_profiles'].DEVICES[device], remote=str(remote),
                                   runtime=str(runtime), unit=unit, host_sha256=host_hash)
                    script = lifecycle.launch_script(spec, '127.0.0.1', hook_hash, systemd=True)
                    script = script.replace('/opt/usr/share/HitComp/Hitcomp_buffer.sh', str(hook))
                    script = script.replace('/usr/bin/dotnet', '/bin/sh')
                    script = script.replace(f'chsmack -a _ {runtime}', ':')
                    script = script.replace('"$attempt" -ge 1300', '"$attempt" -ge 100')
                    try:
                        result = subprocess.run(['sh', '-c', script], capture_output=True, text=True, timeout=15)
                        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                        pid, stamp = (runtime/'launch.pid').read_text().split()
                        self.assertEqual((runtime/'service.pid').read_text().strip(), pid)
                        self.assertEqual(Path('/proc/'+pid+'/stat').read_text().rsplit(') ', 1)[1].split()[19], stamp)
                        ready_pid, token = (runtime/'service.ready').read_text().split()
                        self.assertEqual(ready_pid, pid)
                        self.assertRegex(token, r'^[a-f0-9]{32}$')
                        self.assertEqual(subprocess.check_output(['systemctl', 'show', unit, '-p', 'MainPID', '--value'], text=True).strip(), pid)
                    finally:
                        subprocess.run(['systemctl', 'stop', unit], capture_output=True, timeout=10)
                        subprocess.run(['systemctl', 'reset-failed', unit], capture_output=True, timeout=5)
                        for name in ('launch.pid', 'service.pid', 'service.ready'):
                            (runtime/name).unlink(missing_ok=True)
