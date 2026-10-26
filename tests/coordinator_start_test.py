"""Local coordinator launch/reconciliation checks; no device qualification."""
import copy
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch, create_autospec

from tvsetup import coordinator_start as start
from tvsetup.common import Refused
from tvsetup.engine import Engine
from tvsetup.transport import Transport

BOOT = "00000000-0000-4000-8000-000000000001"


class CoordinatorStartTests(unittest.TestCase):
    def setUp(self):
        self.record = dict(boot_id=BOOT, pid=1234, start_ticks=500, version="0.7.73", verified=False)
        self.status = dict(device="qn90a", boot_id=BOOT, enabled=False, allow_public_shell=False,
                           package_version="0.7.73", coordinator_pid=2345)
        tv = create_autospec(Transport, instance=True)
        tv.root.return_value = "COORDINATOR_EXITED\n"
        self.engine = SimpleNamespace(device="qn90a", driver=SimpleNamespace(tv=tv, profile={}),
            doc={"coordinator": self.record, "pilot": {"credentials_artifact": "/private/enrollment"}}, save=Mock())
        self.enterContext(patch.object(start, "credentials", return_value={}))
        self.now = 0

    def sleep(self, seconds):
        self.now += seconds

    def finish(self, call):
        return start.finish(self.engine, call=call, sleep=self.sleep, now=lambda: self.now)

    def test_automatic_start_requires_version_and_disabled_pinned_status(self):
        self.finish(Mock(return_value=self.status))
        self.assertTrue(self.record["verified"])
        self.assertNotIn("launch_submitted", self.record)
        self.engine.driver.tv.root.assert_not_called()

    def test_lost_start_reply_is_reconciled_without_repeating_launch(self):
        ready = False
        def launch(script, **kw):
            nonlocal ready
            if "app_launcher -s" in script:
                syntax = subprocess.run(["sh", "-n"], input=script, text=True, capture_output=True)
                self.assertEqual(syntax.returncode, 0, syntax.stderr)
                self.assertTrue(self.record["launch_submitted"])
                self.engine.save.assert_called()
                ready = True
                raise TimeoutError("lost response")
            return "COORDINATOR_EXITED\n"
        self.engine.driver.tv.root.side_effect = launch
        def call(*a, **kw):
            if not ready:
                raise ConnectionError("not listening")
            return self.status
        self.finish(call)
        self.finish(call)
        self.assertTrue(self.record["verified"])
        self.assertEqual(sum("app_launcher -s" in c.args[0] for c in self.engine.driver.tv.root.call_args_list), 1)

    def test_unverified_start_stays_pending_and_resume_only_observes(self):
        unavailable = Mock(side_effect=ConnectionError())
        for _ in range(2):
            with self.assertRaisesRegex(Refused, "without reinstalling or repeating launch"):
                self.finish(unavailable)
        self.assertFalse(self.record["verified"])
        self.assertEqual(sum("app_launcher -s" in c.args[0] for c in self.engine.driver.tv.root.call_args_list), 1)
        self.finish(Mock(return_value=self.status))
        self.assertTrue(self.record["verified"])

    def test_old_host_delay_is_polled_before_launch(self):
        self.engine.driver.tv.root.side_effect = ["COORDINATOR_EXITING\n", "COORDINATOR_EXITED\n"]
        self.finish(Mock(side_effect=[ConnectionError(), self.status]))
        self.assertTrue(self.record["verified"])
        self.assertEqual(self.now, 2)

    def test_nonexiting_old_host_withholds_launch(self):
        self.engine.driver.tv.root.side_effect = Refused("old host alive")
        with self.assertRaises(Refused):
            self.finish(Mock(side_effect=ConnectionError()))
        self.assertNotIn("launch_submitted", self.record)

    def test_wrong_identity_or_enabled_policy_never_completes(self):
        for key, value in (("device", "s90d"), ("boot_id", "wrong"), ("enabled", True), ("allow_public_shell", True)):
            with self.subTest(key=key), self.assertRaises(Refused):
                self.finish(Mock(return_value={**self.status, key: value}))
        self.assertFalse(self.record["verified"])

    def test_reused_host_with_new_version_is_ready_but_old_version_is_not(self):
        self.finish(Mock(return_value={**self.status, "coordinator_pid": 1234}))
        self.assertTrue(self.record["verified"])
        self.engine.driver.tv.root.assert_not_called()
        self.record["verified"] = False
        self.record["launch_submitted"] = True
        for changed in ({"coordinator_pid": 0}, {"package_version": "0.7.72"}):
            with self.subTest(changed=changed), self.assertRaises(Refused):
                self.finish(Mock(return_value={**self.status, **changed}))
        self.assertFalse(self.record["verified"])

    def test_engine_cannot_finalize_before_coordinator_verification(self):
        engine = Engine.__new__(Engine)
        engine.doc = dict(scope="autonomous-root-pilot", phase="configuration-applied",
                          pilot={"status": "disabled-update"}, coordinator=self.record)
        engine.save = Mock()
        with self.assertRaisesRegex(Refused, "Coordinator readiness"):
            engine.finalize()
        self.record["verified"] = True
        engine.finalize()
        self.assertEqual(engine.doc["phase"], "complete")

    def test_exit_barrier_waits_for_bound_host_and_refuses_reused_pid(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "sys/kernel/random").mkdir(parents=True)
            (root / "sys/kernel/random/boot_id").write_text(BOOT)
            process = root / "1234"
            process.mkdir()
            (process / "exe").symlink_to("/usr/bin/wrt-service")
            (root / "net").mkdir()
            (root / "net/tcp").write_text("0: 00000000:6F1B 0 0A 0 0 0 0 0 77\n")
            (root / "net/tcp6").write_text("")
            stat = process / "stat"
            stat.write_text("1234 (wrt-service) " + " ".join(["0"] * 19 + ["500"]))
            script = "app_launcher() { echo 'result: not running'; return 1; }\n" + start.exit_barrier(self.record).replace("/proc/", str(root) + "/")
            result = subprocess.run(["sh", "-c", script], capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, b"COORDINATOR_EXITING\n")
            (root / "net/tcp").write_text("")
            result = subprocess.run(["sh", "-c", script], capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, b"COORDINATOR_QUIESCENT\n")
            running = script.replace("echo 'result: not running'; return 1", "echo 'result: running'; return 0")
            result = subprocess.run(["sh", "-c", running], capture_output=True)
            self.assertEqual(result.stdout, b"COORDINATOR_EXITING\n")
            self.finish(Mock(side_effect=[ConnectionError(), ConnectionError(), self.status]))
            launch = next(c.args[0] for c in self.engine.driver.tv.root.call_args_list
                          if "app_launcher -s" in c.args[0])
            launch = launch.replace("/proc/", str(root) + "/")
            launcher = "app_launcher() { if test \"$1\" = -r; then echo 'result: not running'; return 1; fi; echo STARTED; }\n"
            result = subprocess.run(["sh", "-c", launcher + launch], capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.count(b"STARTED"), 1)
            (root / "net/tcp").write_text("0: 00000000:6F1B 0 0A 0 0 0 0 0 77\n")
            result = subprocess.run(["sh", "-c", launcher + launch], capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn(b"STARTED", result.stdout)
            (root / "net/tcp").write_text("")
            stat.write_text("1234 (wrt-service) " + " ".join(["0"] * 19 + ["501"]))
            result = subprocess.run(["sh", "-c", script], capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue(process.exists())
            stat.unlink()
            (process / "exe").unlink()
            process.rmdir()
            result = subprocess.run(["sh", "-c", script], capture_output=True)
            self.assertEqual(result.stdout, b"COORDINATOR_EXITED\n")

    def test_capture_binds_actual_listener_and_refuses_multiple_listeners(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "sys/kernel/random").mkdir(parents=True)
            (root / "sys/kernel/random/boot_id").write_text(BOOT)
            (root / "net").mkdir()
            tcp = root / "net/tcp"
            tcp.write_text("0: 00000000:6F1B 00000000:0000 0A 0 0 0 0 0 77\n")
            (root / "net/tcp6").write_text("")
            host = root / "1234"
            (host / "fd").mkdir(parents=True)
            (host / "fd/5").symlink_to("socket:[77]")
            (host / "exe").symlink_to("/usr/bin/wrt-service")
            (host / "stat").write_text("1234 (wrt-service) " + " ".join(["0"] * 19 + ["500"]))
            def execute(script):
                result = subprocess.run(["sh", "-c", script.replace("/proc/", str(root) + "/")], capture_output=True, text=True)
                if result.returncode:
                    raise Refused("listener binding failed")
                return result.stdout
            tv = SimpleNamespace(root=execute)
            with patch.object(start, "request", return_value=self.status):
                observed = start.capture(tv, {}, "qn90a")
                self.assertEqual((observed["pid"], observed["start_ticks"]), (1234, 500))
                tcp.write_text(tcp.read_text() * 2)
                with self.assertRaises(Refused):
                    start.capture(tv, {}, "qn90a")


if __name__ == "__main__":
    unittest.main()
