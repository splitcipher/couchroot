"""Start an updated disabled coordinator once, without acquiring a worker."""

import re
import ssl
import time
from pathlib import Path

from agent.client import request
from .common import Refused, read_json, sha
from .transport import Q


def credentials(folder, profile):
    folder = Path(folder)
    try:
        value = read_json(folder / "client.json")
        certificate = (folder / "provision/server.pem").read_text()
        pin = sha(ssl.PEM_cert_to_DER_cert(certificate))
    except (OSError, ValueError) as error:
        raise Refused(
            "Coordinator readiness requires the retained enrolled client.json and certificate"
        ) from error
    if (
        not isinstance(value, dict)
        or value.get("device") != profile["id"]
        or value.get("host") != profile["host"]
        or value.get("port") != 28443
        or value.get("server_sha256") != pin
    ):
        raise Refused(
            "Coordinator client must match the retained enrollment and target"
        )
    return value


def capture(tv, client, device):
    status = request(client, "GET", "/v1/status", timeout=10)
    if (
        status.get("device") != device
        or status.get("enabled") is not False
        or status.get("allow_public_shell") is not False
    ):
        raise Refused(
            "Update requires the enrolled disabled coordinator with public shell off"
        )
    boot = status.get("boot_id")
    if not re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", boot or ""):
        raise Refused("Coordinator boot identity unavailable")
    # Bind the actual HTTPS listener, not app_launcher's service-wrapper PID.
    # Filter executables before scanning FDs: all-process FD scans exceed the
    # bounded root transport's execution window on a running TV.
    output = tv.root(
        "set -eu\n"
        'test "$(cat /proc/sys/kernel/random/boot_id)" = ' + Q(boot) + "\n"
        "inodes=$(awk '$2 ~ /:6F1B$/ && $4 == \"0A\" {print $10}' /proc/net/tcp /proc/net/tcp6)\n"
        'set -- $inodes\ntest "$#" = 1\ninode=$1\n'
        'case "$inode" in ""|*[!0-9]*) exit 1;; esac\n'
        "found=\nfor directory in /proc/[0-9]*; do\n"
        'test "$(readlink "$directory/exe" 2>/dev/null || true)" = /usr/bin/wrt-service || continue\n'
        'for fd in "$directory"/fd/*; do\n'
        'if test "$(readlink "$fd" 2>/dev/null || true)" = "socket:[$inode]"; then\n'
        'test "$(readlink "$directory/exe")" = /usr/bin/wrt-service\n'
        'test -z "$found" || test "$found" = "$directory"\nfound=$directory\nfi\ndone\ndone\n'
        'test -n "$found"\nline=$(cat "$found/stat")\nrest=${line##*) }\nset -- $rest\n'
        'test "$#" -ge 20\nshift 19\nprintf "%s:%s\\n" "${found##*/}" "$1"\n'
    ).strip()
    if not re.fullmatch(r"[1-9][0-9]*:[1-9][0-9]*", output):
        raise Refused("Coordinator process binding was malformed")
    pid, started = map(int, output.split(":"))
    if pid <= 1:
        raise Refused("Invalid coordinator PID")
    return dict(boot_id=boot, pid=pid, start_ticks=started, verified=False)


def exit_barrier(record):
    boot, pid, started = record["boot_id"], record["pid"], record["start_ticks"]
    if (
        not re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", boot or "")
        or type(pid) is not int
        or pid <= 1
        or type(started) is not int
        or started <= 0
    ):
        raise Refused("Invalid saved coordinator identity")
    return (
        "set -eu\n"
        + 'test "$(cat /proc/sys/kernel/random/boot_id)" = '
        + Q(boot)
        + "\n"
        + "if test -d /proc/"
        + str(pid)
        + "; then\n"
        + "line=$(cat /proc/"
        + str(pid)
        + "/stat) || { if test ! -d /proc/"
        + str(pid)
        + "; then echo COORDINATOR_EXITED; exit 0; fi; exit 1; }\n"
        + 'rest=${line##*) }\nset -- $rest\ntest "$#" -ge 20\nshift 19\n'
        + 'test "$1" = '
        + str(started)
        + "\n"
        + 'test "$(readlink /proc/'
        + str(pid)
        + '/exe)" = /usr/bin/wrt-service\n'
        + "listeners=$(awk '$2 ~ /:6F1B$/ && $4 == \"0A\" {print $10}' /proc/net/tcp /proc/net/tcp6)\n"
        + "code=0\nstate=$(app_launcher -r MiniRoot01.Service) || code=$?\n"
        + 'if test -z "$listeners" && test "$code" = 1; then\n'
        + 'case "$state" in\n'
        + "'result: not running'|'Failed to get filter count\nresult: not running') echo COORDINATOR_QUIESCENT; exit 0;;\n"
        + "esac\nfi\n"
        + "echo COORDINATOR_EXITING\nelse echo COORDINATOR_EXITED\nfi\n"
    )


def finish(engine, *, call=request, sleep=time.sleep, now=time.monotonic):
    record = engine.doc.get("coordinator")
    if record is None:
        return  # Legacy runs retain their original contract.
    client = credentials(
        engine.doc["pilot"]["credentials_artifact"], engine.driver.profile
    )
    version = record["version"]

    def ready():
        try:
            status = call(client, "GET", "/v1/status", timeout=5)
        except Exception:
            return False
        if (
            status.get("device") != engine.device
            or status.get("boot_id") != record["boot_id"]
            or status.get("enabled") is not False
            or status.get("allow_public_shell") is not False
        ):
            raise Refused("Updated coordinator identity or disabled policy changed")
        return (
            status.get("package_version") == version
            and type(status.get("coordinator_pid")) is int
            and status["coordinator_pid"] > 1
        )

    # main.js captures version when the service context starts. Samsung may
    # reuse its WRT host PID, so a different PID is not proof of a new context.
    if ready():
        record["verified"] = True
        engine.save()
        return
    deadline = now() + 120
    while True:
        state = engine.driver.tv.root(exit_barrier(record)).strip()
        if state in ("COORDINATOR_EXITED", "COORDINATOR_QUIESCENT"):
            break
        if state != "COORDINATOR_EXITING" or now() >= deadline:
            raise Refused("Old coordinator host exit is unverified; launch withheld")
        sleep(2)
    if not ready():
        if not record.get("launch_submitted"):
            record["launch_submitted"] = True
            engine.save()  # Never repeat a launch after a lost reply.
            script = (
                "set -eu\ncoordinator_state() {\n"
                + exit_barrier(record)
                + "}\nstate=$(coordinator_state)\n"
                + 'case "$state" in COORDINATOR_EXITED|COORDINATOR_QUIESCENT) ;; *) exit 1;; esac\n'
                + (
                    "code=0\nstate=$(app_launcher -r MiniRoot01.Service) || code=$?\n"
                    # An automatic start can race our read-only HTTPS probe.
                    'if test "$code" = 0 && test "$state" = "result: running"; then exit 0; fi\n'
                    'test "$code" = 1\ncase "$state" in\n'
                    "'result: not running'|'Failed to get filter count\nresult: not running') ;;\n"
                    "*) exit 1;; esac\napp_launcher -s MiniRoot01.Service\n"
                )
            )
            try:
                engine.driver.tv.root(script)
            except Exception:
                # A submitted start may have succeeded. Reconcile read-only.
                pass
        deadline = now() + 30
        while not ready():
            if now() >= deadline:
                raise Refused(
                    "Coordinator launch remains unverified; resume this run without reinstalling or repeating launch"
                )
            sleep(1)
    record["verified"] = True
    engine.save()
