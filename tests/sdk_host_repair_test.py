"""SDK-host transaction behavior with fake transports; no physical-device proof."""

from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from tvsetup.common import read_json
from tvsetup.config import profile
from tvsetup.sdk_host_repair import Repair, ROLLBACK_DELAY, SWITCH_DELAY

BOOT = "00000000-0000-4000-8000-000000000001"
HELPER = "/opt/couchroot-native-recovery/" + "a" * 32 + "/code/sdk-host-recovery"
WORKER = "d" * 64


class Clock:
    def __init__(self):
        self.now = 1000.0

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += max(0, seconds)


class Agent:
    def __init__(self, clock, *, acquire=True, timer="active"):
        self.clock, self.acquire, self.timer = clock, acquire, timer
        self.enabled = True
        self.operation = None
        self.switch_at = self.rollback_at = None
        self.native_calls = []
        self.routes = []
        self.fail_retire = False
        self.retire_after_lost = True
        self.outage_until = 0
        self.fail_disable = False
        self.lose_switch = False
        self.refuse_switch = False
        self.failed_switch = False
        self.settled_switch = False
        self.lose_settle = False
        self.settle_calls = 0
        self.lose_rollback = False
        self.units = {}
        self.unit_descriptions = {}

    def status(self):
        switched = self.switch_at is not None and self.clock.now >= self.switch_at
        ready = (
            self.enabled
            and switched
            and self.acquire
            and not self.failed_switch
            and self.clock.now >= self.outage_until
            and (self.rollback_at is None or self.clock.now < self.rollback_at)
        )
        return dict(
            device="qn90a",
            boot_id=BOOT,
            enabled=self.enabled,
            connected=ready,
            worker_ready=ready,
            identity={"uid": 0, "pid": 1234} if ready else None,
            admission_held=False,
            phase="ready" if ready else "selection-required",
            in_flight_requests=0,
            selected_implementation="native-prototype",
        )

    def __call__(self, credentials, method, route, body=None, **kw):
        self.routes.append((method, route))
        assert route not in ("/v1/exec", "/v1/op"), "public shell must stay unused"
        if (method, route) == ("GET", "/v1/status"):
            return self.status()
        if (method, route) == ("GET", "/v1/native/status"):
            return dict(operation=self.operation, durable={"action": "none"})
        if route == "/v1/native/upgrade?target=previous":
            return {"from": {"worker_sha256": WORKER}}
        if (method, route) == ("POST", "/v1/disable"):
            self.enabled = False
            if self.fail_disable:
                self.fail_disable = False
                raise TimeoutError("lost disable reply")
            return {"enabled": False}
        if (method, route) == ("POST", "/v1/enable"):
            self.enabled = True
            return {"enabled": True}
        if (method, route) == ("POST", "/v1/native/sdk-host"):
            self.native_calls.append(body)
            kind = "native.sdk-host-" + body["action"]
            self.operation = dict(id=body["id"], kind=kind, state="submitted")
            if body["action"] == "retire" and self.fail_retire:
                self.fail_retire = False
                self.operation["state"] = "unknown"
                if self.retire_after_lost:
                    self.timer = "inactive"
                raise TimeoutError("lost finalization reply")
            if body["action"] == "inspect":
                output = (
                    "NATIVE_RESCUE_INSPECTED\nActiveState="
                    + self.timer
                    + "\nNextElapseUSecMonotonic="
                    + ("1234" if self.timer == "active" else "infinity")
                    + "\nActiveState=inactive\nResult=\nExecMainStatus=0"
                    + "\nExecMainStartTimestampMonotonic=0\nMainPID=0\n"
                )
                result = {
                    "action": "inspect",
                    "tag": body["plan"]["tag"],
                    "output": output,
                }
            else:
                self.timer = "inactive"
                result = {"action": "retire", "tag": body["plan"]["tag"]}
            self.operation.update(state="completed", result=result)
            return {"id": body["id"], "state": "submitted"}
        raise AssertionError((method, route, body))


