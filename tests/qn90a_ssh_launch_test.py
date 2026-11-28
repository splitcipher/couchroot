"""Exercise generated launch/rollback across the pre-managed startup boundary.

The shell and flock are real. A local child stands in for the vendor host and
pauses before service.pid publication; proc stat is adapted for macOS runners.
No captured executable, device transport, or live deployment is used.
"""
from dataclasses import replace
import hashlib
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from qn90a_ssh_recovery_test import load_modules, utilities


def alive(pid):
    result = subprocess.run(['/bin/ps', '-p', str(pid), '-o', 'stat='], capture_output=True, text=True)
    return result.returncode == 0 and result.stdout.strip() and not result.stdout.strip().startswith('Z')


def wait_for(predicate):
    deadline = time.monotonic() + 8
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError('Launch fixture deadline exceeded')
        time.sleep(.02)


class SshLaunchTest(unittest.TestCase):
    def exercise_rollback(self, *, systemd, queued):
        modules = load_modules()
        lifecycle, persistence = modules['lifecycle'], modules['persistence']
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            remote, runtime, hook = root / 'payload', root / 'runtime', root / 'hook'
            remote.mkdir(mode=0o700)
            runtime.mkdir(mode=0o700)
            baseline, updated = b'original fixture\n', b'active SSH fixture\n'
            hook.write_bytes(updated)
            (remote / 'Hitcomp_buffer.sh.pre-ssh').write_bytes(baseline)
            (remote / 'SshService.dll').write_text('fixture payload')
            wrapper_hash = hashlib.sha256(updated).hexdigest()
            (remote / 'wrapper.sha256').write_text(wrapper_hash)
            (root / 'uuid').write_text('00000000-0000-4000-8000-0000000000aa')
            env = utilities(root)
            env['LAUNCH_FIXTURE'] = str(root)
            env['HOLD_SUBMISSION'] = '1' if queued else '0'
            host = root / 'fake-dotnet'
            host.write_text(f'#!{sys.executable}\n' + '''import os,time,json
from pathlib import Path
r=Path(os.environ['LAUNCH_FIXTURE'])
inherited=[]
for fd in range(3,64):
    try:
        if os.fstat(fd).st_ino==(r/'runtime/launch.flock').stat().st_ino: inherited.append(fd)
    except OSError: pass
(r/'inherited').write_text(json.dumps(inherited))
print('managed-stdout', flush=True)
print('managed-stderr', file=__import__('sys').stderr, flush=True)
(r/'entered').write_text(str(os.getpid()))
while not (r/'publish').exists(): time.sleep(.02)
(r/'published').write_text('Startup continued after rollback')
while True: time.sleep(.1)
''')
            host.chmod(0o700)
            # Delayed submission also models an asynchronous systemd job whose
            # initiating launcher has already died. exec preserves child PID.
            submit = root / 'submit'
            submit.write_text(f'#!{sys.executable}\n' + '''import os,sys,time
from pathlib import Path
r=Path(os.environ['LAUNCH_FIXTURE'])
(r/'queued').write_text(str(os.getpid()))
while os.environ['HOLD_SUBMISSION']=='1' and not (r/'release').exists(): time.sleep(.02)
os.execv(sys.argv[1],sys.argv[1:])
''')
            submit.chmod(0o700)
            for name in ('cat', 'ps', 'setsid', 'systemd-run'):
                path = root / 'bin' / name
                path.unlink(missing_ok=True)
                path.write_text(f'#!{sys.executable}\n' + '''import os,re,subprocess,sys
from pathlib import Path
r=Path(os.environ['LAUNCH_FIXTURE']); name=Path(sys.argv[0]).name
def state(pid):
    p=subprocess.run(['/bin/ps','-p',str(pid),'-o','stat='],capture_output=True,text=True)
    return p.stdout.strip() if p.returncode==0 else ''
if name=='cat':
    match=re.fullmatch(r'/proc/([0-9]+)/stat',sys.argv[-1])
    if match:
        pid=int(match[1]); status=state(pid)
        if not status: sys.exit(1)
        # Linux stat field 22 = field 20 after the final closing parenthesis.
        print(str(pid)+' (fixture with ) spaces) '+status[0]+' '+'0 '*18+str(pid*10))
    else: os.execv('/bin/cat',['cat',*sys.argv[1:]])
elif name=='ps':
    if (r/'entered').exists():
        pid=int((r/'entered').read_text()); status=state(pid)
        if status and not status.startswith('Z'):
            print(str(pid)+' /usr/bin/dotnet '+str(r/'payload/SshService.dll'))
elif name=='setsid':
    os.execv(str(r/'submit'),[str(r/'submit'),*sys.argv[1:]])
elif name=='systemd-run':
    args=sys.argv[sys.argv.index('/bin/sh'):]
    # systemd expands ${...} even inside a shell program passed as one argv
    # element. $$ is a literal dollar, not the shell's PID substitution.
    args=[re.sub(r'\\$(\\$|\\{[^}]*\\})',lambda m: '$' if m[1]=='$' else os.environ.get(m[1][1:-1],''),a) for a in args]
    subprocess.Popen([str(r/'submit'),*args],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,close_fds=True)
''')
                path.chmod(0o700)
            spec = replace(modules['ssh_profiles'].DEVICES['s90d'], remote=str(remote), runtime=str(runtime),
                           host_sha256=hashlib.sha256(host.read_bytes()).hexdigest(),
                           baseline_sha256=hashlib.sha256(baseline).hexdigest())
            launch = lifecycle.launch_script(spec, '192.0.2.20', systemd=systemd)
            launch = launch.replace('/opt/usr/share/HitComp/Hitcomp_buffer.sh', str(hook))
            launch = launch.replace('/usr/bin/dotnet', str(host)).replace('/proc/sys/kernel/random/uuid', str(root / 'uuid'))
            worker = subprocess.Popen(['/bin/sh', '-c', launch], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            child = None
            try:
                wait_for((root / ('queued' if queued else 'entered')).exists)
                child = int((root / 'queued').read_text())
                self.assertFalse((runtime / 'service.pid').exists())
                if queued:
                    worker.kill()
                    worker.wait(timeout=3)
                    self.assertFalse((runtime / 'launch.pid').exists())
                else:
                    self.assertEqual((root / 'inherited').read_text(), '[]', 'Service inherited a launch-lock descriptor')
                    self.assertIn('managed-stdout', (remote / 'service.log').read_text())
                    self.assertIn('managed-stderr', (remote / 'service.log').read_text())
                    self.assertEqual((runtime / 'launch.pid').read_text().split(), [str(child), str(child * 10)])
                    ownership = (runtime / 'launch.pid').read_text()
                    (runtime / 'launch.pid').write_text(f'{child} {child * 10 + 1}\n')
                    probe = subprocess.run(['/bin/sh', '-c', lifecycle.process_functions(str(remote), str(runtime), spec.host_sha256) + 'launch_running'], env=env, capture_output=True, timeout=3)
                    self.assertNotEqual(probe.returncode, 0, 'A reused PID with a different start time must not identify the pending child')
                    self.assertTrue(alive(child))
                    (runtime / 'launch.pid').write_text(ownership)
                    # A second submission must not overwrite pending ownership.
                    checked = root / 'duplicate-checked'
                    duplicate = launch.replace('fi\nexec 9>&-\n', f'fi\nexec 9>&-\nprintf checked >{checked}\n')
                    other = subprocess.Popen(['/bin/sh', '-c', duplicate], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    try:
                        wait_for(checked.exists)
                        self.assertEqual(int((root / 'queued').read_text()), child)
                    finally:
                        other.terminate()
                        other.wait(timeout=3)
                manager = object.__new__(persistence.Persistence)
                manager.spec, manager.device = spec, 's90d'
                manager.guards = lambda **kw: 'set -eu\n'
                with patch.object(persistence, 'HOOK', str(hook)):
                    rollback = manager.rollback_script({'wrapper_hash': wrapper_hash})
                result = subprocess.run(['/bin/sh', '-x', '-c', rollback], env=env, capture_output=True, text=True, timeout=20)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(hook.read_bytes(), baseline)
                self.assertFalse(remote.exists())
                self.assertEqual(list(runtime.iterdir()), [runtime / 'launch.flock'])
                (root / 'release').touch()
                (root / 'publish').touch()
                wait_for(lambda: not alive(child))
                self.assertFalse((root / 'published').exists())
                if queued:
                    self.assertFalse((root / 'entered').exists(), 'Disabled hook must reject delayed child before exec')
            finally:
                if child and alive(child):
                    os.kill(child, signal.SIGKILL)
                if worker.poll() is None:
                    worker.terminate()
                worker.wait(timeout=3)

    def test_rollback_stops_child_before_managed_pid_publication(self):
        for systemd in (False, True):
            with self.subTest(systemd=systemd):
                self.exercise_rollback(systemd=systemd, queued=False)

    def test_delayed_child_refuses_after_rollback_and_launcher_sigkill(self):
        for systemd in (False, True):
            with self.subTest(systemd=systemd):
                self.exercise_rollback(systemd=systemd, queued=True)


if __name__ == '__main__':
    unittest.main()
