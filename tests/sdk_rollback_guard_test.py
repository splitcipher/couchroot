"""Execute both generators' rollback guards under a local shell, never on a TV."""
import json
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path

from native_rescue_test import fixture_plan
from tvsetup import native_rescue as rescue
from tvsetup.common import Refused, REPO


class RollbackGuardTests(unittest.TestCase):
    def pair(self):
        rollback = fixture_plan()
        return rescue.plan(rollback["model"], rollback["boot_id"], rollback["code_directory"],
                           rollback["binary_sha256"], rollback["target"], rollback["expected"],
                           tag="e" * 32, delay_seconds=10, rollback=rollback)

    def test_pair_cannot_change_boot_direction_or_identity(self):
        plan = self.pair()
        for key, value in (("boot_id", "00000000-0000-4000-8000-000000000002"),
                           ("expected", "192.0.2.99"), ("tag", plan["tag"]),
                           ("delay_seconds", 20), ("rollback", plan["rollback"])):
            broken = {**plan, "rollback": {**plan["rollback"], key: value}}
            with self.subTest(key=key), self.assertRaises(Refused):
                rescue.commands(broken)
            result = subprocess.run(["node", "-e", "require('./agent/service/native-rescue').validatePlan(JSON.parse(process.argv[1]), 'qn90a')", json.dumps(broken)], cwd=REPO, capture_output=True)
            self.assertNotEqual(result.returncode, 0)

    def test_python_and_js_guards_refuse_expired_fired_missing_and_wrong_peers(self):
        plan = self.pair()
        js = subprocess.check_output(["node", "-e", "process.stdout.write(require('./agent/service/native-rescue').rollbackGuard(JSON.parse(process.argv[1]), 40))", json.dumps(plan)], cwd=REPO, text=True)
        description = "couchroot-native-rescue:" + rescue.sha(json.dumps(plan["rollback"], sort_keys=True).encode())
        base = {"Description": description, "RemainAfterExit": "yes", "ActiveState": "inactive",
                "ExecMainStartTimestampMonotonic": "0", "MainPID": "0",
                "timer": "active", "NextElapseUSecMonotonic": "200000000"}
        cases = [(True, {}), (False, {"NextElapseUSecMonotonic": "139000000"}),
                 (True, {"NextElapseUSecMonotonic": "3h 44min 17.248642s"}),
                 (True, {"NextElapseUSecMonotonic": "2min 20.000001s"}),
                 (False, {"NextElapseUSecMonotonic": "2min 20s"}),
                 (False, {"NextElapseUSecMonotonic": "2min 19.999999s"}),
                 (False, {"NextElapseUSecMonotonic": "4min 4min"}),
                 (False, {"NextElapseUSecMonotonic": "4s 4min"}),
                 (False, {"NextElapseUSecMonotonic": "4min junk"}),
                 (False, {"NextElapseUSecMonotonic": ""}),
                 (False, {"NextElapseUSecMonotonic": "infinity"}),
                 (False, {"Description": "foreign"}), (False, {"Description": ""}),
                 (False, {"ExecMainStartTimestampMonotonic": "123"}),
                 (False, {"MainPID": "1234"}), (False, {"timer": "inactive"})]
        with tempfile.TemporaryDirectory() as temp:
            uptime = Path(temp) / "uptime"
            uptime.write_text("100.0 0.0\n")
            for generator, guard in (("python", rescue.rollback_guard(plan, 40)), ("js", js)):
                for valid, overrides in cases:
                    props = {**base, **overrides}
                    stub = 'systemctl() {\ncase "$3:$4" in\n'
                    for key, value in props.items():
                        if key == "timer":
                            stub += "ActiveState:*.timer) printf '%s\\n' 'ActiveState=" + value + "';;\n"
                        elif key != "ActiveState":
                            stub += key + ":*) printf '%s\\n' '" + key + "=" + value + "';;\n"
                    stub += "ActiveState:*.service) echo ActiveState=" + props["ActiveState"] + ";;\n*) return 1;;\nesac\n}\n"
                    result = subprocess.run(["sh", "-c", "set -eu\n" + stub + guard.replace("/proc/uptime", str(uptime))], capture_output=True)
                    with self.subTest(generator=generator, overrides=overrides):
                        self.assertEqual(result.returncode == 0, valid, result.stderr)

    def test_host_deadline_parser_accepts_systemd_timespans_and_refuses_malformed(self):
        self.assertEqual(rescue.monotonic_usec("3h 44min 17.248642s"), 13457248642)
        self.assertEqual(rescue.monotonic_usec("13457248642"), 13457248642)
        for value in ("infinity", "3h 3h", "1s 3h", "1h junk", "", "-1s"):
            with self.subTest(value=value), self.assertRaises(Refused):
                rescue.monotonic_usec(value)

    def test_both_arm_and_delayed_execution_check_the_peer(self):
        arm = rescue.commands(self.pair())["arm"]
        self.assertEqual(arm.count("deadline=$(systemctl show -p NextElapseUSecMonotonic"), 1)
        self.assertEqual(arm.count("deadline=$$(systemctl show -p NextElapseUSecMonotonic"), 1)
        words = shlex.split(arm)
        delayed = words[words.index("/bin/sh") + 2]
        self.assertIn('$${deadline#NextElapseUSecMonotonic=}', delayed)
        self.assertIn(rescue.rollback_guard(self.pair(), 30), delayed.replace('$$', '$'))


if __name__ == "__main__":
    unittest.main()
