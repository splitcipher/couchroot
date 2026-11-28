"""Generate a separate, generation-scoped S90D runtime trial. No transport API."""

from dataclasses import dataclass
import hashlib
import ipaddress
import re
import shlex

from tvsetup.transport import managed_guard

Q = shlex.quote
HOST = "e5840c05c567183295f0bb37e3b28613618cec5e0c8c08a44a400672a1c73310"
LAUNCHER = "3186666daae073ec8528ff277b71ea071f71e8a30fa58126b4db6494104e55cf"
FIRMWARE = "T-PTMDAKUC-0090-2130.0"
NOTIFY = "d595dd556e6e065dbf32915798832f0b4dfd19ad7b11e719b34b53429be02ffb"
ARTIFACTS = frozenset(
    (
        "SshService.dll",
        "SshService.deps.json",
        "SshService.runtimeconfig.json",
        "Microsoft.DevTunnels.Ssh.dll",
        "Microsoft.DevTunnels.Ssh.Keys.dll",
        "Microsoft.DevTunnels.Ssh.Tcp.dll",
        "Dispatcher.dll",
        "Dispatcher.deps.json",
        "Dispatcher.runtimeconfig.json",
        "authorized_keys",
        "ssh_host_rsa_key",
    )
)


@dataclass(frozen=True)
class Trial:
    generation: str
    host: str
    port: int
    manifest_hash: str
    artifacts: dict
    profile: dict

    def __post_init__(self):
        if not re.fullmatch("[0-9a-f]{32}", self.generation):
            raise ValueError("A fresh 128-bit generation is required")
        if not re.fullmatch("[0-9a-f]{64}", self.manifest_hash):
            raise ValueError("Invalid manifest hash")
        address = ipaddress.IPv4Address(self.host)
        if (
            address.is_unspecified
            or address.is_multicast
            or self.host == "255.255.255.255"
        ):
            raise ValueError("Use an explicit unicast IPv4 bind address")
        if type(self.port) is not int or not 1024 <= self.port <= 65535:
            raise ValueError("Runtime trial requires an unprivileged explicit port")
        if (
            self.profile.get("id"),
            self.profile.get("host_sha256"),
            self.profile.get("firmware"),
            self.profile.get("architecture"),
            self.profile.get("runtime"),
            self.profile.get("launcher_sha256"),
        ) != ("s90d", HOST, FIRMWARE, "armv7l", "6.0.9", LAUNCHER):
            raise ValueError("Only the pinned S90D profile is supported")
        if self.profile.get("host") != self.host:
            raise ValueError("Bind address must match the enrolled profile")
        if set(self.artifacts) != ARTIFACTS:
            raise ValueError("Pin every dispatcher/service artifact and both key files")
        for name, digest in self.artifacts.items():
            if not re.fullmatch("[A-Za-z0-9_.-]+", name) or name in (".", ".."):
                raise ValueError("Invalid artifact name")
            if not re.fullmatch("[0-9a-f]{64}", digest):
                raise ValueError("Invalid artifact digest")

    @property
    def root(self):
        return "/run/couchroot-s90d-trial-" + self.generation

    @property
    def payload(self):
        return self.root + "/payload"

    @property
    def control(self):
        return self.root + "/control"

    @property
    def unit(self):
        return "couchroot-s90d-trial-" + self.generation + "-ssh.service"

    @property
    def parent(self):
        return "couchroot-s90d-trial-" + self.generation + "-probe.service"

    @property
    def recovery(self):
        return "couchroot-s90d-trial-" + self.generation + "-rollback"

    @property
    def owner(self):
        return "couchroot-s90d:" + self.generation + ":" + self.manifest_hash

    @property
    def admission(self):
        return self.generation + " " + self.manifest_hash


def regular(path, mode="600"):
    return f"""test ! -L {Q(path)}
test -f {Q(path)}
test "$(stat -c '%a:%u:%g:%h' {Q(path)})" = {mode}:0:0:1
test "$(chsmack {Q(path)})" = {Q(path + ' access="_"')}
"""


def base(t):
    text = (
        "set -eu\nPATH=/usr/bin:/bin\nexport PATH\nLC_ALL=C\nexport LC_ALL\numask 077\n"
    )
    text += 'test "$(id -u)" = 0\ntest ! -L /run\n'
    for directory in (t.root, t.payload, t.control):
        text += f"""test ! -L {Q(directory)}
test -d {Q(directory)}
test "$(stat -c '%a:%u:%g' {Q(directory)})" = 700:0:0
test "$(chsmack {Q(directory)})" = {Q(directory + ' access="_"')}
"""
    return text


