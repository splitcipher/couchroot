"""Journaled native SDK rescue commands for an already admitted root executor.

No transport, installation, root acquisition or automatic fallback is provided.
Callers own physical-device admission, the per-device lock and pending-run checks.
This orchestration is locally tested; hardware adoption remains a separate gate.
"""

import ipaddress
import json
from pathlib import Path
import re
import shlex
import time
import uuid
from decimal import Decimal

from .common import Refused, atomic_json, sha
from .config import profile
from .transport import hash_guard
from .registry import accepted_devices

Q = shlex.quote


def monotonic_usec(value):
    """Parse systemctl's raw microseconds or formatted monotonic timespan."""
    if re.fullmatch(r"[0-9]+", value):
        return int(value)
    units = {
        "w": 604800000000,
        "d": 86400000000,
        "h": 3600000000,
        "min": 60000000,
        "s": 1000000,
        "ms": 1000,
        "us": 1,
    }
    total, previous = Decimal(0), float("inf")
    for token in value.split(" "):
        match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)(min|ms|us|w|d|h|s)", token)
        if not match or units[match[2]] >= previous:
            raise Refused("Malformed monotonic timer deadline")
        previous = units[match[2]]
        total += Decimal(match[1]) * previous
    return int(total)


# Kept identical to the device-side JavaScript generator; executed by shell tests.
DEADLINE_AWK = (
    'BEGIN {ok=0; units["w"]=604800000000; units["d"]=86400000000; '
    'units["h"]=3600000000; units["min"]=60000000; units["s"]=1000000; '
    'units["ms"]=1000; units["us"]=1; '
    "if (deadline ~ /^[0-9]+$/) value=deadline+0; else { "
    'n=split(deadline,parts," "); previous=1e20; value=0; '
    "for (i=1;i<=n;i++) { token=parts[i]; "
    "if (token !~ /^[0-9]+([.][0-9]+)?(w|d|h|min|s|ms|us)$/) exit 1; "
    'unit=token; sub(/^[0-9]+([.][0-9]+)?/,"",unit); '
    "scale=units[unit]; if (!scale || scale>=previous) exit 1; "
    "value+=(token+0)*scale; previous=scale; } } } "
)


def plan(
    model,
    boot_id,
    code_directory,
    binary_sha256,
    expected,
    target,
    *,
    tag=None,
    firmware=None,
    delay_seconds=300,
    rollback=None,
):
    if model not in accepted_devices():
        raise Refused("Unsupported native rescue model")
    safety = profile(model)
    if firmware is not None and firmware != safety["firmware"]:
        raise Refused("Native rescue firmware differs from the enrolled baseline")
    tag = uuid.uuid4().hex if tag is None else tag
    if not isinstance(tag, str) or not re.fullmatch("[a-f0-9]{32}", tag):
        raise Refused("Invalid native rescue identity")
    if not isinstance(boot_id, str) or not re.fullmatch(
        r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", boot_id
    ):
        raise Refused("Invalid native rescue boot binding")
    if not isinstance(code_directory, str) or not re.fullmatch(
        r"/opt/couchroot-native-recovery/[a-f0-9]{32}/code", code_directory
    ):
        raise Refused("Native rescue requires an owned versioned code directory")
    if not isinstance(binary_sha256, str) or not re.fullmatch(
        "[a-f0-9]{64}", binary_sha256
    ):
        raise Refused("Invalid native recovery digest")
    for address in (expected, target):
        try:
            parsed = ipaddress.IPv4Address(address)
            if (
                not isinstance(address, str)
                or str(parsed) != address
                or parsed.is_unspecified
            ):
                raise ValueError()
        except (ValueError, TypeError, ipaddress.AddressValueError):
            raise Refused("Native rescue requires canonical nonzero IPv4") from None
    if expected == target:
        raise Refused("Rescue must change the expected host")
    if type(delay_seconds) is not int or not 5 <= delay_seconds <= 300:
        raise Refused("Native rescue delay must be 5..300 seconds")
    result = dict(
        schema=1,
        model=model,
        firmware=safety["firmware"],
        architecture=safety["architecture"],
        boot_id=boot_id,
        code_directory=code_directory,
        binary_sha256=binary_sha256,
        expected=expected,
        target=target,
        tag=tag,
        delay_seconds=delay_seconds,
    )
    if "firmware_file_sha256" in safety:
        result["firmware_file_sha256"] = safety["firmware_file_sha256"]
    if rollback is not None:
        if not isinstance(rollback, dict) or "rollback" in rollback:
            raise Refused("Invalid paired rollback")
        peer = validate(rollback)
        if (
            any(
                peer[k] != result[k]
                for k in (
                    "model",
                    "boot_id",
                    "code_directory",
                    "binary_sha256",
                    "firmware",
                )
            )
            or peer["expected"] != target
            or peer["target"] != expected
            or peer["tag"] == tag
            or peer["delay_seconds"] <= delay_seconds + 30
        ):
            raise Refused("Paired rollback does not protect this switch")
        result["rollback"] = peer
    return result


