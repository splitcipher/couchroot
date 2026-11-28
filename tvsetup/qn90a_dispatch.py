"""Render the standalone, bounded QN90A signed-relay dispatcher. No device I/O."""
from pathlib import Path
import hashlib
import shlex

from . import early_hook

BASE = Path(__file__).resolve().parents[1] / 'native/qn90a-boot-relay-dispatch'
VENDOR_SHA256 = 'c6369e7dec69408e176daa252d436acf6f8e265f560504d8bd831c8023c71d61'


def render_dispatch(paths=None):
    values = dict(identity='/etc/prd_info.ini', boot='/proc/sys/kernel/random/boot_id',
                  uptime='/proc/uptime', session='/run/user/5001',
                  logdir='/tmp/couchroot-signed-handoff')
    if paths:
        values.update(paths)
    script = (BASE / 'dispatch.sh.in').read_text()
    for key, value in values.items():
        script = script.replace('@' + key.upper() + '@', shlex.quote(str(value)))
    return script


def render_hook(vendor='/opt/couchroot-signed-handoff/vendor-parseinfo.sh',
                dispatcher='/opt/couchroot-signed-handoff/dispatch.sh'):
    vendor = shlex.quote(vendor)
    digest = hashlib.sha256(render_dispatch().encode()).hexdigest()
    vendor_command = (f"test \"$(sha256sum {vendor} | cut -d ' ' -f1)\" = {VENDOR_SHA256} "
                      f"&& /bin/bash {vendor}")
    submit_command = ("systemd-run --no-block --unit=couchroot-signed-hub-dispatch "
               "--service-type=oneshot -p TimeoutStartSec=115s -p TimeoutStopSec=1s -p KillMode=control-group -p RemainAfterExit=yes "
               "-p User=5001 -p Group=100 -p SmackProcessLabel=User "
               "--setenv=DBUS_SESSION_BUS_ADDRESS=kernel:path=/sys/fs/kdbus/5001-user/bus "
               "--setenv=XDG_RUNTIME_DIR=/run/user/5001 "
               "/bin/sh -c '" + early_hook.verified_stdin(dispatcher, digest, delimiter='" "') + "'")
    # The vendor script must succeed; a failed submission is reported, not fatal.
    return (early_hook.SHEBANG + 'BEGIN { if (' + early_hook.system(vendor_command)
            + ' != 0) exit 1; if (' + early_hook.system(submit_command)
            + ' != 0) print "dispatch submission failed" > "/dev/stderr"; exit 0 }\n')
