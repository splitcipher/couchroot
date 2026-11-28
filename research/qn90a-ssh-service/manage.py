#!/usr/bin/env python3
"""Explicitly targeted SSH research manager. S90D is offline preparation only."""
import argparse
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import uuid

from tvsetup.common import PRIVATE, Refused, atomic_json, lock
from tvsetup.fieldkit import configured_profile, load_site
from tvsetup.transport import Transport, managed_guard
from ssh_profiles import DEVICES, HOOK, QN90A_BASELINE

HERE = Path(__file__).resolve().parent
PROJECT = HERE / "SshService.csproj"
BUILD = HERE / "bin/Release/netcoreapp3.1"
ARTIFACTS = (
    "SshService.dll", "SshService.deps.json", "SshService.runtimeconfig.json",
    "Microsoft.DevTunnels.Ssh.dll", "Microsoft.DevTunnels.Ssh.Keys.dll", "Microsoft.DevTunnels.Ssh.Tcp.dll",
)
Q = shlex.quote
DEFAULT_HOOK = object()


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def run(argv, **kwargs):
    return subprocess.run([str(x) for x in argv], check=True, **kwargs)


def hashes(expected):
    return "".join(
        f'test ! -L {Q(path)}\ntest "$(sha256sum {Q(path)} | cut -d \' \' -f1)" = {value}\n'
        for path, value in expected
    )