def validate(value):
    try:
        bound = plan(
            *(
                value[k]
                for k in (
                    "model",
                    "boot_id",
                    "code_directory",
                    "binary_sha256",
                    "expected",
                    "target",
                )
            ),
            tag=value["tag"],
            firmware=value["firmware"],
            delay_seconds=value["delay_seconds"],
            rollback=value.get("rollback"),
        )
        if value != bound:
            raise Refused("Native rescue plan drift")
        return bound
    except (KeyError, TypeError):
        raise Refused("Malformed native rescue plan") from None


def rollback_guard(p, margin):
    """Check the exact unfired peer on the device, including its live deadline.

    /proc/uptime includes suspend, so comparing it to a monotonic timer can
    conservatively refuse after suspend, never grant extra time. awk avoids
    overflowing a 32-bit shell's arithmetic on Samsung firmware.
    """
    peer = p.get("rollback")
    if peer is None:
        return ""
    unit = "couchroot-native-rescue-" + peer["tag"]
    description = "couchroot-native-rescue:" + sha(
        json.dumps(peer, sort_keys=True).encode()
    )
    script = ""
    for suffix, prop, expected in (
        ("service", "Description", description),
        ("service", "RemainAfterExit", "yes"),
        ("service", "ActiveState", "inactive"),
        ("service", "ExecMainStartTimestampMonotonic", "0"),
        ("service", "MainPID", "0"),
        ("timer", "ActiveState", "active"),
    ):
        script += (
            'test "$(systemctl show -p '
            + prop
            + " "
            + unit
            + "."
            + suffix
            + ')" = '
            + Q(prop + "=" + expected)
            + "\n"
        )
    script += (
        "deadline=$(systemctl show -p NextElapseUSecMonotonic " + unit + ".timer)\n"
        "deadline=${deadline#NextElapseUSecMonotonic=}\n"
        'awk -v deadline="$deadline" '
        + Q(
            DEADLINE_AWK
            + "NF == 2 && $1 ~ /^[0-9]+([.][0-9]+)?$/ {ok=(value > ($1 + "
            + str(margin)
            + ") * 1000000)} END {exit !ok}"
        )
        + " /proc/uptime\n"
    )
    return script


