"""One concise proposal; no per-setting questions or implicit reboots."""

import argparse
import contextlib
import json
import math
import errno
import os
from pathlib import Path
import sys
import time
from .common import (
    STATE,
    Refused,
    DeadlineExpired,
    atomic_json,
    lock,
    read_json,
    safe_id,
)
from .registry import accepted_devices
from .config import COMPONENTS, LAUNCHER_COMPONENTS, profile, resolve, selected
from .engine import Engine, pending, run_id
from .nas import NAS
from .operations import Driver
from .hub_agent import HubAgentTransport
from .ssh_transport import ENV as SSH_STATE_ENV, SshTransport
from .planner import plan, order_actions, Action
from .transport import Transport
from .site import load_site, configured_profile, binding
from .observation import (
    filter_nas_verification,
    observe,
    reboot_verifiable_components,
)
from .reboot import reboot_command


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    from . import __version__

    p.add_argument("--version", action="version", version="tv-setup " + __version__)
    sub = p.add_subparsers(dest="command", required=True)
    for name in ("plan", "apply", "status", "verify", "rollback"):
        c = sub.add_parser(name)
        c.add_argument(
            "--site",
            type=Path,
            help="Private connection/trust config; defaults to TV_SETUP_SITE or ~/.config/samsung-tv-hub/site.json",
        )
        c.add_argument("--device", choices=accepted_devices(), required=True)
        c.add_argument(
            "--agent",
            type=Path,
            help="UI-only: authenticated native-agent enrollment client.json for loopback deployment",
        )
        c.add_argument(
            "--json",
            action="store_true",
            help="Machine-readable summary (never credentials/raw evidence)",
        )
        c.add_argument(
            "--privileged-inspection",
            action="store_true",
            help="Read private state through the bounded temporary root transport",
        )
        if name != "rollback":
            c.add_argument(
                "--config", type=Path, help="JSON choices; overrides saved choices"
            )
            c.add_argument("--preset", choices=("recommended",), default="recommended")
            c.add_argument(
                "--components",
                help="Comma-separated selection; dependencies must be correct or selected",
            )
            c.add_argument("--exclude", help="Comma-separated exclusions")
            c.add_argument(
                "--keep", help="Comma-separated reviewed optional package IDs"
            )
            c.add_argument(
                "--remove", help="Comma-separated reviewed optional package IDs"
            )
            c.add_argument("--telemetry-enabled", choices=("true", "false", "preserve"))
            c.add_argument(
                "--artifact",
                action="append",
                default=[],
                metavar="NAME=PATH",
                help="Override a private artifact path; signatures and content guards still apply",
            )
            c.add_argument(
                "--endpoint", help="Pinned HTTPS receiver endpoint for this device"
            )
            c.add_argument(
                "--shared-nas",
                action="store_true",
                help="Authorize managed receiver/dashboard code changes for BOTH TVs",
            )
        if name in ("apply", "rollback"):
            c.add_argument(
                "--yes",
                action="store_true",
                help="Accept the single proposed-change summary",
            )
            c.add_argument(
                "--non-interactive",
                action="store_true",
                help="Fail instead of prompting; use with --yes",
            )
        if name == "apply":
            c.add_argument(
                "--resume", help="Reconcile this incomplete run before continuing"
            )
            c.add_argument(
                "--retry-unchanged",
                action="store_true",
                help="Explicitly retry an uncertain action only after unchanged state and idle installer checks",
            )
            c.add_argument(
                "--activate",
                action="store_true",
                help="Refresh Hub/S90D helper after applying; this is not autonomous boot verification",
            )
        if name == "verify":
            c.add_argument(
                "--reboot",
                action="store_true",
                help="Explicitly request ONE full reboot and observe startup without launching Hub",
            )
            c.add_argument(
                "--wait-seconds",
                type=int,
                default=180,
                help="Reboot observation deadline, 30..300 seconds",
            )
        if name == "rollback":
            c.add_argument("--run", required=True, help="Private run ID to roll back")
    for name in ("repair-sdk-host", "external-sdk-host"):
        repair = sub.add_parser(name)
        repair.add_argument("--site", type=Path)
        repair.add_argument("--device", choices=accepted_devices(), required=True)
        repair.add_argument(
            "--agent",
            type=Path,
            required=True,
            help="Authenticated native-agent enrollment client.json",
        )
        repair.add_argument("--resume", metavar="RUN_ID")
        if name == "external-sdk-host":
            repair.add_argument(
                "--test-rollback",
                action="store_true",
                help="Deliberately leave rollback armed, then verify its real on-device execution",
            )
        repair.add_argument("--yes", action="store_true")
        repair.add_argument("--non-interactive", action="store_true")
        repair.add_argument("--json", action="store_true")
    return p