class Manager:
    def __init__(self, state, *, device):
        if device not in DEVICES:
            raise Refused("Select an explicit supported SSH device")
        self.device = device
        self.spec = DEVICES[device]
        self.profile = configured_profile(device, load_site())
        if self.profile['id'] != device or self.profile['host_sha256'] != self.spec.host_sha256:
            raise Refused("SSH and enrolled safety profiles disagree")
        # Bind physical identity, destination, firmware, signing trust and safety
        # pins. Never infer a device from a directory name or borrow another key.
        self.target = self.current_target()
        self.state = Path(state).resolve()
        self.ledger_path = self.state / "ledger.json"
        self.binding_path = self.state / "target.json"
        self.identity = self.state / "client_rsa"
        self.wrong_identity = self.state / "wrong_rsa"
        if self.binding_path.exists() or self.binding_path.is_symlink():
            self.check_target()
        else:
            if self.state.exists() and any(self.state.iterdir()):
                raise Refused("Unbound/legacy state is untouched; use a new device-specific state directory")
            self.state.mkdir(parents=True, exist_ok=True, mode=0o700)
            try:
                with self.binding_path.open('x') as output:
                    json.dump(self.target, output, sort_keys=True)
                self.binding_path.chmod(0o600)
            except FileExistsError:
                self.check_target()
        if self.ledger_path.exists():
            self.ledger()

    def current_target(self):
        return {
            "schema": 1, "device": self.device,
            "profile_sha256": hashlib.sha256(json.dumps(self.profile, sort_keys=True).encode()).hexdigest(),
            "ssh_profile_sha256": hashlib.sha256(json.dumps(asdict(self.spec), sort_keys=True).encode()).hexdigest(),
        }

    def check_target(self):
        if self.current_target() != self.target or self.binding_path.is_symlink() or json.loads(self.binding_path.read_text()) != self.target:
            raise Refused("State belongs to another device, destination, or safety profile")

    def ledger(self):
        self.check_target()
        if self.ledger_path.is_symlink():
            raise Refused("Ledger must not be a symlink")
        current = json.loads(self.ledger_path.read_text())
        if current.get('target') != self.target:
            raise Refused("Ledger target binding is absent or mismatched")
        return current

    def save(self, **values):
        self.check_target()
        current = self.ledger() if self.ledger_path.exists() else {}
        current.update(values)
        current['target'] = self.target
        atomic_json(self.ledger_path, current)

    def require_remote(self):
        self.check_target()
        if not self.spec.remote_enabled:
            raise Refused("S90D SSH is preparation-only; runtime/hook/rollback qualification is required before enabling remote operations")
        if self.ledger_path.exists():
            self.ledger()

    def transport(self, label):
        self.require_remote()
        return Transport(self.profile, self.state / label)

    def ensure_keys(self):
        self.require_remote()
        for key in (self.identity, self.wrong_identity):
            if key.is_symlink():
                raise Refused("Identity must not be a symlink")
            if not key.exists():
                run(["ssh-keygen", "-q", "-t", "rsa", "-b", "3072", "-N", "", "-f", key])
                key.chmod(0o600)

    def build(self):
        run(["dotnet", "restore", PROJECT, "--nologo", "--locked-mode"], cwd=HERE, timeout=120)
        run(["dotnet", "build", PROJECT, "-c", "Release", "--nologo", "--no-restore"], cwd=HERE, timeout=120)
        return {name: digest(BUILD / name) for name in ARTIFACTS}

    def guards(self, hook_hash=DEFAULT_HOOK):
        if hook_hash is DEFAULT_HOOK:
            hook_hash = self.spec.baseline_sha256
        return managed_guard(self.profile) + hashes(self.spec.preserved) + (
            hashes(((HOOK, hook_hash),)) if hook_hash is not None else ""
        )

    def prepare(self, baseline=None):
        # No Transport, SSH, enrollment, key generation, or live-ledger migration.
        self.check_target()
        # An installed state need not contain candidate/. Never replace its
        # recovery hashes, credentials, or an interrupted preparation's files.
        if any(path != self.binding_path for path in self.state.iterdir()):
            raise Refused("Preparation requires fresh state containing only target.json; existing deployment/candidate state is untouched")
        from persistence import Persistence
        from lifecycle import launch_script
        original = Path(baseline).read_bytes() if baseline else QN90A_BASELINE.encode() if self.device == 'qn90a' else None
        if original is None or hashlib.sha256(original).hexdigest() != self.spec.baseline_sha256:
            raise Refused("Supply the exact captured baseline script for the selected device")
        candidate = self.state / 'candidate'
        if candidate.exists():
            raise Refused("Candidate already exists; retain it and select a fresh state for another build")
        artifacts = self.build()
        candidate.mkdir(mode=0o700)
        for name in ARTIFACTS:
            shutil.copyfile(BUILD / name, candidate / name)
            (candidate / name).chmod(0o600)
        wrapper = Persistence.wrapper(self)
        (candidate / 'Hitcomp_buffer.sh.new').write_text(wrapper)
        (candidate / 'Hitcomp_buffer.sh.baseline').write_bytes(original)
        wrapper_hash = hashlib.sha256(wrapper.encode()).hexdigest()
        (candidate / 'launch-preview.sh').write_text(launch_script(self.spec, self.profile['host'], wrapper_hash))
        plan = {
            'target': self.target, 'device': self.device, 'remote_actions_enabled': self.spec.remote_enabled,
            'qualification': 'offline-only; no live checks performed',
            'remote': self.spec.remote, 'runtime': self.spec.runtime, 'unit': self.spec.unit,
            'baseline_sha256': self.spec.baseline_sha256, 'wrapper_hash': wrapper_hash,
            'artifacts': artifacts,
            'required_gates': ['fresh identity/metadata and unknown-hook drift inspection',
                'legacy state/launch-directory-lock migration review', 'signed host runtime compatibility',
                'manual isolated startup, authentication and protocol tests',
                'launch/stop/rollback and unsigned AWK/original-script qualification',
                'separately authorized boot and standby acceptance'],
        }
        if self.device == 's90d':
            plan['retained_original'] = self.spec.retained_original
        atomic_json(candidate / 'plan.json', plan)
        self.save(phase='prepared-offline', **{k: v for k, v in plan.items() if k != 'target'})
        print(f"Prepared {self.device} candidate locally: {candidate}; no device contacted")

    def stage(self, transport, artifacts):
        self.require_remote()
        stage = f"/home/owner/share/tmp/sdk_tools/couchroot-ssh-{self.device}-" + uuid.uuid4().hex
        transport.sdk("set -eu\nmkdir -m 777 " + Q(stage) + "\n")
        sources = {name: BUILD / name for name in ARTIFACTS}
        sources['authorized_keys'] = Path(str(self.identity) + '.pub')
        for name, source in sources.items():
            transport.push(source, stage + '/' + name)
        transport.sdk('set -eu\n' + hashes((stage + '/' + name, digest(source)) for name, source in sources.items()) + 'chmod 700 ' + Q(stage) + '\n')
        return stage

    def write_known_hosts(self):
        self.require_remote()
        ledger = self.ledger()
        path = self.state / 'known_hosts'
        if path.is_symlink():
            raise Refused("Host-key file must not be a symlink")
        path.write_text(f"{self.profile['host']} {ledger['host_public']}\n")
        path.chmod(0o600)

    def ssh(self, command='true', identity=None, extra=(), timeout=20):
        self.require_remote()
        identity = identity or self.identity
        argv = [
            'ssh', '-F', '/dev/null', '-T', '-p', '22', '-i', identity,
            '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes', '-o', 'IdentityAgent=none',
            '-o', 'PasswordAuthentication=no', '-o', 'KbdInteractiveAuthentication=no',
            '-o', 'StrictHostKeyChecking=yes', '-o', f'UserKnownHostsFile={self.state / "known_hosts"}',
            '-o', 'GlobalKnownHostsFile=/dev/null', '-o', 'ConnectTimeout=5',
            '-o', 'ConnectionAttempts=1', '-o', 'LogLevel=ERROR', *extra, 'root@' + self.profile['host'],
        ]
        if command is not None:
            argv.append(command)
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)

    def test(self):
        self.require_remote()
        self.write_known_hosts()
        result = self.ssh('id -u; printf protocol-ok')
        if result.returncode != 0 or result.stdout != '0\nprotocol-ok':
            raise Refused('Pinned root SSH readiness failed')
        if self.ssh('true', identity=self.wrong_identity).returncode == 0:
            raise Refused('Wrong key accepted')
        if self.ssh(None, extra=('-W', '127.0.0.1:80')).returncode == 0:
            raise Refused('Forwarding accepted')
        self.save(phase='tested')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('build', 'prepare', 'test'))
    parser.add_argument('--device', required=True, choices=tuple(DEVICES))
    parser.add_argument('--state', required=True, type=Path)
    parser.add_argument('--baseline', type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    with lock(PRIVATE / f'{args.device}-ssh-service.lock'):
        manager = Manager(args.state, device=args.device)
        if args.action == 'prepare':
            manager.prepare(args.baseline)
        else:
            getattr(manager, args.action)()


if __name__ == '__main__':
    main()