def locked(t, seconds=0):
    # Precreated once during explicit staging. No dispatch/rollback mkdir or
    # lock creation; stale invocations cannot recreate an abandoned control tree.
    path = t.control + "/launch.flock"
    return regular(path) + f"exec 9<>{Q(path)}\nflock -w {seconds} 9\n"


def not_retired(t):
    return f"""test ! -e {Q(t.control + "/retired")}
test ! -L {Q(t.control + "/retired")}
"""


def active(t):
    return (
        not_retired(t)
        + regular(t.control + "/enabled")
        + f"""test "$(cat {Q(t.control + "/enabled")})" = {Q(t.admission)}
"""
        + recovery_guard(t)
    )


def recovery_guard(t, fresh=False):
    text = ""
    for suffix, generator in ((".service", recovery_unit), (".timer", recovery_timer)):
        path = "/run/systemd/system/" + t.recovery + suffix
        digest = hashlib.sha256(generator(t).encode()).hexdigest()
        text += (
            regular(path)
            + f"test \"$(sha256sum {Q(path)} | cut -d ' ' -f1)\" = {digest}\n"
        )
    text += f"""recovery=$(systemctl show {t.recovery}.service -p LoadState -p Description -p DropInPaths -p FragmentPath)
printf '%s\\n' "$recovery" | grep -Fx 'LoadState=loaded' >/dev/null
printf '%s\\n' "$recovery" | grep -Fx {Q("Description=" + t.owner + ":rollback")} >/dev/null
printf '%s\\n' "$recovery" | grep -Fx 'DropInPaths=' >/dev/null
printf '%s\\n' "$recovery" | grep -Fx 'FragmentPath=/run/systemd/system/{t.recovery}.service' >/dev/null
timer=$(systemctl show {t.recovery}.timer -p ActiveState -p SubState -p Description -p Unit -p ActiveEnterTimestampMonotonic -p DropInPaths -p FragmentPath)
printf '%s\\n' "$timer" | grep -Fx 'ActiveState=active' >/dev/null
printf '%s\\n' "$timer" | grep -Fx 'SubState=waiting' >/dev/null
printf '%s\\n' "$timer" | grep -Fx {Q("Description=" + t.owner + ":timer")} >/dev/null
printf '%s\\n' "$timer" | grep -Fx 'Unit={t.recovery}.service' >/dev/null
printf '%s\\n' "$timer" | grep -Fx 'DropInPaths=' >/dev/null
printf '%s\\n' "$timer" | grep -Fx 'FragmentPath=/run/systemd/system/{t.recovery}.timer' >/dev/null
"""
    if fresh:
        text += """started=$(printf '%s\\n' "$timer" | sed -n 's/^ActiveEnterTimestampMonotonic=//p')
case "$started" in ''|*[!0-9]*) exit 1;; esac
awk -v started="$started" 'NR==1 {age=$1*1000000-started; ok=(started>0 && age>=0 && age<60000000)} END {exit !ok}' /proc/uptime
"""
    return text


def parent_guard(t, starting=False):
    path = "/run/systemd/system/" + t.parent
    digest = hashlib.sha256(parent_unit(t).encode()).hexdigest()
    text = (
        regular(path)
        + f"""test "$(sha256sum {Q(path)} | cut -d ' ' -f1)" = {digest}
parent=$(systemctl show {t.parent} -p LoadState -p DropInPaths -p FragmentPath -p Description -p ActiveState -p SubState)
printf '%s\\n' "$parent" | grep -Fx 'LoadState=loaded' >/dev/null
printf '%s\\n' "$parent" | grep -Fx 'DropInPaths=' >/dev/null
printf '%s\\n' "$parent" | grep -Fx 'FragmentPath={path}' >/dev/null
printf '%s\\n' "$parent" | grep -Fx 'Description=S90D isolated dispatcher probe {t.generation}' >/dev/null
"""
    )
    if starting:
        text += """printf '%s\\n' "$parent" | grep -Fx 'ActiveState=activating' >/dev/null
printf '%s\\n' "$parent" | grep -Fx 'SubState=start-post' >/dev/null
"""
    return text


def pins(t):
    text = managed_guard(t.profile)
    text += f"""test ! -L /usr/bin/systemd-notify
test -f /usr/bin/systemd-notify
test "$(sha256sum /usr/bin/systemd-notify | cut -d ' ' -f1)" = {NOTIFY}
"""
    for path, digest in [(t.payload + "/manifest.json", t.manifest_hash)] + [
        (t.payload + "/" + name, digest) for name, digest in sorted(t.artifacts.items())
    ]:
        text += (
            regular(path)
            + f"test \"$(sha256sum {Q(path)} | cut -d ' ' -f1)\" = {digest}\n"
        )
    return text


