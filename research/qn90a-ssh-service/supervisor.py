#!/usr/bin/env python3
"""Restart supervision for the QN90A managed SSH service.

Renders the supervisor script and the HitComp entry that starts it, and applies
or reverses the upgrade of the existing QN90A installation over the SDB
transport, so a faulty build never has to be repaired through itself.

    supervisor.py plan
    supervisor.py upgrade  --state PRIVATE_SSH_STATE
    supervisor.py verify   --state PRIVATE_SSH_STATE [--crash-test]
    supervisor.py rollback --state PRIVATE_SSH_STATE
"""
import argparse
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))

from tvsetup import early_hook  # noqa: E402
from tvsetup.common import PRIVATE, Refused, atomic_json, lock, read_json  # noqa: E402
from ssh_profiles import DEVICES, HOOK, QN90A_AGENT, QN90A_ORIGINAL  # noqa: E402

Q = shlex.quote
TEMPLATE = HERE / "supervise.sh.in"
BUILD = HERE / "bin/Release/netcoreapp3.1"
UNIT = "couchroot-ssh-supervisor"
SPEC = DEVICES["qn90a"]
SCRIPT = SPEC.remote + "/supervise.sh"
SERVICE = SPEC.remote + "/SshService.dll"
STOP = SPEC.runtime + "/stop"
STAGED = SERVICE + ".staged"
KEEP = ".pre-supervisor"


def render_supervisor(bind, service_sha256, paths=None):
    values = dict(
        remote=SPEC.remote, runtime=SPEC.runtime, dotnet="/usr/bin/dotnet", flock="flock",
        uptime="/proc/uptime", host_sha256=SPEC.host_sha256, service_sha256=service_sha256,
        bind=bind, port="22", path="/usr/sbin:/usr/bin:/sbin:/bin",
    )
    values.update(paths or {})
    text = TEMPLATE.read_text()
    for key, value in values.items():
        text = text.replace("@" + key.upper() + "@", Q(str(value)))
    return text


def start_command(supervisor_sha256, script=SCRIPT, delimiter="' '"):
    return early_hook.verified_stdin(script, supervisor_sha256, delimiter=delimiter)


def render_hook(supervisor_sha256, script=SCRIPT, agent=QN90A_AGENT, original=QN90A_ORIGINAL):
    """The existing agent and original chain, with the supervisor in between."""
    return early_hook.render(
        [agent, early_hook.detached(start_command(supervisor_sha256, script))], original
    )


def service_functions():
    """Shell: find the service by exact command-line argument, not by pid file.

    A stale or missing pid file must not hide a live listener, and a supervisor
    started by the boot hook is not a systemd unit: it is found by the lock it
    holds on descriptor 8 (its `sleep` children inherit it; the service does not).
    """
    lock_file = SPEC.runtime + "/supervisor.lock"
    return f'''service_pids() {{
 for c in /proc/[0-9]*/cmdline; do
  if tr '\\0' '\\n' <"$c" 2>/dev/null | grep -Fxq {Q(SERVICE)}; then p=${{c#/proc/}}; echo "${{p%/cmdline}}"; fi
 done
}}
stop_service() {{
 for pid in $(service_pids); do kill -TERM "$pid" 2>/dev/null || :; done
 i=0; while test -n "$(service_pids)" && test $i -lt 40; do i=$((i+1)); sleep 0.1; done
 for pid in $(service_pids); do kill -KILL "$pid" 2>/dev/null || :; done
 i=0; while test -n "$(service_pids)" && test $i -lt 10; do i=$((i+1)); sleep 0.1; done
 test -z "$(service_pids)"
}}
stop_supervisor() {{
 for f in /proc/[0-9]*/fd/8; do
  test "$(readlink "$f" 2>/dev/null || :)" = {Q(lock_file)} || continue
  p=${{f#/proc/}}; p=${{p%/fd/8}}
  test "$p" = "$$" || kill -TERM "$p" 2>/dev/null || :
 done
 i=0
 while test $i -lt 20; do
  held=0
  for f in /proc/[0-9]*/fd/8; do test "$(readlink "$f" 2>/dev/null || :)" = {Q(lock_file)} && held=1; done
  test $held = 1 || return 0
  i=$((i+1)); sleep 0.1
 done
 return 1
}}
'''


def systemd_start(command):
    # ExecStart expands dollars before the shell sees them.
    return (
        f"systemctl reset-failed {UNIT}.service 2>/dev/null || :\n"
        f"systemd-run --no-block --unit={UNIT} /bin/sh -c {Q(command.replace('$', '$$'))}\n"
    )