def commands(value):
    p = validate(value)
    unit = "couchroot-native-rescue-" + p["tag"]
    description = "couchroot-native-rescue:" + sha(
        json.dumps(p, sort_keys=True).encode()
    )
    code = p["code_directory"]
    binary = code + "/sdk-host-recovery"
    prefix = (
        "set -eu\nexport PATH=/usr/bin:/bin\n"
        "export DBUS_SYSTEM_BUS_ADDRESS=kernel:path=/sys/fs/kdbus/0-system/bus\n"
        'test "$(id -u)" = 0\n'
        'test "$(cat /proc/sys/kernel/random/boot_id)" = ' + Q(p["boot_id"]) + "\n"
        "grep -qx " + Q("Version=" + p["firmware"] + ";") + " /etc/prd_info.ini\n"
        'test "$(uname -m)" = ' + Q(p["architecture"]) + "\n"
    )
    if "firmware_file_sha256" in p:
        prefix += hash_guard("/etc/prd_info.ini", p["firmware_file_sha256"])
    guards = 'test "$(readlink -f ' + Q(code) + ')" = ' + Q(code) + "\n"
    # Every ancestor is root-owned and non-writable by group/other; never repair it.
    for path in (
        "/opt",
        "/opt/couchroot-native-recovery",
        str(Path(code).parent),
        code,
    ):
        guards += "test ! -L " + Q(path) + "; test -d " + Q(path) + "\n"
        guards += (
            'case "$(stat -c %u:%g:%a '
            + Q(path)
            + ')" in 0:0:700|0:0:755|0:0:500|0:0:555) ;; *) exit 1;; esac\n'
        )
    guards += (
        "test -f "
        + Q(binary)
        + '\ntest "$(stat -c %u:%g:%a '
        + Q(binary)
        + ')" = 0:0:500\n'
        + hash_guard(binary, p["binary_sha256"])
    )
    invocation = (
        prefix
        + hash_guard(binary, p["binary_sha256"])
        + rollback_guard(p, 30)
        + "/usr/bin/env -i PATH=/usr/bin:/bin "
        + Q(binary)
        + " set "
        + Q(p["expected"])
        + " "
        + Q(p["target"])
        + " 0\n"
        "/usr/bin/systemctl restart sdbd.service\n"
    )
    arm = prefix + guards + rollback_guard(p, p["delay_seconds"] + 30)
    for suffix in (".service", ".timer"):
        arm += (
            'test "$(systemctl show -p LoadState '
            + unit
            + suffix
            + ')" = LoadState=not-found\n'
        )
    # A rollback is armed before the forward transition. At arm time either
    # endpoint is therefore valid; the helper still requires ``expected`` when
    # the timer fires, so an unrelated host is never overwritten.
    arm += (
        "current=$(vconftool get db/sdk/develop/ip)\n"
        'test "$current" = '
        + Q("db/sdk/develop/ip, value = " + p["expected"] + " (String)")
        + ' || test "$current" = '
        + Q("db/sdk/develop/ip, value = " + p["target"] + " (String)")
        + "\n"
        "systemd-run --unit="
        + unit
        + " --description="
        + description
        + " --on-active="
        + str(p["delay_seconds"])
        + "s --timer-property=AccuracySec=1s "
        "-p Type=oneshot -p RemainAfterExit=yes -p User=0 -p Group=0 -p SmackProcessLabel=System "
        "-p PrivateMounts=yes -p BindReadOnlyPaths="
        + Q(code)
        + " /bin/sh -c "
        # systemd expands ${...} in ExecStart before invoking the shell.
        + Q(invocation.replace("$", "$$"))
        + "\n"
        'test "$(systemctl show -p ActiveState '
        + unit
        + '.timer)" = ActiveState=active\n'
        'test "$(systemctl show -p ExecMainStartTimestampMonotonic '
        + unit
        + '.service)" = ExecMainStartTimestampMonotonic=0\n'
        "echo NATIVE_RESCUE_ARMED\n"
    )
    retire = prefix + (
        'test "$(systemctl show -p Description '
        + unit
        + '.service)" = '
        + Q("Description=" + description)
        + "\n"
        'test "$(systemctl show -p RemainAfterExit '
        + unit
        + '.service)" = RemainAfterExit=yes\n'
        "systemctl stop " + unit + ".timer\n"
        'test "$(systemctl show --all -p Job ' + unit + '.service)" = Job=\n'
    )
    # Check AFTER stopping the timer: a trigger racing retirement must be reported,
    # never called unfired, and its independently running rescue must not be killed.
    for prop, expected in (
        ("ExecMainStartTimestampMonotonic", "0"),
        ("MainPID", "0"),
        ("ActiveState", "inactive"),
    ):
        retire += (
            'test "$(systemctl show -p '
            + prop
            + " "
            + unit
            + '.service)" = '
            + prop
            + "="
            + expected
            + "\n"
        )
    retire += (
        'test "$(systemctl show -p ActiveState '
        + unit
        + '.timer)" = ActiveState=inactive\n'
        "echo NATIVE_RESCUE_RETIRED_UNFIRED\n"
    )
    scripts = dict(arm=arm, retire=retire)
    if p.get("rollback"):
        scripts["settle"] = prefix + settlement_guard(p)
    return scripts


