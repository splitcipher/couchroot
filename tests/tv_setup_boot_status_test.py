"""Current-boot relay evidence is not physical or automatically autonomous proof."""
import json
import unittest
from tvsetup.cli import verification
from tvsetup.config import profile


class BootStatusTests(unittest.TestCase):
    def setUp(self):
        self.state = {'boot': 'current', 'boot_status': '', 'uptime': 30,
                      'telemetry_status': '{}', 'preferences': {'enabled': False}}
        self.valid = dict(schema=2, boot='current', outcome='framework-foreground-stable-physical-unknown',
                          foreground='MiniHub001.Hub', stable=2, bootUptime=10, elapsed=3,
                          sendPossible=True, physical_ready='unknown')

    def read(self, status):
        self.state['boot_status'] = json.dumps(status)
        return verification(profile('qn90a'), self.state)['startup']

    def test_current_schema_two_reports_framework_not_physical_proof(self):
        result = self.read(self.valid)
        self.assertIn('stable Hub framework foreground', result)
        self.assertIn('physical presentation/input remain unknown', result)
        self.assertIn('delivery', result)

    def test_already_foreground_does_not_establish_autonomous_launch(self):
        result = self.read({**self.valid, 'sendPossible': False})
        self.assertIn('autonomous launch not established', result)
        self.assertIn('physical presentation/input unknown', result)

    def test_stale_or_incomplete_records_do_not_establish_startup(self):
        changes = [dict(boot='old'), dict(stable=1), dict(stable=True),
                   dict(foreground='org.tizen.tv-viewer'), dict(physical_ready='yes'),
                   dict(bootUptime=120), dict(elapsed=-1), dict(elapsed=float('nan')),
                   dict(outcome='deadline-launch-uncertain'), dict(sendPossible='true')]
        for change in changes:
            with self.subTest(change=change):
                self.assertIn('not established', self.read({**self.valid, **change}))

    def test_legacy_record_still_requires_accepted_current_boot(self):
        old = dict(boot='current', accepted=True, outcome='foreground-confirmed', entered=10)
        self.assertIn('independently confirmed', self.read(old))
        self.assertIn('not established', self.read({**old, 'accepted': False}))

    def test_non_object_is_not_evidence(self):
        self.assertIn('not established', self.read([]))


if __name__ == '__main__':
    unittest.main()