def summary(plan_value, as_json=False, extra=None):
    data = plan_value.json()
    if extra:
        data.update(extra)
    if as_json:
        print(json.dumps(data, indent=2))
        return
    print(
        plan_value.device
        + ": "
        + ", ".join(k + " " + v for k, v in plan_value.states.items())
    )
    counts = {}
    for a in plan_value.actions:
        counts[a.component] = counts.get(a.component, 0) + 1
    print(
        "Proposed changes: "
        + (", ".join(k + " (" + str(n) + ")" for k, n in counts.items()) or "none")
        + "."
    )
    for c in plan_value.states:
        print("  " + c + ": " + plan_value.reasons.get(c, ""))
    removes = [
        a.options["package"] for a in plan_value.actions if a.kind == "uninstall"
    ]
    if removes:
        names = profile(plan_value.device)["cleanup"]
        print(
            "  Remove reviewed optional apps: "
            + ", ".join(names[p]["name"] + " (" + p + ")" for p in removes)
            + ". Store/signed-package recovery may be required."
        )
    for a in plan_value.actions:
        if a.kind == "pairing":
            print(
                "  Pair this TV with its existing NAS credential and certificate; NAS credentials stay unchanged."
            )
        if a.kind == "preferences":
            print(
                "  Telemetry: enabled="
                + str(a.after["enabled"]).lower()
                + ", endpoint="
                + a.after["endpoint"]
            )
        if a.kind in ("setting", "home_operation"):
            print(
                "  "
                + a.options.get("key", "Native Home")
                + ": "
                + str(a.before)
                + " → "
                + str(a.after)
            )
    if "dashboard" in counts:
        print(
            "  Shared NAS: receiver/dashboard code for BOTH TVs; preserve compose, pairing and history."
        )
    for issue in plan_value.issues:
        print("  Blocked: " + issue)
    if extra:
        for key, value in extra.items():
            print(key + ": " + (value if isinstance(value, str) else json.dumps(value)))


def accept(args):
    if args.yes:
        return
    if args.non_interactive or not sys.stdin.isatty():
        raise Refused("Noninteractive changes require --yes")
    if input("Apply this summary? [y/N] ").strip().lower() not in ("y", "yes"):
        raise Refused("Cancelled before changes")


def reconcile_instruction(identifier, doc):
    if doc.get("scope") == "sdk-host-repair":
        return "repair-sdk-host --resume " + identifier
    if doc.get("scope") == "sdk-host-external":
        return "external-sdk-host --resume " + identifier
    return "apply --resume " + identifier + " or rollback --run " + identifier


