"""Device separation and offline preparation must fail before any remote I/O."""
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from qn90a_ssh_recovery_test import CODE, load_modules


def profile(modules, device, **changes):
    return {
        'id': device, 'host': '192.0.2.10' if device == 'qn90a' else '192.0.2.20',
        'device_id': device + '-fixture-identity', 'architecture': 'armv7l',
        'runtime': '3.1.3' if device == 'qn90a' else '6.0.9',
        'firmware': device + '-fixture-firmware', 'host_sha256': modules['ssh_profiles'].DEVICES[device].host_sha256,
        **changes,
    }


class SshProfilesTest(unittest.TestCase):
    def test_required_selection_and_reuse_refused_before_remote_io(self):
        modules = load_modules()
        manage = modules['manage']
        for changed in ('device', 'physical-identity', 'address', 'ledger'):
            with self.subTest(changed=changed), tempfile.TemporaryDirectory() as directory:
                selected = profile(modules, 'qn90a')
                with patch.object(manage, 'load_site', return_value={}), patch.object(manage, 'configured_profile', return_value=selected) as select, patch.object(manage, 'Transport') as transport:
                    manager = manage.Manager(directory, device='qn90a')
                    manager.save(phase='fixture')
                    select.assert_called_with('qn90a', {})
                    before = {p.name: p.read_bytes() for p in Path(directory).iterdir()}
                    if changed == 'device':
                        requested = 's90d'
                        select.return_value = profile(modules, 's90d')
                    else:
                        requested = 'qn90a'
                        select.return_value = dict(selected)
                        if changed == 'physical-identity':
                            select.return_value['device_id'] = 'other-tv'
                        elif changed == 'address':
                            select.return_value['host'] = '192.0.2.30'
                        else:
                            data = json.loads(manager.ledger_path.read_text())
                            data['target']['device'] = 's90d'
                            manager.ledger_path.write_text(json.dumps(data))
                    with self.assertRaises(manage.Refused):
                        manage.Manager(directory, device=requested)
                    transport.assert_not_called()
                    self.assertEqual((Path(directory) / 'target.json').read_bytes(), before['target.json'])
                    self.assertFalse((Path(directory) / 'client_rsa').exists())
        result = subprocess.run([sys.executable, str(CODE / 'manage.py'), 'prepare', '--state', '/not-used'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn('--device', result.stderr)

    def test_legacy_state_is_never_adopted_or_modified(self):
        modules = load_modules()
        manage = modules['manage']
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            (state / 'ledger.json').write_text('{"remote":"/opt/couchroot-ssh"}')
            (state / 'client_rsa').write_text('fixture identity; not a real key')
            before = {p.name: p.read_bytes() for p in state.iterdir()}
            with patch.object(manage, 'load_site', return_value={}), patch.object(manage, 'configured_profile', return_value=profile(modules, 's90d')), patch.object(manage, 'Transport') as transport:
                with self.assertRaisesRegex(manage.Refused, 'legacy'):
                    manage.Manager(state, device='s90d')
                transport.assert_not_called()
            self.assertEqual({p.name: p.read_bytes() for p in state.iterdir()}, before)

    def test_live_manager_target_changes_are_refused_before_io(self):
        modules = load_modules()
        manage = modules['manage']
        for change in ('address', 'profile', 'device'):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as directory, patch.object(manage, 'load_site', return_value={}), patch.object(manage, 'configured_profile', return_value=profile(modules, 'qn90a')), patch.object(manage, 'Transport') as transport, patch.object(manage.subprocess, 'run') as command:
                manager = manage.Manager(directory, device='qn90a')
                if change == 'address':
                    manager.profile['host'] = '192.0.2.99'
                elif change == 'profile':
                    manager.spec = modules['ssh_profiles'].DEVICES['s90d']
                else:
                    manager.device = 's90d'
                for action in (lambda: manager.transport('changed'), manager.ssh, manager.ensure_keys, manager.prepare):
                    with self.assertRaises(manage.Refused):
                        action()
                transport.assert_not_called()
                command.assert_not_called()

    def test_s90d_every_remote_entry_point_is_disabled(self):
        modules = load_modules()
        manage, persistence = modules['manage'], modules['persistence']
        with tempfile.TemporaryDirectory() as directory, patch.object(manage, 'load_site', return_value={}), patch.object(manage, 'configured_profile', return_value=profile(modules, 's90d')), patch.object(manage, 'Transport') as transport, patch.object(manage.subprocess, 'run') as command:
            manager = persistence.Persistence(directory, device='s90d')
            for action in (manager.install, manager.start, manager.rollback, manager.status, manager.test, manager.ssh, manager.ensure_keys, lambda: manager.transport('attempt')):
                with self.subTest(action=action), self.assertRaisesRegex(manage.Refused, 'preparation-only'):
                    action()
            transport.assert_not_called()
            command.assert_not_called()
            self.assertFalse(manager.identity.exists())

    def test_prepare_refuses_deployment_state_without_changing_any_bytes(self):
        modules = load_modules()
        manage = modules['manage']
        for phase in ('installing', 'installed', 'running', 'tested', 'rolled-back', 'prepared-offline'):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as directory, patch.object(manage, 'load_site', return_value={}), patch.object(manage, 'configured_profile', return_value=profile(modules, 'qn90a')), patch.object(manage, 'Transport') as transport:
                manager = modules['persistence'].Persistence(directory, device='qn90a')
                manager.save(phase=phase, wrapper_hash='1' * 64, artifacts={'SshService.dll': '2' * 64}, host_public='fixture-public-only')
                manager.identity.write_text('fixture identity; not a real key')
                before = {p.name: p.read_bytes() for p in manager.state.iterdir()}
                manager.build = Mock(side_effect=AssertionError('Preparation must refuse before building'))
                with self.assertRaisesRegex(manage.Refused, 'fresh state'):
                    manager.prepare()
                self.assertEqual({p.name: p.read_bytes() for p in manager.state.iterdir()}, before)
                manager.build.assert_not_called()
                transport.assert_not_called()

    def test_offline_bundle_preserves_s90d_baseline_and_has_no_qn90a_chain(self):
        modules = load_modules()
        manage, persistence = modules['manage'], modules['persistence']
        baseline = b'#!/bin/sh\nprintf original-fixture\nexit 7\n'
        selected = replace(modules['ssh_profiles'].DEVICES['s90d'], baseline_sha256=hashlib.sha256(baseline).hexdigest())
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            original = root / 'captured.sh'
            original.write_bytes(baseline)
            build = root / 'build'
            build.mkdir()
            for name in manage.ARTIFACTS:
                (build / name).write_bytes(('fixture '+name).encode())
            artifacts = {name: manage.digest(build / name) for name in manage.ARTIFACTS}
            with patch.dict(sys.modules, modules), patch.dict(manage.DEVICES, {'s90d': selected}), patch.object(manage, 'BUILD', build), patch.object(manage, 'load_site', return_value={}), patch.object(manage, 'configured_profile', return_value=profile(modules, 's90d')), patch.object(manage, 'Transport') as transport, patch.object(manage.subprocess, 'run') as command:
                manager = persistence.Persistence(root / 'state', device='s90d')
                manager.build = Mock(return_value=artifacts)
                wrong = root / 'wrong'
                wrong.write_text('not the captured baseline')
                with self.assertRaises(manage.Refused):
                    manager.prepare(wrong)
                manager.build.assert_not_called()
                manager.prepare(original)
                candidate = manager.state / 'candidate'
                self.assertEqual((candidate / 'Hitcomp_buffer.sh.baseline').read_bytes(), baseline)
                wrapper = (candidate / 'Hitcomp_buffer.sh.new').read_text()
                self.assertIn(selected.retained_original, wrapper)
                self.assertNotIn(selected.backup, wrapper)
                self.assertNotIn('couchroot-hitcomp-agent', wrapper)
                self.assertNotIn('Dlog_buffer', wrapper)
                plan = json.loads((candidate / 'plan.json').read_text())
                self.assertEqual(plan['target']['device'], 's90d')
                self.assertEqual(plan['retained_original'], selected.retained_original)
                self.assertFalse(plan['remote_actions_enabled'])
                self.assertEqual(plan['artifacts'], artifacts)
                self.assertFalse(manager.identity.exists())
                transport.assert_not_called()
                command.assert_not_called()
                self.assertNotIn('couchroot-hitcomp-agent', manager.guards())
                self.assertNotIn('Dlog_buffer', manager.guards())
                self.assertIn(selected.host_sha256, manager.guards())
                with self.assertRaises(manage.Refused):
                    manager.prepare(original)
            # Syntax and original-script exit status through a real host AWK.
            # The test worker fails its vendor-host guard before doing anything;
            # the original-script fixture must still run immediately and return 7.
            remote = root / 'payload'
            remote.mkdir()
            retained = Path(selected.retained_original.replace(selected.remote, str(remote)))
            retained.write_bytes(baseline)
            retained.chmod(0o700)
            wrapper = wrapper.replace(selected.remote, str(remote)).replace(selected.runtime, str(root / 'run'))
            awkscript = root / 'wrapper.awk'
            awkscript.write_text(wrapper)
            result = subprocess.run([shutil.which('awk'), '-f', str(awkscript)], capture_output=True, timeout=5)
            self.assertEqual(result.returncode, 7, result.stderr)
            self.assertEqual(result.stdout, b'original-fixture')

    def test_qn90a_wrapper_keeps_agent_and_original_and_closes_launch_descriptor(self):
        modules = load_modules()
        manager = object.__new__(modules['persistence'].Persistence)
        manager.device = 'qn90a'
        manager.spec = modules['ssh_profiles'].DEVICES['qn90a']
        manager.profile = profile(modules, 'qn90a')
        wrapper = manager.wrapper()
        self.assertIn('/opt/couchroot-hitcomp-agent/agent.awk', wrapper)
        self.assertIn('/opt/couchroot-hitcomp-agent/Hitcomp_buffer.sh.orig', wrapper)
        self.assertIn('exit status', wrapper)
        launch = modules['lifecycle'].launch_script(manager.spec, manager.profile['host'])
        self.assertIn('9>&- </dev/null', launch)
        self.assertIn('exec 9>&-', launch)
        self.assertIn('service.ready', launch)
        subprocess.run(['/bin/sh', '-n'], input=launch, text=True, check=True)


if __name__ == '__main__':
    unittest.main()
