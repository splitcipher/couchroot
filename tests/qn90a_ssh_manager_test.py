"""Manager submission errors and authenticated readiness are separate outcomes."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from qn90a_ssh_recovery_test import load_modules


class SshManagerTest(unittest.TestCase):
    def fixture(self):
        modules = load_modules()
        persistence = modules['persistence']
        manager = object.__new__(persistence.Persistence)
        manager.spec = modules['ssh_profiles'].DEVICES['s90d']
        manager.profile = {'host': '192.0.2.20'}
        manager.require_remote = Mock()
        manager.ledger = Mock(return_value={'wrapper_hash': 'a' * 64, 'artifacts': {}})
        manager.guards = Mock(return_value='set -eu\n')
        transport = Mock()
        manager.transport = Mock()
        manager.transport.return_value.__enter__ = Mock(return_value=transport)
        manager.transport.return_value.__exit__ = Mock(return_value=False)
        manager.ssh, manager.save = Mock(), Mock()
        return modules, manager, transport

    def test_submission_failure_never_probes_or_advances_state(self):
        modules, manager, transport = self.fixture()
        transport.root.side_effect = modules['persistence'].Refused('guard or unit submission refused')
        with self.assertRaisesRegex(modules['persistence'].Refused, 'submission refused'):
            manager.start()
        manager.ssh.assert_not_called()
        manager.save.assert_not_called()

    def test_submitted_unit_is_not_running_until_authenticated_marker_matches(self):
        _, manager, transport = self.fixture()
        manager.ssh.side_effect = [
            SimpleNamespace(returncode=255, stdout=''),
            SimpleNamespace(returncode=0, stdout='0\nwrong-marker'),
            SimpleNamespace(returncode=0, stdout='0\nready'),
        ]
        with patch('time.sleep'):
            manager.start()
        transport.root.assert_called_once()
        self.assertEqual(manager.ssh.call_count, 3)
        manager.save.assert_called_once_with(phase='running')

    def test_successful_submission_without_readiness_has_bounded_failure(self):
        modules, manager, transport = self.fixture()
        manager.ssh.return_value = SimpleNamespace(returncode=0, stdout='0\nwrong-marker')
        with patch('time.monotonic', side_effect=[0, 0, 0, 136]), patch('time.sleep'):
            with self.assertRaisesRegex(modules['persistence'].Refused, 'readiness deadline exceeded'):
                manager.start()
        transport.root.assert_called_once()
        manager.ssh.assert_called_once()
        manager.save.assert_not_called()

    def test_direct_child_cannot_use_submission_only_mode(self):
        modules = load_modules()
        with self.assertRaisesRegex(ValueError, 'systemd descriptor isolation'):
            modules['lifecycle'].launch_script(modules['ssh_profiles'].DEVICES['s90d'],
                                               '192.0.2.20', 'a' * 64, wait_ready=False)