def verification(profile_value, state, components=None):
    results = {}
    try:
        telemetry = json.loads(state["telemetry_status"])
    except (ValueError, TypeError):
        telemetry = {}
    enabled = (state.get("preferences") or {}).get("enabled", True)
    results["telemetry"] = (
        "disabled by saved TV preference"
        if not enabled
        else "fresh collector not observed"
    )
    if (
        enabled
        and telemetry.get("boot") == state["boot"]
        and telemetry.get("sent", 0) > 0
        and 0 <= state["uptime"] - telemetry.get("uptime", -1000) <= 90
        and telemetry.get("monitoring") is True
        and not telemetry.get("last_error")
    ):
        results["telemetry"] = "fresh, sending on current boot"
    if profile_value["id"] == "qn90a":
        try:
            boot = json.loads(state["boot_status"])
        except (ValueError, TypeError):
            boot = {}
        results["startup"] = "autonomous startup not established"
        if not isinstance(boot, dict):
            boot = {}
        def finite_number(value):
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                return False
            try:
                return math.isfinite(value)
            except OverflowError:
                return False
        entered = boot.get("entered")
        if (
            boot.get("schema") in (None, 1)
            and boot.get("boot") == state["boot"]
            and boot.get("accepted") is True
            and boot.get("outcome") == "foreground-confirmed"
            and finite_number(entered) and 0 <= entered <= 120
        ):
            results["startup"] = (
                "boot relay independently confirmed Hub on current boot"
            )
        uptime, elapsed = boot.get("bootUptime"), boot.get("elapsed")
        stable = boot.get("stable")
        if (
            boot.get("schema") == 2
            and isinstance(state.get("boot"), str) and bool(state["boot"])
            and boot.get("boot") == state["boot"]
            and isinstance(boot.get("sendPossible"), bool)
            and boot.get("outcome") == "framework-foreground-stable-physical-unknown"
            and boot.get("foreground") == "MiniHub001.Hub"
            and isinstance(stable, int) and not isinstance(stable, bool) and stable >= 2
            and finite_number(uptime) and 0 <= uptime < 120
            and finite_number(elapsed) and 0 <= elapsed and uptime + elapsed <= 121
            and boot.get("physical_ready") == "unknown"
        ):
            if boot.get("sendPossible") is True:
                results["startup"] = (
                    "relay observed stable Hub framework foreground on current boot; "
                    "launch delivery and physical presentation/input remain unknown"
                )
            else:
                results["startup"] = (
                    "stable Hub framework foreground observed on current boot; "
                    "autonomous launch not established; physical presentation/input unknown"
                )
    else:
        text = state["boot_status"]
        results["startup"] = "native splash/Hub startup not established"
        if (
            "boot_id=" + state["boot"] in text
            and "ack=True" in text
            and "resume=True" in text
        ):
            results["startup"] = "native splash acknowledged Hub resume on current boot"
    if (
        profile_value["id"] == "qn90a"
        and components is not None
        and "ad-markers" in components
    ):
        from . import qn90a_markers

        all_installed = all(
            state.get("files", {}).get(spec["marker"])
            == qn90a_markers.marker_sha256(fam)
            for fam, spec in qn90a_markers.FAMILIES.items()
        )
        units = state.get("ad_marker_units") or {}
        all_services = [
            svc
            for fam in sorted(qn90a_markers.FAMILIES)
            for svc in qn90a_markers.FAMILIES[fam]["service_names"]
        ]
        probe_complete = bool(all_services) and all(
            isinstance(units.get(svc), dict)
            and {"condition", "active", "pid"} <= units[svc].keys()
            for svc in all_services
        )
        all_excluded = probe_complete and all(
            units[svc]["condition"] == "no"
            and units[svc]["active"] == "inactive"
            and units[svc]["pid"] == "0"
            for svc in all_services
        )
        if not all_installed:
            results["ad-markers"] = "ad/ACR markers not established"
        elif not probe_complete:
            results["ad-markers"] = "ad/ACR systemd exclusion status unavailable"
        elif all_excluded:
            results["ad-markers"] = (
                "reviewed ad/ACR markers installed and gated services excluded on current boot"
            )
        else:
            results["ad-markers"] = (
                "reviewed ad/ACR markers installed; systemd exclusion not established (reboot required)"
            )
    if components is not None:
        results = {k: v for k, v in results.items() if k in components}
    results["scope"] = (
        "Read-only configuration/runtime checks; physical Home/AirPlay, saver visibility and playback require owner acceptance."
    )
    return results


OBSERVE_ATTEMPT_SECONDS = 45.0
VERIFICATION_FAILURE_TERMS = (
    "not established",
    "not observed",
    "not verified",
    "unavailable",
)


def _failing_verification_items(observations):
    return [
        (key, value)
        for key, value in observations.items()
        if key != "scope"
        and any(term in value for term in VERIFICATION_FAILURE_TERMS)
    ]


