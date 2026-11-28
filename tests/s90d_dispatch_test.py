"""Offline admission, retirement and candidate-separation regressions."""

from dataclasses import replace
import fcntl
import hashlib
import json
import os
import subprocess
from types import SimpleNamespace
import time
import unittest
from unittest.mock import patch

from s90d_dispatch_support import Fixture, modules


class S90dDispatchTest(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.addCleanup(self.f.close)
        self.s, self.t = self.f.s, self.f.t

    def test_rejects_wrong_device_bind_port_or_incomplete_manifest(self):
        for change in (
            {"profile": {**self.t.profile, "id": "qn90a"}},
            {"host": "0.0.0.0"},
            {"host": "192.0.2.21"},
            {"port": 22},
            {"generation": "../other"},
            {"artifacts": {}},
            {"profile": {**self.t.profile, "firmware": "unknown"}},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                replace(self.t, **change)

    def test_disabled_and_retired_worker_never_create_log_or_pid(self):
        for retired in (False, True):
            if retired:
                self.f.enabled()
                self.assertEqual(self.f.run(self.s.rollback(self.t)).returncode, 0)
            for generator, args in (
                (self.s.submit, ()),
                (self.s.worker, (self.t.generation, self.t.manifest_hash)),
            ):
                result = self.f.run(generator(self.t), args)
                self.assertNotEqual(result.returncode, 0)
            self.assertFalse((self.f.control / "service.log").exists())
            self.assertFalse((self.f.control / "launch.pid").exists())

    def test_missing_stale_or_modified_fallback_refuses_enable(self):
        missing = self.f.path / "timer-missing"
        missing.touch()
        self.assertNotEqual(self.f.run(self.s.enable(self.t)).returncode, 0)
        missing.unlink()
        dropin = self.f.path / "timer-dropin"
        dropin.touch()
        self.assertNotEqual(self.f.run(self.s.enable(self.t)).returncode, 0)
        dropin.unlink()
        (self.f.path / "uptime").write_text("1200.0 0\n")
        self.assertNotEqual(self.f.run(self.s.enable(self.t)).returncode, 0)
        (self.f.path / "uptime").write_text("1000.0 0\n")
        timer = self.f.path / "units" / (self.t.recovery + ".timer")
        timer.write_text(timer.read_text().replace("8min", "80min"))
        self.assertNotEqual(self.f.run(self.s.enable(self.t)).returncode, 0)
        self.assertFalse((self.f.control / "enabled").exists())

    def test_modified_parent_deadline_refuses_enable(self):
        parent = self.f.path / "units" / self.t.parent
        parent.write_text(parent.read_text().replace("2500ms", "90s"))
        self.assertNotEqual(self.f.run(self.s.enable(self.t)).returncode, 0)
        self.assertFalse((self.f.control / "enabled").exists())

    def test_submission_uses_separate_owned_unit_and_no_hook(self):
        self.f.enabled()
        result = self.f.run(self.s.submit(self.t))
        self.assertEqual(result.returncode, 0, result.stderr)
        argv = json.loads((self.f.path / "submitted.json").read_text())
        for value in (
            "--no-block",
            "--service-type=notify",
            "TimeoutStartSec=5s",
            "--unit=" + self.t.unit,
            "KillMode=control-group",
            "Restart=no",
            "TimeoutStopSec=15s",
        ):
            self.assertIn(value, argv)
        self.assertEqual(argv[-2:], [self.t.generation, self.t.manifest_hash])
        self.assertFalse((self.f.control / "service.ready").exists())
        combined = "".join(
            g(self.t)
            for g in (
                self.s.submit,
                self.s.worker,
                self.s.rollback,
                self.s.enable,
                self.s.parent_unit,
            )
        )
        for forbidden in (
            "HitComp",
            "Boot.dll",
            "AT-HUB",
            "oneservice",
            "reboot",
            "reset-failed",
        ):
            self.assertNotIn(forbidden, combined)

    def test_second_submission_does_not_start_another_unit(self):
        self.f.enabled()
        self.assertEqual(self.f.run(self.s.submit(self.t)).returncode, 0)
        before = (self.f.path / "submitted.json").stat().st_mtime_ns
        self.assertEqual(self.f.run(self.s.submit(self.t)).returncode, 0)
        self.assertEqual((self.f.path / "submitted.json").stat().st_mtime_ns, before)
        state = json.loads(self.f.state.read_text())
        state["ActiveState"] = "failed"
        self.f.state.write_text(json.dumps(state))
        self.assertNotEqual(self.f.run(self.s.submit(self.t)).returncode, 0)

    def test_payload_key_manifest_and_firmware_drift_refuse_admission(self):
        self.f.enabled()
        for path in [self.f.payload / name for name in self.s.ARTIFACTS] + [
            self.f.manifest,
            self.f.path / "identity",
        ]:
            with self.subTest(path=path.name):
                before = path.read_bytes()
                path.write_bytes(
                    b"Version=wrong;\n"
                    if path.name == "identity"
                    else before + b"drift"
                )
                self.assertNotEqual(self.f.run(self.s.submit(self.t)).returncode, 0)
                self.assertFalse((self.f.path / "submitted.json").exists())
                path.write_bytes(before)

    def test_symlink_hardlink_and_open_permissions_refuse(self):
        self.f.enabled()
        target = self.f.payload / "authorized_keys"
        original = target.read_bytes()
        target.unlink()
        outside = self.f.path / "outside"
        outside.write_bytes(original)
        outside.chmod(0o600)
        target.symlink_to(outside)
        self.assertNotEqual(self.f.run(self.s.submit(self.t)).returncode, 0)
        target.unlink()
        os.link(outside, target)
        self.assertNotEqual(self.f.run(self.s.submit(self.t)).returncode, 0)
        target.unlink()
        target.write_bytes(original)
        target.chmod(0o644)
        self.assertNotEqual(self.f.run(self.s.submit(self.t)).returncode, 0)

    def test_held_lock_fails_fast_and_sigkill_releases_same_inode(self):
        self.f.enabled()
        lock = self.f.control / "launch.flock"
        inode = lock.stat().st_ino
        with lock.open("r+") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            started = time.monotonic()
            self.assertNotEqual(self.f.run(self.s.submit(self.t)).returncode, 0)
            self.assertLess(time.monotonic() - started, 1)
        worker = subprocess.Popen(
            [
                "/bin/sh",
                "-c",
                self.f.adapt(self.s.base(self.t) + self.s.locked(self.t))
                + f"echo ready >{self.f.path}/held\nexec sleep 30",
            ],
            env=self.f.env,
        )
        try:
            deadline = time.monotonic() + 3
            while not (self.f.path / "held").exists():
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.01)
            worker.kill()
            worker.wait(timeout=2)
            self.assertEqual(self.f.run(self.s.submit(self.t)).returncode, 0)
            self.assertEqual(lock.stat().st_ino, inode)
        finally:
            if worker.poll() is None:
                worker.kill()
                worker.wait()

    def test_late_submission_after_retirement_cannot_admit_or_recreate(self):
        self.f.enabled()
        (self.f.path / "pause-submit").touch()
        process = subprocess.Popen(
            ["/bin/sh", "-c", self.f.adapt(self.s.submit(self.t))], env=self.f.env
        )
        try:
            deadline = time.monotonic() + 4
            while not (self.f.path / "submit-paused").exists():
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.02)
            result = self.f.run(self.s.rollback(self.t))
            self.assertEqual(result.returncode, 0, result.stderr)
            (self.f.path / "pause-submit").unlink()
            process.wait(timeout=2)
            result = self.f.run(
                self.s.worker(self.t), (self.t.generation, self.t.manifest_hash)
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((self.f.control / "service.log").exists())
            self.assertFalse((self.f.control / "launch.pid").exists())
            self.assertNotEqual(self.f.run(self.s.enable(self.t)).returncode, 0)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()

    def test_rollback_retries_after_retirement_and_preserves_unrelated_files(self):
        self.f.enabled()
        self.assertEqual(self.f.run(self.s.submit(self.t)).returncode, 0)
        keeper = self.f.control / "unrelated"
        keeper.write_text("keep")
        inode = (self.f.control / "launch.flock").stat().st_ino
        # Simulate a crash immediately after the atomic retirement mkdir.
        (self.f.control / "retired").mkdir(mode=0o700)
        (self.f.payload / "SshService.dll").write_text(
            "drift must not block retirement"
        )
        for _ in range(2):
            result = self.f.run(self.s.rollback(self.t))
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.f.control / "enabled").exists())
        self.assertEqual(keeper.read_text(), "keep")
        self.assertEqual((self.f.control / "launch.flock").stat().st_ino, inode)

    def test_retirement_and_stop_precede_wait_for_held_launch_lock(self):
        self.f.enabled()
        self.assertEqual(self.f.run(self.s.submit(self.t)).returncode, 0)
        with (self.f.control / "launch.flock").open("r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            result = self.f.run(self.s.rollback(self.t))
            # Cleanup can time out, but cancellation must already be durable.
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue((self.f.control / "retired").is_dir())
            self.assertFalse((self.f.control / "enabled").exists())
            self.assertTrue((self.f.path / "stopped").exists())
        self.assertEqual(self.f.run(self.s.rollback(self.t)).returncode, 0)

    def test_retirement_racing_enable_publication_cannot_reenable(self):
        held, release = self.f.path / "enable-held", self.f.path / "release-enable"
        script = self.s.enable(self.t).replace(
            "mv -T ",
            f"touch {held}\nwhile test ! -e {release}; do sleep .02; done\nmv -T ",
            1,
        )
        process = subprocess.Popen(
            ["/bin/sh", "-c", self.f.adapt(script)], env=self.f.env
        )
        try:
            deadline = time.monotonic() + 5
            while not held.exists():
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.02)
            self.assertNotEqual(self.f.run(self.s.rollback(self.t)).returncode, 0)
            self.assertTrue((self.f.control / "retired").is_dir())
            release.touch()
            self.assertNotEqual(process.wait(timeout=2), 0)
            self.assertFalse((self.f.control / "enabled").exists())
            self.assertEqual(self.f.run(self.s.rollback(self.t)).returncode, 0)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()

    def test_recovery_retries_are_bounded(self):
        unit = self.s.recovery_unit(self.t)
        self.assertIn("Restart=on-failure", unit)
        self.assertIn("StartLimitBurst=3", unit)
        self.assertIn("StartLimitIntervalSec=120s", unit)

    def test_unknown_unit_is_never_stopped_and_generation_still_retires(self):
        self.f.enabled()
        self.f.state.write_text(
            json.dumps(
                {
                    "LoadState": "loaded",
                    "ActiveState": "active",
                    "Description": "unrelated",
                    "Transient": "yes",
                    "MainPID": "42",
                }
            )
        )
        self.assertNotEqual(self.f.run(self.s.rollback(self.t)).returncode, 0)
        self.assertTrue((self.f.control / "retired").is_dir())
        self.assertFalse((self.f.path / "stopped").exists())

    def test_listener_conflict_and_submission_failure_do_not_claim_readiness(self):
        self.f.enabled()
        (self.f.path / "tcp").write_text("0: 00000000:56CE 00000000:0000 0A\n")
        self.assertNotEqual(self.f.run(self.s.submit(self.t)).returncode, 0)
        self.assertFalse((self.f.path / "submitted.json").exists())
        (self.f.path / "tcp").write_text("")
        (self.f.path / "fail-submit").touch()
        self.assertNotEqual(self.f.run(self.s.submit(self.t)).returncode, 0)
        self.assertFalse((self.f.control / "service.ready").exists())

    def test_runtime_parent_has_external_deadline_and_no_install_section(self):
        unit = self.s.parent_unit(self.t)
        self.assertIn("TimeoutStartSec=2500ms", unit)
        self.assertIn("KillSignal=SIGKILL", unit)
        self.assertNotIn("ExecStartPost=-", unit)
        self.assertIn("ExecStart=/bin/sleep 300", unit)
        self.assertNotIn("[Install]", unit)
        self.assertIn("/run/couchroot-s90d-trial-", unit)

    def test_worker_registers_exec_pid_and_closes_lock_before_log_output(self):
        payload = self.f.payload / "SshService.dll"
        payload.write_text("""import fcntl, os
try:
    fcntl.fcntl(9, fcntl.F_GETFD)
    raise SystemExit(90)
except OSError:
    print('worker-exec-ok')
""")
        artifacts = {
            **self.t.artifacts,
            "SshService.dll": hashlib.sha256(payload.read_bytes()).hexdigest(),
        }
        self.t = replace(self.t, artifacts=artifacts)
        self.f.t = self.t
        self.f.enabled()
        self.f.state.write_text(
            json.dumps(
                {
                    "LoadState": "loaded",
                    "ActiveState": "active",
                    "Description": self.t.owner,
                    "Transient": "yes",
                }
            )
        )
        script = f"echo $$ >{self.f.path}/worker-pid\n" + self.s.worker(self.t)
        import sys

        script = script.replace("exec /usr/bin/dotnet ", "exec " + sys.executable + " ")
        result = self.f.run(script, (self.t.generation, self.t.manifest_hash))
        self.assertEqual(result.returncode, 0, result.stderr)
        pid, stamp, generation = (self.f.control / "launch.pid").read_text().split()
        self.assertEqual(pid, (self.f.path / "worker-pid").read_text().strip())
        self.assertEqual((stamp, generation), ("12345", self.t.generation))
        self.assertIn("worker-exec-ok", (self.f.control / "service.log").read_text())
        with (self.f.control / "launch.flock").open("r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_preparation_refuses_existing_output_and_never_constructs_transport(self):
        p = modules()["prepare"]
        public, private = self.f.path / "pub", self.f.path / "key"
        public.write_text("ssh-rsa fixture\n")
        private.write_text("private fixture\n")
        with self.assertRaisesRegex(ValueError, "fresh"):
            p.prepare(self.f.root, self.f.profile, public, private)
        with self.assertRaisesRegex(ValueError, "exclusively S90D"):
            p.prepare(
                self.f.path / "new", {**self.f.profile, "id": "qn90a"}, public, private
            )

    def test_prepared_bundle_is_complete_disabled_and_bound_to_s90d(self):
        p = modules()["prepare"]
        public, private = self.f.path / "pub", self.f.path / "key"
        public.write_text("ssh-rsa fixture\n")
        private.write_text("private fixture\n")
        builds = self.f.path / "builds"
        build = builds / "bin/Release/netcoreapp3.1"
        build.mkdir(parents=True)
        for name in p.SERVICE_FILES + p.DISPATCH_FILES:
            (build / name).write_text("fixture " + name)
        output = self.f.path / "candidate"
        with (
            patch.object(p, "SERVICE", builds),
            patch.object(p, "HERE", builds),
            patch.object(
                p.subprocess,
                "run",
                return_value=SimpleNamespace(stdout="ssh-rsa fixture\n"),
            ),
            patch(
                "tvsetup.transport.Transport",
                side_effect=AssertionError("No device transport"),
            ),
        ):
            plan = p.prepare(output, self.f.profile, public, private)
        self.assertFalse(plan["enabled"])
        self.assertFalse(plan["boot_ready"])
        self.assertFalse(plan["deployment_actions_available"])
        self.assertEqual(
            list((output / "control").iterdir()), [output / "control/launch.flock"]
        )
        for name, digest in plan["files"].items():
            self.assertEqual(
                hashlib.sha256((output / name).read_bytes()).hexdigest(), digest
            )
            self.assertEqual((output / name).stat().st_mode & 0o777, 0o600)
        config = json.loads(
            (output / "payload/Dispatcher.runtimeconfig.json").read_text()
        )
        self.assertEqual(config["runtimeOptions"]["framework"]["version"], "6.0.9")

    def test_stale_readiness_cannot_pass_missing_or_mismatched_manager(self):
        self.f.enabled()
        for name, value in (
            ("service.pid", "123"),
            ("service.ready", "123 " + self.t.generation),
            ("launch.pid", "123 12345 " + self.t.generation),
        ):
            path = self.f.control / name
            path.write_text(value + "\n")
            path.chmod(0o600)
        self.assertNotEqual(self.f.run(self.s.readiness(self.t)).returncode, 0)
        self.f.state.write_text(
            json.dumps(
                {
                    "LoadState": "loaded",
                    "ActiveState": "active",
                    "Description": self.t.owner,
                    "Transient": "yes",
                    "MainPID": "124",
                }
            )
        )
        self.assertNotEqual(self.f.run(self.s.readiness(self.t)).returncode, 0)


if __name__ == "__main__":
    unittest.main()
