"""SSH transport against a local stand-in for the ssh client. No TV or network access."""
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from tvsetup import ssh_transport  # noqa: E402
from tvsetup.common import Refused, sha  # noqa: E402
from tvsetup.transport import managed_guard  # noqa: E402

# Runs the remote command locally under a fake root, recording each invocation.
FAKE_SSH = '''#!/bin/sh
printf '%s\\n' "$*" >>"$FAKE_LOG"
test ! -e "$FAKE_DIR/unreachable" || exit 255
for last; do :; done
PATH="$FAKE_DIR/bin:$PATH" exec /bin/sh -c "$last"
'''
PROFILE = dict(id='qn90a', host='192.0.2.11', runtime='3.1.3', firmware='T-TEST-1.0', architecture='armv7l',
               model='M', platform='P', host_sha256='a' * 64, launcher_sha256='b' * 64)


class SshTransportTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='ssh-transport-'))
        self.addCleanup(__import__('shutil').rmtree, self.dir, True)
        self.state = self.dir / 'state'; self.state.mkdir(mode=0o700)
        (self.state / 'client_rsa').write_text('key'); (self.state / 'client_rsa').chmod(0o600)
        (self.state / 'known_hosts').write_text('192.0.2.11 ssh-rsa AAAA\n')
        fake = self.dir / 'ssh'; fake.write_text(FAKE_SSH); fake.chmod(0o755)
        (self.dir / 'bin').mkdir(); fake_id = self.dir / 'bin' / 'id'; fake_id.write_text('#!/bin/sh\necho 0\n'); fake_id.chmod(0o755)
        os.environ.update(FAKE_LOG=str(self.dir / 'log'), FAKE_DIR=str(self.dir))
        self.addCleanup(lambda: [os.environ.pop(k, None) for k in ('FAKE_LOG', 'FAKE_DIR')])
        self.program = ssh_transport.SshTransport.program
        ssh_transport.SshTransport.program = str(fake)
        self.addCleanup(setattr, ssh_transport.SshTransport, 'program', self.program)
        # The identity probe and guards read the device; neutralise them for a local shell.
        self.patches = []
        for name, value in (('identity_probe_script', lambda: 'true\n'), ('compare_identity_probe', lambda p, o: []),
                            ('managed_guard', lambda p: 'GUARD=1\n')):
            self.patches.append((name, getattr(ssh_transport, name))); setattr(ssh_transport, name, value)
        self.addCleanup(lambda: [setattr(ssh_transport, n, v) for n, v in self.patches])

    def open(self):
        return ssh_transport.SshTransport(PROFILE, self.dir / 'evidence', self.state)

    def records(self):
        return [json.loads(p.read_text()) for p in sorted((self.dir / 'evidence').glob('*.json'), key=lambda p: p.stat().st_mtime)]

    def test_requires_a_private_identity_and_the_devices_single_pinned_key(self):
        (self.state / 'client_rsa').chmod(0o644)
        with self.assertRaisesRegex(Refused, 'readable'): self.open()
        (self.state / 'client_rsa').chmod(0o600)
        for pins in ('', '192.0.2.99 ssh-rsa AAAA\n', '192.0.2.11 ssh-rsa AAAA\n192.0.2.11 ssh-rsa BBBB\n'):
            (self.state / 'known_hosts').write_text(pins)
            with self.assertRaisesRegex(Refused, 'Pinned host key'): self.open()
        (self.state / 'known_hosts').unlink(); (self.state / 'known_hosts').symlink_to(self.state / 'client_rsa')
        with self.assertRaisesRegex(Refused, 'symlink'): self.open()
        self.assertFalse((self.dir / 'log').exists(), 'contacted the device before validating local state')

    def test_every_invocation_pins_the_host_key_and_disables_fallbacks(self):
        tv = self.open(); tv.sdk('true\n')
        for line in (self.dir / 'log').read_text().splitlines():
            for option in ('-F /dev/null', 'StrictHostKeyChecking=yes', 'UserKnownHostsFile=' + str(self.state / 'known_hosts'),
                           'GlobalKnownHostsFile=/dev/null', 'BatchMode=yes', 'IdentitiesOnly=yes', 'PasswordAuthentication=no', 'root@192.0.2.11'):
                self.assertIn(option, line)

    def test_output_exit_status_and_guard_marker_handling(self):
        tv = self.open()
        self.assertEqual(tv.sdk('printf "a\\nb\\n"; echo hidden >&2\n'), 'a\nb\n')
        self.assertEqual(tv.sdk(ssh_transport.managed_guard(PROFILE) + 'echo body\n'), 'body\n')
        self.assertEqual(tv._execute(ssh_transport.managed_guard(PROFILE) + 'echo post\n', preamble='echo pre\n'), 'pre\npost\n')
        tv.identity_diagnostics = [('dotnet_sha256', 'a' * 64, 'c' * 64)]
        with self.assertRaises(Refused) as post_guard_err:
            tv._execute(ssh_transport.managed_guard(PROFILE) + 'echo line1\nexit 4\n', preamble='prefix=1\n')
        self.assertIsNone(post_guard_err.exception.code)
        self.assertNotIn('TVSETUP_MANAGED_GUARD_OK_', post_guard_err.exception.output)
        self.assertIn('line1', post_guard_err.exception.output)
        # Guard failure during label="read" keeps wrapped.output redacted.
        old_guard = ssh_transport.managed_guard
        ssh_transport.managed_guard = lambda p: 'echo SECRET_READ >&2\nexit 1\n'
        try:
            with self.assertRaises(Refused) as read_guard_err:
                tv.root_reads({'x': 'true'})
            self.assertEqual(read_guard_err.exception.code, 'CR-ID-HASH')
            self.assertEqual(read_guard_err.exception.output, '')
        finally:
            ssh_transport.managed_guard = old_guard
            tv.identity_diagnostics = []
        with self.assertRaisesRegex(Refused, 'exit code 3'): tv.sdk('exit 3\n')
        self.assertEqual(self.records()[-1]['exit_code'], 3)
        self.assertEqual(tv.root('echo "$GUARD"\n'), '1\n')
        with self.assertRaises(Refused): tv.root('false\necho unreachable\n')

    def test_lost_connection_and_timeout_report_unknown_outcome_without_retry(self):
        tv = self.open(); before = len((self.dir / 'log').read_text().splitlines())
        (self.dir / 'unreachable').touch()
        with self.assertRaisesRegex(Refused, 'outcome unknown'): tv.sdk('true\n')
        (self.dir / 'unreachable').unlink()
        with self.assertRaisesRegex(Refused, 'timed out; outcome unknown'): tv._execute('sleep 5\n', timeout=0.5)
        self.assertEqual(len((self.dir / 'log').read_text().splitlines()), before + 2)
        self.assertEqual(self.records()[-1]['state'], 'timed-out')

    def test_privileged_reads_return_exact_text_per_query(self):
        tv = self.open()
        result = tv.root_reads({'a': 'printf "x\\ny"', 'b': 'printf \'"quoted" \\\\ \'; echo err >&2', 'empty': 'true'})
        self.assertEqual(result, {'a': 'x\ny', 'b': '"quoted" \\ ', 'empty': ''})
        with self.assertRaisesRegex(Refused, 'Invalid'): tv.root_reads({'bad-name': 'true'})

    def test_privileged_reads_keep_pairing_credentials_out_of_results_and_evidence(self):
        tv = self.open(); secret = 'SECRET-TOKEN-VALUE'
        private = self.dir / 'pairing.json'; private.write_text(json.dumps({'token': secret}))
        result = tv.root_reads({'pairing_config': 'cat ' + str(private), 'other': 'echo plain'})
        self.assertEqual(result['other'], 'plain\n')
        self.assertNotIn(secret, json.dumps(result))
        evidence = ''.join(p.read_text() for p in (self.dir / 'evidence').glob('*.json'))
        self.assertNotIn(secret, evidence); self.assertNotIn(secret.encode().hex(), evidence)
        self.assertEqual(tv.root_reads({'pairing_config': 'true'})['pairing_config'], None)

    def test_push_is_exact_never_overwrites_and_leaves_no_partial_file(self):
        tv = self.open(); source = self.dir / 'payload'; data = bytes(range(256)) * 300; source.write_bytes(data)
        target = self.dir / 'remote' / 'file'; target.parent.mkdir()
        tv.push(source, target)
        self.assertEqual(target.read_bytes(), data); self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        self.assertEqual(self.records()[-2]['request']['input_sha256'], sha(data))
        self.assertNotIn('script', self.records()[-2]['request'])
        with self.assertRaisesRegex(Refused, 'Upload refused'): tv.push(source, target)
        self.assertEqual([p.name for p in target.parent.iterdir()], ['file'])
        with self.assertRaisesRegex(Refused, 'absolute'): tv.push(source, 'relative')

    def test_corrupted_upload_is_removed_not_published(self):
        tv = self.open(); source = self.dir / 'payload'; source.write_bytes(b'expected')
        cat = self.dir / 'bin' / 'cat'; cat.write_text('#!/bin/sh\nprintf corrupted\n'); cat.chmod(0o755)
        target = self.dir / 'remote' / 'file'; target.parent.mkdir()
        with self.assertRaises(Refused): tv.push(source, target)
        self.assertEqual(list(target.parent.iterdir()), [])

    def test_only_signed_package_types_are_installed(self):
        tv = self.open(); other = self.dir / 'thing.zip'; other.write_bytes(b'x')
        with self.assertRaisesRegex(Refused, 'WGT or TPK'): tv.install_local(other)

    def test_cleanup_and_s90d_namespace_requests_are_refused_here(self):
        tv = self.open()
        with self.assertRaises(Refused): tv.root('true\n', cleanup_index=0)
        with self.assertRaisesRegex(Refused, 'S90D-only'): tv.root('true\n', namespace=True)

    def test_connect_selects_ssh_only_when_configured(self):
        os.environ[ssh_transport.ENV] = str(self.state); self.addCleanup(os.environ.pop, ssh_transport.ENV, None)
        self.assertIsInstance(ssh_transport.connect(PROFILE, self.dir / 'evidence2'), ssh_transport.SshTransport)

    def test_launch_hub_and_foreground_app_run_through_ssh_transport(self):
        sr = self.dir / 'bin' / 'systemd-run'
        sr.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >"$FAKE_DIR/sr.args"\n')
        sr.chmod(0o755)
        vc = self.dir / 'bin' / 'vconftool'
        vc.write_text('#!/bin/sh\necho "memory/appfw/current_fullscreen_appid, value = MiniHub001.Hub (String)"\n')
        vc.chmod(0o755)
        tv = self.open()
        tv.launch_hub()
        args = (self.dir / 'sr.args').read_text()
        self.assertIn('-p User=5001', args)
        self.assertIn('/usr/bin/app_launcher -s MiniHub001.Hub', args)
        self.assertEqual(tv.foreground_app(timeout=5), 'MiniHub001.Hub')
        vc.write_text('#!/bin/sh\necho "memory/appfw/current_fullscreen_appid, value =  (String)"\n')
        self.assertEqual(tv.foreground_app(timeout=5), '')
        tv.profile = {**PROFILE, 'id': 's90d'}
        with self.assertRaisesRegex(Refused, 'QN90A-only'):
            tv.launch_hub()


if __name__ == '__main__':
    unittest.main()