def upgrade_scripts(bind, current_hook, current_service, new_service):
    """Two short root scripts: publish everything, then switch processes."""
    supervisor = render_supervisor(bind, early_hook.digest(new_service))
    hook = render_hook(early_hook.digest(supervisor))
    keep_hook, keep_service = SPEC.remote + "/Hitcomp_buffer.sh" + KEEP, SERVICE + KEEP
    publish = (
        "set -eu\n" + early_hook.expect(HOOK, current_hook) + early_hook.expect(SERVICE, current_service)
        + "".join(early_hook.expect(path, value) for path, value in SPEC.preserved)
        + f"test \"$(stat -c '%a:%u:%g' {Q(SPEC.remote)})\" = 700:0:0\ncommand -v flock >/dev/null\n"
        # The new build was staged over the still-running service and is only
        # trusted by hash. Backups are taken once and never refreshed.
        + early_hook.expect(STAGED, early_hook.digest(new_service))
        + f"test ! -e {Q(SCRIPT)}\n"
        + f"test -e {Q(keep_hook)} || cp -p {Q(HOOK)} {Q(keep_hook)}\n"
        + f"test -e {Q(keep_service)} || cp -p {Q(SERVICE)} {Q(keep_service)}\n"
        + early_hook.expect(keep_hook, current_hook) + early_hook.expect(keep_service, current_service)
        + early_hook.publish_file(SCRIPT, supervisor, mode="600")
        + f"chown root:root {Q(STAGED)}\nchmod 600 {Q(STAGED)}\nchsmack -a _ {Q(STAGED)}\nsync\n"
        + f"mv -f {Q(STAGED)} {Q(SERVICE)}\nsync\n" + early_hook.expect(SERVICE, early_hook.digest(new_service))
        + early_hook.publish_file(HOOK, hook)
    )
    switch = (
        "set -eu\n" + early_hook.expect(HOOK, early_hook.digest(hook))
        + early_hook.expect(SERVICE, early_hook.digest(new_service))
        + service_functions() + f"rm -f {Q(STOP)}\nstop_service\n"
        + systemd_start(start_command(early_hook.digest(supervisor), delimiter='" "'))
    )
    return publish, switch, dict(
        hook_sha256=early_hook.digest(hook), supervisor_sha256=early_hook.digest(supervisor),
        service_sha256=early_hook.digest(new_service), previous_hook_sha256=current_hook,
        previous_service_sha256=current_service,
    )


def rollback_scripts(bind, record):
    """Two short root scripts, like the upgrade.

    ``restore`` puts both previous files back while SSH keeps running, hook
    first: a reboot at any point then starts something consistent. ``switch``
    stops the supervisor and service and starts the previous build. The kept
    copies are never deleted here, so either script can be submitted again.
    """
    keep_hook, keep_service = SPEC.remote + "/Hitcomp_buffer.sh" + KEEP, SERVICE + KEEP
    legacy = (
        f"umask 077; exec /usr/bin/dotnet {Q(SERVICE)} --bind {Q(bind)} --port 22 "
        f"--host-key {Q(SPEC.remote + '/ssh_host_rsa_key')} --authorized-key {Q(SPEC.remote + '/authorized_keys')} "
        f"--pid-file {Q(SPEC.runtime + '/service.pid')} </dev/null >>{Q(SPEC.remote + '/service.log')} 2>&1"
    )
    restore = (
        "set -eu\n" + early_hook.expect(keep_hook, record["previous_hook_sha256"])
        + early_hook.expect(keep_service, record["previous_service_sha256"])
    )
    for keep, target, digest, mode in (
        (keep_hook, HOOK, record["previous_hook_sha256"], "755"),
        (keep_service, SERVICE, record["previous_service_sha256"], "600"),
    ):
        new = target + ".couchroot-new"
        restore += (
            f"if test \"$(sha256sum {Q(target)} | cut -d ' ' -f1)\" != {digest}; then\n"
            f"test ! -L {Q(new)}\nrm -f {Q(new)}\ncp -p {Q(keep)} {Q(new)}\nchown root:root {Q(new)}\n"
            f"chmod {mode} {Q(new)}\nchsmack -a _ {Q(new)}\n" + early_hook.expect(new, digest)
            + f"sync\nmv -f {Q(new)} {Q(target)}\nfi\n" + early_hook.expect(target, digest)
        )
    restore += "sync\n"
    runtime = Q(SPEC.runtime)
    previous = UNIT + "-previous"
    switch = (
        "set -eu\n" + early_hook.expect(HOOK, record["previous_hook_sha256"])
        + early_hook.expect(SERVICE, record["previous_service_sha256"])
        + f"test ! -L {runtime}\ntest -d {runtime} || mkdir -m 700 {runtime}\n"
        + f"test \"$(stat -c '%a:%u:%g' {runtime})\" = 700:0:0\nchsmack -a _ {runtime}\n"
        + service_functions() + f": >{Q(STOP)}\nsystemctl stop --no-block {UNIT}.service 2>/dev/null || :\n"
        + "stop_supervisor\nstop_service\n" + f"rm -f {Q(SCRIPT)} {Q(STOP)}\n"
        + f"systemctl stop {previous}.service 2>/dev/null || :\n"
        + systemd_start(legacy).replace(UNIT, previous)
    )
    return restore, switch


def ssh(state, command, data=b"", timeout=20):
    state = Path(state)
    return subprocess.run(
        ["ssh", "-F", "/dev/null", "-T", "-p", "22", "-i", str(state / "client_rsa"),
         "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
         "-o", f"UserKnownHostsFile={state / 'known_hosts'}", "-o", "GlobalKnownHostsFile=/dev/null",
         "-o", "ConnectTimeout=5", "-o", "LogLevel=ERROR", "root@" + profile()["host"], command],
        input=data, capture_output=True, timeout=timeout,
    )


