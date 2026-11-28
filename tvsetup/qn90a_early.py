"""QN90A pre-systemd entry: restore the Hub-owned saved boot source.

Samsung's ``fb.sh`` starts ``/opt/usr/apps/libave/libavePreload`` as root before
the settings daemon, TV viewer and boot manager. This module renders the AWK
entry that stands in for it and the guarded install/restore scripts. The
preserved vendor program is always started first. See
``docs/guides/qn90a-startup-handoff.md``.

    python -m tvsetup.qn90a_early plan|install|restore|status [--early-launch]
"""

import argparse
import json
import os
import shlex
import time
from pathlib import Path

from . import early_hook as hook
from .common import STATE, Refused, atomic_json, lock, read_json

Q = shlex.quote
# The reviewed firmware is profile data, not a literal in product code.
FIRMWARE = json.loads((Path(__file__).parent / "profiles/qn90a.json").read_text())["firmware"]
ENTRY = "/opt/usr/apps/libave/libavePreload"
HOME = "/opt/couchroot-early"
VENDOR = HOME + "/libavePreload.vendor"
WORKER = HOME + "/source.sh"
LOG = "/tmp/couchroot-early"
LAUNCH = HOME + "/launch.sh"
LAUNCH_LOG = "/tmp/couchroot-early-launch"
LAUNCH_TEMPLATE = Path(__file__).resolve().parents[1] / "native/qn90a-early/launch.sh.in"
# One owner-context submission of the signed boot relay, in the same unit
# context the AT-HUB dispatcher uses. MiniHubBoot.Start remains the sole Hub
# launch owner per boot via its exclusive /tmp/minimal-hub-boot/claimed lock.
LAUNCH_SUBMIT = (
    "systemd-run --no-block --unit=couchroot-early-hub-launch --service-type=oneshot "
    "-p TimeoutStartSec=30s -p User=5001 -p Group=100 -p SmackProcessLabel=User "
    "--setenv=DBUS_SESSION_BUS_ADDRESS=kernel:path=/sys/fs/kdbus/5001-user/bus "
    "--setenv=XDG_RUNTIME_DIR=/run/user/5001 "
    "/usr/bin/app_launcher -s MiniHubBoot.Start"
)
LAUNCH_DEADLINE = "40"
VENDOR_SHA256 = "c502166e77b976a90a7dabc842ccf3d599daa94f105733860e953a418d46265c"
TEMPLATE = Path(__file__).resolve().parents[1] / "native/qn90a-early/source.sh.in"
# Files an earlier proof-of-concept layout left in HOME; removed on install.
RETIRED = (HOME + "/early.sh", HOME + "/write-enabled")


def render_worker(paths=None):
    values = dict(
        path="/usr/bin:/bin:/usr/sbin:/sbin", log=LOG, markers="/tmp", uptime="/proc/uptime"
    )
    values.update(paths or {})
    text = TEMPLATE.read_text()
    for key, value in values.items():
        text = text.replace("@" + key.upper() + "@", Q(str(value)))
    return text


def render_launch(paths=None):
    """Early Hub launch worker: one guarded submission once launching is possible."""
    values = dict(
        path="/usr/bin:/bin:/usr/sbin:/sbin", log=LAUNCH_LOG, markers="/tmp", run="/run",
        uptime="/proc/uptime", submit=LAUNCH_SUBMIT, deadline=LAUNCH_DEADLINE,
    )
    values.update(paths or {})
    text = LAUNCH_TEMPLATE.read_text()
    for key, value in values.items():
        text = text.replace("@" + key.upper() + "@", Q(str(value)))
    return text


def render_entry(
    vendor=VENDOR,
    worker=WORKER,
    worker_sha256=None,
    launch=LAUNCH,
    launch_sha256=None,
    *,
    include_launch=False,
):
    """The vendor program first, then the hash-checked worker(s); never blocks."""
    worker_sha256 = worker_sha256 or hook.digest(render_worker())
    statements = [
        Q(vendor) + " </dev/null >/dev/null 2>&1 &",
        hook.detached(hook.verified_stdin(worker, worker_sha256, "boot")),
    ]
    if include_launch:
        launch_sha256 = launch_sha256 or hook.digest(render_launch())
        statements.append(hook.detached(hook.verified_stdin(launch, launch_sha256, "boot")))
    return hook.render(statements)


def guard():
    return "set -eu\n" + f"grep -qx {Q('Version=' + FIRMWARE + ';')} /etc/prd_info.ini\n"


def install_script(known_entries=(), *, include_launch=False):
    """Replace only the vendor program or an entry this tool installed before."""
    entry, worker = render_entry(include_launch=include_launch), render_worker()
    allowed = {
        VENDOR_SHA256,
        hook.digest(render_entry(include_launch=False)),
        hook.digest(render_entry(include_launch=True)),
        *known_entries,
    }
    script = guard() + hook.expect_any(ENTRY, allowed)
    script += f"test ! -L {Q(HOME)}\nmkdir -p {Q(HOME)}\nchown root:root {Q(HOME)}\nchmod 755 {Q(HOME)}\nchsmack -a _ {Q(HOME)}\n"
    # Keep the first verified vendor copy; never refresh it from a replaced entry.
    script += f"if test ! -e {Q(VENDOR)}; then\n" + hook.expect(ENTRY, VENDOR_SHA256)
    script += f"cp -p {Q(ENTRY)} {Q(VENDOR)}\nchsmack -a _ {Q(VENDOR)}\nfi\n"
    script += hook.expect(VENDOR, VENDOR_SHA256)
    script += f"test \"$(stat -c '%a:%u:%g' {Q(VENDOR)})\" = 755:0:0\n"
    script += hook.publish_file(WORKER, worker, mode="644")
    if include_launch:
        script += hook.publish_file(LAUNCH, render_launch(), mode="644")
    script += hook.publish_file(ENTRY, entry)
    retire = list(RETIRED)
    if not include_launch:
        retire.append(LAUNCH)
    script += "".join(f"rm -f {Q(p)}\n" for p in retire)
    return script


