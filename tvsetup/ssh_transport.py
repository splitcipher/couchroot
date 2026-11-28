"""Host-key-pinned root SSH transport: setup without an SDB session or worker.

The TV's managed SSH service starts from its boot hook and does not depend on
Developer Mode, the SDK host setting or the root agent. Every operation is one
bounded ``ssh`` invocation whose script is fed on standard input, journalled
before submission and after completion. There are no retries: a timeout or lost
connection leaves the outcome unknown and is reported as such.

Select it with ``TV_SETUP_SSH_STATE`` (see ``connect``). The state directory
holds only the client identity and the pinned ``known_hosts``.
"""

import json
import os
import re
import subprocess
import uuid
from pathlib import Path

from .common import Refused, atomic_json, sha
from .transport import (
    Q,
    Transport,
    compare_identity_probe,
    identity_probe_script,
    managed_guard,
    managed_guard_refusal,
)

STAGE = "/opt/usr/home/owner/share/tmp/sdk_tools"
PACKAGE_TYPES = {".wgt": "wgt", ".tpk": "tpk"}
ENV = "TV_SETUP_SSH_STATE"
# Never start a second installer beside one that is already running.
INSTALLER_IDLE = '! ps -eo comm | grep -E "^(pkgcmd|pkgmgr|wrt-installer|wgt-installer)$"\n'


def connect(profile, evidence):
    """The SSH transport when a state directory is configured, otherwise SDB."""
    state = os.environ.get(ENV)
    return SshTransport(profile, evidence, state) if state else Transport(profile, evidence)


def private_file(path, what):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise Refused(what + " is missing or is a symlink")
    if path.stat().st_mode & 0o077 and what == "SSH identity":
        raise Refused("SSH identity must not be readable by other users")
    return path