def reboot_verify(profile_value, tv, evidence, seconds, nas=None, components=None):
    if not 30 <= seconds <= 300:
        raise Refused("--wait-seconds must be 30..300")
    selected_components = list(components) if components is not None else None
    if selected_components is not None and not reboot_verifiable_components(
        profile_value, selected_components
    ):
        allowed = "startup, telemetry, dashboard" + (
            ", or ad-markers" if profile_value["id"] == "qn90a" else ""
        )
        raise Refused(
            "Selected components have no post-reboot verification checks; select "
            + allowed
        )
    before = tv.snapshot(privileged=True)
    record = dict(
        before_boot=before["boot"],
        phase="requesting",
        hub_launches=0,
        components=selected_components,
    )
    path = evidence / "reboot-verification.json"
    atomic_json(path, record)
    # Submitted once. No postboot launcher, service start, key or settings operation.
    tv.root(
        reboot_command(
            "tv-setup-reboot", "Owner-authorized tv-setup reboot verification"
        )
    )
    record["phase"] = "observing"
    atomic_json(path, record)
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        time.sleep(min(5, max(0, deadline - time.monotonic())))
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        attempt_budget = min(remaining, OBSERVE_ATTEMPT_SECONDS)
        try:
            result = (
                observe(profile_value, evidence, nas, attempt_budget)
                if selected_components is None
                else observe(
                    profile_value,
                    evidence,
                    nas,
                    attempt_budget,
                    components=selected_components,
                )
            )
            if time.monotonic() >= deadline:
                break
            if result["boot"] == before["boot"]:
                record["connection"] = "still on pre-reboot boot " + before["boot"]
                atomic_json(path, record)
                continue
            latest = result["verification"]
            record.update(
                after_boot=result["boot"],
                observations=latest,
                connection="connected",
            )
            checked_keys = [k for k in latest if k != "scope"]
            failed_items = _failing_verification_items(latest)
            if checked_keys and not failed_items:
                record["phase"] = "verified"
                atomic_json(path, record)
                return latest
            atomic_json(path, record)
        except DeadlineExpired:
            record["connection"] = (
                "observation timed out; diagnostic cleanup unconfirmed"
            )
            atomic_json(path, record)
            if time.monotonic() >= deadline:
                break
        except KeyboardInterrupt:
            record["phase"] = "unverified"
            record["connection"] = (
                "observation interrupted; diagnostic cleanup unconfirmed"
            )
            atomic_json(path, record)
            raise
        except Exception:
            record["connection"] = "unavailable during reboot"
            atomic_json(path, record)
    record["phase"] = "unverified"
    atomic_json(path, record)
    if record.get("after_boot") and isinstance(record.get("observations"), dict):
        failed_items = _failing_verification_items(record["observations"])
        detail = (
            "; ".join(f"{k}: {v}" for k, v in failed_items)
            if failed_items
            else "no selected component verification returned before deadline"
        )
    else:
        detail = "new boot not observed (" + record.get("connection", "no response") + ")"
    raise Refused(
        f"Reboot verification not verified within deadline ({seconds}s): {detail}. "
        "No Hub launch was sent. Inspect " + str(path)
    )


SSH_ACTIVATE_SETTLE_SECONDS = 15.0
SSH_ACTIVATE_POLL_SECONDS = 0.5


def activate(driver, doc, path):
    doc["activation"] = "requesting"
    atomic_json(path, doc)
    if doc.get("scope") == "ui" and isinstance(driver.tv, HubAgentTransport):
        driver.tv.launch_hub()
    elif (
        doc.get("scope") == "ui"
        or driver.profile["id"] == "qn90a"
        or not (set(selected(driver.choices)) & {"startup", "splash", "screensaver"})
    ):
        if isinstance(driver.tv, SshTransport):
            driver.tv.launch_hub()
        else:
            driver.tv.sdk(
                "set -eu\napp_launcher -k MiniHub001.Hub || true\napp_launcher -s MiniHub001.Hub\n"
            )
    else:
        driver.tv.root("systemctl restart AT-HUB.service\n", namespace=True)
    if doc.get("scope") == "ui" and not isinstance(driver.tv, HubAgentTransport):
        if isinstance(driver.tv, SshTransport):
            deadline = time.monotonic() + SSH_ACTIVATE_SETTLE_SECONDS
            foreground = ""
            while True:
                remaining = deadline - time.monotonic()
                foreground = driver.tv.foreground_app(
                    timeout=min(10.0, max(1.0, remaining))
                )
                if foreground == "MiniHub001.Hub":
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                time.sleep(min(SSH_ACTIVATE_POLL_SECONDS, remaining))
        else:
            foreground = driver.tv.snapshot()["settings"].get(
                "memory/appfw/current_fullscreen_appid"
            )
        if foreground != "MiniHub001.Hub":
            raise Refused(
                "Hub launch submitted but foreground not confirmed; inspect the TV before retrying"
            )
    doc["activation"] = "submitted (explicit refresh, not autonomous startup)"
    atomic_json(path, doc)


