"""QN90A vendor ConditionPathExists marker control for reviewed ad/ACR families.

Uses only Samsung's own negative ``ConditionPathExists`` markers under
``/opt/usr/share/systemd/system/`` without masking units, editing firmware
files, or removing packages. Every apply and remove checks firmware identity,
ancestor non-symlink directories, exact unit-file SHA-256 hashes, and exact
owned marker bytes.

    python -m tvsetup.qn90a_markers plan|apply|remove|status [--family advertising|canalysis]
"""

import argparse
import json
import os
import posixpath
import shlex
import time
import uuid
from pathlib import Path

from . import early_hook as hook
from .common import STATE, Refused, atomic_json, lock, read_json

Q = shlex.quote
FIRMWARE = json.loads((Path(__file__).parent / "profiles/qn90a.json").read_text())[
    "firmware"
]
MARKER_DIR = "/opt/usr/share/systemd/system"
VALID_PHASES = ("submitted", "uncertain", "completed", "refused")

# Reviewed 2310.0 families strictly classified as advertising or content
# recognition (ACR), each verified to have an existing vendor ConditionPathExists
# guard and zero RequiredBy dependents.
FAMILIES = {
    "advertising": {
        "classification": "advertising",
        "description": "Samsung Smart Hub ad delivery daemons (adagent-service, pisa-service)",
        "marker": MARKER_DIR + "/pisa-service",
        "units": {
            "/usr/lib/systemd/system/adagent-service.service": (
                "0096b98f2a7aef6a4c53a7ec41902d37a1a244060547027e0ae48b5f66ea5e15"
            ),
            "/usr/lib/systemd/system/pisa-service.service": (
                "6f20ab372bd9d427d0f0b88bcd712ea48f161de26737af06f6746300bc5194ed"
            ),
        },
        "service_names": ("adagent-service.service", "pisa-service.service"),
    },
    "canalysis": {
        "classification": "content-recognition",
        "description": "Samsung ACR content-analysis daemon (canalysis-service)",
        "marker": MARKER_DIR + "/canalysis-daemon",
        "units": {
            "/usr/lib/systemd/system/canalysis-service.service": (
                "71aee4ce76c4addf3a5f6b28ce0378995d265b60d66c5bc3f9d34ad6e5b26c98"
            ),
        },
        "service_names": ("canalysis-service.service",),
    },
}


def _spec(family):
    if family not in FAMILIES:
        raise Refused("Unreviewed QN90A marker family: " + str(family))
    return FAMILIES[family]


def _check_norm_abs(value, label):
    if (
        not isinstance(value, str)
        or not value.startswith("/")
        or value.startswith("//")
        or value == "/"
    ):
        raise Refused(f"{label} must be a normalized absolute path")
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise Refused(f"{label} contains control characters")
    if posixpath.normpath(value) != value:
        raise Refused(f"{label} must be normalized without '..' or redundant slashes")
    return value


def marker_content(family):
    spec = _spec(family)
    return (
        f"couchroot-qn90a-marker-v1\n"
        f"family={family}\n"
        f"classification={spec['classification']}\n"
        f"firmware={FIRMWARE}\n"
    )


def marker_sha256(family):
    return hook.digest(marker_content(family))


def _resolve_paths(family, paths=None):
    spec = _spec(family)
    resolved = {
        "prd_info": "/etc/prd_info.ini",
        "marker_dir": MARKER_DIR,
        "marker": spec["marker"],
        "units": dict(spec["units"]),
    }
    if paths:
        resolved.update(paths)
    _check_norm_abs(resolved["prd_info"], "prd_info")
    _check_norm_abs(resolved["marker_dir"], "marker_dir")
    _check_norm_abs(resolved["marker"], "marker")
    if posixpath.dirname(resolved["marker"]) != resolved["marker_dir"]:
        raise Refused("marker must be a direct child of marker_dir")
    if not isinstance(resolved["units"], dict) or not resolved["units"]:
        raise Refused("At least one unit hash guard is required")
    for unit_path in resolved["units"]:
        _check_norm_abs(unit_path, "unit path")
    return resolved


def _ancestor_dir_guards(directory):
    """Require every prefix of ``directory`` to be a real non-symlink directory.

    Each check is on its own line so POSIX ``set -e`` always aborts immediately
    (``A && B`` does not exit under ``set -e`` when ``A`` fails in bash/sh).
    """
    parts = [p for p in directory.strip("/").split("/") if p]
    cur = ""
    lines = []
    for part in parts:
        cur += "/" + part
        lines.append(f"test ! -L {Q(cur)}\ntest -d {Q(cur)}\n")
    return "".join(lines)