def restore_script(known_entries=()):
    allowed = {
        VENDOR_SHA256,
        hook.digest(render_entry(include_launch=False)),
        hook.digest(render_entry(include_launch=True)),
        *known_entries,
    }
    new = ENTRY + ".couchroot-new"
    return (
        guard() + hook.expect(VENDOR, VENDOR_SHA256) + hook.expect_any(ENTRY, allowed)
        + f"if test \"$(sha256sum {Q(ENTRY)} | cut -d ' ' -f1)\" != {VENDOR_SHA256}; then\n"
        + f"test ! -e {Q(new)} && test ! -L {Q(new)}\ncp -p {Q(VENDOR)} {Q(new)}\nchown root:root {Q(new)}\nchmod 755 {Q(new)}\nchsmack -a _ {Q(new)}\n"
        + hook.expect(new, VENDOR_SHA256) + f"sync\nmv -f {Q(new)} {Q(ENTRY)}\nsync\nfi\n"
        + hook.expect(ENTRY, VENDOR_SHA256)
        # The vendor copy stays: an already parsed entry may still start it.
        + f"rm -f {Q(WORKER)} {Q(LAUNCH)}\n" + "".join(f"rm -f {Q(p)}\n" for p in RETIRED)
    )


def status_script():
    """Read-only: installed hashes, this boot's record, and a no-write probe."""
    return (
        "set +e\n"
        f"sha256sum {Q(ENTRY)} {Q(VENDOR)} {Q(WORKER)} 2>&1\n"
        f"if test -e {Q(LAUNCH)}; then sha256sum {Q(LAUNCH)} 2>&1; else echo 'launch worker absent'; fi\n"
        f"echo '-- boot record'; cat {Q(LOG + '/log')} 2>&1\n"
        "echo '-- probe'\n"
        + f"({hook.verified_stdin(WORKER, hook.digest(render_worker()), 'probe')}) 2>&1\n"
        + f"echo '-- launch record'; cat {Q(LAUNCH_LOG + '/log')} 2>&1\n"
        + "echo '-- launch probe'\n"
        + f"if test -e {Q(LAUNCH)}; then ({hook.verified_stdin(LAUNCH, hook.digest(render_launch()), 'probe')}) 2>&1; else echo 'launch worker absent'; fi\ntrue\n"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "install", "restore", "status"))
    parser.add_argument(
        "--early-launch",
        action="store_true",
        help="Opt in to the pre-systemd early relay trigger worker (disabled by default).",
    )
    args = parser.parse_args(argv)
    entry, worker = render_entry(include_launch=args.early_launch), render_worker()
    plan = dict(
        device="qn90a", firmware=FIRMWARE, entry=ENTRY, entry_sha256=hook.digest(entry),
        worker=WORKER, worker_sha256=hook.digest(worker), early_launch=args.early_launch,
        launch=LAUNCH if args.early_launch else None,
        launch_sha256=hook.digest(render_launch()) if args.early_launch else None,
        vendor=VENDOR, vendor_sha256=VENDOR_SHA256,
    )
    if args.action == "plan":
        print(json.dumps(plan, indent=2))
        print(entry, end="")
        return 0
    # Deferred: rendering and planning must work without site configuration.
    from .site import configured_profile, load_site
    from .ssh_transport import connect

    os.environ.setdefault("TV_SETUP_LIVE_SDK_HOST", "1")
    folder = STATE / "qn90a-early"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    with lock(STATE / "qn90a.lock"):
        ledger = read_json(folder / "ledger.json") or {}
        known = set(ledger.get("entries", []))
        profile = configured_profile("qn90a", load_site())
        if profile.get("firmware") != FIRMWARE:
            raise Refused("Early entry is pinned to " + FIRMWARE)
        with connect(profile, folder / (args.action + "-" + stamp)) as tv:
            if args.action == "status":
                print(tv.root_reads({"status": status_script()})["status"])
                return 0
            # Record intent first: an interrupted run must still know its entry.
            if args.action == "install":
                ledger.update(phase="install-submitted", at=stamp, **plan)
                ledger["entries"] = sorted(known | {plan["entry_sha256"]})
            else:
                ledger.update(phase="restore-submitted", at=stamp, vendor_sha256=VENDOR_SHA256)
                ledger["entries"] = sorted(known)
            atomic_json(folder / "ledger.json", ledger)
            tv.root(
                install_script(known, include_launch=args.early_launch)
                if args.action == "install"
                else restore_script(known)
            )
        ledger["phase"] = "installed" if args.action == "install" else "restored"
        atomic_json(folder / "ledger.json", ledger)
    print(ledger["phase"], plan["entry_sha256"] if args.action == "install" else VENDOR_SHA256)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
