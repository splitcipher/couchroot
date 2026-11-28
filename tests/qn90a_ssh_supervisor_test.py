"""Restart supervisor and its hook, run for real against stand-in programs. No TV access."""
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
import supervisor  # noqa: E402
import ssh_profiles  # noqa: E402
from tvsetup import early_hook  # noqa: E402

FAKES = {
    'sha256sum': '#!/bin/sh\nshasum -a 256 "$@"\n',
    'stat': '#!/bin/sh\necho 700:0:0\n',
    'chsmack': '#!/bin/sh\nexit 0\n',
    'flock': '#!/bin/sh\nmkdir "$WORK/held" 2>/dev/null\n',
    'sleep': '#!/bin/sh\necho "$1" >>"$WORK/sleeps"\n',
    # Each start consumes one line of the plan: an exit status, or "run" to stay up.
    'dotnet': '#!/bin/sh\necho "$*" >>"$WORK/starts"\nn=$(wc -l <"$WORK/starts" | tr -d " ")\n'
              'code=$(sed -n "${n}p" "$WORK/plan")\ntest -n "$code" || code=0\n'
              'if test "$code" = run; then while test ! -e "$WORK/release"; do /bin/sleep 0.05; done; exit 0; fi\nexit "$code"\n',
}


class SupervisorTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='ssh-supervisor-'))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.bin = self.dir / 'bin'
        self.bin.mkdir()
        for name, text in FAKES.items():
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)
        self.remote = self.dir / 'remote'
        self.remote.mkdir()
        self.runtime = self.dir / 'run'
        self.runtime.mkdir()
        (self.remote / 'SshService.dll').write_bytes(b'service')
        self.uptime = self.dir / 'uptime'
        self.uptime.write_text('100.0 0\n')
        self.env = dict(os.environ, WORK=str(self.dir))
        self.host_digest = early_hook.digest((self.bin / 'dotnet').read_bytes())

    def script(self, service=b'service'):
        return supervisor.render_supervisor('192.0.2.11', early_hook.digest(service), dict(
            remote=self.remote, runtime=self.runtime, dotnet=self.bin / 'dotnet', flock='flock', uptime=self.uptime,
            host_sha256=self.host_digest, path=str(self.bin) + ':/usr/bin:/bin'))

    def run_supervisor(self, plan, **kwargs):
        (self.dir / 'plan').write_text('\n'.join(map(str, plan)) + '\n')
        return subprocess.run(['/bin/sh'], input=self.script(**kwargs), text=True, env=self.env,
                              capture_output=True, timeout=30)

    def starts(self):
        path = self.dir / 'starts'
        return path.read_text().splitlines() if path.exists() else []

    def reset(self):
        for name in ('starts', 'sleeps'):
            (self.dir / name).unlink(missing_ok=True)
        if (self.dir / 'held').exists():
            (self.dir / 'held').rmdir()

    def log(self):
        return (self.remote / 'service.log').read_text()

    def test_restarts_faults_and_stops_on_orderly_or_configuration_exit(self):
        self.assertEqual(self.run_supervisor([70, 137, 1, 0]).returncode, 0)
        self.assertEqual(len(self.starts()), 4)
        self.assertIn('--bind 192.0.2.11 --port 22', self.starts()[0])
        self.assertIn('--pid-file ' + str(self.runtime / 'service.pid'), self.starts()[0])
        self.assertIn('orderly shutdown', self.log())
        self.reset()
        self.run_supervisor([70, 64, 0])
        self.assertEqual(len(self.starts()), 2)
        self.assertIn('not restarting', self.log())

    def test_backoff_grows_while_failing_quickly(self):
        self.run_supervisor([70, 70, 70, 70, 70, 70, 0])
        self.assertEqual((self.dir / 'sleeps').read_text().split(), ['2', '5', '15', '60', '60', '60'])

    def test_stop_flag_ends_supervision_without_another_start(self):
        (self.runtime / 'stop').touch()
        self.run_supervisor([70, 70])
        self.assertEqual(self.starts(), [])
        (self.runtime / 'stop').unlink()
        self.reset()
        (self.bin / 'sleep').write_text('#!/bin/sh\n: >"%s"\n' % (self.runtime / 'stop'))
        self.run_supervisor([70, 70, 70])
        self.assertEqual(len(self.starts()), 1)

    def test_changed_payload_or_runtime_is_never_started(self):
        self.assertEqual(self.run_supervisor([0], service=b'other build').returncode, 1)
        self.assertEqual(self.starts(), [])
        self.assertIn('service payload changed', self.log())
        self.reset()
        self.host_digest = '0' * 64
        self.assertEqual(self.run_supervisor([0]).returncode, 1)
        self.assertEqual(self.starts(), [])

    def test_second_supervisor_exits_while_the_first_holds_the_lock(self):
        (self.dir / 'plan').write_text('run\n')
        first = subprocess.Popen(['/bin/sh'], stdin=subprocess.PIPE, text=True, env=self.env)
        first.stdin.write(self.script())
        first.stdin.close()
        deadline = time.monotonic() + 5
        while not self.starts() and time.monotonic() < deadline:
            time.sleep(0.05)
        second = subprocess.run(['/bin/sh'], input=self.script(), text=True, env=self.env, timeout=10)
        self.assertEqual((second.returncode, len(self.starts())), (0, 1))
        (self.dir / 'release').touch()
        self.assertEqual(first.wait(timeout=10), 0)

    def test_symlinked_runtime_directory_is_refused(self):
        self.runtime.rmdir()
        self.runtime.symlink_to(self.remote)
        self.assertEqual(self.run_supervisor([0]).returncode, 1)
        self.assertEqual(self.starts(), [])

    def test_hook_keeps_agent_and_original_and_starts_only_verified_supervisor(self):
        script = self.remote / 'supervise.sh'
        script.write_text(self.script())
        original = self.dir / 'original'
        original.write_text('#!/bin/sh\nexit 6\n')
        original.chmod(0o755)
        (self.dir / 'plan').write_text('0\n')
        for digest, expected in ((early_hook.digest(script.read_bytes()), 1), ('0' * 64, 0)):
            with self.subTest(digest=digest):
                self.reset()
                (self.dir / 'agent').unlink(missing_ok=True)
                hook = self.dir / ('hook-' + digest[:8])
                hook.write_text(
                    supervisor.render_hook(digest, str(script), 'touch ' + str(self.dir / 'agent'), str(original))
                    .replace('sha256sum', str(self.bin / 'sha256sum')))
                hook.chmod(0o755)
                self.assertEqual(subprocess.run([str(hook)], env=self.env, timeout=10).returncode, 6)
                time.sleep(1.5)
                self.assertTrue((self.dir / 'agent').exists())
                self.assertEqual(len(self.starts()), expected)

    def test_upgrade_and_rollback_scripts_are_guarded_and_ordered(self):
        publish, switch, facts = supervisor.upgrade_scripts('192.0.2.11', 'a' * 64, 'b' * 64, b'new build')
        restore, rollback = supervisor.rollback_scripts('192.0.2.11', facts)
        for text in (publish, switch, restore, rollback):
            subprocess.run(['/bin/sh', '-n'], input=text, text=True, check=True)
        self.assertLess(publish.index('a' * 64), publish.index('cp -p'))
        self.assertLess(publish.index('.pre-supervisor'), publish.index('mv -f'))
        for _, digest in ssh_profiles.DEVICES['qn90a'].preserved:
            self.assertIn(digest, publish)
        self.assertIn(facts['service_sha256'], publish)
        self.assertIn(facts['hook_sha256'], switch)
        self.assertLess(switch.index('stop_service\n'), switch.index('systemd-run'))
        self.assertIn('$$(sha256sum', switch)
        # Restoring never stops anything or deletes the kept copies; hook first.
        for forbidden in ('stop_service', 'kill ', 'systemctl', 'rm -f /opt/couchroot-ssh/SshService.dll.pre'):
            self.assertNotIn(forbidden, restore)
        self.assertLess(restore.index('Hitcomp_buffer.sh.couchroot-new'), restore.index('SshService.dll.couchroot-new'))
        self.assertNotIn('.pre-supervisor', rollback)
        self.assertLess(rollback.index('/stop'), rollback.index('stop_supervisor\n'))
        self.assertLess(rollback.index('stop_supervisor\n'), rollback.index('stop_service\n'))
        self.assertLess(rollback.index('stop_service\n'), rollback.index('rm -f'))
        self.assertLess(rollback.index('rm -f'), rollback.index('systemd-run'))
        self.assertIn('a' * 64, rollback)
        self.assertIn('b' * 64, rollback)

    def test_process_helpers_find_and_stop_real_processes(self):
        """The stop helpers against real local processes, with a stand-in /proc."""
        proc = self.dir / 'proc'
        service_path = supervisor.SERVICE
        lock_file = supervisor.SPEC.runtime + '/supervisor.lock'
        children = [subprocess.Popen(['/bin/sh', '-c', 'exec sleep 30']) for _ in range(3)]
        self.addCleanup(lambda: [c.kill() for c in children if c.poll() is None])
        roles = {children[0].pid: ('service', None), children[1].pid: ('other', None), children[2].pid: ('supervisor', lock_file)}
        for pid, (role, lock_target) in roles.items():
            (proc / str(pid) / 'fd').mkdir(parents=True)
            args = ['/usr/bin/dotnet', service_path if role == 'service' else service_path + '.pre-supervisor']
            (proc / str(pid) / 'cmdline').write_bytes(b'\0'.join(a.encode() for a in args) + b'\0')
            if lock_target:
                (proc / str(pid) / 'fd' / '8').symlink_to(lock_target)
        reaper = self.dir / 'reap.sh'
        # A stand-in /proc is static: drop an entry once its process has exited
        # (it stays a zombie until this test collects it).
        functions = supervisor.service_functions().replace('/proc/', str(proc) + '/')
        script = functions + (
            'reap() { for d in %s/[0-9]*; do p=${d##*/}; case "$(ps -o stat= -p "$p" 2>/dev/null)" in ""|Z*) rm -r "$d";; esac; done; }\n' % proc
            + 'test "$(service_pids)" = %d || exit 11\n' % children[0].pid
            + 'stop_supervisor & sleep 0.5; reap; wait $! || exit 12\n'
            + 'for pid in $(service_pids); do kill -TERM "$pid"; done; sleep 0.5; reap\n'
            + 'stop_service || exit 13\n')
        reaper.write_text(script)
        result = subprocess.run(['/bin/sh', str(reaper)], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        deadline = time.monotonic() + 3
        while children[0].poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertIsNotNone(children[0].poll(), 'service was not stopped')
        self.assertIsNotNone(children[2].wait(timeout=3), 'supervisor was not stopped')
        self.assertIsNone(children[1].poll(), 'a process with a similar command line was stopped')

if __name__ == '__main__':
    unittest.main()
