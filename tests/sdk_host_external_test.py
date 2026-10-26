"""Loopback-to-external SDK maintenance transactions; no physical-device proof."""

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from tvsetup.common import Refused, read_json
from tvsetup.cli import parser
from tvsetup.config import profile
from tvsetup.sdk_host_repair import Repair, ROLLBACK_DELAY, SWITCH_DELAY


BOOT = "00000000-0000-4000-8000-000000000001"
MANAGEMENT = "192.0.2.75"
HELPER = "/opt/couchroot-native-recovery/" + "a" * 32 + "/code"
WORKER = "d" * 64


class Clock:
    def __init__(self):
        self.now = 1000.0

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += max(0, seconds)


class Agent:
    def __init__(self, clock):
        self.clock = clock
        self.host = "127.0.0.1"
        self.enabled = True
        self.acquire = True
        self.operation = None
        self.units = {}
        self.native_calls = []
        self.routes = []
        self.lose_arm = None
        self.lose_disable_at = None
        self.recover_on_disable = False
        self.disable_calls = 0
        self.sdk_calls = 0
        self.sdk_failures = set()
        self.fail_rollback = False
        self.fail_switch = False

    def _advance(self):
        for unit in sorted(self.units.values(), key=lambda row: row["at"]):
            if unit["retired"] or unit["fired"] or self.clock.now < unit["at"]:
                continue
            unit["fired"] = True
            plan = unit["plan"]
            if self.fail_switch and plan['delay_seconds'] == SWITCH_DELAY:
                unit['result'] = 'exit-code'
                continue
            if self.host in (plan["expected"], plan["target"]):
                self.host = plan["target"]
                unit["result"] = (
                    "failed"
                    if self.fail_rollback and plan["delay_seconds"] == ROLLBACK_DELAY
                    else "success"
                )
            else:
                unit["result"] = "failed"

    def status(self):
        self._advance()
        ready = self.enabled and self.acquire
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
            sdk_host_transition={"schema": 2, "paired_rollback": True},
        )

    def __call__(self, credentials, method, route, body=None, **kw):
        self._advance()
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
            self.disable_calls += 1
            if self.recover_on_disable:
                self.acquire = True
                self.recover_on_disable = False
            if self.lose_disable_at == self.disable_calls:
                self.lose_disable_at = None
                raise TimeoutError("lost disable reply")
            return {"enabled": False}
        if (method, route) == ("POST", "/v1/enable"):
            self.enabled = True
            return {"enabled": True}
        if (method, route) != ("POST", "/v1/native/sdk-host"):
            raise AssertionError((method, route, body))

        self.native_calls.append(body)
        action = body["action"]
        kind = "native.sdk-host-" + action
        if action == "survey":
            result = dict(
                action="survey",
                developer_host=self.host,
                helpers=[dict(code_directory=HELPER, binary_sha256="b" * 64)],
            )
        else:
            plan = body["plan"]
            unit = self.units.get(plan["tag"])
            if action == "arm":
                assert unit is None, "an arm request must never be replayed"
                if "rollback" in plan:
                    peer = self.units[plan["rollback"]["tag"]]
                    if peer["fired"] or peer["retired"] or peer["at"] <= self.clock.now + plan["delay_seconds"] + 30:
                        raise Refused("Paired rollback is not live")
                unit = self.units[plan["tag"]] = dict(
                    plan=plan,
                    at=self.clock.now + plan["delay_seconds"],
                    fired=False,
                    retired=False,
                    result=None,
                )
                result = dict(action="arm", tag=plan["tag"])
            elif action == "retire":
                assert unit is not None and not unit["fired"]
                unit["retired"] = True
                result = dict(action="retire", tag=plan["tag"])
            elif action == 'settle':
                assert unit['fired'] and unit['result'] == 'exit-code'
                unit['retired'] = True
                result = dict(action='settle', tag=plan['tag'])
            elif action == "inspect":
                active = (not unit["fired"] or unit['result'] == 'exit-code') and not unit["retired"]
                result = dict(
                    action="inspect",
                    tag=plan["tag"],
                    output=(
                        "NATIVE_RESCUE_INSPECTED\nActiveState="
                        + ("active" if active else "inactive")
                        + "\nNextElapseUSecMonotonic="
                        + (("0" if unit['result'] == 'exit-code' else "1234") if active else "infinity")
                        # Samsung may reorder systemctl properties.
                        + "\nMainPID=0\nExecMainStartTimestampMonotonic="
                        + ("123" if unit["fired"] else "0")
                        + "\nResult="
                        + (unit["result"] or "")
                        + "\nExecMainStatus="
                        + ("0" if unit["result"] == "success" else "1")
                        + "\nActiveState=" + ("active" if unit["result"] == "success" else "failed" if unit['result'] == 'exit-code' else "inactive") + "\nJob=\n"
                    ),
                )
            else:
                raise AssertionError(action)
        self.operation = dict(
            id=body["id"], kind=kind, state="completed", result=result
        )
        if action == "arm" and self.lose_arm == plan["delay_seconds"]:
            self.lose_arm = None
            raise TimeoutError("lost arm reply")
        return {"id": body["id"], "state": "submitted"}