def settlement_guard(p):
    """Stop only a failed forward timer after its exact inverse succeeded."""
    peer = p.get("rollback")
    if peer is None:
        raise Refused("Settlement requires a paired forward plan")
    unit = "couchroot-native-rescue-" + p["tag"]
    rollback = "couchroot-native-rescue-" + peer["tag"]
    script = (
        'test "$(vconftool get db/sdk/develop/ip)" = '
        + Q("db/sdk/develop/ip, value = " + p["expected"] + " (String)")
        + "\n"
    )
    for name, plan_value, active, result in (
        (unit, p, "failed", None),
        (rollback, peer, "active", "success"),
    ):
        properties = {
            "Description": "couchroot-native-rescue:"
            + sha(json.dumps(plan_value, sort_keys=True).encode()),
            "RemainAfterExit": "yes",
            "ActiveState": active,
            "MainPID": "0",
        }
        if result:
            properties.update(Result=result, ExecMainStatus="0")
        for prop, expected in properties.items():
            script += (
                'test "$(systemctl show -p '
                + prop
                + " "
                + name
                + '.service)" = '
                + Q(prop + "=" + expected)
                + "\n"
            )
        script += (
            "started=$(systemctl show -p ExecMainStartTimestampMonotonic "
            + name
            + ".service)\n"
        )
        script += 'started=${started#ExecMainStartTimestampMonotonic=}\ncase "$started" in ""|*[!0-9]*) exit 1;; esac\ntest "$started" != 0\n'
    script += (
        "result=$(systemctl show -p Result " + unit + ".service)\n"
        'test "$result" != Result=success\ntest "$result" != Result=\n'
    )
    script += (
        'test "$(systemctl show -p NextElapseUSecMonotonic '
        + rollback
        + '.timer)" = NextElapseUSecMonotonic=infinity\n'
    )
    script += 'test "$(systemctl show --all -p Job ' + unit + '.service)" = Job=\n'
    script += (
        'case "$(systemctl show -p ActiveState '
        + unit
        + '.timer)" in\nActiveState=active) systemctl stop '
        + unit
        + ".timer;;\nActiveState=inactive) :;;\n*) exit 1;;\nesac\n"
    )
    for prop, expected in (("MainPID", "0"), ("ActiveState", "failed")):
        script += (
            'test "$(systemctl show -p '
            + prop
            + " "
            + unit
            + '.service)" = '
            + prop
            + "="
            + expected
            + "\n"
        )
    script += 'test "$(systemctl show --all -p Job ' + unit + '.service)" = Job=\n'
    return (
        script
        + 'test "$(systemctl show -p ActiveState '
        + unit
        + '.timer)" = ActiveState=inactive\necho NATIVE_RESCUE_SETTLED_FAILED\n'
    )


def plan_sha256(value):
    """Compact canonical JSON shared with the native finalization endpoint."""
    validate(value)
    return sha(json.dumps(value, sort_keys=True, separators=(",", ":")).encode())


def submit(value, action, directory, execute):
    """Submit once through execute(request_id, shell); persist unknown outcomes.

    The executor must return exit_code, timed_out and stdout. A lost/failed reply
    leaves a non-replayable record. Retirement may reconcile an uncertain arm,
    but only the exact boot/unit binding and an unfired service can pass it.
    """
    scripts = commands(value)
    if action not in scripts:
        raise Refused("Unknown native rescue action")
    directory = Path(directory)
    if directory.is_symlink():
        raise Refused("Rescue journal must not be a symlink")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    from .common import lock

    with lock(directory / "lock"):
        file = directory / (action + ".json")
        if file.exists() or file.is_symlink():
            raise Refused("Rescue action already submitted; reconcile without replay")
        plan_path = directory / "plan.json"
        if plan_path.is_symlink():
            raise Refused("Rescue plan must not be a symlink")
        if plan_path.exists():
            if json.loads(plan_path.read_text()) != value:
                raise Refused("Rescue journal binding changed")
        elif action != "arm":
            raise Refused("Retirement requires the original arm journal")
        else:
            atomic_json(plan_path, value)
        if action in ("retire", "settle"):
            arm_path = directory / "arm.json"
            if arm_path.is_symlink() or not arm_path.is_file():
                raise Refused("Retirement requires the original arm intent")
            arm = json.loads(arm_path.read_text())
            if (
                arm.get("action") != "arm"
                or arm.get("script") != scripts["arm"]
                or arm.get("state") not in ("submitted", "unknown", "completed")
            ):
                raise Refused("Original arm intent binding changed")
        record = dict(
            id=str(uuid.uuid4()),
            action=action,
            state="submitted",
            script=scripts[action],
            submitted_monotonic=time.monotonic(),
            submitted_utc_seconds=time.time(),
        )
        atomic_json(file, record)
        try:
            result = execute(record["id"], record["script"])
            record["result"] = result
            marker = {
                "arm": "NATIVE_RESCUE_ARMED",
                "retire": "NATIVE_RESCUE_RETIRED_UNFIRED",
                "settle": "NATIVE_RESCUE_SETTLED_FAILED",
            }[action]
            if (
                result.get("exit_code") != 0
                or result.get("timed_out") is not False
                or result.get("stdout", "").splitlines()[-1:] != [marker]
            ):
                raise Refused(
                    "Native rescue outcome unconfirmed; inspect without replay"
                )
            record.update(state="completed", result=result)
        except Exception as error:
            record.update(state="unknown", error_type=type(error).__name__)
            atomic_json(file, record)
            raise
        atomic_json(file, record)
        return record