class Transport:
    def __init__(self, profile_value, evidence, *, agent, clock):
        self.agent, self.clock = agent, clock
        self.callback = "192.0.2.75"
        self.evidence = Path(evidence)

    def sdk(self, script, timeout=30):
        if script.startswith("systemctl show"):
            return (
                "Result=success\nExecMainStatus=0\nExecMainStartTimestampMonotonic=123\n"
                "NextElapseUSecMonotonic=infinity\n"
            )
        return "db/sdk/develop/ip, value = 192.0.2.75 (String)\n"

    def root(self, script, *args, **kw):
        if 'NATIVE_RESCUE_SETTLED_FAILED' in script:
            self.agent.settle_calls += 1
            self.agent.settled_switch = True
            if self.agent.lose_settle:
                raise TimeoutError('lost settlement reply')
            return 'NATIVE_RESCUE_SETTLED_FAILED\n'
        if (
            script.startswith('set -eu\ntest "$(cat /proc/sys/kernel/random/boot_id)"')
            and "sha256sum /opt/couchroot-native-recovery/" in script
        ):
            return "b" * 64 + "  " + HELPER + "\n"
        if "--on-active=" in script:
            tag = re.search(
                r"--unit=couchroot-native-rescue-([a-f0-9]{32})", script
            ).group(1)
            description = re.search(
                r"--description=couchroot-native-rescue:([a-f0-9]{64})", script
            ).group(1)
            kind = "rollback" if "--on-active=120s" in script else "switch"
            if kind == "switch" and self.agent.refuse_switch:
                raise TimeoutError("switch refused before creating units")
            if kind == "rollback":
                self.agent.rollback_at = self.clock.now + ROLLBACK_DELAY
            else:
                self.agent.switch_at = self.clock.now + SWITCH_DELAY
            self.agent.units[tag] = kind
            self.agent.unit_descriptions[tag] = description
            if self.agent.lose_switch and self.agent.units[tag] == "switch":
                self.agent.lose_switch = False
                raise TimeoutError("lost switch arm reply")
            if self.agent.lose_rollback and self.agent.units[tag] == "rollback":
                self.agent.lose_rollback = False
                raise TimeoutError("lost rollback arm reply")
            return "NATIVE_RESCUE_ARMED\n"
        if "printf 'TIMER" in script:
            tag = re.search(
                r"systemctl show .*couchroot-native-rescue-([a-f0-9]{32})\.timer",
                script,
            ).group(1)
            kind = self.agent.units.get(tag)
            if kind is None:
                return (
                    "TIMER\nLoadState=not-found\nActiveState=inactive\nNextElapseUSecMonotonic=infinity\n"
                    "SERVICE\nLoadState=not-found\nActiveState=inactive\nDescription=couchroot-native-rescue-"
                    + tag
                    + ".service\nRemainAfterExit=no\n"
                    "Result=\nExecMainStatus=0\nExecMainStartTimestampMonotonic=0\nMainPID=0\n"
                )
            at = self.agent.rollback_at if kind == "rollback" else self.agent.switch_at
            fired = self.clock.now >= at
            active = "inactive" if fired else "active"
            started = "123" if fired else "0"
            if kind == 'switch' and fired and self.agent.failed_switch:
                timer = ('LoadState=not-found\nActiveState=inactive\nNextElapseUSecMonotonic=infinity'
                         if self.agent.settled_switch else 'LoadState=loaded\nActiveState=active\nNextElapseUSecMonotonic=0')
                return ('TIMER\n' + timer + '\nSERVICE\nLoadState=loaded\nActiveState=failed\nDescription=couchroot-native-rescue:'
                        + self.agent.unit_descriptions[tag] + '\nRemainAfterExit=yes\nResult=exit-code\nExecMainStatus=1\nExecMainStartTimestampMonotonic=123\nMainPID=0\nJob=\n')
            return (
                "TIMER\nLoadState=loaded\nActiveState="
                + active
                + "\nNextElapseUSecMonotonic="
                + ("infinity" if fired else "1234")
                + "\nSERVICE\nLoadState=loaded\nActiveState=" + ("active" if fired else "inactive") + "\nDescription="
                + "couchroot-native-rescue:"
                + self.agent.unit_descriptions[tag]
                + "\nRemainAfterExit=yes\nResult="
                + ("success" if fired else "")
                + "\nExecMainStatus=0\nExecMainStartTimestampMonotonic="
                + started
                + "\nMainPID=0\n"
            )
        raise AssertionError(script[:200])

    def close(self):
        pass


class RepairTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name) / "run"
        self.clock = Clock()
        self.agent = Agent(self.clock)
        self.transports = 0

        def factory(profile_value, evidence):
            self.transports += 1
            return Transport(
                profile_value, evidence, agent=self.agent, clock=self.clock
            )

        self.factory = factory
        self.patches = [
            patch("tvsetup.sdk_host_repair.time.time", self.clock.time),
            patch("tvsetup.native_rescue.time.time", self.clock.time),
        ]
        for p in self.patches:
            p.start()
        self.addCleanup(patch.stopall)

    def repair(self):
        return Repair(
            "qn90a",
            profile("qn90a"),
            {"device": "qn90a"},
            self.folder,
            call=self.agent,
            transport_factory=self.factory,
            sleep=self.clock.sleep,
        )

    def test_success_retires_rollback_immediately_without_public_shell(self):
        repair = self.repair()
        doc = repair.prepare()
        self.assertEqual(doc["phase"], "prepared")
        self.assertEqual(self.agent.native_calls, [])
        result = repair.apply()
        self.assertEqual(result["phase"], "complete")
        self.assertEqual(self.clock.now, 1000 + SWITCH_DELAY + 1)
        self.assertEqual([x["action"] for x in self.agent.native_calls], ["retire"])
        self.assertEqual(self.transports, 1)
        self.assertLess(self.clock.now, 1000 + ROLLBACK_DELAY)
        self.assertTrue(result["verified"])

    def test_lost_retire_reply_is_inspected_not_replayed(self):
        self.agent.fail_retire = True
        repair = self.repair()
        repair.prepare()
        with self.assertRaises(TimeoutError):
            repair.apply()
        self.assertEqual(
            read_json(self.folder / "journal.json")["phase"], "finalize-submitted"
        )
        result = self.repair().resume()
        self.assertEqual(result["phase"], "complete")
        self.assertEqual(
            [x["action"] for x in self.agent.native_calls], ["retire", "inspect"]
        )

    def test_unfired_armed_timer_is_retired_after_inspection(self):
        repair = self.repair()
        repair.prepare()
        self.agent.fail_retire = True
        with self.assertRaises(TimeoutError):
            repair.apply()
        self.agent.timer = "active"
        result = self.repair().resume()
        self.assertEqual(result["phase"], "complete")
        self.assertEqual(
            [x["action"] for x in self.agent.native_calls],
            ["retire", "inspect", "retire"],
        )
        self.assertNotEqual(
            self.agent.native_calls[0]["id"], self.agent.native_calls[-1]["id"]
        )

    def test_uncertain_finalize_resume_uses_fired_fallback_not_native_replay(self):
        self.agent.fail_retire = True
        self.agent.retire_after_lost = False
        repair = self.repair()
        repair.prepare()
        with self.assertRaises(TimeoutError):
            repair.apply()
        self.clock.now = 1000 + ROLLBACK_DELAY + 2
        calls = len(self.agent.native_calls)
        result = self.repair().resume()
        self.assertEqual(result["phase"], "fallback-restored")
        self.assertEqual(len(self.agent.native_calls), calls)

    def test_uncertain_finalize_reacquires_then_inspects_before_any_retire(self):
        self.agent.fail_retire = True
        repair = self.repair()
        repair.prepare()
        with self.assertRaises(TimeoutError):
            repair.apply()
        self.agent.outage_until = self.clock.now + 4
        result = self.repair().resume()
        self.assertEqual(result["phase"], "complete")
        self.assertEqual(
            [x["action"] for x in self.agent.native_calls], ["retire", "inspect"]
        )

    def test_failed_acquisition_restores_external_sdk_and_stops(self):
        self.agent.acquire = False
        repair = self.repair()
        repair.prepare()
        result = repair.apply()
        self.assertEqual(result["phase"], "fallback-restored")
        self.assertFalse(result["verified"])
        self.assertEqual(self.agent.native_calls, [])
        self.assertEqual(self.transports, 2)
        self.assertGreaterEqual(self.clock.now, 1000 + ROLLBACK_DELAY)

    def test_failed_switch_recovers_and_settles_without_replaying_switch(self):
        self.agent.failed_switch = True
        repair = self.repair(); repair.prepare()
        result = repair.apply()
        self.assertEqual(result['phase'], 'fallback-restored')
        self.assertFalse(result['verified'])
        self.assertEqual(result['switch_failure']['Result'], 'exit-code')
        self.assertEqual(self.agent.settle_calls, 1)

    def test_lost_settlement_reply_reconciles_unloaded_timer_without_replay(self):
        self.agent.failed_switch = self.agent.lose_settle = True
        repair = self.repair(); repair.prepare()
        with self.assertRaises(TimeoutError): repair.apply()
        result = self.repair().resume()
        self.assertEqual(result['phase'], 'fallback-restored')
        self.assertEqual(self.agent.settle_calls, 1)

    def test_refused_switch_resumes_by_inspecting_fired_rollback_without_worker_attempt(self):
        self.agent.refuse_switch = True
        repair = self.repair()
        repair.prepare()
        with self.assertRaises(TimeoutError):
            repair.apply()
        self.clock.now = 1000 + ROLLBACK_DELAY + 2
        routes = len(self.agent.routes)
        result = self.repair().resume()
        self.assertEqual(result["phase"], "fallback-restored")
        self.assertNotIn(("POST", "/v1/enable"), self.agent.routes[routes:])
        self.assertEqual(list(self.agent.units.values()), ["rollback"])

    def test_lost_disable_reply_is_reconciled_from_disabled_state(self):
        self.agent.fail_disable = True
        repair = self.repair()
        repair.prepare()
        with self.assertRaises(TimeoutError):
            repair.apply()
        result = self.repair().resume()
        self.assertEqual(result["phase"], "complete")
        self.assertEqual(self.agent.routes.count(("POST", "/v1/disable")), 1)

    def test_lost_switch_reply_is_not_replayed_after_loopback(self):
        self.agent.lose_switch = True
        repair = self.repair()
        repair.prepare()
        with self.assertRaises(TimeoutError):
            repair.apply()
        self.clock.now += SWITCH_DELAY + 1
        result = self.repair().resume()
        self.assertEqual(result["phase"], "complete")
        self.assertEqual(self.agent.native_calls[-1]["action"], "retire")

    def test_interrupted_second_arm_is_adopted_without_replay(self):
        self.agent.lose_switch = True
        repair = self.repair()
        repair.prepare()
        with self.assertRaises(TimeoutError):
            repair.apply()
        result = self.repair().resume()
        self.assertEqual(result["phase"], "complete")
        self.assertEqual(len(self.agent.units), 2)
        self.assertEqual(len(self.agent.native_calls), 1)

    def test_rollback_only_interruption_arms_switch_with_margin(self):
        self.agent.lose_rollback = True
        repair = self.repair()
        repair.prepare()
        with self.assertRaises(TimeoutError):
            repair.apply()
        result = self.repair().resume()
        self.assertEqual(result["phase"], "complete")
        self.assertEqual(len(self.agent.units), 2)

    def test_rollback_only_interruption_uses_fallback_when_margin_expired(self):
        self.agent.lose_rollback = True
        repair = self.repair()
        repair.prepare()
        with self.assertRaises(TimeoutError):
            repair.apply()
        self.clock.now += ROLLBACK_DELAY + 2
        result = self.repair().resume()
        self.assertEqual(result["phase"], "fallback-restored")
        self.assertEqual(len(self.agent.units), 1)


if __name__ == "__main__":
    unittest.main()