def unit_functions(t):
    return f"""unit_state() {{
 systemctl show {t.unit} -p LoadState -p ActiveState -p Description -p Transient -p MainPID
}}
owned_unit() {{
 printf '%s\\n' "$state" | grep -Fx {Q("Description=" + t.owner)} >/dev/null &&
 printf '%s\\n' "$state" | grep -Fx 'Transient=yes' >/dev/null
}}
"""


def enable(t):
    return (
        base(t)
        + locked(t)
        + pins(t)
        + parent_guard(t)
        + recovery_guard(t, fresh=True)
        + unit_functions(t)
        + f"""test ! -e {Q(t.control + "/retired")}
test ! -L {Q(t.control + "/retired")}
test ! -e {Q(t.control + "/enabled")}
test ! -L {Q(t.control + "/enabled")}
state=$(unit_state)
printf '%s\\n' "$state" | grep -Fx 'LoadState=not-found' >/dev/null
test ! -e {Q(t.control + "/enabled.new")}
test ! -L {Q(t.control + "/enabled.new")}
printf '%s\\n' {Q(t.admission)} >{Q(t.control + "/enabled.new")}
mv -T {Q(t.control + "/enabled.new")} {Q(t.control + "/enabled")}
# Retirement does not wait for our lock. Do not leave an enabled marker if
# cancellation raced the publication; retired always takes precedence.
if test -e {Q(t.control + "/retired")} || test -L {Q(t.control + "/retired")}; then
 rm -f {Q(t.control + "/enabled")}
 exit 1
fi
"""
    )


def submit(t):
    # Admission shares the cleanup lock, but retirement never waits for it.
    # Worker repeats admission after PID 1 starts it, even after client death.
    return (
        base(t)
        + locked(t)
        + active(t)
        + pins(t)
        + parent_guard(t, starting=True)
        + unit_functions(t)
        + f'''state=$(unit_state)
if ! printf '%s\\n' "$state" | grep -Fx 'LoadState=not-found' >/dev/null; then
 owned_unit || exit 1
 # A previous failed/inactive submission is not silently reset/restarted.
 printf '%s\\n' "$state" | grep -Ex 'ActiveState=(active|activating)' >/dev/null
 exit 0
fi
awk '$4 == "0A" {{split($2,a,":"); if (toupper(a[2]) == "{t.port:04X}") busy=1}} END {{exit busy}}' /proc/net/tcp /proc/net/tcp6
exec 9>&-
exec systemd-run --no-block --unit={t.unit} --description={Q(t.owner)} --service-type=notify \\
 -p NotifyAccess=all -p TimeoutStartSec=5s -p Restart=no -p KillMode=control-group -p TimeoutStopSec=15s \\
 -p StandardInput=null -p StandardOutput=null -p StandardError=null \\
 /bin/sh {Q(t.payload + "/worker.sh")} {t.generation} {t.manifest_hash}
'''
    )


def worker(t):
    text = base(t) + f'test "$#" = 2\ntest "$1 $2" = {Q(t.admission)}\n'
    text += locked(t, 2) + active(t) + pins(t) + unit_functions(t)
    text += """state=$(unit_state)
owned_unit
printf '%s\\n' "$state" | grep -Fx "MainPID=$$" >/dev/null
"""
    # The service's own pid-file flock is the final singleton. This registration
    # identifies the pre-exec process, which systemd already owns in its cgroup.
    for name in ("service.log", "launch.pid", "service.pid", "service.ready"):
        path = t.control + "/" + name
        text += (
            f"test ! -L {Q(path)}\nif test -e {Q(path)}; then\n"
            + regular(path)
            + "fi\n"
        )
    return (
        text
        + not_retired(t)
        + f"""start_stamp=$(sed 's/^.*) //' /proc/$$/stat | awk '{{if (NF >= 20 && $1 != "Z" && $1 != "X") print $20}}')
case "$start_stamp" in ''|*[!0-9]*) exit 1;; esac
printf '%s %s %s\\n' "$$" "$start_stamp" {t.generation} >{Q(t.control + "/launch.pid")}
# Open exactly once while admission is serialized. Never reopen after unlock.
exec >>{Q(t.control + "/service.log")} 2>&1
exec 9>&-
# Notify only completes bounded admission. Listener readiness remains separate.
/usr/bin/systemd-notify --ready --pid="$$"
exec /usr/bin/dotnet {Q(t.payload + "/SshService.dll")} --bind {Q(t.host)} --port {t.port} \\
 --host-key {Q(t.payload + "/ssh_host_rsa_key")} --authorized-key {Q(t.payload + "/authorized_keys")} \\
 --pid-file {Q(t.control + "/service.pid")} --ready-file {Q(t.control + "/service.ready")} \\
 --startup-token {t.generation} --bind-retry-seconds 120 </dev/null
"""
    )