def ui_scope(choices, actions=()):
    if selected(choices) != ["hub"] or choices.get("artifacts"):
        raise Refused("UI deployment requires only hub from current source")
    for action in actions:
        if (
            action.component != "hub"
            or action.kind != "package"
            or action.options.get("package") != "MiniHub001"
        ):
            raise Refused(
                "UI deployment cannot modify other components; use tv-setup for this run"
            )


def launcher_scope(choices, actions=()):
    if (
        set(selected(choices)) != set(LAUNCHER_COMPONENTS)
        or choices.get("artifacts")
        or choices.get("remove")
    ):
        raise Refused(
            "Launcher installation requires Hub/Home/AirPlay/startup from current source"
        )
    for action in actions:
        if action.component not in LAUNCHER_COMPONENTS or action.kind in (
            "nas",
            "uninstall",
            "pairing",
            "preferences",
        ):
            raise Refused(
                "Launcher installation cannot modify unrelated components; use tv-setup for this run"
            )


def has_completed_verified_run(state_dir, device, target_binding):
    """A completed full-setup run follows action readback and local finalization.

    Only schema-2 setup journals for this device and destination/trust qualify.
    A pending run or rollback cannot enable broader recommendations. Physical
    hardware acceptance is separate.
    """
    for path in (state_dir / "runs").glob("*/journal.json"):
        doc = read_json(path)
        if (
            isinstance(doc, dict)
            and doc.get("schema") == 2
            and doc.get("device") == device
            and doc.get("target_binding") == target_binding
            and doc.get("scope") == "setup"
            and doc.get("phase") == "complete"
            and isinstance(doc.get("actions"), list)
            and all(
                isinstance(row, dict) and row.get("phase") == "applied"
                for row in doc["actions"]
            )
        ):
            return True
    return False


