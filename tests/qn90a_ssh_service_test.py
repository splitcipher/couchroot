import concurrent.futures
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import tempfile
import time
import unittest

REPO = Path(__file__).resolve().parents[1]
PROJECT = REPO / "research/qn90a-ssh-service/SshService.csproj"
PROBE = REPO / "tests/qn90a-ssh-probe/Probe.csproj"


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class SshServiceTest(unittest.TestCase):
    def test_openssh_protocol(self):
        if shutil.which("ssh") is None or shutil.which("ssh-keygen") is None:
            self.skipTest("OpenSSH client tools are unavailable")
        subprocess.run(
            ["dotnet", "build", str(PROBE), "-c", "Release", "--nologo", "-v", "quiet"],
            check=True,
            timeout=90,
            cwd=REPO,
        )
        with tempfile.TemporaryDirectory(prefix="qn90a-ssh-test-") as directory:
            work = Path(directory)
            identity = work / "client"
            wrong_identity = work / "wrong"
            host_key = work / "host"
            for key in (identity, wrong_identity, host_key):
                subprocess.run(
                    ["ssh-keygen", "-q", "-t", "rsa", "-b", "3072", "-N", "", "-f", str(key)],
                    check=True,
                    timeout=30,
                )
            port = free_port()
            pid_file = work / "service.pid"
            ready_file = work / "service.ready"
            startup_token = "a" * 32
            known_hosts = work / "known_hosts"
            host_public = subprocess.run(
                ["ssh-keygen", "-y", "-f", str(host_key)],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
            known_hosts.write_text(f"[127.0.0.1]:{port} {host_public}\n")
            output_dir = PROJECT.parent / "bin/Release/netcoreapp3.1"
            service_command = [
                "dotnet",
                str(output_dir / "SshService.dll"),
                "--bind", "127.0.0.1",
                "--port", str(port),
                "--host-key", str(host_key),
                "--authorized-key", str(identity) + ".pub",
                "--pid-file", str(pid_file),
                "--ready-file", str(ready_file),
                "--startup-token", startup_token,
                "--bind-retry-seconds", "2",
                "--allow-non-root",
                "--session-lifetime-minutes", "5",
            ]
            service_environment = {**os.environ, "DOTNET_ROLL_FORWARD": "Major"}
            occupied = socket.socket()
            occupied.bind(("127.0.0.1", port))
            occupied.listen()
            service = subprocess.Popen(
                service_command,
                cwd=output_dir,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=service_environment,
            )
            try:
                deadline = time.monotonic() + 15
                while not pid_file.exists():
                    if service.poll() is not None or time.monotonic() > deadline:
                        stdout, stderr = service.communicate(timeout=2)
                        self.fail(f"service did not start: {service.returncode}\n{stdout}\n{stderr}")
                    time.sleep(0.05)

                self.assertFalse(ready_file.exists(), "PID ownership is not listener readiness")
                time.sleep(0.3)
                self.assertIsNone(service.poll(), "Bind retries should keep the service alive")
                occupied.close()

                def ssh(command=None, identity_file=identity, extra=(), input_text=None):
                    argv = [
                        "ssh", "-T", "-p", str(port),
                        "-i", str(identity_file),
                        "-o", "BatchMode=yes",
                        "-o", "IdentitiesOnly=yes",
                        "-o", "IdentityAgent=none",
                        "-o", "PasswordAuthentication=no",
                        "-o", "KbdInteractiveAuthentication=no",
                        "-o", "StrictHostKeyChecking=yes",
                        "-o", f"UserKnownHostsFile={known_hosts}",
                        "-o", "GlobalKnownHostsFile=/dev/null",
                        "-o", "ConnectTimeout=5",
                        "-o", "ConnectionAttempts=1",
                        "-o", "LogLevel=ERROR",
                        *extra,
                        "root@127.0.0.1",
                    ]
                    if command is not None:
                        argv.append(command)
                    return subprocess.run(
                        argv,
                        input=input_text,
                        capture_output=True,
                        text=True,
                        timeout=15,
                    )

                def restart_service():
                    nonlocal service
                    service = subprocess.Popen(
                        service_command,
                        cwd=output_dir,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                        env=service_environment,
                    )
                    deadline = time.monotonic() + 15
                    while time.monotonic() < deadline:
                        if service.poll() is not None:
                            stdout, stderr = service.communicate()
                            self.fail(f"service restart failed: {stdout}\n{stderr}")
                        result = ssh("true")
                        if result.returncode == 0:
                            return
                        time.sleep(0.1)
                    self.fail("service did not become ready after restart")

                deadline = time.monotonic() + 15
                while True:
                    readiness = ssh("true")
                    if readiness.returncode == 0:
                        break
                    if service.poll() is not None or time.monotonic() > deadline:
                        if service.poll() is None:
                            service.kill()
                        stdout, stderr = service.communicate()
                        self.fail(f"listener did not become ready: rc={readiness.returncode}\n{readiness.stdout}\n{readiness.stderr}\n{stdout}\n{stderr}")
                    time.sleep(0.05)

                self.assertEqual(ready_file.read_text(), f"{service.pid} {startup_token}\n")

                # A second arrival must not prune the first client's live KEX.
                with socket.create_connection(("127.0.0.1", port), timeout=2) as first:
                    first.settimeout(0.4)
                    self.assertTrue(first.recv(4096).startswith(b"SSH-"))
                    with socket.create_connection(("127.0.0.1", port), timeout=2) as second:
                        second.recv(4096)
                        with self.assertRaises(socket.timeout):
                            while first.recv(4096):
                                pass
                            self.fail("Second arrival closed an unfinished handshake")
                time.sleep(0.2)

                for mode in ("stdout", "stderr", "mixed", "forward"):
                    with self.subTest(flow_control=mode):
                        probe = subprocess.run(
                            ["dotnet", str(PROBE.parent / "bin/Release/netcoreapp3.1/Probe.dll"),
                             "127.0.0.1", str(port), str(identity), str(host_key), mode],
                            capture_output=True, text=True, timeout=20, env=service_environment,
                        )
                        self.assertEqual(probe.returncode, 0, probe.stdout + probe.stderr)

                for _ in range(4):
                    socket.create_connection(("127.0.0.1", port), timeout=2).close()
                time.sleep(0.2)

                result = ssh("printf stdout-ok; printf stderr-ok >&2; exit 7")
                self.assertEqual(result.returncode, 7, result)
                self.assertIn("stdout-ok", result.stdout)
                self.assertNotIn("stderr-ok", result.stdout)
                self.assertIn("stderr-ok", result.stderr)

                result = ssh("head -c 1048576 /dev/zero | tr '\\000' 'x' >&2")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(len(result.stderr), 1048576)
                self.assertEqual(result.stdout, "")

                result = ssh("id")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("uid=", result.stdout)

                result = ssh(input_text="printf shell-ok; exit 0\n")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("shell-ok", result.stdout)

                result = ssh("sleep 2 & echo $!")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(result.stdout.strip().isdigit(), result)

                result = ssh("true", identity_file=wrong_identity)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Permission denied", result.stderr)

                result = ssh("true", extra=("-o", "PubkeyAuthentication=no"))
                self.assertNotEqual(result.returncode, 0)

                result = ssh(extra=("-W", "127.0.0.1:80"))
                self.assertEqual(result.returncode, 255, result)
                # ERROR suppresses the channel-open reason. The protocol probe
                # above verifies reason 1; do not infer it from client log text.
                self.assertIn("stdio forwarding failed", result.stderr)

                result = ssh("sftp", extra=("-s",))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("subsystem request failed", result.stderr)

                with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                    results = list(pool.map(lambda i: ssh(f"printf concurrent-{i}"), range(4)))
                for i, result in enumerate(results):
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn(f"concurrent-{i}", result.stdout)

                # Automation use: bursts of short sessions, payloads on standard
                # input, and commands that leave a descendant holding the pipes.
                with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
                    results = list(pool.map(lambda i: ssh(f"sleep 0.3; printf burst-{i}"), range(12)))
                for i, result in enumerate(results):
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout, f"burst-{i}")
                payload = "".join(f"line {i} \u00e9\n" for i in range(120000))
                result = ssh("cat | shasum -a 256 | cut -d ' ' -f1", input_text=payload)
                import hashlib
                self.assertEqual(result.stdout.strip(), hashlib.sha256(payload.encode()).hexdigest(), result.stderr)
                result = ssh("/bin/sh -s first", input_text='printf "%s-%s" "$1" script; exit 5\n')
                self.assertEqual((result.returncode, result.stdout), (5, "first-script"), result.stderr)
                started = time.monotonic()
                result = ssh("sleep 30 & printf before-exit; exit 3")
                self.assertEqual((result.returncode, result.stdout), (3, "before-exit"), result.stderr)
                self.assertLess(time.monotonic() - started, 12, "a lingering descendant held the session open")
                result = ssh("kill -9 $$")
                self.assertEqual(result.returncode, 137, result.stderr)

                held = [socket.create_connection(("127.0.0.1", port), timeout=2) for _ in range(4)]
                try:
                    time.sleep(16)
                    result = ssh("true")
                    self.assertEqual(result.returncode, 0, result.stderr)
                finally:
                    for connection in held:
                        connection.close()

                duplicate = subprocess.run(
                    service_command,
                    cwd=output_dir,
                    capture_output=True,
                    text=True,
                    timeout=10,
                    env=service_environment,
                )
                self.assertEqual(duplicate.returncode, 64, duplicate)
                self.assertEqual(ready_file.read_text(), f"{service.pid} {startup_token}\n", "Duplicate must not clear owner readiness")

                # Exercise runtime-dispatched shutdown while a command is alive.
                # Linux/TV uses a session group; macOS has no /usr/bin/setsid
                # and only promises termination of the directly owned process.
                active_command = (
                    "sh -c 'trap \"\" TERM; exec sleep 30' </dev/null >/dev/null 2>&1 & echo $!; wait"
                    if Path("/usr/bin/setsid").exists() else "echo $$; exec sleep 30"
                )
                child = subprocess.Popen(
                    ["ssh", "-F", "/dev/null", "-T", "-p", str(port), "-i", str(identity),
                     "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none",
                     "-o", f"UserKnownHostsFile={known_hosts}", "-o", "StrictHostKeyChecking=yes",
                     "root@127.0.0.1", active_command],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                )
                try:
                    descendant = int(child.stdout.readline().strip())
                    self.assertEqual(subprocess.run(["ps", "-p", str(descendant)], capture_output=True).returncode, 0)
                    service.send_signal(signal.SIGTERM)
                    stdout, stderr = service.communicate(timeout=10)
                    child.communicate(timeout=5)
                finally:
                    if child.poll() is None:
                        child.kill()
                        child.communicate(timeout=5)
                self.assertEqual(service.returncode, 0, f"{stdout}\n{stderr}")
                self.assertIn("SshService: shutdown complete", stderr)
                self.assertFalse(ready_file.exists(), "TERM must dispose readiness without an external stop script")
                state = subprocess.run(["ps", "-p", str(descendant), "-o", "stat="], capture_output=True, text=True)
                self.assertTrue(state.returncode != 0 or state.stdout.strip().startswith("Z"), "TERM-ignoring descendant survived managed shutdown")
                restart_service()
                service.kill()
                service.communicate(timeout=5)
                restart_service()
                service.terminate()
                stdout, stderr = service.communicate(timeout=5)
                self.assertEqual(service.returncode, 0, stderr)
                self.assertIn("SshService: shutdown complete", stderr)
                self.assertFalse(ready_file.exists())
                # Exhausted retry and cancellation both leave no false readiness.
                with socket.socket() as blocked:
                    blocked.bind(("127.0.0.1", port))
                    blocked.listen()
                    ready_file.write_text("stale readiness\n")
                    service = subprocess.Popen(service_command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                               text=True, env=service_environment)
                    stdout, stderr = service.communicate(timeout=6)
                    # An address that never became available is a fault a supervisor
                    # may retry, unlike a configuration error or a duplicate instance.
                    self.assertEqual(service.returncode, 70, stderr)
                    self.assertFalse(ready_file.exists())
                    service = subprocess.Popen(service_command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                               text=True, env=service_environment)
                    deadline = time.monotonic() + 3
                    while pid_file.read_text().strip() != str(service.pid):
                        self.assertLess(time.monotonic(), deadline)
                        time.sleep(0.02)
                    service.terminate()
                    stdout, stderr = service.communicate(timeout=5)
                    self.assertEqual(service.returncode, 0, stderr)
                    self.assertFalse(ready_file.exists())
                restart_service()
                result = ssh("true")
                self.assertEqual(result.returncode, 0, result.stderr)
            finally:
                occupied.close()
                if service.poll() is None:
                    service.send_signal(signal.SIGTERM)
                    try:
                        service.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        service.kill()
                        service.wait(timeout=5)
                stdout, stderr = service.communicate()
                if service.returncode not in (0, -signal.SIGTERM, 128 + signal.SIGTERM):
                    self.fail(f"service failed: {service.returncode}\n{stdout}\n{stderr}")
            self.assertTrue(pid_file.exists(), "PID metadata should remain informational, not a stale lock")


if __name__ == "__main__":
    unittest.main()