class SshTransport(Transport):
    program = "ssh"

    def __init__(self, profile, evidence, state):
        self.profile, self.evidence = profile, Path(evidence)
        self.identity_diagnostics = []
        self.native_bundle = None
        self.root_acquisition = dict(kind="ssh")
        self.evidence.mkdir(parents=True, exist_ok=True, mode=0o700)
        state = Path(state).expanduser()
        self.identity = private_file(state / "client_rsa", "SSH identity")
        self.known_hosts = private_file(state / "known_hosts", "Pinned host key")
        # Exactly one pinned key, for exactly the configured destination.
        pins = [line.split() for line in self.known_hosts.read_text().splitlines() if line.strip()]
        if len(pins) != 1 or len(pins[0]) < 3 or pins[0][0] != profile["host"]:
            raise Refused("Pinned host key does not belong to the selected device")
        self.identity_diagnostics = compare_identity_probe(
            profile,
            self._execute(identity_probe_script().replace("PROFILE_RUNTIME", Q(profile["runtime"]))),
        )
        if self.identity_diagnostics:
            atomic_json(
                self.evidence / "identity-diagnostics.json",
                {"differences": [dict(field=f, expected=e, found=g) for f, e, g in self.identity_diagnostics]},
            )
        self._execute(managed_guard(profile) + 'test "$(id -u)" = 0\n')

    def close(self):
        pass

    def argv(self, command):
        return [
            self.program, "-F", "/dev/null", "-T", "-p", "22", "-i", str(self.identity),
            "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "PasswordAuthentication=no",
            "-o", "StrictHostKeyChecking=yes", "-o", "UserKnownHostsFile=" + str(self.known_hosts),
            "-o", "GlobalKnownHostsFile=/dev/null", "-o", "ConnectTimeout=10",
            "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=3", "-o", "LogLevel=ERROR",
            "root@" + self.profile["host"], command,
        ]

    def run(self, command, data, timeout, label):
        """One submission. Returns (exit code, stdout bytes, stderr text)."""
        record = self.evidence / (label + "-" + uuid.uuid4().hex + ".json")
        request = dict(command=command, input_sha256=sha(data), input_bytes=len(data), timeout=timeout)
        if label != "upload":
            request["script"] = data.decode()
        # Privileged reads can carry pairing credentials: keep their raw frame
        # out of the journal. The redacted values are returned to the caller.
        private = label == "read"
        atomic_json(record, dict(state="submitted", request=request))
        try:
            result = subprocess.run(self.argv(command), input=data, capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            atomic_json(record, dict(state="timed-out", request=request))
            raise Refused("SSH command timed out; outcome unknown; inspect private evidence: " + str(record)) from None
        stderr = result.stderr.decode(errors="replace")
        atomic_json(record, dict(
            state="completed", request=request, exit_code=result.returncode,
            stdout="omitted: privileged read" if private else result.stdout.decode(errors="replace"),
            stderr=stderr,
        ))
        # OpenSSH itself exits 255 for connection, authentication and host-key failures.
        if result.returncode == 255:
            raise Refused("SSH connection failed or was lost; outcome unknown; inspect private evidence: " + str(record))
        return result.returncode, result.stdout, stderr

    def _execute(self, script, timeout=30, label="ssh", *, preamble=""):
        guard, marker = managed_guard(self.profile), None
        if guard and script.startswith(guard):
            marker = "TVSETUP_MANAGED_GUARD_OK_" + uuid.uuid4().hex
            script = (
                preamble + guard + "printf '%s\\n' " + Q(marker) + "\n" + script[len(guard):]
            )
        else:
            script = preamble + script
        code, stdout, stderr = self.run("/bin/sh", script.encode(), timeout, label)
        stdout = stdout.decode(errors="replace")
        if marker is None:
            guard_ok = True
        elif stdout.startswith(marker + "\n"):
            guard_ok = True
            stdout = stdout[len(marker) + 1:]
        elif "\n" + marker + "\n" in stdout:
            guard_ok = True
            stdout = stdout.replace("\n" + marker + "\n", "\n", 1)
        else:
            guard_ok = False
        if code != 0:
            failure = Refused(
                "SSH command completed with exit code " + str(code)
                + "; inspect private evidence in " + str(self.evidence)
            )
            # Callers keep this as the operation's log, as with the SDK path.
            failure.output = "" if label == "read" else stdout + stderr
            if not guard_ok:
                wrapped = managed_guard_refusal(
                    failure, self.identity_diagnostics, prefix=str(failure)
                )
                wrapped.output = failure.output
                raise wrapped
            raise failure
        return stdout

    def sdk(self, script, timeout=30):
        # Inherited snapshot parsing is reused; this runs as root, and is not
        # evidence of what the SDK user may read.
        return self._execute(script, timeout)

    def launch_hub(self):
        """Restart Minimal Hub in the owner session context over root SSH (QN90A)."""
        if self.profile["id"] != "qn90a":
            raise Refused("SSH Hub activation is QN90A-only")
        unit = "tv-setup-activate-" + uuid.uuid4().hex[:12]
        cmd = (
            "/usr/bin/app_launcher -k MiniHub001.Hub || true; "
            "i=0; while [ $i -lt 10 ]; do "
            "case \"$(/usr/bin/app_launcher -r MiniHub001.Hub 2>&1 || true)\" in "
            "*\"result: running\"*) sleep 0.2; i=$((i+1));; *) break;; esac; done; "
            "/usr/bin/app_launcher -s MiniHub001.Hub"
        )
        return self.root(
            f"systemd-run --unit={unit} --service-type=oneshot "
            "-p TimeoutStartSec=30s -p TimeoutStopSec=5s "
            "-p User=5001 -p Group=100 -p SmackProcessLabel=User "
            "--setenv=DBUS_SESSION_BUS_ADDRESS=kernel:path=/sys/fs/kdbus/5001-user/bus "
            "--setenv=XDG_RUNTIME_DIR=/run/user/5001 "
            f"/bin/sh -c {Q(cmd)}\n"
        )

    def foreground_app(self, timeout=10.0):
        """Read current fullscreen app ID without full snapshot SQLite overhead."""
        out = self._execute(
            "vconftool get memory/appfw/current_fullscreen_appid 2>/dev/null || true\n",
            timeout=max(1.0, float(timeout)),
            label="read",
        )
        for line in out.splitlines():
            if "value =" in line:
                value = line.split("value =", 1)[1].strip()
                return re.sub(r"(?:^|\s+)\([^()]*\)$", "", value).strip()
        return ""

    def root(self, script, namespace=False, cleanup_index=None, *, json_reads=False):
        if cleanup_index is not None or json_reads:
            raise Refused("Allowlisted cleanup needs the managed SDK transport")
        if namespace:
            if self.profile["id"] != "s90d":
                raise Refused("Writable-cache/mount-namespace operation is S90D-only")
            script = "nsenter -t 1 -m -- sh -c " + Q("set -eu\n" + script)
        return self._execute(managed_guard(self.profile) + "set -eu\n" + script, 360)

    def root_reads(self, queries):
        script = "set -eu\nTV_SETUP_READ_TMP=$(mktemp)\ntrap 'rm -f \"$TV_SETUP_READ_TMP\"' EXIT\nprintf '{'\n"
        for index, (name, command) in enumerate(queries.items()):
            if not re.fullmatch("[a-zA-Z0-9_]+", name):
                raise Refused("Invalid privileged result name")
            script += "(\n" + command + '\n) >"$TV_SETUP_READ_TMP"\n'
            script += "printf " + Q(("," if index else "") + json.dumps(name) + ':"') + "\n"
            script += "od -An -v -tx1 <\"$TV_SETUP_READ_TMP\" | tr -d ' \\n'\nprintf '\"'\n"
        script += "printf '}\\n'\n"
        from .worker import decode_reads

        # Same decoding and pairing-credential redaction as the SDB worker.
        data = decode_reads(self._execute(managed_guard(self.profile) + script, 120, "read"))
        if set(data) != set(queries):
            raise Refused("Incomplete privileged read results")
        return data

    def push(self, source, target, *, mode="600", label=None):
        """Write exact bytes to a new path: never overwrite, verify, then publish."""
        data, target = Path(source).read_bytes(), str(target)
        if not target.startswith("/") or "\n" in target:
            raise Refused("Upload target must be an absolute path")
        new = target + ".ssh-" + uuid.uuid4().hex
        code, _, _ = self.run(
            "umask 077; test ! -e " + Q(target) + " && test ! -L " + Q(target) + " && cat >" + Q(new)
            + " || { rm -f " + Q(new) + "; exit 1; }",
            data, 300, "upload",
        )
        if code != 0:
            raise Refused("Upload refused: the target exists or its directory is not writable")
        self._execute(
            "set -eu\nnew=" + Q(new) + "\ntrap 'rm -f \"$new\"' EXIT\n"
            + 'test "$(sha256sum "$new" | cut -d \' \' -f1)" = ' + sha(data) + "\n"
            + "chmod " + Q(mode) + ' "$new"\n'
            + ("chsmack -a " + Q(label) + ' "$new"\n' if label else "")
            + "test ! -e " + Q(target) + '\nmv "$new" ' + Q(target) + "\n",
            60,
        )

    def install_local(self, path):
        """Install a locally signed package with the TV's own package manager."""
        path = Path(path)
        kind = PACKAGE_TYPES.get(path.suffix)
        if kind is None:
            raise Refused("Only signed WGT or TPK packages can be installed")
        stage = STAGE + "/tv-setup-ssh-" + uuid.uuid4().hex + path.suffix
        digest = sha(path.read_bytes())
        # Uploaded root-only; it becomes readable to the package manager only
        # inside the guarded script below, after ownership and bytes are checked.
        self.push(path, stage)
        parents, directory = "", ""
        for part in STAGE.strip("/").split("/"):
            directory += "/" + part
            parents += "test ! -L " + Q(directory) + "\ntest -d " + Q(directory) + "\n"
        return self._execute(
            managed_guard(self.profile) + "set -eu\nPATH=/usr/bin:/bin; export PATH\n"
            + INSTALLER_IDLE + parents
            + 'test ! -L "$stage"\ntest -f "$stage"\ntest "$(stat -c %u:%g "$stage")" = 0:0\n'
            + 'test "$(sha256sum "$stage" | cut -d \' \' -f1)" = ' + digest + "\n"
            # Samsung's own staging contract: a User-labelled, read-only file.
            + 'chmod 444 "$stage"\nchsmack -a User "$stage"\n'
            + 'test "$(sha256sum "$stage" | cut -d \' \' -f1)" = ' + digest + "\n"
            + "echo TVSETUP_INSTALL_START\n"
            + "/usr/bin/pkgcmd -i -t " + kind + ' -p "$stage" -q -G\n',
            240,
            # Register cleanup strictly before managed_guard can exit the script.
            preamble="stage=" + Q(stage) + "\ntrap 'rm -f \"$stage\"' EXIT HUP INT TERM\n",
        )