def rollback(t):
    # Payload drift must not prevent retirement. The root-only control directory
    # and fixed unit ownership are sufficient; never source a mutable manifest.
    text = (
        base(t)
        + f"""test ! -L {Q(t.control + "/retired")}
if test ! -e {Q(t.control + "/retired")}; then
 mkdir -m 700 {Q(t.control + "/retired")} || test -d {Q(t.control + "/retired")}
fi
test ! -L {Q(t.control + "/retired")}
test -d {Q(t.control + "/retired")}
test "$(stat -c '%a:%u:%g' {Q(t.control + "/retired")})" = 700:0:0
test ! -L {Q(t.control + "/enabled")}
rm -f {Q(t.control + "/enabled")}
"""
        + unit_functions(t)
        + f"""state=$(unit_state)
if ! printf '%s\\n' "$state" | grep -Fx 'LoadState=not-found' >/dev/null; then
 owned_unit || exit 1
 systemctl stop {t.unit}
 state=$(unit_state)
 if ! printf '%s\\n' "$state" | grep -Fx 'LoadState=not-found' >/dev/null; then
  owned_unit || exit 1
  printf '%s\\n' "$state" | grep -Ex 'ActiveState=(inactive|failed)' >/dev/null
  printf '%s\\n' "$state" | grep -Fx 'MainPID=0' >/dev/null
 fi
fi
"""
    )
    # Only cleanup waits for admission holders, after terminal retirement and
    # owned-unit cancellation. A delayed submission cannot pass retired.
    text += locked(t, 2)
    text += (
        f"test ! -L {Q(t.control + '/enabled')}\nrm -f {Q(t.control + '/enabled')}\n"
    )
    for name in ("service.log", "service.ready", "service.pid", "launch.pid"):
        path = t.control + "/" + name
        text += (
            f"test ! -L {Q(path)}\nif test -e {Q(path)}; then\n"
            + regular(path)
            + f"rm {Q(path)}\nfi\n"
        )
    return (
        text
        + "printf 'retired-and-stopped; retain disabled control and payload for late callers\\n'\n"
    )


def readiness(t):
    text = base(t) + locked(t) + active(t) + unit_functions(t)
    for name in ("launch.pid", "service.pid", "service.ready"):
        text += regular(t.control + "/" + name)
    return (
        text
        + f"""state=$(unit_state)
owned_unit
printf '%s\\n' "$state" | grep -Fx 'ActiveState=active' >/dev/null
pid=$(cat {Q(t.control + "/service.pid")})
case "$pid" in ''|*[!0-9]*) exit 1;; esac
test "$pid" -gt 1
printf '%s\\n' "$state" | grep -Fx "MainPID=$pid" >/dev/null
test "$(cat {Q(t.control + "/service.ready")})" = "$pid {t.generation}"
stamp=$(sed 's/^.*) //' /proc/$pid/stat | awk '{{if (NF >= 20 && $1 != "Z" && $1 != "X") print $20}}')
case "$stamp" in ''|*[!0-9]*) exit 1;; esac
test "$(cat {Q(t.control + "/launch.pid")})" = "$pid $stamp {t.generation}"
test "$(sha256sum /proc/$pid/exe | cut -d ' ' -f1)" = {HOST}
tr '\\000' '\\n' </proc/$pid/cmdline | grep -Fx {Q(t.payload + "/SshService.dll")} >/dev/null
printf 'listener-marker-validated; authenticated SSH probe still required\\n'
"""
    )


def parent_unit(t):
    # This timeout may fail the disposable parent. It MUST NOT be copied onto
    # AT-HUB; no boot cache/unit edit is emitted by preparation.
    return f"""[Unit]
Description=S90D isolated dispatcher probe {t.generation}
[Service]
Type=simple
ExecStart=/bin/sleep 300
ExecStartPost=/usr/bin/dotnet {t.payload}/Dispatcher.dll submit
TimeoutStartSec=2500ms
TimeoutStopSec=200ms
KillSignal=SIGKILL
KillMode=control-group
Restart=no
StandardInput=null
StandardOutput=null
StandardError=null
"""


def recovery_unit(t):
    # Independent of the CLR being validated. SDK/agent maintenance still needs
    # its existing, separately armed restoration workflow.
    return f"""[Unit]
Description={t.owner}:rollback
StartLimitIntervalSec=120s
StartLimitBurst=3
[Service]
Type=oneshot
ExecStart=/bin/sh {t.payload}/rollback.sh
TimeoutStartSec=25s
TimeoutStopSec=3s
KillMode=control-group
Restart=on-failure
RestartSec=1s
StandardInput=null
StandardOutput=journal
StandardError=journal
"""


def recovery_timer(t):
    return f"""[Unit]
Description={t.owner}:timer
[Timer]
OnActiveSec=8min
AccuracySec=1s
Unit={t.recovery}.service
"""
