"""Device edges for real generated-shell tests; no transport or device access."""

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
CODE = REPO / "research/s90d-ssh-dispatch"


def modules():
    loaded = {}
    for name in ("scripts", "prepare"):
        spec = importlib.util.spec_from_file_location(name, CODE / (name + ".py"))
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {**loaded, name: module}):
            spec.loader.exec_module(module)
        loaded[name] = module
    return loaded


class Fixture:
    def __init__(self):
        self.temp = tempfile.TemporaryDirectory(prefix="s90d-dispatch-")
        self.path = Path(self.temp.name)
        self.s = modules()["scripts"]
        self.root = self.path / "trial"
        self.payload, self.control = self.root / "payload", self.root / "control"
        for path in (self.root, self.payload, self.control):
            path.mkdir(mode=0o700)
        self.profile = json.loads((REPO / "tvsetup/profiles/s90d.json").read_text())
        self.profile["host"] = "192.0.2.20"
        self.artifacts = {}
        for name in self.s.ARTIFACTS:
            path = self.payload / name
            path.write_text(name + "\n")
            path.chmod(0o600)
            self.artifacts[name] = hashlib.sha256(path.read_bytes()).hexdigest()
        self.manifest = self.payload / "manifest.json"
        self.manifest.write_text('{"fixture": true}\n')
        self.manifest.chmod(0o600)
        self.t = self.s.Trial(
            "a" * 32,
            self.profile["host"],
            22222,
            hashlib.sha256(self.manifest.read_bytes()).hexdigest(),
            self.artifacts,
            self.profile,
        )
        self.real_systemd = False
        (self.path / "units").mkdir()
        parent = self.path / "units" / self.t.parent
        parent.write_text(self.s.parent_unit(self.t))
        parent.chmod(0o600)
        for suffix, generator in (
            (".service", self.s.recovery_unit),
            (".timer", self.s.recovery_timer),
        ):
            path = self.path / "units" / (self.t.recovery + suffix)
            path.write_text(generator(self.t))
            path.chmod(0o600)
        (self.path / "uptime").write_text("1000.0 0\n")
        (self.control / "launch.flock").touch(mode=0o600)
        (self.path / "identity").write_text(
            "Version=" + self.profile["firmware"] + ";\n"
        )
        (self.path / "runtime").mkdir()
        (self.path / "procstat").write_text("123 (fixture) S " + "0 " * 18 + "12345\n")
        (self.path / "tcp").write_text("  sl local_address rem_address st\n")
        self.state = self.path / "state.json"
        self.bin = self.path / "bin"
        self.bin.mkdir()
        utility = self.bin / "utility"
        utility.write_text(f"#!{sys.executable}\n" + UTILITY)
        utility.chmod(0o755)
        for name in (
            "flock",
            "sha256sum",
            "stat",
            "chsmack",
            "id",
            "uname",
            "systemctl",
            "systemd-run",
            "systemd-notify",
            "mv",
        ):
            (self.bin / name).symlink_to(utility)
        self.env = {
            **os.environ,
            "FIXTURE": str(self.path),
            "OWNER": self.t.owner,
            "HOST_HASH": self.s.HOST,
            "LAUNCHER_HASH": self.profile["launcher_sha256"],
            "NOTIFY_HASH": self.s.NOTIFY,
        }

    def adapt(self, script):
        parent = Path("/run/systemd/system") / self.t.parent
        if self.real_systemd and parent.exists():
            script = script.replace(
                hashlib.sha256(self.s.parent_unit(self.t).encode()).hexdigest(),
                hashlib.sha256(parent.read_bytes()).hexdigest(),
            )
        script = script.replace(self.t.root, str(self.root))
        script = script.replace("PATH=/usr/bin:/bin", f"PATH={self.bin}:/usr/bin:/bin")
        script = script.replace("/etc/prd_info.ini", str(self.path / "identity"))
        script = script.replace(
            "/usr/share/dotnet/shared/Microsoft.NETCore.App/6.0.9",
            str(self.path / "runtime"),
        )
        script = script.replace("/proc/net/tcp6", str(self.path / "tcp")).replace(
            "/proc/net/tcp", str(self.path / "tcp")
        )
        script = script.replace("/proc/$$/stat", str(self.path / "procstat"))
        if not self.real_systemd:
            script = script.replace(
                "test -f /usr/bin/systemd-notify", f"test -f {self.bin}/utility"
            )
            script = script.replace(
                "/usr/bin/systemd-notify --ready", f"{self.bin}/systemd-notify --ready"
            )
            script = script.replace(
                "/run/systemd/system/", str(self.path / "units") + "/"
            )
            script = script.replace("/proc/uptime", str(self.path / "uptime"))
        return script

    def run(self, script, args=(), timeout=5):
        return subprocess.run(
            ["/bin/sh", "-c", self.adapt(script), "fixture", *args],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    def enabled(self):
        result = self.run(self.s.enable(self.t))
        if result.returncode:
            raise AssertionError(result.stdout + result.stderr)

    def close(self):
        self.temp.cleanup()


UTILITY = """import fcntl, hashlib, json, os, sys, time
from pathlib import Path
name = Path(sys.argv[0]).name
root = Path(os.environ['FIXTURE'])
state = root/'state.json'
if name == 'id': print(0)
elif name == 'uname': print('armv7l')
elif name == 'chsmack': print(sys.argv[1]+' access="_"')
elif name == 'systemd-notify': pass
elif name == 'stat':
    st=Path(sys.argv[-1]).stat()
    text=oct(st.st_mode & 0o777)[2:]+':0:0'
    print(text+(':'+str(st.st_nlink) if '%h' in sys.argv[2] else ''))
elif name == 'sha256sum':
    p=sys.argv[-1]
    known={'/usr/bin/dotnet':os.environ['HOST_HASH'], '/usr/bin/dotnet-launcher':os.environ['LAUNCHER_HASH'], '/usr/bin/systemd-notify':os.environ['NOTIFY_HASH']}
    h=known[p] if p in known else hashlib.sha256(Path(p).read_bytes()).hexdigest()
    print(h+'  '+p)
elif name == 'flock':
    deadline=time.monotonic()+float(sys.argv[2])
    while True:
        try: fcntl.flock(int(sys.argv[3]),fcntl.LOCK_EX|fcntl.LOCK_NB); break
        except BlockingIOError:
            if time.monotonic() >= deadline: sys.exit(1)
            time.sleep(.01)
elif name == 'mv': os.rename(sys.argv[-2],sys.argv[-1])
elif name == 'systemctl':
    if sys.argv[1]=='show':
        if sys.argv[2].endswith('-probe.service'):
            generation=sys.argv[2].split('-')[3]
            print('LoadState=loaded\\nDropInPaths=\\nFragmentPath='+str(root/'units'/sys.argv[2])+'\\nDescription=S90D isolated dispatcher probe '+generation+'\\nActiveState=activating\\nSubState=start-post')
            sys.exit(0)
        if sys.argv[2].endswith('-rollback.service'):
            print('LoadState=loaded\\nDescription='+os.environ['OWNER']+':rollback\\nDropInPaths=\\nFragmentPath='+str(root/'units'/sys.argv[2]))
            sys.exit(0)
        if sys.argv[2].endswith('-rollback.timer'):
            if (root/'timer-missing').exists(): print('ActiveState=inactive'); sys.exit(0)
            print('ActiveState=active\\nSubState=waiting\\nDescription='+os.environ['OWNER']+':timer\\nUnit='+sys.argv[2].replace('.timer','.service')+'\\nActiveEnterTimestampMonotonic=999000000')
            print('DropInPaths='+('/unexpected.conf' if (root/'timer-dropin').exists() else ''))
            print('FragmentPath='+str(root/'units'/sys.argv[2]))
            sys.exit(0)
        value=json.loads(state.read_text()) if state.exists() else {'LoadState':'not-found','ActiveState':'inactive','MainPID':'0'}
        if (root/'worker-pid').exists(): value['MainPID']=(root/'worker-pid').read_text().strip()
        print('\\n'.join(k+'='+str(v) for k,v in value.items()))
    elif sys.argv[1]=='stop':
        value=json.loads(state.read_text()); value.update(ActiveState='inactive',MainPID='0')
        state.write_text(json.dumps(value))
        (root/'stopped').touch()
    else: sys.exit(2)
elif name == 'systemd-run':
    (root/'submitted.json').write_text(json.dumps(sys.argv[1:]))
    if (root/'pause-submit').exists():
        (root/'submit-paused').touch()
        while (root/'pause-submit').exists(): time.sleep(.01)
    if (root/'fail-submit').exists(): sys.exit(9)
    with (root/'manager.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        if state.exists(): sys.exit(1)
        state.write_text(json.dumps({'LoadState':'loaded','ActiveState':'active','Description':os.environ['OWNER'],'Transient':'yes','MainPID':'0'}))
else: sys.exit(2)
"""