def guard_script(family, *, paths=None):
    """Read-only guard: firmware pin, ancestor dirs, and exact unit-file hashes."""
    resolved = _resolve_paths(family, paths)
    prd = Q(resolved["prd_info"])
    script = (
        "set -eu\n"
        f"test ! -L {prd}\n"
        f"test -f {prd}\n"
        f"grep -Fqx {Q('Version=' + FIRMWARE + ';')} {prd}\n"
        + _ancestor_dir_guards(resolved["marker_dir"])
    )
    for unit_path, expected_sha in sorted(resolved["units"].items()):
        script += hook.expect(unit_path, expected_sha)
    return script


def apply_script(family, *, paths=None):
    """Create the owned vendor ConditionPathExists marker exclusively and atomically."""
    resolved = _resolve_paths(family, paths)
    marker = resolved["marker"]
    body = marker_content(family)
    digest = hook.digest(body)
    script = guard_script(family, paths=paths)
    script += f"test ! -L {Q(marker)}\n"
    script += (
        f"if test -e {Q(marker)}; then\n"
        + hook.expect(marker, digest)
        + f"test \"$(stat -c '%a:%u:%g' {Q(marker)})\" = 644:0:0\n"
        + "else\n"
        + hook.publish_file(marker, body, mode="644", exclusive=True)
        + "fi\n"
    )
    return script


def remove_script(family, *, paths=None):
    """Exact-hash inverse: remove only our owned marker file; refuse foreign files."""
    resolved = _resolve_paths(family, paths)
    marker = resolved["marker"]
    digest = marker_sha256(family)
    script = guard_script(family, paths=paths)
    script += f"test ! -L {Q(marker)}\n"
    script += (
        f"if test -e {Q(marker)}; then\n"
        + hook.expect(marker, digest)
        + f"rm -f {Q(marker)}\nsync\n"
        + "fi\n"
        + f"test ! -e {Q(marker)}\n"
        + f"test ! -L {Q(marker)}\n"
    )
    return script


def status_script(families=None, *, paths_by_family=None):
    """Read-only: marker hashes, unit hashes, and systemd exclusion status."""
    if isinstance(families, str):
        chosen = [families]
    elif families:
        chosen = list(families)
    else:
        chosen = sorted(FAMILIES)
    lines = ["set +e"]
    for family in chosen:
        spec = _spec(family)
        resolved = _resolve_paths(family, (paths_by_family or {}).get(family))
        marker = resolved["marker"]
        staging = marker + ".couchroot-new"
        lines.append(f"printf '=== family=%s ===\\n' {Q(family)}")
        lines.append(
            f"if test -L {Q(marker)}; then echo 'marker=SYMLINK'; "
            f"elif test -f {Q(marker)}; then printf 'marker='; sha256sum {Q(marker)} 2>&1; "
            f"elif test -e {Q(marker)}; then echo 'marker=NON_REGULAR'; "
            f"else echo 'marker=absent'; fi"
        )
        lines.append(
            f"if test -e {Q(staging)} || test -L {Q(staging)}; then echo 'staging=PRESENT'; fi"
        )
        for unit_path in sorted(resolved["units"]):
            lines.append(f"sha256sum {Q(unit_path)} 2>&1")
        for svc in spec["service_names"]:
            lines.append(
                f"printf 'unit=%s ' {Q(svc)}; "
                f"systemctl show -p ActiveState,SubState,ConditionResult,MainPID --value {Q(svc)} 2>&1 | tr '\\n' ','; "
                "echo ''"
            )
    lines.append("true")
    return "\n".join(lines) + "\n"


def plan_doc(families):
    if isinstance(families, str):
        families = [families]
    return {
        "device": "qn90a",
        "firmware": FIRMWARE,
        "marker_dir": MARKER_DIR,
        "families": {
            fam: {
                "classification": _spec(fam)["classification"],
                "description": _spec(fam)["description"],
                "marker": _spec(fam)["marker"],
                "marker_sha256": marker_sha256(fam),
                "units": _spec(fam)["units"],
            }
            for fam in families
        },
    }


