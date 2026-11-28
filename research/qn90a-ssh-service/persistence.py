#!/usr/bin/env python3
"""Guarded persistence scripts. S90D may generate plans but cannot open transport."""
import argparse
import hashlib
import json
import os
import subprocess
from pathlib import Path

from tvsetup import early_hook
from tvsetup.common import PRIVATE, Refused, lock
from manage import ARTIFACTS, DEVICES, Manager, Q, hashes
from ssh_profiles import HOOK, QN90A_AGENT, QN90A_BASELINE, QN90A_ORIGINAL
from lifecycle import launch_guard, launch_script, process_functions


def digest_bytes(data):
    return hashlib.sha256(data).hexdigest()


class Persistence(Manager):
    def wrapper(self):
        # The worker is asynchronous so a delayed LAN address never blocks the
        # vendor script. Its bounded readiness failure is retained in service.log.
        launch = launch_script(self.spec, self.profile['host'])
        # S90D opens its log inside launch_script, under the launch lock and
        # active-hook guard. A delayed outer redirection could recreate that
        # pathname between rollback's unlink and rmdir.
        output = '>/dev/null' if self.device == 's90d' else '>>' + Q(self.spec.remote + '/service.log')
        worker = '(' + launch + ') </dev/null ' + output + ' 2>&1 &'
        if self.device == 'qn90a':
            if digest_bytes(QN90A_BASELINE.encode()) != self.spec.baseline_sha256:
                raise Refused('QN90A baseline source drift')
            # The existing agent and original chain are kept ahead of the worker.
            return early_hook.render([QN90A_AGENT, worker], QN90A_ORIGINAL)
        # This target outlives payload removal, including wrappers paused before
        # either system() call. Do not depend on registering the wrapper first:
        # it could be descheduled before that registration too.
        return early_hook.render([worker], Q(self.spec.retained_original))

    def retain_original(self):
        """Publish the immutable S90D original before activating any wrapper."""
        if self.device != 's90d':
            return ''
        original = self.spec.retained_original
        temporary = original + '.new'
        # Never overwrite an existing path, even when another installer wins a
        # race. A hard link publishes complete verified bytes atomically.
        script = f'test ! -L {Q(original)}\nif test ! -e {Q(original)}; then\n'
        script += hashes(((self.spec.backup, self.spec.baseline_sha256),))
        script += f'''test ! -e {Q(temporary)}
test ! -L {Q(temporary)}
cp -p {Q(self.spec.backup)} {Q(temporary)}
chown root:root {Q(temporary)}
chmod 755 {Q(temporary)}
chsmack -a _ {Q(temporary)}
'''
        script += hashes(((temporary, self.spec.baseline_sha256),))
        script += f'''ln {Q(temporary)} {Q(original)}
rm {Q(temporary)}
fi
test -f {Q(original)}
test "$(stat -c '%a:%u:%g' {Q(original)})" = 755:0:0
test "$(chsmack {Q(original)})" = {Q(original + ' access="_"')}
'''
        return script + hashes(((original, self.spec.baseline_sha256),))

    def install(self):
        self.require_remote()
        self.ensure_keys()
        spec = self.spec
        remote, runtime = spec.remote, spec.runtime
        artifacts = self.build()
        updated = self.wrapper()
        updated_hash = digest_bytes(updated.encode())
        wrapper_path = self.state / 'Hitcomp_buffer.sh.new'
        wrapper_path.write_text(updated)
        wrapper_path.chmod(0o600)
        with self.transport('install-evidence') as transport:
            transport.root(self.guards() + f'''test ! -e {Q(remote)}
test ! -L {Q(remote)}
test ! -e {Q(runtime)}
test ! -L {Q(runtime)}
if netstat -lnt | grep -q ':22 '; then exit 1; fi
command -v flock
''')
            stage = self.stage(transport, artifacts)
            transport.sdk('chmod 777 ' + Q(stage) + '\n')
            transport.push(wrapper_path, stage + '/Hitcomp_buffer.sh.new')
            transport.sdk('set -eu\n' + hashes(((stage + '/Hitcomp_buffer.sh.new', updated_hash),)) + 'chmod 700 ' + Q(stage) + '\n')
            self.save(stage=stage, remote=remote, artifacts=artifacts, wrapper_hash=updated_hash, phase='installing')
            script = self.guards() + f'''test ! -e {Q(remote)}
mkdir -m 700 {Q(remote)}
'''
            for name in (*ARTIFACTS, 'authorized_keys'):
                script += f'cp {Q(stage + "/" + name)} {Q(remote + "/" + name)}\n'
            script += f'''chown -R root:root {Q(remote)}
chmod 600 {Q(remote)}/*
chsmack -r -a _ {Q(remote)}
'''
            script += hashes((remote + '/' + name, value) for name, value in artifacts.items())
            script += hashes(((remote + '/authorized_keys', digest_bytes(Path(str(self.identity) + '.pub').read_bytes())),))
            script += f'''/usr/bin/ssh-keygen -q -t rsa -b 3072 -N '' -f {Q(remote + '/ssh_host_rsa_key')}
chmod 600 {Q(remote + '/ssh_host_rsa_key')} {Q(remote + '/ssh_host_rsa_key.pub')}
chsmack -a _ {Q(remote + '/ssh_host_rsa_key')} {Q(remote + '/ssh_host_rsa_key.pub')}
cp {Q(HOOK)} {Q(spec.backup)}
chmod 755 {Q(spec.backup)}
chsmack -a _ {Q(spec.backup)}
'''
            script += hashes(((spec.backup, spec.baseline_sha256),))
            script += self.retain_original()
            script += f'''test ! -e {Q(runtime)}
mkdir -m 700 {Q(runtime)}
chsmack -a _ {Q(runtime)}
printf '%s\\n' {updated_hash} >{Q(remote + '/wrapper.sha256')}
touch {Q(remote + '/service.log')}
chmod 600 {Q(remote + '/wrapper.sha256')} {Q(remote + '/service.log')}
chsmack -a _ {Q(remote + '/wrapper.sha256')} {Q(remote + '/service.log')}
cp {Q(stage + '/Hitcomp_buffer.sh.new')} {Q(HOOK + '.ssh-new')}
chown root:root {Q(HOOK + '.ssh-new')}
chmod 755 {Q(HOOK + '.ssh-new')}
chsmack -a _ {Q(HOOK + '.ssh-new')}
'''
            script += hashes(((HOOK + '.ssh-new', updated_hash),))
            script += f'mv -f {Q(HOOK + ".ssh-new")} {Q(HOOK)}\n'
            script += hashes(((HOOK, updated_hash),))
            script += f'/usr/bin/ssh-keygen -y -f {Q(remote + "/ssh_host_rsa_key")}\n'
            output = transport.root(script)
        host_public = output.strip().splitlines()[-1].strip()
        if not host_public.startswith('ssh-rsa '):
            raise Refused('Persistent host public key was not returned')
        self.save(host_public=host_public, phase='installed')
        self.write_known_hosts()
        self.start()
        self.test()
        self.save(phase='ready-for-rollback-rehearsal')

    def start(self):
        self.require_remote()
        ledger = self.ledger()
        with self.transport('start-evidence') as transport:
            # Return the SDK callback after bounded guard/lock checks and unit
            # submission. A background shell waiting for readiness would retain
            # inherited callback descriptors even with stdout/stderr redirected.
            # systemd owns the child; authenticated readiness is polled below.
            script = launch_script(self.spec, self.profile['host'], ledger['wrapper_hash'], systemd=True, wait_ready=False)
            submit = self.guards(hook_hash=ledger['wrapper_hash']) + hashes((self.spec.remote + '/' + name, value) for name, value in ledger['artifacts'].items()) + script
            transport.root(submit)
        import time
        deadline = time.monotonic() + 135
        while time.monotonic() < deadline:
            try:
                result = self.ssh(process_functions(self.spec.remote, self.spec.runtime, self.spec.host_sha256) + 'service_ready && id -u && printf ready', timeout=min(5, max(0.1, deadline - time.monotonic())))
            except subprocess.TimeoutExpired:
                continue
            if result.returncode == 0 and result.stdout == '0\nready':
                self.save(phase='running')
                return
            time.sleep(0.25)
        raise Refused('Pinned root SSH readiness deadline exceeded; inspect evidence before rollback')

    def stop_remote(self):
        spec = self.spec
        return process_functions(spec.remote, spec.runtime, spec.host_sha256) + f'''systemctl stop {Q(spec.unit + '.service')} 2>/dev/null || :
systemctl reset-failed {Q(spec.unit + '.service')} 2>/dev/null || :
if launch_running; then
 kill -TERM "$launch_pid" 2>/dev/null || ! launch_running
 attempt=0
 while launch_running; do
  attempt=$((attempt+1))
  if test "$attempt" -ge 100; then kill -KILL "$launch_pid" 2>/dev/null || ! launch_running; break; fi
  sleep 0.1
 done
fi
attempt=0
while launch_running; do
 attempt=$((attempt+1)); test "$attempt" -lt 30; sleep 0.1
done
if service_running; then
 kill -TERM "$service_pid"
 attempt=0
 while service_running; do
  attempt=$((attempt+1))
  if test "$attempt" -ge 100; then kill -KILL "$service_pid"; break; fi
  sleep 0.1
 done
fi
attempt=0
while service_running; do
 attempt=$((attempt+1)); test "$attempt" -lt 30; sleep 0.1
done
rm -f {Q(spec.runtime + '/service.pid')} {Q(spec.runtime + '/service.ready')} {Q(spec.runtime + '/launch.pid')}
'''

    def rollback_script(self, ledger):
        spec = self.spec
        remote, runtime = spec.remote, spec.runtime
        script = self.guards(hook_hash=None) + f'''test ! -L {Q(runtime)}
if test ! -e {Q(runtime)}; then
 test "$(sha256sum {Q(HOOK)} | cut -d ' ' -f1)" = {spec.baseline_sha256}
 if ps -eo pid,args | awk -v target={Q(remote + '/SshService.dll')} '$2 == "/usr/bin/dotnet" && $3 == target {{ found=1 }} END {{ exit found ? 0 : 1 }}'; then exit 1; fi
 mkdir -m 700 {Q(runtime)}
 chown root:root {Q(runtime)}
 chsmack -a _ {Q(runtime)}
fi
'''
        script += launch_guard(runtime)
        script += f'''if test -f {Q(spec.backup)}; then
 test ! -L {Q(spec.backup)}
 test "$(sha256sum {Q(spec.backup)} | cut -d ' ' -f1)" = {spec.baseline_sha256}
 current=$(sha256sum {Q(HOOK)} | cut -d ' ' -f1)
 test "$current" = {ledger['wrapper_hash']} || test "$current" = {spec.baseline_sha256}
 cp {Q(spec.backup)} {Q(HOOK + '.ssh-restore')}
 chown root:root {Q(HOOK + '.ssh-restore')}
 chmod 755 {Q(HOOK + '.ssh-restore')}
 chsmack -a _ {Q(HOOK + '.ssh-restore')}
 mv -f {Q(HOOK + '.ssh-restore')} {Q(HOOK)}
fi
test "$(sha256sum {Q(HOOK)} | cut -d ' ' -f1)" = {spec.baseline_sha256}
'''
        script += self.stop_remote()
        script += f'''if ps -eo pid,args | awk -v target={Q(remote + '/SshService.dll')} '$2 == "/usr/bin/dotnet" && $3 == target {{ found=1 }} END {{ exit found ? 0 : 1 }}'; then exit 1; fi
if test -d {Q(remote)}; then
 test ! -L {Q(remote)}
'''
        for name in (*ARTIFACTS, 'authorized_keys', 'ssh_host_rsa_key', 'ssh_host_rsa_key.pub', 'service.log', 'wrapper.sha256', 'Hitcomp_buffer.sh.pre-ssh'):
            script += f' rm -f {Q(remote + "/" + name)}\n'
        # S90D's retained_original is deliberately outside remote and untouched.
        # No finite drain/poll can exclude a previously parsed, paused wrapper.
        script += f''' rmdir {Q(remote)}
fi
test ! -e {Q(remote)}
if netstat -lnt | grep -q ':22 '; then exit 1; fi
'''
        script += hashes(spec.preserved)
        if self.device == 'qn90a':
            script += "ps -eo args | grep -q '/usr/bin/awk -f /opt/couchroot-hitcomp-agent/agent.awk'\n"
        # Leave the kernel lock inode in /run. Unlinking it could split waiters
        # across two independent locks. Release the descriptor on shell exit.
        return script

    def rollback(self):
        self.require_remote()
        ledger = self.ledger()
        with self.transport('rollback-evidence') as transport:
            transport.root(self.rollback_script(ledger))
        self.save(phase='rolled-back')

    def status(self):
        self.require_remote()
        with self.transport('status-evidence') as transport:
            script = self.guards(hook_hash=None) + process_functions(self.spec.remote, self.spec.runtime, self.spec.host_sha256)
            script += "if service_ready; then echo listener-ready; else echo not-ready; fi\n"
            print(transport.root(script))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('prepare', 'install', 'start', 'rollback', 'status'))
    parser.add_argument('--device', required=True, choices=tuple(DEVICES))
    parser.add_argument('--state', type=Path, required=True)
    parser.add_argument('--baseline', type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    with lock(PRIVATE / f'{args.device}-ssh-service.lock'):
        manager = Persistence(args.state, device=args.device)
        if args.action == 'prepare':
            manager.prepare(args.baseline)
        else:
            getattr(manager, args.action)()


if __name__ == '__main__':
    main()
