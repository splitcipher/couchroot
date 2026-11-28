"""SSH-specific pins; device identity and transport remain owned by tvsetup."""
from dataclasses import dataclass

HOOK = "/opt/usr/share/HitComp/Hitcomp_buffer.sh"
QN90A_BASELINE = '''#!/usr/bin/awk -f
BEGIN {
    system("setsid /usr/bin/awk -f /opt/couchroot-hitcomp-agent/agent.awk </dev/null >>/opt/couchroot-hitcomp-agent/agent.log 2>&1 &")
    status = system("/opt/couchroot-hitcomp-agent/Hitcomp_buffer.sh.orig")
    exit int(status / 256)
}
'''
# The two commands of that baseline, for the shared hook renderer.
QN90A_AGENT = "setsid /usr/bin/awk -f /opt/couchroot-hitcomp-agent/agent.awk </dev/null >>/opt/couchroot-hitcomp-agent/agent.log 2>&1 &"
QN90A_ORIGINAL = "/opt/couchroot-hitcomp-agent/Hitcomp_buffer.sh.orig"


@dataclass(frozen=True)
class Device:
    name: str
    remote: str
    runtime: str
    unit: str
    host_sha256: str
    baseline_sha256: str
    preserved: tuple
    remote_enabled: bool

    @property
    def backup(self):
        return self.remote + "/Hitcomp_buffer.sh.pre-ssh"

    @property
    def retained_original(self):
        # A parsed S90D wrapper may resume after rollback removes its payload.
        # Keep its original-script target immutable and outside that directory.
        return self.remote + ".hitcomp-original-" + self.baseline_sha256


DEVICES = {
    "qn90a": Device(
        "qn90a", "/opt/couchroot-ssh", "/run/couchroot-ssh", "couchroot-ssh-manual",
        "d2a35114d788c22d22d329acdb2f379c17b75b7099997fb8252cbd6dd940702e",
        "0fb54dd2cd536b2b43fb034cda4077d54a9e0b13012b43b36b24f61aeff8b70f",
        (
            ("/opt/couchroot-hitcomp-agent/agent.awk", "a10c688b4b02fa5800287566f6672cd74d6f6c0e64e3ecd25ab89a9349f32f21"),
            ("/opt/couchroot-hitcomp-agent/Hitcomp_buffer.sh.orig", "f08197d2e90405b5a9d775ffcbb6c59c919114a6c5aee3f1be2c871363eaa679"),
            ("/opt/data/DeviceTracker/Dlog_buffer.sh", "80c00041929fbb37ea1ce31322b4f5143d8d9ab3678a9c09a6a99e05af4ea74e"),
        ), True,
    ),
    # Captured S90D bytes are port inputs, NOT live qualification. There is no
    # CLI override for this gate. Do not substitute QN90A agent/Dlog assumptions.
    "s90d": Device(
        "s90d", "/opt/couchroot-ssh-s90d", "/run/couchroot-ssh-s90d", "couchroot-ssh-s90d",
        "e5840c05c567183295f0bb37e3b28613618cec5e0c8c08a44a400672a1c73310",
        "948be7b829f8e86c15ec0baccf395940d331c5352278297e4e5265edd0256327",
        (), False,
    ),
}