def main(argv=None, *, ui_only=False, launcher_only=False):
    os.umask(0o077)
    args = parser().parse_args(argv)
    try:
        if args.command in ("repair-sdk-host", "external-sdk-host"):
            if ui_only or launcher_only:
                raise Refused("SDK-host repair is a full-setup maintenance scope")
            from .sdk_host_repair import cli_main

            return cli_main(args)
        if ui_only and launcher_only:
            raise Refused("Conflicting setup scopes")
        if getattr(args, "agent", None) is not None and not ui_only:
            raise Refused("--agent is available only for deploy-ui Hub updates")
        site = load_site(args.site)
        p = configured_profile(args.device, site)
        target_binding = binding(site, args.device)
        if getattr(args, "non_interactive", False) and not args.yes:
            raise Refused("Noninteractive changes require --yes")
        if args.json and args.command in ("apply", "rollback") and not args.yes:
            raise Refused(
                "--json mutations require --yes; use plan --json to review first"
            )
        if getattr(args, "config", None) is not None and not args.config.is_file():
            raise Refused("Config file does not exist")
        if args.command == "apply" and args.retry_unchanged and not args.resume:
            raise Refused("--retry-unchanged requires --resume")
        if getattr(args, "resume", None) and (
            cli_overrides(args) or args.config or args.activate
        ):
            raise Refused(
                "Resume uses saved run choices; rollback before changing choices or requesting separate activation"
            )
        with contextlib.ExitStack() as stack:
            if args.command in ("apply", "rollback") or (
                args.command == "verify" and args.reboot
            ):
                stack.enter_context(lock(STATE / (args.device + ".lock")))
                # Shared lock also serializes NAS observations used for pairing/preflight.
                stack.enter_context(lock(STATE / "shared-nas.lock"))
            if args.command == "rollback" or getattr(args, "resume", None):
                identity = safe_id(
                    args.run if args.command == "rollback" else args.resume
                )
                folder = STATE / "runs" / identity
                doc = read_json(folder / "journal.json")
                if not doc or doc.get("device") != args.device:
                    raise Refused("Run does not belong to this device")
                if ui_only:
                    if doc.get("scope") != "ui":
                        raise Refused(
                            "Not a UI deployment run; recover it with tv-setup"
                        )
                    ui_scope(
                        doc["choices"],
                        [Action(**row["action"]) for row in doc["actions"]],
                    )
                if launcher_only:
                    if doc.get("scope") != "launcher-web":
                        raise Refused(
                            "Not a web launcher installation run; recover it with its original entry point"
                        )
                    launcher_scope(
                        doc["choices"],
                        [Action(**row["action"]) for row in doc["actions"]],
                    )
                if doc.get("target_binding") != target_binding:
                    raise Refused(
                        "Run destination/trust differs or predates site binding; recover using its original checkout and configuration"
                    )
                choices = resolve(args.device, doc["choices"])
                transport_kind = transport_name(args)
                if doc.get("transport", "sdb") != transport_kind:
                    raise Refused(
                        "This run requires its original "
                        + doc.get("transport", "sdb")
                        + " transport; do not switch deployment channels during recovery"
                    )
                local_only = (
                    args.command == "apply"
                    and doc.get("phase") in ("configuration-applied", "finalizing")
                ) or (
                    args.command == "rollback"
                    and all(
                        row["phase"]
                        in (
                            "planned",
                            "prepared",
                            "backing-up",
                            "backed-up",
                            "rolled-back",
                        )
                        for row in doc.get("actions", [])
                    )
                )
                managed_update = (
                    doc.get("scope") == "autonomous-root-pilot"
                    and doc.get("coordinator") is not None
                )
                if managed_update:
                    local_only = False
                    from .autonomous_root_trial import PilotTransport, PilotDriver
                tv = (
                    None
                    if local_only
                    else (
                        PilotTransport(p, folder / "evidence", doc["pilot"]["files"])
                        if managed_update
                        else HubAgentTransport(p, folder / "evidence", args.agent)
                        if args.agent
                        else default_transport(p, folder / "evidence")
                    )
                )
                nas = NAS(folder, site.get("nas"))
                if tv is not None:
                    stack.callback(tv.close)
                driver = None if local_only else Driver(tv, p, choices, folder, nas)
                if managed_update:
                    driver = PilotDriver(tv, p, choices, folder, nas)
                engine = Engine(
                    driver,
                    folder,
                    args.device,
                    choices,
                    nas,
                    target_binding=target_binding,
                    state_dir=STATE,
                )
                engine.load()
                print(
                    ("Rollback" if args.command == "rollback" else "Reconcile/resume")
                    + " run "
                    + identity
                    + " for "
                    + args.device
                    + ".",
                    file=sys.stderr if args.json else sys.stdout,
                )
                if any(row["action"]["kind"] == "nas" for row in doc["actions"]):
                    print(
                        "Includes shared NAS files for BOTH TVs.",
                        file=sys.stderr if args.json else sys.stdout,
                    )
                    if args.command == "apply" and not args.shared_nas:
                        raise Refused("Resuming shared changes requires --shared-nas")
                accept(args)
                if args.command == "rollback":
                    manual = engine.rollback()
                    if args.json:
                        print(
                            json.dumps(
                                dict(
                                    run=identity,
                                    phase=engine.doc["phase"],
                                    manual_recovery=manual,
                                )
                            )
                        )
                    else:
                        print(
                            "Reversible configuration rollback complete."
                            + (
                                " Manual app recovery required: " + ", ".join(manual)
                                if manual
                                else ""
                            )
                        )
                    return 3 if manual else 0
                engine.reconcile(args.retry_unchanged)
                if ui_only or managed_update:
                    engine.apply_with_recovery()
                else:
                    engine.apply()
                if managed_update:
                    from .coordinator_start import finish

                    finish(engine)
                engine.finalize()
                print(
                    json.dumps(dict(run=identity, phase=engine.doc["phase"]))
                    if args.json
                    else "Completed run " + identity + "."
                )
                return 0
            from .sdk_host_repair import pending_repairs

            unfinished = pending(STATE, args.device) + pending_repairs(
                STATE, args.device
            )
            if args.command == "apply" and unfinished:
                raise Refused(
                    "Unfinished run "
                    + unfinished[0][0]
                    + ": use "
                    + reconcile_instruction(*unfinished[0])
                    + " before a new apply"
                )
            if launcher_only:
                choices = resolve(
                    args.device,
                    overrides={
                        "components": list(LAUNCHER_COMPONENTS),
                        "exclude": [],
                        "keep": [],
                        "remove": [],
                        "artifacts": {},
                    },
                )
            elif ui_only:
                choices = resolve(
                    args.device,
                    overrides={
                        "components": ["hub"],
                        "exclude": [],
                        "keep": [],
                        "remove": [],
                        "artifacts": {},
                    },
                )
            else:
                choices = resolve(
                    args.device,
                    read_json(STATE / (args.device + "-choices.json")),
                    read_json(args.config) if args.config else None,
                    cli_overrides(args),
                    first_run=not has_completed_verified_run(
                        STATE, args.device, target_binding
                    ),
                )
            identifier = run_id()
            folder = (
                STATE / "runs" / identifier
                if args.command == "apply"
                else STATE / "inspections" / identifier
            )
            tv = (
                HubAgentTransport(p, folder / "evidence", args.agent)
                if args.agent
                else default_transport(p, folder / "evidence")
            )
            nas = NAS(folder, site.get("nas"))
            stack.callback(tv.close)
            state = tv.snapshot(
                privileged=args.privileged_inspection or args.command == "apply"
            )
            atomic_json(folder / "snapshot.json", state)
            if ui_only and not any(row[0] == "MiniHub001" for row in state["packages"]):
                raise Refused(
                    "Hub is not installed; use tv-setup for initial installation"
                )
            proposal = plan(
                p, choices, state, read_json(STATE / (args.device + "-ledger.json"))
            )
            # Loopback exists so the SDB-acquired root worker can return after setup.
            # The SSH service starts from its own boot hook and needs neither.
            if (
                not ui_only
                and not isinstance(tv, SshTransport)
                and state.get("developer_host") != "127.0.0.1"
            ):
                proposal.issues.append(
                    "Developer Mode host must be loopback; run repair-sdk-host before setup"
                )
            if "telemetry" in selected(choices):
                try:
                    nas.check_pairing(proposal, p, state)
                except Exception as e:
                    atomic_json(
                        folder / "telemetry-error.json",
                        dict(type=type(e).__name__, detail=str(e)),
                    )
                    proposal.unsupported(
                        "telemetry",
                        str(e)
                        if isinstance(e, Refused)
                        else "NAS inspection failed; inspect private evidence and connection settings",
                    )
            if "dashboard" in selected(choices):
                try:
                    nas.add_plan(proposal, args.shared_nas)
                except Exception as e:
                    atomic_json(
                        folder / "dashboard-error.json",
                        dict(type=type(e).__name__, detail=str(e)),
                    )
                    proposal.unsupported(
                        "dashboard",
                        str(e)
                        if isinstance(e, Refused)
                        else "NAS inspection failed; inspect private evidence and connection settings",
                    )
            order_actions(proposal)
            if ui_only:
                ui_scope(choices, proposal.actions)
            if launcher_only:
                launcher_scope(choices, proposal.actions)
            unfinished = pending(STATE, args.device) + pending_repairs(
                STATE, args.device
            )
            for run, doc in unfinished:
                proposal.issues.append(
                    "Unfinished run " + run + ": use " + reconcile_instruction(run, doc)
                )
                for row in doc.get("actions", []):
                    if row["phase"] in (
                        "applying",
                        "uncertain",
                        "rolling-back",
                        "manual-recovery",
                    ):
                        proposal.states[row["action"]["component"]] = (
                            "partially applied"
                        )
            if args.command == "verify":
                if args.reboot:
                    if unfinished:
                        raise Refused(
                            "Reconcile partial runs before reboot verification"
                        )
                    result = reboot_verify(
                        p,
                        tv,
                        folder,
                        args.wait_seconds,
                        nas,
                        components=selected(choices),
                    )
                else:
                    result = verification(p, state, selected(choices))
                    if set(selected(choices)) & {"telemetry", "dashboard"}:
                        try:
                            nas_ver = nas.verify(
                                args.device,
                                state["boot"],
                                (state.get("preferences") or {}).get(
                                    "enabled", True
                                ),
                            )
                            result.update(
                                filter_nas_verification(nas_ver, selected(choices))
                            )
                        except Exception:
                            result["receiver"] = (
                                "receiver/dashboard verification unavailable"
                            )
                summary(proposal, args.json, dict(verification=result))
                failed = bool(_failing_verification_items(result))
                return 2 if proposal.actions or proposal.issues or failed else 0
            if args.command != "apply":
                summary(proposal, args.json)
                return 2 if proposal.issues else 0
            if proposal.issues:
                summary(proposal, args.json)
                raise Refused("Preflight blocked; no setup mutations were submitted")
            driver = Driver(tv, p, choices, folder, nas)
            engine = Engine(
                driver,
                folder,
                args.device,
                choices,
                nas,
                target_binding=target_binding,
                state_dir=STATE,
                scope="ui" if ui_only else "launcher-web" if launcher_only else "setup",
            )
            engine.prepare(proposal, state)
            engine.doc["transport"] = transport_name(args)
            engine.save()
            proposal.actions = [
                Action(**row["action"]) for row in engine.doc["actions"]
            ]
            extra = {"run": identifier}
            recovery = [
                row["action"]["options"].get("package")
                for row in engine.doc["actions"]
                if row["info"].get("recovery")
            ]
            if recovery:
                extra["package_recovery"] = (
                    "No matching signed previous package for "
                    + ", ".join(recovery)
                    + "; installed-file archives alone cannot reinstall it."
                )
            if args.activate:
                extra["activation"] = (
                    "Close/reopen Hub and check foreground; no reboot."
                    if ui_only
                    else "Explicitly refresh Hub/AT-HUB after configuration; this is not a reboot."
                )
            summary(proposal, args.json, extra)
            try:
                if proposal.actions or args.activate:
                    accept(args)
            except BaseException:
                engine.doc["phase"] = "cancelled"
                engine.save()
                raise
            if ui_only:
                engine.apply_with_recovery()
            else:
                engine.apply()
            engine.finalize()
            if args.activate:
                try:
                    activate(driver, engine.doc, engine.path)
                except BaseException:
                    # UI installation is already committed and verified. A lost
                    # foreground acknowledgement must not strand package recovery.
                    engine.doc["activation"] = (
                        "uncertain; inspect the TV before requesting another launch"
                    )
                    if not ui_only:
                        engine.doc["phase"] = "activation-uncertain"
                    engine.save()
                    raise
            saved = (
                "Setup choices preserved."
                if ui_only or launcher_only
                else "Choices saved."
            )
            refresh = (
                "Explicit activation submitted."
                if args.activate
                else (
                    "Hub refreshes on its next normal start; use deploy-ui apply --launch to open it now."
                    if ui_only
                    else "Running apps refresh on their next normal start; use --activate when applying to refresh now."
                )
            )
            print(
                "Completed run " + identifier + ". " + saved + " " + refresh,
                file=sys.stderr if args.json else sys.stdout,
            )
            return 0
    except (Exception, KeyboardInterrupt) as error:
        # External tool logs and secrets stay in the private evidence/journal.
        if "folder" in locals():
            with contextlib.suppress(Exception):
                atomic_json(
                    folder / "error.json",
                    dict(type=type(error).__name__, detail=str(error)),
                )
        if "folder" in locals() and (folder / "journal.json").exists():
            print("Private run: " + str(folder), file=sys.stderr)
        if args.json and isinstance(error, Refused):
            print(json.dumps(error.as_json(), indent=2))
        print(
            "tv-setup: "
            + (
                "Interrupted; reconcile the pending run before retrying"
                if isinstance(error, KeyboardInterrupt)
                else "Local storage is full; free space and resume the pending run before retrying changes"
                if isinstance(error, OSError) and error.errno == errno.ENOSPC
                else str(error)
                if isinstance(error, Refused)
                else "Local dependency, configuration or transport failure; inspect the private error log and installation guide"
            ),
            file=sys.stderr,
        )
        return 1


def transport_name(args):
    """Recorded in the journal so recovery cannot silently change channel."""
    return "agent" if args.agent else "ssh" if os.environ.get(SSH_STATE_ENV) else "sdb"


def default_transport(profile, evidence):
    """Pinned root SSH when its state directory is configured, otherwise SDB."""
    state = os.environ.get(SSH_STATE_ENV)
    if state:
        return SshTransport(profile, evidence, state)
    return Transport(profile, evidence)


def cli_overrides(args):
    result = {}
    for k in ("components", "exclude", "keep", "remove"):
        v = getattr(args, k, None)
        if v is not None:
            result[k] = [x.strip() for x in v.split(",") if x.strip()]
    if args.telemetry_enabled is not None:
        result["telemetry_enabled"] = {"true": True, "false": False, "preserve": None}[
            args.telemetry_enabled
        ]
    if args.endpoint is not None:
        result["endpoint"] = args.endpoint
    if args.artifact:
        result["artifacts"] = {}
        for item in args.artifact:
            if "=" not in item:
                raise Refused("--artifact requires NAME=PATH")
            key, value = item.split("=", 1)
            result["artifacts"][key] = value
    return result