class Transport:
    def __init__(self, profile_value, evidence, *, agent):
        assert os.environ.get("TV_SETUP_LIVE_SDK_HOST") == "1"
        self.agent = agent

    def sdk(self, script, timeout=30):
        self.agent._advance()
        self.agent.sdk_calls += 1
        if (
            self.agent.sdk_calls in self.agent.sdk_failures
            or self.agent.host != MANAGEMENT
        ):
            raise TimeoutError("external SDB unavailable")
        return "db/sdk/develop/ip, value = " + MANAGEMENT + " (String)\n"

    def close(self):
        pass


class ExternalRepairTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name) / "run"
        self.clock = Clock()
        self.agent = Agent(self.clock)
        self.patches = [
            patch("tvsetup.sdk_host_repair.time.time", self.clock.time),
            patch("tvsetup.sdk_host_repair.time.monotonic", self.clock.time),
            patch("tvsetup.native_rescue.time.time", self.clock.time),
            patch(
                "tvsetup.toolkit.load",
                return_value=SimpleNamespace(
                    route_callback_host=lambda host: MANAGEMENT
                ),
            ),
        ]
        for item in self.patches:
            item.start()
        self.addCleanup(patch.stopall)

    def repair(self, *, rollback_rehearsal=False):
        return Repair(
            "qn90a",
            dict(profile("qn90a"), host="192.0.2.11"),
            {"device": "qn90a"},
            self.folder,
            direction="external",
            rollback_rehearsal=rollback_rehearsal,
            call=self.agent,
            transport_factory=lambda _profile, evidence: Transport(
                _profile, evidence, agent=self.agent
            ),
            sleep=self.clock.sleep,
        )

    def actions(self, name):
        return sum(row["action"] == name for row in self.agent.native_calls)

    def test_cli_requires_explicit_rollback_rehearsal(self):
        base = [
            "external-sdk-host",
            "--device",
            "qn90a",
            "--agent",
            "private-client.json",
        ]
        self.assertFalse(parser().parse_args(base).test_rollback)
        self.assertTrue(parser().parse_args(base + ["--test-rollback"]).test_rollback)
        self.assertFalse(
            hasattr(
                parser().parse_args(
                    [
                        "repair-sdk-host",
                        "--device",
                        "qn90a",
                        "--agent",
                        "private-client.json",
                    ]
                ),
                "test_rollback",
            )
        )

    def test_success_verifies_sdb_and_leaves_agent_disabled(self):
        repair = self.repair()
        self.assertEqual(repair.prepare()["phase"], "prepared")
        result = repair.apply()
        self.assertEqual(result["phase"], "complete")
        self.assertEqual(self.agent.host, MANAGEMENT)
        self.assertFalse(self.agent.enabled)
        self.assertTrue(result["external_verified"])
        self.assertEqual(self.agent.disable_calls, 1)
        self.assertNotIn(("POST", "/v1/enable"), self.agent.routes)
        rollback = self.agent.units[result["rollback"]["tag"]]
        switch = self.agent.units[result["switch"]["tag"]]
        self.assertTrue(rollback["retired"])
        self.assertFalse(rollback["fired"])
        self.assertTrue(switch["fired"])
        self.assertEqual(
            [row["action"] for row in self.agent.native_calls],
            ["survey", "arm", "arm", "retire"],
        )
        self.assertLess(self.clock.now, 1000 + ROLLBACK_DELAY)

    def test_failed_external_verification_restores_loopback(self):
        self.agent.sdk_failures = set(range(1, 100))
        repair = self.repair()
        repair.prepare()
        result = repair.apply()
        self.assertEqual(result["phase"], "fallback-restored")
        self.assertEqual(self.agent.host, "127.0.0.1")
        self.assertTrue(self.agent.enabled)
        self.assertFalse(result["verified"])
        self.assertEqual(self.actions("retire"), 0)
        self.assertEqual(self.agent.disable_calls, 0)

    def test_failed_forward_rehearsal_is_recovered_failure_not_successful_rehearsal(self):
        self.agent.fail_switch = True
        repair = self.repair(rollback_rehearsal=True); repair.prepare()
        result = repair.apply()
        self.assertEqual(result['phase'], 'fallback-restored')
        self.assertFalse(result['verified'])
        self.assertEqual(self.agent.host, '127.0.0.1')
        self.assertEqual(result['switch_failure']['Result'], 'exit-code')
        self.assertEqual(self.actions('settle'), 1)

    def test_external_sdb_reconnects_while_sdbd_settles(self):
        self.agent.sdk_failures = {1, 2}
        repair = self.repair()
        repair.prepare()
        result = repair.apply()
        self.assertEqual(result["phase"], "complete")
        self.assertEqual(self.agent.host, MANAGEMENT)
        self.assertGreaterEqual(self.agent.sdk_calls, 4)
        self.assertEqual(self.actions("retire"), 1)
        self.assertLess(self.clock.now, 1000 + ROLLBACK_DELAY)

    def test_lost_switch_arm_is_adopted_without_replay(self):
        self.agent.lose_arm = 10
        repair = self.repair()
        repair.prepare()
        with self.assertRaises(TimeoutError):
            repair.apply()
        result = self.repair().resume()
        self.assertEqual(result["phase"], "complete")
        self.assertEqual(self.actions("arm"), 2)

    def test_lost_rollback_arm_is_inspected_before_switch(self):
        self.agent.lose_arm = ROLLBACK_DELAY
        repair = self.repair()
        repair.prepare()
        with self.assertRaises(TimeoutError):
            repair.apply()
        result = self.repair().resume()
        self.assertEqual(result["phase"], "complete")
        self.assertEqual(self.agent.host, MANAGEMENT)
        self.assertEqual(self.actions("arm"), 2)
        self.assertEqual(self.actions("inspect"), 1)

    def test_fired_rollback_uses_fallback_without_switch(self):
        self.agent.lose_arm = ROLLBACK_DELAY
        repair = self.repair()
        repair.prepare()
        with self.assertRaises(TimeoutError):
            repair.apply()
        rollback = self.agent.units[repair.doc["rollback"]["tag"]]
        rollback["fired"] = True
        rollback["result"] = "success"
        rollback["at"] = self.clock.now
        result = self.repair().resume()
        self.assertEqual(result["phase"], "fallback-restored")
        self.assertEqual(self.agent.host, "127.0.0.1")
        self.assertEqual(self.actions("arm"), 1)
        self.assertTrue(self.agent.enabled)

    def test_legacy_cancelled_arm_is_reconciled(self):
        self.agent.lose_arm = ROLLBACK_DELAY
        repair = self.repair()
        repair.prepare()
        with self.assertRaises(TimeoutError):
            repair.apply()
        repair.save("cancelled")
        result = self.repair().resume()
        self.assertEqual(result["phase"], "complete")
        self.assertEqual(self.agent.host, MANAGEMENT)
        self.assertEqual(self.actions("arm"), 2)

    def test_failed_final_sdb_check_resumes_without_rearming(self):
        self.agent.sdk_failures = {2}
        repair = self.repair()
        repair.prepare()
        with self.assertRaises(TimeoutError):
            repair.apply()
        self.assertTrue(self.agent.enabled)
        result = self.repair().resume()
        self.assertEqual(result["phase"], "complete")
        self.assertFalse(self.agent.enabled)
        self.assertEqual(self.actions("arm"), 2)
        self.assertEqual(self.actions("retire"), 1)

    def test_lost_final_disable_resumes_without_worker_reacquisition(self):
        self.agent.lose_disable_at = 1
        repair = self.repair()
        repair.prepare()
        with self.assertRaises(TimeoutError):
            repair.apply()
        self.assertEqual(
            read_json(self.folder / "journal.json")["phase"],
            "external-finalizing",
        )
        self.assertFalse(self.agent.enabled)
        result = self.repair().resume()
        self.assertEqual(result["phase"], "complete")
        self.assertFalse(self.agent.enabled)
        self.assertEqual(self.agent.disable_calls, 1)
        self.assertEqual(self.actions("arm"), 2)
        self.assertEqual(self.actions("retire"), 1)
        self.assertEqual(
            self.agent.routes.count(("POST", "/v1/enable")),
            0,
            "the original worker is retained until rollback is retired",
        )

    def test_fallback_resets_exhausted_loopback_acquisition(self):
        repair = self.repair()
        repair.prepare()
        repair.arm()
        repair.save("fallback-required")
        self.agent.acquire = False
        self.agent.recover_on_disable = True
        result = repair.resume()
        self.assertEqual(result["phase"], "fallback-restored")
        self.assertTrue(self.agent.enabled)
        self.assertTrue(
            self.agent.worker_ready
            if hasattr(self.agent, "worker_ready")
            else self.agent.acquire
        )
        self.assertEqual(self.agent.disable_calls, 1)

    def test_prepare_refuses_when_already_external(self):
        self.agent.host = MANAGEMENT
        with self.assertRaises(Refused):
            self.repair().prepare()
        self.assertEqual(self.actions("arm"), 0)

    def test_old_agent_is_refused_before_arming_any_timer(self):
        repair = self.repair()
        status = self.agent.status()
        status.pop("sdk_host_transition")
        with patch.object(repair, "status", return_value=status), self.assertRaisesRegex(Refused, "paired-rollback support"):
            repair.prepare()
        self.assertEqual(self.actions("arm"), 0)

    def test_rollback_rehearsal_fires_real_timer_and_recovers_worker(self):
        repair = self.repair(rollback_rehearsal=True)
        repair.prepare()
        result = repair.apply()
        self.assertEqual(result["phase"], "rollback-verified")
        self.assertTrue(result["verified"])
        self.assertTrue(result["rollback_verified"])
        self.assertTrue(result["external_verified"])
        self.assertEqual(self.agent.host, "127.0.0.1")
        self.assertTrue(self.agent.enabled)
        self.assertGreaterEqual(self.clock.now, 1000 + ROLLBACK_DELAY + 2)
        self.assertEqual(self.actions("retire"), 0)
        for name in ("rollback", "switch"):
            unit = self.agent.units[result[name]["tag"]]
            self.assertTrue(unit["fired"])
            self.assertFalse(unit["retired"])
            self.assertEqual(unit["result"], "success")

    def test_rollback_rehearsal_refuses_failed_service_completion(self):
        self.agent.fail_rollback = True
        repair = self.repair(rollback_rehearsal=True)
        repair.prepare()
        with self.assertRaisesRegex(Refused, "did not fire and complete cleanly"):
            repair.apply()
        self.assertEqual(
            read_json(self.folder / "journal.json")["phase"], "fallback-required"
        )

    def test_delay_after_rollback_arm_cannot_arm_unprotected_switch(self):
        repair = self.repair()
        repair.prepare()
        original = repair._arm
        def delayed(value, name):
            result = original(value, name)
            if name == "rollback":
                self.clock.sleep(ROLLBACK_DELAY + 1)
            return result
        with patch.object(repair, "_arm", side_effect=delayed):
            with self.assertRaisesRegex(Refused, "not live"):
                repair.arm()
        self.clock.sleep(11)
        self.agent._advance()
        self.assertEqual(self.agent.host, "127.0.0.1")
        self.assertEqual(len(self.agent.units), 1)

    def test_resume_ready_rehearsal_preserves_rollback(self):
        repair = self.repair(rollback_rehearsal=True)
        repair.prepare()
        repair.arm()
        self.clock.sleep(11)
        repair.save("ready", external_verified=True)
        result = self.repair().resume()
        self.assertEqual(result["phase"], "rollback-verified")
        self.assertEqual(self.actions("retire"), 0)
        self.assertTrue(self.agent.enabled)
        self.assertEqual(self.agent.host, "127.0.0.1")

    def test_running_service_is_polled_and_never_accepted_early(self):
        repair = self.repair()
        running = dict(state="fired", timer={"NextElapseUSecMonotonic": "infinity"},
                       service=dict(ActiveState="activating", MainPID="1234", Result="success", ExecMainStatus="0"))
        with self.assertRaises(Refused):
            repair._require_fired("SDK rollback", running)
        complete = {**running, "service": {**running["service"], "ActiveState": "active", "MainPID": "0"}}
        with patch.object(repair, "_inspect_unit", side_effect=[running, complete]) as inspect:
            self.assertEqual(repair._wait_fired("rollback"), complete)
        self.assertEqual(inspect.call_count, 2)
        with patch.object(repair, "_inspect_unit", return_value=running):
            with self.assertRaisesRegex(Refused, "still running"):
                repair._wait_fired("rollback")


if __name__ == "__main__":
    unittest.main()
