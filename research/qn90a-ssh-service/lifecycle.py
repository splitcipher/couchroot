"""Shared launch/rollback primitives. Shell strings are also executed by fixtures."""
import shlex

Q = shlex.quote
BIND_SECONDS = 120
READY_SECONDS = 130


def launch_guard(runtime, timeout=10):
    # Never unlink this inode: waiters must not acquire different lock files.
    # A legacy mkdir lock is not evidence that its owner died. Refuse it.
    return f'''test ! -L {Q(runtime)}
test -d {Q(runtime)}
test "$(stat -c '%a:%u:%g' {Q(runtime)})" = 700:0:0
test ! -e {Q(runtime + '/launch.lock')}
test ! -L {Q(runtime + '/launch.lock')}
test ! -L {Q(runtime + '/launch.flock')}
exec 9>>{Q(runtime + '/launch.flock')}
chmod 600 {Q(runtime + '/launch.flock')}
flock -w {int(timeout)} 9
'''


def process_functions(remote, runtime, host_hash):
    return f'''process_stamp() {{
 process_stat=$(cat /proc/$1/stat 2>/dev/null) || return 1
 process_stat=${{process_stat##*) }}
 printf '%s\\n' "$process_stat" | awk '$1 == "Z" || $1 == "X" {{ exit 1 }} NF >= 20 {{ print $20; found=1 }} END {{ if (!found) exit 1 }}'
}}
launch_running() {{
 test ! -L {Q(runtime + '/launch.pid')} || return 1
 test -s {Q(runtime + '/launch.pid')} || return 1
 IFS=' ' read -r launch_pid launch_stamp launch_extra <{Q(runtime + '/launch.pid')} || return 1
 case "$launch_pid:$launch_stamp" in *[!0-9:]*|:*|*:) return 1;; esac
 test -z "$launch_extra" || return 1
 test "$(process_stamp "$launch_pid")" = "$launch_stamp" || return 1
}}
service_running() {{
 test ! -L {Q(runtime + '/service.pid')} || return 1
 test -s {Q(runtime + '/service.pid')} || return 1
 service_pid=$(cat {Q(runtime + '/service.pid')})
 case "$service_pid" in ''|*[!0-9]*) return 1;; esac
 test "$(sha256sum /proc/$service_pid/exe 2>/dev/null | cut -d ' ' -f1)" = {host_hash} || return 1
 tr '\\000' '\\n' </proc/$service_pid/cmdline | grep -Fx {Q(remote + '/SshService.dll')} >/dev/null || return 1
}}
service_ready() {{
 service_running || return 1
 service_token=$(tr '\\000' '\\n' </proc/$service_pid/cmdline | awk 'previous == "--startup-token" {{ print; exit }} {{ previous=$0 }}')
 test "${{#service_token}}" = 32 || return 1
 case "$service_token" in *[!a-f0-9]*) return 1;; esac
 test ! -L {Q(runtime + '/service.ready')} || return 1
 test "$(cat {Q(runtime + '/service.ready')} 2>/dev/null)" = "$service_pid $service_token" || return 1
}}
'''


def readiness_wait(seconds=READY_SECONDS):
    return f'''attempt=0
until service_ready; do
 attempt=$((attempt+1))
 if test "$attempt" -ge {int(seconds * 10)}; then echo 'SSH listener readiness deadline exceeded' >&2; exit 1; fi
 sleep 0.1
done
'''


def active_hook(spec, expected):
    return f'''expected_hook={expected}
test "${{#expected_hook}}" = 64
case "$expected_hook" in *[!a-f0-9]*) exit 1;; esac
test ! -L /opt/usr/share/HitComp/Hitcomp_buffer.sh
test "$(sha256sum /opt/usr/share/HitComp/Hitcomp_buffer.sh | cut -d ' ' -f1)" = "$expected_hook"
test ! -L {Q(spec.remote)}
test "$(stat -c '%a:%u:%g' {Q(spec.remote)})" = 700:0:0
test ! -L {Q(spec.remote + '/service.log')}
'''