def wait_ssh(state, seconds, expect_pid_other_than=None):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            result = ssh(state, f"id -u; cut -d ' ' -f1 {Q(SPEC.runtime + '/service.pid')}", timeout=8)
        except subprocess.TimeoutExpired:
            continue
        lines = result.stdout.decode(errors="replace").split()
        if result.returncode == 0 and lines[:1] == ["0"] and len(lines) == 2 and lines[1] != expect_pid_other_than:
            return lines[1]
        time.sleep(1)
    raise Refused("Root SSH did not answer in time; inspect the TV over SDB before retrying")


def profile():
    from tvsetup.site import configured_profile, load_site

    return configured_profile("qn90a", load_site())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "upgrade", "verify", "rollback"))
    parser.add_argument("--state", type=Path)
    parser.add_argument("--crash-test", action="store_true")
    args = parser.parse_args(argv)
    # Only planning and upgrading need a local build; recovery must not.
    new_service = (BUILD / "SshService.dll").read_bytes() if args.action in ("plan", "upgrade") else b""
    if args.action == "plan":
        supervisor = render_supervisor("TV_ADDRESS", early_hook.digest(new_service))
        print(json.dumps(dict(service_sha256=early_hook.digest(new_service),
                              supervisor_sha256=early_hook.digest(supervisor)), indent=2))
        print(render_hook(early_hook.digest(supervisor)), end="")
        return 0
    if not args.state or not (args.state / "client_rsa").is_file():
        raise Refused("--state must be the private SSH state directory holding the client identity")
    os.environ.setdefault("TV_SETUP_LIVE_SDK_HOST", "1")
    from tvsetup.transport import Transport

    target = profile()
    record_path = args.state / "supervisor.json"
    record = read_json(record_path) or {}
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    with lock(PRIVATE / "qn90a-ssh-service.lock"):
        if args.action == "verify":
            pid = wait_ssh(args.state, 20)
            print("root SSH ready; service pid", pid)
            if args.crash_test:
                # The connection carrying this command dies with the service.
                try:
                    ssh(args.state, f"kill -KILL {int(pid)}", timeout=8)
                except subprocess.TimeoutExpired:
                    pass
                print("service killed; restarted as pid", wait_ssh(args.state, 60, expect_pid_other_than=pid))
            log = ssh(args.state, f"tail -n 5 {Q(SPEC.remote + '/service.log')}").stdout.decode(errors="replace")
            print(log, end="")
            return 0
        legacy = read_json(args.state / "ledger.json") or {}
        if args.action == "upgrade":
            if record.get("phase") not in (None, "rolled-back"):
                raise Refused("A supervisor upgrade is already recorded; verify or roll it back first")
            publish, switch, facts = upgrade_scripts(
                target["host"], legacy["wrapper_hash"], legacy["artifacts"]["SshService.dll"], new_service
            )
            atomic_json(record_path, dict(phase="upgrade-submitted", at=stamp, **facts))
            staged = ssh(args.state, f"umask 077; test ! -e {Q(STAGED)} && cat >{Q(STAGED)}", new_service, timeout=60)
            if staged.returncode != 0:
                raise Refused("Could not stage the new service build over SSH")
            with Transport(target, args.state / ("supervisor-upgrade-" + stamp)) as tv:
                tv.root(publish)
                atomic_json(record_path, dict(phase="published", at=stamp, **facts))
                tv.root(switch)
            atomic_json(record_path, dict(phase="switched", at=stamp, **facts))
            print("supervised service pid", wait_ssh(args.state, 60))
            atomic_json(record_path, dict(phase="supervised", at=stamp, **facts))
        else:
            if not record.get("previous_hook_sha256") or not record.get("previous_service_sha256"):
                raise Refused("No recorded supervisor upgrade to roll back")
            if record.get("phase") == "rolled-back":
                raise Refused("The supervisor upgrade is already rolled back")
            restore, switch = rollback_scripts(target["host"], record)
            try:
                old_pid = wait_ssh(args.state, 8)
            except Refused:
                old_pid = None  # Rolling back is most needed when SSH is already down.
            atomic_json(record_path, dict(record, phase="rollback-submitted"))
            with Transport(target, args.state / ("supervisor-rollback-" + stamp)) as tv:
                tv.root(restore)
                atomic_json(record_path, dict(record, phase="rollback-restored"))
                tv.root(switch)
            print("previous service pid", wait_ssh(args.state, 60, expect_pid_other_than=old_pid))
            check = ssh(args.state, f"sha256sum {Q(HOOK)} {Q(SERVICE)} | cut -d ' ' -f1; test ! -e {Q(SCRIPT)}")
            if check.returncode != 0 or check.stdout.decode().split() != [
                record["previous_hook_sha256"], record["previous_service_sha256"]
            ]:
                raise Refused("SSH answers but the previous hook and service are not both in place")
            atomic_json(record_path, dict(record, phase="rolled-back"))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Refused as error:
        raise SystemExit("supervisor: " + str(error))
