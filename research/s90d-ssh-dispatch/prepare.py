#!/usr/bin/env python3
"""Prepare disabled runtime trial files locally. Deliberately no deploy action."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import uuid

from tvsetup.fieldkit import configured_profile, load_site
from scripts import (
    ARTIFACTS,
    Trial,
    enable,
    parent_unit,
    readiness,
    recovery_timer,
    recovery_unit,
    rollback,
    submit,
    worker,
)

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
SERVICE = HERE.parent / "qn90a-ssh-service"
SERVICE_FILES = (
    "SshService.dll",
    "SshService.deps.json",
    "SshService.runtimeconfig.json",
    "Microsoft.DevTunnels.Ssh.dll",
    "Microsoft.DevTunnels.Ssh.Keys.dll",
    "Microsoft.DevTunnels.Ssh.Tcp.dll",
)
DISPATCH_FILES = (
    "Dispatcher.dll",
    "Dispatcher.deps.json",
    "Dispatcher.runtimeconfig.json",
)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build():
    for directory, project in (
        (HERE, "Dispatcher.csproj"),
        (SERVICE, "SshService.csproj"),
    ):
        subprocess.run(
            [
                "dotnet",
                "restore",
                str(directory / project),
                "--locked-mode",
                "--configfile",
                str(HERE / "NuGet.Config"),
                "-p:NuGetAudit=false",
            ],
            check=True,
            timeout=120,
        )
        subprocess.run(
            [
                "dotnet",
                "build",
                str(directory / project),
                "-c",
                "Release",
                "--no-restore",
                "--nologo",
            ],
            check=True,
            timeout=120,
        )


def prepare(output, profile, authorized_key, host_key, *, port=22222, generation=None):
    """Inputs are explicit local files; an existing output is never replaced."""
    output = Path(output)
    if output.resolve().is_relative_to(REPO):
        raise ValueError("Keep candidate keys and evidence outside the repository")
    if output.exists() or output.is_symlink():
        raise ValueError("Use a fresh private output directory")
    if profile.get("id") != "s90d":
        raise ValueError("This candidate is exclusively S90D")
    for key in (authorized_key, host_key):
        if key.is_symlink() or not key.is_file():
            raise ValueError("Keys must be regular local files")
    public = authorized_key.read_text().strip()
    if not public.startswith("ssh-rsa ") or len(public.splitlines()) != 1:
        raise ValueError("Supply one explicit RSA authorized public key")
    subprocess.run(
        ["ssh-keygen", "-l", "-f", str(authorized_key)],
        check=True,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=5,
    )
    host_public = subprocess.run(
        ["ssh-keygen", "-y", "-P", "", "-f", str(host_key)],
        check=True,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=5,
    ).stdout
    if not host_public.startswith("ssh-rsa "):
        raise ValueError("Supply an unencrypted RSA host private key")
    generation = generation or uuid.uuid4().hex
    Trial(
        generation,
        profile["host"],
        port,
        "0" * 64,
        dict.fromkeys(ARTIFACTS, "0" * 64),
        profile,
    )
    output.mkdir(mode=0o700)
    payload = output / "payload"
    control = output / "control"
    payload.mkdir(mode=0o700)
    control.mkdir(mode=0o700)
    for directory, names in ((SERVICE, SERVICE_FILES), (HERE, DISPATCH_FILES)):
        for name in names:
            shutil.copyfile(
                directory / "bin/Release/netcoreapp3.1" / name, payload / name
            )
    shutil.copyfile(authorized_key, payload / "authorized_keys")
    shutil.copyfile(host_key, payload / "ssh_host_rsa_key")
    # The CLR-compatible IL is unchanged; this candidate explicitly selects the
    # S90D runtime rather than borrowing QN90A's runtime configuration.
    for name in ("SshService.runtimeconfig.json", "Dispatcher.runtimeconfig.json"):
        (payload / name).write_text(
            json.dumps(
                {
                    "runtimeOptions": {
                        "tfm": "net6.0",
                        "framework": {
                            "name": "Microsoft.NETCore.App",
                            "version": "6.0.9",
                        },
                        "rollForward": "LatestPatch",
                    }
                },
                indent=2,
            )
            + "\n"
        )
    artifacts = {p.name: digest(p) for p in payload.iterdir()}
    manifest = {
        "schema": 1,
        "device": "s90d",
        "generation": generation,
        "profile_sha256": hashlib.sha256(
            json.dumps(profile, sort_keys=True).encode()
        ).hexdigest(),
        "bind": profile["host"],
        "port": port,
        "artifacts": artifacts,
        "scope": "runtime-only; no hook/cache/agent operations",
    }
    (payload / "manifest.json").write_text(
        json.dumps(manifest, sort_keys=True, indent=2) + "\n"
    )
    trial = Trial(
        generation,
        profile["host"],
        port,
        digest(payload / "manifest.json"),
        artifacts,
        profile,
    )
    for name, generator in (
        ("enable", enable),
        ("submit", submit),
        ("worker", worker),
        ("rollback", rollback),
        ("readiness", readiness),
    ):
        (payload / (name + ".sh")).write_text(generator(trial))
    (control / "launch.flock").touch(mode=0o600)
    (output / trial.parent).write_text(parent_unit(trial))
    (output / (trial.recovery + ".service")).write_text(recovery_unit(trial))
    (output / (trial.recovery + ".timer")).write_text(recovery_timer(trial))
    # No enabled marker and no installation/boot scripts. The unique root and
    # every destination digest must be checked by a future journaled staging run.
    for path in output.rglob("*"):
        if path.is_file():
            path.chmod(0o600)
    files = {
        str(p.relative_to(output)): digest(p) for p in output.rglob("*") if p.is_file()
    }
    plan = {
        "schema": 1,
        "device": "s90d",
        "generation": generation,
        "destination": trial.root,
        "unit": trial.unit,
        "parent": trial.parent,
        "recovery_timer": trial.recovery + ".timer",
        "manifest_sha256": trial.manifest_hash,
        "files": files,
        "prepared_offline": True,
        "enabled": False,
        "deployment_actions_available": False,
        "boot_ready": False,
        "live_validation_performed": False,
        "required_gates": [
            "fresh S90D identity, unit/path absence and original-agent snapshot",
            "verified root ownership, modes and SMACK labels at every destination",
            "independent recovery armed before maintenance or enable",
            "harmless runtime parent/ExecStartPost and actual dispatcher timing",
            "protocol, lifecycle, rollback races, agent restoration",
            "no AT-HUB, HitComp, cache, reboot or QN90A operation",
        ],
    }
    (output / "plan.json").write_text(json.dumps(plan, indent=2) + "\n")
    (output / "plan.json").chmod(0o600)
    return plan


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", required=True, choices=("s90d",))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--authorized-key", type=Path, required=True)
    parser.add_argument("--host-key", type=Path, required=True)
    parser.add_argument("--port", type=int, default=22222)
    args = parser.parse_args()
    os.umask(0o077)
    # Loading the enrolled profile is local; never construct Manager/Transport.
    profile = configured_profile(args.device, load_site())
    if args.output.exists() or args.output.is_symlink():
        parser.error("Output already exists; nothing replaced")
    build()
    plan = prepare(
        args.output, profile, args.authorized_key, args.host_key, port=args.port
    )
    print(
        json.dumps(
            {
                "candidate": str(args.output),
                "generation": plan["generation"],
                "enabled": False,
                "devices_contacted": False,
            }
        )
    )


if __name__ == "__main__":
    main()