def launch_script(spec, host, wrapper_hash=None, *, systemd=False, wait_ready=True):
    if not wait_ready and not systemd:
        raise ValueError('Submission without readiness requires systemd descriptor isolation')
    remote, runtime = spec.remote, spec.runtime
    guarded_log = f'exec >>{Q(remote + "/service.log")} 2>&1\n' if spec.name == 's90d' else ''
    command = (
        f"/usr/bin/dotnet {Q(remote + '/SshService.dll')} --bind {Q(host)} --port 22 "
        f"--host-key {Q(remote + '/ssh_host_rsa_key')} "
        f"--authorized-key {Q(remote + '/authorized_keys')} "
        f"--pid-file {Q(runtime + '/service.pid')} --ready-file {Q(runtime + '/service.ready')} "
        f"--bind-retry-seconds {BIND_SECONDS} --startup-token "
    )
    script = f"""set -eu
umask 077
test "$(sha256sum /usr/bin/dotnet | cut -d ' ' -f1)" = {spec.host_sha256}
test ! -L {Q(runtime)}
if test ! -e {Q(runtime)}; then mkdir -m 700 {Q(runtime)} || test -d {Q(runtime)}; fi
test "$(stat -c '%a:%u:%g' {Q(runtime)})" = 700:0:0
chsmack -a _ {Q(runtime)}
""" + launch_guard(runtime)
    expected_hook = wrapper_hash or '"$(cat ' + Q(remote + '/wrapper.sha256') + ')"' 
    script += active_hook(spec, expected_hook)
    script += guarded_log
    script += process_functions(remote, runtime, spec.host_sha256)
    script += '''if ! service_running && ! launch_running; then
 service_token=$(tr -d '-' </proc/sys/kernel/random/uuid)
 test "${#service_token}" = 32
 case "$service_token" in *[!a-f0-9]*) exit 1;; esac
'''
    # A detached child must reacquire the lock and recheck the captured hook,
    # even if submission outlives its parent. Register its exec-stable PID and
    # kernel start time before unlocking so rollback can cancel pre-managed startup.
    child = 'set -eu\numask 077\n' + launch_guard(runtime) + active_hook(spec, '"$2"')
    child += guarded_log
    child += process_functions(remote, runtime, spec.host_sha256)
    child += f'''if service_running || launch_running; then exit 0; fi
test ! -L {Q(runtime + '/launch.pid')}
start_stamp=$(process_stamp "$$")
case "$start_stamp" in ''|*[!0-9]*) exit 1;; esac
printf '%s %s\\n' "$$" "$start_stamp" >{Q(runtime + '/launch.pid')}
chmod 600 {Q(runtime + '/launch.pid')}
# Close separately: an exec-command redirection can retain a shell backup fd.
exec 9>&-
exec {command}"$1" </dev/null{(' >>' + Q(remote + '/service.log') + ' 2>&1') if not guarded_log else ''}
'''
    if systemd:
        # ExecStart expands dollars before /bin/sh sees its argv, including
        # ${...} inside the quoted program. Preserve every shell dollar through
        # that extra parsing layer (not just variables known to this script).
        systemd_child = child.replace('$', '$$')
        script += f''' systemctl reset-failed {Q(spec.unit + '.service')} 2>/dev/null || :
 systemd-run --no-block --unit={Q(spec.unit)} --service-type=simple -p TimeoutStopSec=15s /bin/sh -c {Q(systemd_child)} ssh-launch "$service_token" "$expected_hook" 9>&-
'''
    else:
        output = (' >>' + Q(remote + '/service.log') + ' 2>&1') if not guarded_log else ''
        script += f' setsid /bin/sh -c {Q(child)} ssh-launch "$service_token" "$expected_hook" 9>&- </dev/null{output} &\n'
    script += 'fi\nexec 9>&-\n'
    # Read-only readiness polling occurs outside the launch lock. Rollback can
    # disable the hook and stop a pending bind without waiting two minutes.
    if wait_ready:
        script += readiness_wait()
    return script
