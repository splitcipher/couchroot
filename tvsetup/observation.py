"""One supervised read-only reboot observation, including nested SDK/root/NAS calls."""

import os
from pathlib import Path
import sys
import uuid
from .common import REPO, Refused, atomic_json, read_json, run


def reboot_verifiable_components(profile, components):
    """Return the subset of selected components that have post-reboot checks."""
    allowed = {"startup", "telemetry", "dashboard"}
    if profile["id"] == "qn90a":
        allowed.add("ad-markers")
    if components is None:
        return sorted(allowed - {"ad-markers"})
    return [c for c in components if c in allowed]


def filter_nas_verification(nas_result, components):
    """Keep only NAS verification keys belonging to the selected components."""
    if components is None:
        return dict(nas_result)
    chosen = set(components)
    allowed = set()
    if "telemetry" in chosen:
        allowed.add("receiver")
    if "dashboard" in chosen:
        allowed.add("dashboard")
    return {k: v for k, v in nas_result.items() if k in allowed}


def required_verification_keys(profile, components, *, has_nas=False):
    """Keys that observation must return for the selected reboot components."""
    keys = {"scope"}
    if components is None:
        keys |= {"startup", "telemetry"}
        if has_nas:
            keys |= {"receiver", "dashboard"}
        return keys
    chosen = set(components)
    if "startup" in chosen:
        keys.add("startup")
    if "telemetry" in chosen:
        keys.add("telemetry")
        if has_nas:
            keys.add("receiver")
    if "dashboard" in chosen and has_nas:
        keys.add("dashboard")
    if profile["id"] == "qn90a" and "ad-markers" in chosen:
        keys.add("ad-markers")
    return keys


def observe(profile, evidence, nas, remaining, components=None):
    identifier = "observation-" + uuid.uuid4().hex
    request = evidence / (identifier + "-request.json")
    response = evidence / (identifier + "-response.json")
    selected_components = list(components) if components is not None else None
    need_nas = nas is not None and (
        selected_components is None
        or bool(set(selected_components) & {"telemetry", "dashboard"})
    )
    nas_settings = nas.settings if need_nas else None
    atomic_json(
        request,
        dict(
            profile=profile,
            nas=nas_settings,
            components=selected_components,
        ),
    )
    try:
        run(
            [sys.executable, "-m", "tvsetup.observation", request, response],
            cwd=REPO,
            timeout=remaining,
            supervise=True,
        )
    except Refused as error:
        (evidence / (identifier + ".log")).write_text(
            getattr(error, "output", str(error))
        )
        raise
    result = read_json(response)
    if (
        not isinstance(result, dict)
        or not isinstance(result.get("boot"), str)
        or not isinstance(result.get("verification"), dict)
    ):
        raise Refused("Reboot observation returned incomplete evidence")
    verification = result["verification"]
    needed = required_verification_keys(
        profile, selected_components, has_nas=nas_settings is not None
    )
    missing = sorted(needed - set(verification.keys()))
    if missing:
        raise Refused(
            "Reboot observation is missing required verification evidence: "
            + ", ".join(missing)
        )
    if any(not isinstance(v, str) for v in verification.values()):
        raise Refused("Reboot observation returned non-string verification values")
    return result


def main():
    os.umask(0o077)
    # common.run descendants must remain inside the supervisor's process group.
    os.environ["TV_SETUP_SUPERVISED_PGID"] = str(os.getpgrp())
    request, response = map(Path, sys.argv[1:])
    data = read_json(request)
    from .cli import default_transport as Transport
    from .nas import NAS
    from .cli import verification

    p = data["profile"]
    components = data.get("components")
    with Transport(p, request.parent) as tv:
        state = tv.snapshot(privileged=True)
    result = verification(p, state, components)
    if data["nas"] is not None:
        nas_result = NAS(request.parent, data["nas"]).verify(
            p["id"],
            state["boot"],
            (state.get("preferences") or {}).get("enabled", True),
        )
        result.update(filter_nas_verification(nas_result, components))
    atomic_json(response, dict(boot=state["boot"], verification=result))


if __name__ == "__main__":
    main()