def _load_ledger(path):
    path = Path(path)
    if not path.exists():
        return {"history": []}
    raw = read_json(path)
    if not isinstance(raw, dict) or "history" not in raw:
        raise Refused("Corrupt qn90a-markers ledger; inspect before mutating")
    history = raw["history"]
    if not isinstance(history, list):
        raise Refused("Corrupt qn90a-markers ledger history; inspect before mutating")
    for entry in history:
        if not isinstance(entry, dict) or entry.get("phase") not in VALID_PHASES:
            raise Refused(
                "Corrupt qn90a-markers ledger entry; inspect before mutating"
            )
    return raw


def _preflight_script(action, families, *, paths_by_family=None):
    """Combined read-only guard for all selected families before any mutation."""
    if action not in ("apply", "remove"):
        raise Refused("Unsupported preflight action: " + str(action))
    parts = []
    for fam in families:
        overrides = (paths_by_family or {}).get(fam)
        resolved = _resolve_paths(fam, overrides)
        marker = resolved["marker"]
        staging = marker + ".couchroot-new"
        digest = marker_sha256(fam)
        parts.append(guard_script(fam, paths=overrides))
        parts.append(f"test ! -L {Q(marker)}\n")
        if action == "apply":
            parts.append(
                f"if test -e {Q(marker)}; then\n"
                + hook.expect(marker, digest)
                + f"test \"$(stat -c '%a:%u:%g' {Q(marker)})\" = 644:0:0\n"
                + "else\n"
                + f"test ! -e {Q(staging)}\n"
                + f"test ! -L {Q(staging)}\n"
                + "fi\n"
            )
        elif action == "remove":
            parts.append(
                f"if test -e {Q(marker)}; then\n"
                + hook.expect(marker, digest)
                + "fi\n"
            )
    return "".join(parts)


def main(argv=None, *, state_dir=None, connector=None, profile_loader=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "apply", "remove", "status"))
    parser.add_argument(
        "--family",
        action="append",
        choices=sorted(FAMILIES),
        help="Reviewed marker family (may be repeated; defaults to all for plan/status).",
    )
    args = parser.parse_args(argv)
    if args.action in ("apply", "remove") and not args.family:
        raise Refused(args.action + " requires at least one --family")
    families = list(dict.fromkeys(args.family or sorted(FAMILIES)))
    doc = plan_doc(families)
    if args.action == "plan":
        print(json.dumps(doc, indent=2))
        return 0

    if connector is None or profile_loader is None:
        from .site import configured_profile, load_site
        from .ssh_transport import connect

        os.environ.setdefault("TV_SETUP_LIVE_SDK_HOST", "1")
        connector = connector or connect
        profile_loader = profile_loader or (
            lambda: configured_profile("qn90a", load_site())
        )

    root_state = Path(state_dir) if state_dir is not None else STATE
    folder = root_state / "qn90a-markers"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with lock(root_state / "qn90a.lock"):
        profile = profile_loader()
        if profile.get("firmware") != FIRMWARE:
            raise Refused("QN90A markers are pinned to " + FIRMWARE)
        # Validate ledger BEFORE opening any device transport on mutating runs.
        ledger = None
        if args.action in ("apply", "remove"):
            ledger = _load_ledger(folder / "ledger.json")
            unresolved = [
                e for e in ledger["history"] if e["phase"] not in ("completed", "refused")
            ]
            if unresolved:
                raise Refused(
                    "Unresolved qn90a-markers entry in ledger; run status and reconcile before mutating"
                )
        stamp = (
            time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
            + "-"
            + uuid.uuid4().hex[:8]
        )
        with connector(profile, folder / (args.action + "-" + stamp)) as tv:
            if args.action == "status":
                print(tv.root_reads({"status": status_script(families)})["status"])
                return 0
            # Pre-validate all selected families read-only before mutating any.
            if len(families) > 1:
                tv.root_reads({"preflight": _preflight_script(args.action, families)})
            for fam in families:
                entry = {
                    "at": stamp,
                    "action": args.action,
                    "family": fam,
                    "marker": FAMILIES[fam]["marker"],
                    "marker_sha256": marker_sha256(fam),
                    "phase": "submitted",
                }
                ledger["history"].append(entry)
                atomic_json(folder / "ledger.json", ledger)
                try:
                    tv.root(
                        apply_script(fam)
                        if args.action == "apply"
                        else remove_script(fam)
                    )
                except BaseException:
                    # Any mutation failure over SSH/SDB leaves unknown remote state
                    # until reconciled with read-only status.
                    entry["phase"] = "uncertain"
                    atomic_json(folder / "ledger.json", ledger)
                    raise
                entry["phase"] = "completed"
                atomic_json(folder / "ledger.json", ledger)
    print(args.action, ",".join(families))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
