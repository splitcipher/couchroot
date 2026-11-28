"""Real PID 1/CLR tests; explicit network-disabled container only.

Requires COUCHROOT_SYSTEMD_CONTAINER=1, S90D_DISPATCH_MANAGED_TESTS=1,
/dotnet and locally built dispatcher output. Never downloads or contacts a TV.
"""

from dataclasses import replace
import hashlib
import fcntl
import os
from pathlib import Path
import select
import shutil
import subprocess
import time
import unittest

from s90d_dispatch_support import CODE, Fixture


@unittest.skipUnless(
    os.environ.get("COUCHROOT_SYSTEMD_CONTAINER") == "1"
    and os.environ.get("S90D_DISPATCH_MANAGED_TESTS") == "1",
    "Explicit isolated systemd + managed runtime fixture required",
)
class S90dDispatchSystemdTest(unittest.TestCase):
    def setUp(self):
        self.assertEqual(Path("/proc/1/comm").read_text().strip(), "systemd")
        self.f = Fixture()
        self.addCleanup(self.f.close)
        self.t = self.f.t
        root = Path(self.t.root)
        self.assertFalse(root.exists(), "Refuse existing fixture root")
        shutil.copytree(self.f.root, root)
        self.addCleanup(shutil.rmtree, root)
        self.f.root = root
        self.f.payload, self.f.control = root / "payload", root / "control"
        self.f.manifest = self.f.payload / "manifest.json"
        self.f.real_systemd = True
        for name in ("systemctl", "systemd-run"):
            (self.f.bin / name).unlink()
        for name in (
            "Dispatcher.dll",
            "Dispatcher.deps.json",
            "Dispatcher.runtimeconfig.json",
        ):
            shutil.copyfile(
                CODE / "bin/Release/netcoreapp3.1" / name, self.f.payload / name
            )
        self.t = replace(
            self.t,
            artifacts={
                name: hashlib.sha256((self.f.payload / name).read_bytes()).hexdigest()
                for name in self.t.artifacts
            },
        )
        self.f.t = self.t
        self.parent_file = Path("/run/systemd/system") / self.t.parent
        self.addCleanup(self.clean_units)

    def clean_units(self):
        for unit in (
            self.t.recovery + "-expiry.timer",
            self.t.recovery + ".timer",
            self.t.recovery + ".service",
            self.t.parent,
            self.t.unit,
        ):
            subprocess.run(["systemctl", "stop", unit], capture_output=True, timeout=20)
            subprocess.run(
                ["systemctl", "reset-failed", unit], capture_output=True, timeout=3
            )
        self.parent_file.unlink(missing_ok=True)
        (self.parent_file.parent / (self.t.recovery + "-expiry.timer")).unlink(
            missing_ok=True
        )
        for suffix in (".service", ".timer"):
            (self.parent_file.parent / (self.t.recovery + suffix)).unlink(
                missing_ok=True
            )
        subprocess.run(["systemctl", "daemon-reload"], check=True, timeout=5)

    def arm_recovery(self):
        for suffix, generator in (
            (".service", self.f.s.recovery_unit),
            (".timer", self.f.s.recovery_timer),
        ):
            path = self.parent_file.parent / (self.t.recovery + suffix)
            path.write_text(generator(self.t))
            path.chmod(0o600)
        subprocess.run(["systemctl", "daemon-reload"], check=True, timeout=5)
        subprocess.run(
            ["systemctl", "start", self.t.recovery + ".timer"], check=True, timeout=5
        )

    def script(self, name, text):
        exports = "".join(
            "export " + key + "=" + value + "\n"
            for key, value in self.f.env.items()
            if key in ("FIXTURE", "OWNER", "HOST_HASH", "LAUNCHER_HASH", "NOTIFY_HASH")
        )
        text = self.f.adapt(text).replace(
            str(self.f.path / "procstat"), "/proc/$$/stat"
        )
        path = self.f.payload / (name + ".sh")
        path.write_text(exports + text)
        path.chmod(0o600)

    def managed(self, action):
        return subprocess.run(
            ["/dotnet/dotnet", str(self.f.payload / "Dispatcher.dll"), action],
            capture_output=True,
            text=True,
            timeout=24,
        )

    def install_parent(self, post=None):
        unit = self.f.s.parent_unit(self.t).replace("/usr/bin/dotnet", "/dotnet/dotnet")
        unit += "Environment=DOTNET_ROOT=/dotnet DOTNET_ROLL_FORWARD=Major DOTNET_SYSTEM_GLOBALIZATION_INVARIANT=1\n"
        if post:
            unit = unit.replace(
                f"/dotnet/dotnet {self.t.payload}/Dispatcher.dll submit", post
            )
        self.parent_file.write_text(unit)
        self.parent_file.chmod(0o600)
        subprocess.run(["systemctl", "daemon-reload"], check=True, timeout=5)

    def test_managed_deadline_kills_term_ignoring_group_and_releases_callback(self):
        child = self.f.path / "descendant"
        self.script("submit", f"trap '' TERM\nsleep 30 &\necho $! >{child}\nwait\n")
        self.install_parent()
        read, write = os.pipe()
        start = time.monotonic()
        process = subprocess.Popen(
            ["systemctl", "start", self.t.parent],
            pass_fds=(write,),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        os.close(write)
        try:
            out, err = process.communicate(timeout=4)
            self.assertNotEqual(process.returncode, 0, out + err)
            status = subprocess.check_output(
                ["systemctl", "show", self.t.parent, "-p", "ExecStartPost", "--value"],
                text=True,
            )
            self.assertIn("status=124", status)
            self.assertLess(time.monotonic() - start, 3)
            self.assertTrue(
                select.select([read], [], [], 0.3)[0], "descendant retained callback"
            )
            self.assertEqual(os.read(read, 1), b"")
            pid = child.read_text().strip()
            proc = Path("/proc") / pid / "stat"
            self.assertTrue(
                not proc.exists()
                or proc.read_text().rsplit(") ", 1)[1].startswith("Z ")
            )
        finally:
            os.close(read)
            if process.poll() is None:
                process.kill()
                process.communicate()

    def test_sigkill_dispatcher_cancels_child_and_releases_launch_lock(self):
        child = self.f.path / "locked-child"
        self.script(
            "submit",
            f"exec 9<>{self.f.control}/launch.flock\nflock -w 0 9\necho $$ >{child}\nexec sleep 30\n",
        )
        self.install_parent()
        process = subprocess.Popen(
            ["systemctl", "start", self.t.parent],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            deadline = time.monotonic() + 2
            while not child.exists():
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.01)
            pid = int(
                subprocess.check_output(
                    ["systemctl", "show", self.t.parent, "-p", "ControlPID", "--value"],
                    text=True,
                )
            )
            os.kill(pid, 9)
            process.communicate(timeout=2)
            self.assertNotEqual(process.returncode, 0)
            with (self.f.control / "launch.flock").open("r+") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            child_pid = child.read_text().strip()
            proc = Path("/proc") / child_pid / "stat"
            self.assertTrue(
                not proc.exists()
                or proc.read_text().rsplit(") ", 1)[1].startswith("Z ")
            )
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()

    def test_direct_submission_without_parent_deadline_is_refused(self):
        self.script("submit", "touch " + str(self.f.path / "should-not-exist") + "\n")
        self.assertEqual(self.managed("submit").returncode, 64)
        self.assertFalse((self.f.path / "should-not-exist").exists())

    def test_parent_deadline_covers_post_start_before_managed_entry(self):
        self.install_parent("/bin/sleep 30")
        start = time.monotonic()
        result = subprocess.run(
            ["systemctl", "start", self.t.parent], capture_output=True, timeout=5
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertLess(time.monotonic() - start, 4)
        self.assertEqual(
            subprocess.check_output(
                ["systemctl", "show", self.t.parent, "-p", "Result", "--value"],
                text=True,
            ).strip(),
            "timeout",
        )

    def test_timer_expiry_runs_clr_independent_retirement(self):
        self.script("rollback", self.f.s.rollback(self.t))
        self.install_parent()
        self.arm_recovery()
        self.f.enabled()
        expiry = self.t.recovery + "-expiry.timer"
        (self.parent_file.parent / expiry).write_text(
            "[Timer]\nOnActiveSec=200ms\nAccuracySec=1ms\nUnit="
            + self.t.recovery
            + ".service\n"
        )
        subprocess.run(["systemctl", "daemon-reload"], check=True, timeout=5)
        subprocess.run(["systemctl", "start", expiry], check=True, timeout=5)
        deadline = time.monotonic() + 5
        while (
            not (self.f.control / "retired").is_dir()
            or (self.f.control / "enabled").exists()
        ):
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)
        result = subprocess.check_output(
            [
                "systemctl",
                "show",
                self.t.recovery + ".service",
                "-p",
                "Result",
                "--value",
            ],
            text=True,
        ).strip()
        self.assertEqual(result, "success")

    def stalled_worker(self, ignore_term=False):
        self.install_parent()
        self.script("submit", self.f.s.submit(self.t))
        self.script("rollback", self.f.s.rollback(self.t))
        held, release = self.f.path / "worker-held", self.f.path / "release-worker"
        stall = "trap '' TERM\n" if ignore_term else ""
        stall += f"touch {held}\nwhile test ! -e {release}; do sleep .02; done\n"
        worker = self.f.s.worker(self.t).replace(
            "start_stamp=", stall + "start_stamp=", 1
        )
        worker = worker.split("exec /usr/bin/dotnet ", 1)[0]
        worker += f"touch {self.f.path}/escaped\nexec sleep 60\n"
        self.script("worker", worker)
        self.arm_recovery()
        self.f.enabled()
        subprocess.run(["systemctl", "start", self.t.parent], check=True, timeout=4)
        deadline = time.monotonic() + 4
        while not held.exists():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)
        return release

    def assert_cancelled(self, inode):
        self.assertTrue((self.f.control / "retired").is_dir())
        self.assertFalse((self.f.control / "enabled").exists())
        self.assertFalse((self.f.path / "escaped").exists())
        self.assertFalse((self.f.control / "service.log").exists())
        self.assertEqual((self.f.control / "launch.flock").stat().st_ino, inode)
        self.assertEqual(
            subprocess.check_output(
                ["systemctl", "show", self.t.unit, "-p", "MainPID", "--value"],
                text=True,
            ).strip(),
            "0",
        )
        with (self.f.control / "launch.flock").open("r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_manual_rollback_cancels_term_ignoring_admitted_lock_holder(self):
        release = self.stalled_worker(ignore_term=True)
        inode = (self.f.control / "launch.flock").stat().st_ino
        start = time.monotonic()
        result = self.managed("rollback")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLess(time.monotonic() - start, 20)
        release.touch()
        self.assert_cancelled(inode)

    def test_timer_rollback_cancels_admitted_lock_holder(self):
        release = self.stalled_worker()
        inode = (self.f.control / "launch.flock").stat().st_ino
        expiry = self.t.recovery + "-expiry.timer"
        (self.parent_file.parent / expiry).write_text(
            "[Timer]\nOnActiveSec=100ms\nAccuracySec=1ms\nUnit="
            + self.t.recovery
            + ".service\n"
        )
        subprocess.run(["systemctl", "daemon-reload"], check=True, timeout=5)
        subprocess.run(["systemctl", "start", expiry], check=True, timeout=5)
        deadline = time.monotonic() + 5
        while not (self.f.control / "retired").exists():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)
        # Observe timer-only completion; a manual start could hide its failure.
        while True:
            status = dict(
                line.split("=", 1)
                for line in subprocess.check_output(
                    [
                        "systemctl",
                        "show",
                        self.t.recovery + ".service",
                        "-p",
                        "Result",
                        "-p",
                        "ActiveState",
                    ],
                    text=True,
                ).splitlines()
            )
            if status == {"Result": "success", "ActiveState": "inactive"}:
                break
            self.assertLess(time.monotonic(), deadline, status)
            time.sleep(0.02)
        release.touch()
        self.assert_cancelled(inode)

    def test_worker_admission_has_independent_deadline(self):
        release = self.stalled_worker()
        deadline = time.monotonic() + 8
        while (
            subprocess.check_output(
                ["systemctl", "show", self.t.unit, "-p", "MainPID", "--value"],
                text=True,
            ).strip()
            != "0"
        ):
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.05)
        self.assertEqual(
            subprocess.check_output(
                ["systemctl", "show", self.t.unit, "-p", "Result", "--value"], text=True
            ).strip(),
            "timeout",
        )
        release.touch()
        self.assertFalse((self.f.path / "escaped").exists())
        with (self.f.control / "launch.flock").open("r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_recovery_retries_cleanup_failure_after_durable_retirement(self):
        self.install_parent()
        self.script("rollback", self.f.s.rollback(self.t))
        self.arm_recovery()
        self.f.enabled()
        unit = self.t.recovery + ".service"
        with (self.f.control / "launch.flock").open("r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            result = subprocess.run(
                ["systemctl", "start", unit], capture_output=True, timeout=5
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue((self.f.control / "retired").is_dir())
            self.assertFalse((self.f.control / "enabled").exists())
        deadline = time.monotonic() + 6
        while True:
            status = dict(
                line.split("=", 1)
                for line in subprocess.check_output(
                    [
                        "systemctl",
                        "show",
                        unit,
                        "-p",
                        "Result",
                        "-p",
                        "NRestarts",
                        "-p",
                        "ActiveState",
                    ],
                    text=True,
                ).splitlines()
            )
            if (
                status["Result"] == "success"
                and int(status["NRestarts"]) >= 1
                and status["ActiveState"] == "inactive"
            ):
                break
            self.assertLess(time.monotonic(), deadline, status)
            time.sleep(0.05)

    def test_actual_parent_dispatch_worker_readiness_and_retirement(self):
        # Only the signed host is replaced. The generated shell, locks, systemd
        # parsing, PID, cgroup and deadline run through their real boundaries.
        (self.f.payload / "SshService.dll").write_text("""set -eu
while test "$#" -gt 0; do
 case "$1" in
 --pid-file) pid=$2;;
 --ready-file) ready=$2;;
 --startup-token) token=$2;;
 esac
 shift 2
done
printf '%s\\n' "$$" >"$pid"
trap 'rm -f "$ready"; exit 0' TERM
sleep 4
printf '%s %s\\n' "$$" "$token" >"$ready"
while :; do sleep .1; done
""")
        for path in self.f.payload.iterdir():
            path.chmod(0o600)
        artifacts = {
            name: hashlib.sha256((self.f.payload / name).read_bytes()).hexdigest()
            for name in self.t.artifacts
        }
        self.t = replace(self.t, artifacts=artifacts)
        self.f.t = self.t
        self.install_parent()
        for name, generator in (
            ("submit", self.f.s.submit),
            ("worker", self.f.s.worker),
            ("rollback", self.f.s.rollback),
        ):
            script = generator(self.t)
            if name == "worker":
                script = script.replace("exec /usr/bin/dotnet ", "exec /bin/sh ")
            self.script(name, script)
        self.arm_recovery()
        self.f.enabled()
        start = time.monotonic()
        result = subprocess.run(
            ["systemctl", "start", self.t.parent],
            capture_output=True,
            text=True,
            timeout=4,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLess(time.monotonic() - start, 3)
        self.assertFalse((self.f.control / "service.ready").exists())
        deadline = time.monotonic() + 8
        while not (self.f.control / "service.ready").exists():
            self.assertLess(
                time.monotonic(),
                deadline,
                subprocess.check_output(
                    ["journalctl", "-u", self.t.unit, "--no-pager"], text=True
                ),
            )
            time.sleep(0.05)
        pid, token = (self.f.control / "service.ready").read_text().split()
        self.assertEqual(token, self.t.generation)
        self.assertEqual(
            subprocess.check_output(
                ["systemctl", "show", self.t.unit, "-p", "MainPID", "--value"],
                text=True,
            ).strip(),
            pid,
        )
        self.assertIn(self.t.unit, Path("/proc/" + pid + "/cgroup").read_text())
        self.assertNotIn(self.t.parent, Path("/proc/" + pid + "/cgroup").read_text())
        self.assertFalse(Path("/proc/" + pid + "/fd/9").exists())
        subprocess.run(["systemctl", "stop", self.t.parent], check=True, timeout=5)
        self.assertTrue(
            Path("/proc/" + pid).exists(), "separate worker died with benign parent"
        )
        result = self.managed("rollback")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.f.control / "retired").is_dir())
        self.assertFalse((self.f.control / "service.log").exists())
        self.assertFalse((self.f.control / "service.ready").exists())
        self.assertNotEqual(self.managed("submit").returncode, 0)
        self.assertFalse((self.f.control / "service.log").exists())


if __name__ == "__main__":
    unittest.main()
