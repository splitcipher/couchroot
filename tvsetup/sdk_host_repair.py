"""Owner-approved Developer Mode transitions with bounded, verified rollback."""

import json
import os
from pathlib import Path
import re
import shlex
import sys
import time
import uuid

from agent.client import request
from .common import Refused, STATE, atomic_json, lock, read_json, safe_id, sha
from .engine import pending, run_id
from .fieldkit import Run
from .native_rescue import plan as rescue_plan, plan_sha256, submit, monotonic_usec
from .site import configured_profile, load_site
from .transport import Transport

SWITCH_DELAY = 10
ROLLBACK_DELAY = 120
TERMINAL = {"complete", "fallback-restored", "rollback-verified", "cancelled"}


def pending_repairs(state, device):
    rows = []
    for path in (state / "sdk-host-repairs").glob("*/journal.json"):
        doc = read_json(path)
        if doc.get("device") == device and doc.get("phase") not in TERMINAL:
            rows.append((path.parent.name, doc))
    return sorted(rows)


class Repair:
    """One transaction engine for loopback repair and external maintenance."""

    def __init__(
        self,
        device,
        profile,
        credentials,
        folder,
        *,
        direction=None,
        rollback_rehearsal=False,
        call=request,
        transport_factory=Transport,
        sleep=time.sleep,
    ):
        self.device, self.profile, self.folder = device, profile, Path(folder)
        self.transport_factory, self.sleep = transport_factory, sleep
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.doc = read_json(self.folder / "journal.json")
        inferred = (
            "external"
            if self.doc and self.doc.get("scope") == "sdk-host-external"
            else "loopback"
        )
        self.direction = direction or inferred
        if self.direction not in ("external", "loopback"):
            raise Refused("Invalid SDK-host transition direction")
        expected_scope = (
            "sdk-host-external" if self.direction == "external" else "sdk-host-repair"
        )
        if self.doc and self.doc.get("scope") != expected_scope:
            raise Refused("SDK-host journal direction differs from the command")
        self.rehearse = bool(
            rollback_rehearsal or (self.doc or {}).get("rollback_rehearsal")
        )
        if self.rehearse and self.direction != "external":
            raise Refused(
                "Rollback rehearsal is available only for external transitions"
            )
        self.run = Run(device, self.folder / "agent", credentials, timeout=40)

        def journaled_call(method, route, body=None, **kw):
            base = self.run._journal(
                "request", dict(method=method, route=route, body=body)
            )
            result = call(credentials, method, route, body, **kw)
            atomic_json(Path(str(base) + "-result.json"), result)
            return result

        self.run.call = journaled_call
        self.tv = None

    @property
    def external_direction(self):
        return self.direction == "external"

    def save(self, phase=None, **values):
        if phase:
            self.doc["phase"] = phase
        self.doc.update(values)
        atomic_json(self.folder / "journal.json", self.doc)

    def status(self):
        value = self.run.call("GET", "/v1/status")
        if value.get("device") != self.device:
            raise Refused("Agent identity changed during SDK-host repair")
        return value

    def native_status(self):
        return self.run.call("GET", "/v1/native/status")

    def require_idle_native(self):
        native = self.native_status()
        operation = native.get("operation")
        if (
            operation is not None
            and operation.get("state") not in ("completed", "rejected", "failed")
        ) or (native.get("durable") or {}).get("action") != "none":
            raise Refused("Another native operation requires reconciliation")

    def external(self):
        if self.tv is None:
            previous = os.environ.get("TV_SETUP_LIVE_SDK_HOST")
            os.environ["TV_SETUP_LIVE_SDK_HOST"] = "1"
            try:
                self.tv = self.transport_factory(self.profile, self.folder / "sdk")
            finally:
                if previous is None:
                    os.environ.pop("TV_SETUP_LIVE_SDK_HOST", None)
                else:
                    os.environ["TV_SETUP_LIVE_SDK_HOST"] = previous
        return self.tv

    def close_external(self):
        if self.tv is not None:
            self.tv.close()
            self.tv = None

    def _set_enabled(self, enabled):
        """Reconcile a lost reply from observed state before a fresh mutation."""
        current = self.status()
        if current.get("boot_id") != self.doc.get("boot_id") or not isinstance(
            current.get("enabled"), bool
        ):
            raise Refused("Agent identity or enabled state is unavailable")
        if current.get("enabled") is enabled:
            return
        if current.get("in_flight_requests"):
            raise Refused("Agent requests must settle before SDK-host repair")
        name = "enable" if enabled else "disable"
        intent = self.folder / "agent" / (name + "-intent.json")
        if intent.exists():
            name += "-reconciled-" + uuid.uuid4().hex
        self.run.intent(
            name,
            dict(
                route="/v1/" + name.split("-", 1)[0],
                observed_enabled=current.get("enabled"),
            ),
        )
        self.run.call("POST", "/v1/" + ("enable" if enabled else "disable"), {})

    @staticmethod
    def _boot(status):
        boot = status.get("boot_id")
        if not re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", boot or ""):
            raise Refused("Agent boot identity is unavailable")
        return boot

    def prepare(self):
        if self.doc is not None:
            raise Refused("SDK-host transition was already prepared; use --resume")
        status = self.status()
        self.require_idle_native()
        if status.get("selected_implementation") != "native-prototype":
            raise Refused("SDK-host repair requires the committed native worker")
        if self.external_direction and status.get("sdk_host_transition") != {
            "schema": 2,
            "paired_rollback": True,
        }:
            raise Refused(
                "External SDK switching requires paired-rollback support in the installed agent; use separately approved external maintenance to upgrade it"
            )
        if self.external_direction and (
            not status.get("worker_ready")
            or not status.get("connected")
            or status.get("identity", {}).get("uid") != 0
        ):
            raise Refused("External SDK transition requires a ready native worker")
        boot = self._boot(status)
        if status.get("in_flight_requests"):
            raise Refused("Agent requests must settle before SDK-host transition")

        if self.external_direction:
            worker = self._worker_digest()
            survey = self._native("survey", worker=worker, boot_id=boot)
            current_host = survey.get("developer_host")
            if current_host != "127.0.0.1":
                raise Refused(
                    "Developer Mode is not on loopback; no external transition is needed"
                )
            helpers = survey.get("helpers")
            if (
                not isinstance(helpers, list)
                or len(helpers) != 1
                or not isinstance(helpers[0], dict)
            ):
                raise Refused("Expected exactly one retained SDK recovery helper")
            helper = helpers[0]
            code, digest = helper.get("code_directory"), helper.get("binary_sha256")
            from .toolkit import load

            management = load().route_callback_host(self.profile["host"])
            if management == "127.0.0.1":
                raise Refused("The routed management address cannot be loopback")
        else:
            tv = self.external()
            host = tv.sdk("vconftool get db/sdk/develop/ip\n")
            match = re.search(r"db/sdk/develop/ip, value = (\S+) \(String\)", host)
            if not match:
                raise Refused("Could not read the live Developer Mode host")
            management = match[1]
            if management == "127.0.0.1":
                raise Refused("Developer Mode is already loopback; no repair is needed")
            if management != tv.callback:
                raise Refused("Developer Mode host differs from the admitted SDK route")
            output = tv.root(
                "set -eu\n"
                + 'test "$(cat /proc/sys/kernel/random/boot_id)" = '
                + boot
                + "\nsha256sum /opt/couchroot-native-recovery/*/code/sdk-host-recovery\n"
            )
            helpers = re.findall(
                r"^([a-f0-9]{64})  (/opt/couchroot-native-recovery/[a-f0-9]{32}/code/sdk-host-recovery)$",
                output,
                re.M,
            )
            if len(helpers) != 1:
                raise Refused(
                    "Expected exactly one retained, verified SDK recovery helper"
                )
            digest, binary = helpers[0]
            code = binary.rsplit("/", 1)[0]
            worker = None

        source = "127.0.0.1" if self.external_direction else management
        target = management if self.external_direction else "127.0.0.1"
        rollback = rescue_plan(
            self.device,
            boot,
            code,
            digest,
            target,
            source,
            firmware=self.profile["firmware"],
            delay_seconds=ROLLBACK_DELAY,
        )
        switch = rescue_plan(
            self.device,
            boot,
            code,
            digest,
            source,
            target,
            firmware=self.profile["firmware"],
            delay_seconds=SWITCH_DELAY,
            rollback=rollback,
        )
        self.doc = dict(
            schema=1,
            scope="sdk-host-external" if self.external_direction else "sdk-host-repair",
            run=self.folder.name,
            device=self.device,
            phase="prepared",
            boot_id=boot,
            management_host=management,
            rollback_rehearsal=self.rehearse,
            rollback=rollback,
            switch=switch,
        )
        if worker is not None:
            self.doc["worker_sha256"] = worker
        self.save()
        return self.doc

    def _arm(self, value, name):
        if name == "switch" and value.get("rollback") != self.doc["rollback"]:
            raise Refused(
                "Unpaired legacy switch cannot be armed; reconcile rollback first"
            )

        def execute(_request, script):
            if self.external_direction:
                result = self._native("arm", plan=value)
                if result.get("tag") != value["tag"]:
                    raise Refused("Wrong SDK transition unit was armed")
                output = "NATIVE_RESCUE_ARMED\n"
            else:
                output = self.external().root(script)
            return dict(exit_code=0, timed_out=False, stdout=output, stderr="")

        return submit(value, "arm", self.folder / name, execute)

    def arm(self):
        allowed = ("prepared",) if self.external_direction else ("prepared", "disabled")
        if self.doc.get("phase") not in allowed:
            raise Refused("SDK-host transition is not ready to arm")
        before = self.status()
        if (
            before.get("boot_id") != self.doc["boot_id"]
            or before.get("in_flight_requests")
            or (self.external_direction and not before.get("worker_ready"))
        ):
            raise Refused("Agent state changed before SDK-host transition")
        if not self.external_direction and self.doc["phase"] == "prepared":
            self._set_enabled(False)
            self.save("disabled")
        rollback = self._arm(self.doc["rollback"], "rollback")
        switch = self._arm(self.doc["switch"], "switch")
        self.save(
            "armed",
            rollback_submitted=rollback["submitted_utc_seconds"],
            switch_submitted=switch["submitted_utc_seconds"],
        )
        self.close_external()

    def apply(self):
        self.arm()
        return self.acquire()

    def _arm_record(self, name):
        record = read_json(self.folder / name / "arm.json")
        if record is None:
            return None
        submitted = record.get("submitted_utc_seconds")
        if (
            record.get("action") != "arm"
            or record.get("state") not in ("submitted", "unknown", "completed")
            or not isinstance(submitted, (int, float))
            or isinstance(submitted, bool)
        ):
            raise Refused("SDK rescue arm journal is invalid")
        return record

    def _reconcile_arm(self):
        records = {name: self._arm_record(name) for name in ("rollback", "switch")}
        if records["rollback"] is None:
            if records["switch"] is not None:
                raise Refused("A switch exists without its rollback journal")
            return self.apply()
        for name, record in records.items():
            if record is not None:
                self.save(**{name + "_submitted": record["submitted_utc_seconds"]})
        states = {
            name: self._inspect_unit(name) if record else {"state": "missing"}
            for name, record in records.items()
        }
        for name, record in records.items():
            if record is None and states[name]["state"] != "missing":
                raise Refused("An unjournaled SDK rescue unit requires inspection")
        rollback, switch = states["rollback"]["state"], states["switch"]["state"]
        if rollback == "fired":
            self.save("fallback-required")
            self.close_external()
            return self.reconcile_fallback()
        if rollback != "armed" or switch == "inactive":
            raise Refused(
                "SDK repair has no verified live rollback; inspect before a fresh run"
            )
        if switch == "missing":
            remaining = (
                self.doc["rollback_submitted"] + ROLLBACK_DELAY - 30 - time.time()
            )
            if remaining <= 0:
                self.save("fallback-required")
                self.close_external()
                return self.reconcile_fallback()
            record = self._arm(self.doc["switch"], "switch")
            self.save(switch_submitted=record["submitted_utc_seconds"])
        self.save("armed")
        self.close_external()
        return self.acquire()

    def _wait_switch(self):
        remaining = self.doc["switch_submitted"] + SWITCH_DELAY + 1 - time.time()
        if remaining > 0:
            self.sleep(remaining)

    def _verify_external(self):
        output = self.external().sdk("set -eu\nvconftool get db/sdk/develop/ip\n")
        expected = (
            "db/sdk/develop/ip, value = " + self.doc["management_host"] + " (String)"
        )
        if expected not in output.splitlines():
            raise Refused(
                "Live Developer Mode host did not reach the management address"
            )

    def _worker_ready(self, status):
        return (
            status.get("worker_ready")
            and status.get("connected")
            and status.get("phase") == "ready"
            and not status.get("admission_held")
            and status.get("boot_id") == self.doc["boot_id"]
            and status.get("identity", {}).get("uid") == 0
        )

    def acquire(self, *, reconcile=False):
        if self.doc["phase"] not in ("armed", "acquiring"):
            raise Refused("SDK-host transition cannot acquire from this phase")
        self._wait_switch()
        self.save("acquiring")
        deadline = self.doc["rollback_submitted"] + ROLLBACK_DELAY - 15
        if self.external_direction:
            while True:
                try:
                    self._verify_external()
                    break
                except Exception:
                    self.close_external()
                    if time.time() >= deadline:
                        self.save("fallback-required")
                        return self.reconcile_fallback()
                    self.sleep(min(2, max(0, deadline - time.time())))
            if not self._worker_ready(self.status()):
                self.save("fallback-required")
                return self.reconcile_fallback()
            self.save(
                "fallback-required" if self.rehearse else "ready",
                external_verified=True,
            )
        else:
            self._set_enabled(True)
            while time.time() < deadline:
                if self._worker_ready(self.status()):
                    self.save("ready")
                    break
                self.sleep(2)
            else:
                self.save("fallback-required")
                return self.reconcile_fallback()
        if self.rehearse:
            # Deliberately leave the live rollback untouched. This is the real
            # failure path, not a simulated timer or a forced host write.
            self.save("fallback-required")
            return self.reconcile_fallback()
        return self.resume() if reconcile else self.finalize()

    def _review_worker(self):
        digest = self._worker_digest()
        if self.doc.get("worker_sha256", digest) != digest:
            raise Refused("Native worker bytes changed during SDK-host repair")
        self.save(worker_sha256=digest)
        return digest

    def _worker_digest(self):
        review = self.run.call("GET", "/v1/native/upgrade?target=previous")
        digest = review.get("from", {}).get("worker_sha256")
        if not re.fullmatch(r"[a-f0-9]{64}", digest or ""):
            raise Refused("Committed native worker review is unavailable")
        return digest

    def _native(self, action, *, plan=None, worker=None, boot_id=None):
        body = dict(
            id=uuid.uuid4().hex,
            action=action,
            worker_sha256=worker or self._review_worker(),
        )
        if action == "survey":
            body.update(
                model=self.device,
                firmware=self.profile["firmware"],
                architecture=self.profile["architecture"],
                boot_id=boot_id or self.doc["boot_id"],
            )
        else:
            selected = plan or self.doc["rollback"]
            body.update(plan=selected, plan_sha256=plan_sha256(selected))
        self.run.intent(
            action + "-" + body["id"], dict(endpoint="/v1/native/sdk-host", body=body)
        )
        if action == "settle":
            self.save(settle_request=body["id"])
        if action == "retire" and selected == self.doc["rollback"]:
            self.save("finalize-submitted", finalize_request=body["id"])
        response = self.run.call("POST", "/v1/native/sdk-host", body)
        if response.get("state") != "submitted" or response.get("id") != body["id"]:
            raise Refused("SDK-host finalization was not accepted")
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            operation = self.native_status().get("operation")
            if operation and operation.get("id") == body["id"]:
                state = operation.get("state")
                if state == "completed":
                    return operation.get("result") or {}
                if state in ("unknown", "failed", "rejected"):
                    raise Refused(
                        "SDK-host " + action + " requires reconciliation: " + state
                    )
            self.sleep(1)
        raise Refused(
            "SDK-host operation status deadline expired; inspect without replay"
        )

    def _finish(self):
        if not self.external_direction:
            return
        self._set_enabled(False)
        try:
            self._verify_external()
        except Exception:
            self._set_enabled(True)
            raise
        self.close_external()

    def _complete(self, *, require_worker=True):
        status = self.status()
        if require_worker and not self._worker_ready(status):
            raise Refused("Final native worker verification failed")
        native = self.native_status()
        operation = native.get("operation")
        if (native.get("durable") or {}).get("action") != "none" or (
            operation is not None
            and (
                operation.get("state") != "completed"
                or not operation.get("kind", "").startswith("native.sdk-host-")
            )
        ):
            raise Refused("Another native operation requires reconciliation")
        self._finish()
        self.save(
            "complete",
            verified=True,
            public_command_policy_changed=False,
            package_installed=False,
            reboot_submitted=False,
        )
        return self.doc

    def _retired(self):
        if self.external_direction:
            self.save("external-finalizing")
            return self._complete(require_worker=False)
        return self._complete()

    def finalize(self):
        if self.rehearse:
            self.save("fallback-required")
            return self.reconcile_fallback()
        result = self._native("retire")
        if result.get("tag") != self.doc["rollback"]["tag"]:
            raise Refused("Wrong SDK rollback was retired")
        return self._retired()

    @staticmethod
    def _inspection(result):
        lines = (result.get("output") or "").splitlines()
        if (
            not lines
            or lines[0] != "NATIVE_RESCUE_INSPECTED"
            or len(lines) not in (8, 9)
        ):
            raise Refused("SDK rescue inspection was incomplete")
        if any("=" not in line for line in lines[1:]):
            raise Refused("SDK rescue inspection was malformed")
        pairs = [line.split("=", 1) for line in lines[1:]]
        timer_keys = [key for key, _ in pairs[:2]]
        service_keys = [key for key, _ in pairs[2:]]
        if (
            len(set(timer_keys)) != 2
            or len(set(service_keys)) != len(service_keys)
            or set(timer_keys)
            != {
                "ActiveState",
                "NextElapseUSecMonotonic",
            }
            or set(service_keys) - {"Job"}
            != {
                "ActiveState",
                "ExecMainStartTimestampMonotonic",
                "ExecMainStatus",
                "MainPID",
                "Result",
            }
        ):
            raise Refused("SDK rescue unit state was malformed")
        timer_values, values = dict(pairs[:2]), dict(pairs[2:])
        return dict(
            timer=timer_values["ActiveState"],
            next_elapse=timer_values["NextElapseUSecMonotonic"],
            service=values["ActiveState"],
            started=values["ExecMainStartTimestampMonotonic"],
            pid=values["MainPID"],
            result=values["Result"],
            exec_status=values["ExecMainStatus"],
            job=values.get("Job"),
        )

    def _inspect_unit(self, name):
        value = self.doc[name]
        plan_sha256(value)
        if self.external_direction:
            native = self._inspection(self._native("inspect", plan=value))
            if not native["started"].isdigit() or not native["pid"].isdigit():
                raise Refused("SDK rescue execution evidence was invalid")
            if int(native["started"]) > 0 or int(native["pid"]) > 0:
                state = "fired"
            elif native["timer"] == "active" and native["service"] == "inactive":
                if monotonic_usec(native["next_elapse"]) <= 0:
                    raise Refused("Armed SDK rescue timer has no bounded deadline")
                state = "armed"
            elif native["timer"] == native["service"] == "inactive":
                state = "inactive"
            else:
                raise Refused("SDK rescue unit is in an unexpected transitional state")
            return dict(
                state=state,
                timer={
                    "ActiveState": native["timer"],
                    "NextElapseUSecMonotonic": native["next_elapse"],
                },
                service={
                    "ActiveState": native["service"],
                    "Result": native["result"],
                    "ExecMainStatus": native["exec_status"],
                    "ExecMainStartTimestampMonotonic": native["started"],
                    "MainPID": native["pid"],
                    "Job": native["job"],
                },
            )

        unit = "couchroot-native-rescue-" + value["tag"]
        description = "couchroot-native-rescue:" + sha(
            json.dumps(value, sort_keys=True).encode()
        )
        output = self.external().root(
            "set -eu\n"
            + 'test "$(cat /proc/sys/kernel/random/boot_id)" = '
            + shlex.quote(self.doc["boot_id"])
            + "\nprintf 'TIMER\\n'\n"
            + "systemctl show -p LoadState -p ActiveState -p NextElapseUSecMonotonic "
            + unit
            + ".timer\nprintf 'SERVICE\\n'\n"
            + "systemctl show -p LoadState -p ActiveState -p Description "
            + "-p RemainAfterExit -p Result -p ExecMainStatus "
            + "-p ExecMainStartTimestampMonotonic -p MainPID "
            + unit
            + ".service\nsystemctl show --all -p Job "
            + unit
            + ".service\n"
        )
        sections, current = {}, None
        for line in output.splitlines():
            if line in ("TIMER", "SERVICE"):
                if line.lower() in sections:
                    raise Refused("SDK rescue inspection was duplicated")
                current = sections.setdefault(line.lower(), {})
            elif current is None or "=" not in line or line.split("=", 1)[0] in current:
                raise Refused("SDK rescue inspection was malformed")
            else:
                key, item = line.split("=", 1)
                current[key] = item
        expected = {
            "timer": {"LoadState", "ActiveState", "NextElapseUSecMonotonic"},
            "service": {
                "LoadState",
                "ActiveState",
                "Description",
                "RemainAfterExit",
                "Result",
                "ExecMainStatus",
                "ExecMainStartTimestampMonotonic",
                "MainPID",
            },
        }
        # Old saved transport fixtures omit Job; settlement requires it explicitly.
        actual = {
            key: set(value) - ({"Job"} if key == "service" else set())
            for key, value in sections.items()
        }
        if actual != expected:
            raise Refused("SDK rescue inspection was incomplete")
        timer, service = sections["timer"], sections["service"]
        if timer["LoadState"] == service["LoadState"] == "not-found":
            if (
                timer["ActiveState"] != "inactive"
                or service["ActiveState"] != "inactive"
                or service["Description"] not in ("", unit + ".service")
                or service["ExecMainStartTimestampMonotonic"] != "0"
                or service["MainPID"] != "0"
            ):
                raise Refused("Missing SDK rescue unit has inconsistent evidence")
            return dict(state="missing", timer=timer, service=service)
        if (
            (
                timer["LoadState"] != "loaded"
                and not (
                    timer["LoadState"] == "not-found"
                    and timer["ActiveState"] == "inactive"
                    and timer["NextElapseUSecMonotonic"] == "infinity"
                )
            )
            or service["LoadState"] != "loaded"
            or service["Description"] != description
            or service["RemainAfterExit"] != "yes"
        ):
            raise Refused("SDK rescue unit identity differs from the repair plan")
        started = service["ExecMainStartTimestampMonotonic"]
        if not started.isdigit() or not service["MainPID"].isdigit():
            raise Refused("SDK rescue execution evidence was invalid")
        if int(started) > 0 or int(service["MainPID"]) > 0:
            state = "fired"
        elif timer["ActiveState"] == "active" and service["ActiveState"] == "inactive":
            if monotonic_usec(timer["NextElapseUSecMonotonic"]) <= 0:
                raise Refused("Armed SDK rescue timer has no bounded deadline")
            state = "armed"
        elif (
            timer["ActiveState"] == "inactive" and service["ActiveState"] == "inactive"
        ):
            state = "inactive"
        else:
            raise Refused("SDK rescue unit is in an unexpected transitional state")
        return dict(state=state, timer=timer, service=service)

    def resume(self):
        phase = self.doc.get("phase")
        if phase == "cancelled" and (
            (self.folder / "rollback/arm.json").exists()
            or (self.folder / "switch/arm.json").exists()
        ):
            self.save("prepared")
            phase = "prepared"
        if phase in TERMINAL:
            return self.doc
        if phase == "external-finalizing":
            return self._complete(require_worker=False)
        if phase in ("prepared", "disabled", "disabling"):
            if (self.folder / "rollback/arm.json").exists() or (
                self.folder / "switch/arm.json"
            ).exists():
                before = self.status()
                if before.get("boot_id") != self.doc["boot_id"] or before.get(
                    "in_flight_requests"
                ):
                    raise Refused("Agent state changed before SDK-host repair")
                return self._reconcile_arm()
            self.close_external()
            return self.apply()
        if phase in ("armed", "acquiring"):
            return self.acquire()
        if phase in ("ready", "finalize-submitted"):
            if self.rehearse:
                self.save("fallback-required")
                return self.reconcile_fallback()
            current = self.status()
            if not current.get("worker_ready") or not current.get("connected"):
                self.save("acquiring")
                return self.acquire(reconcile=True)
            state = self._inspection(self._native("inspect"))
            if (
                state["started"] != "0"
                or state["pid"] != "0"
                or state["service"] != "inactive"
            ):
                self.save("fallback-required")
                return self.reconcile_fallback()
            if state["timer"] == "active":
                return self.finalize()
            if state["timer"] == "inactive":
                return self._retired()
            raise Refused("Unexpected SDK rollback timer state")
        if phase == "fallback-required":
            return self.reconcile_fallback()
        raise Refused("SDK-host repair requires manual journal reconciliation")

    @staticmethod
    def _require_fired(name, state):
        service = state["service"]
        if (
            state["state"] != "fired"
            or service["Result"] != "success"
            or service["ExecMainStatus"] != "0"
            or service["ActiveState"] != "active"
            or service["MainPID"] != "0"
            or state["timer"]["NextElapseUSecMonotonic"] != "infinity"
        ):
            raise Refused(
                name + " did not fire and complete cleanly; inspect without replay"
            )

    def _wait_fired(self, name):
        deadline = time.monotonic() + 30
        while True:
            state = self._inspect_unit(name)
            service = state["service"]
            if service["ActiveState"] != "activating" and service["MainPID"] == "0":
                self._require_fired("SDK " + name, state)
                return state
            if time.monotonic() >= deadline:
                raise Refused(
                    "SDK " + name + " is still running; inspect without replay"
                )
            self.sleep(1)

    def reconcile_fallback(self):
        remaining = self.doc["rollback_submitted"] + ROLLBACK_DELAY + 2 - time.time()
        if remaining > 0:
            self.sleep(remaining)
        self.close_external()
        if self.external_direction:
            if not self.status().get("worker_ready"):
                self._set_enabled(False)
            self._set_enabled(True)
            deadline = time.time() + 30
            while not self._worker_ready(self.status()):
                if time.time() >= deadline:
                    raise Refused(
                        "Loopback worker recovery is unverified; inspect without replay"
                    )
                self.sleep(2)
            survey = self._native("survey")
            if survey.get("developer_host") != "127.0.0.1":
                raise Refused(
                    "Rollback did not restore loopback; inspect without replay"
                )
            self._wait_fired("rollback")
            switched = self._reconcile_switch()
            rehearsed = self.rehearse and switched and self.doc.get("external_verified")
            phase = "rollback-verified" if rehearsed else "fallback-restored"
            self.save(
                phase,
                verified=bool(rehearsed),
                rollback_verified=True,
                external_verified=bool(
                    self.rehearse and self.doc.get("external_verified")
                ),
                agent_enabled=True,
            )
            return self.doc

        output = self.external().sdk("set -eu\nvconftool get db/sdk/develop/ip\n")
        if "value = " + self.doc["management_host"] + " (String)" not in output:
            raise Refused(
                "Rollback did not restore external SDK access; inspect without replay"
            )
        self._wait_fired("rollback")
        self._reconcile_switch()
        self.close_external()
        self.save("fallback-restored", verified=False, rollback_verified=True)
        return self.doc

    def _reconcile_switch(self):
        if self.external_direction and self._arm_record("switch") is None:
            return False
        state = self._inspect_unit("switch")
        service = state["service"]
        if (
            state["state"] == "fired"
            and service["ActiveState"] == "failed"
            and service["MainPID"] == "0"
        ):
            if service["Result"] in ("", "success"):
                raise Refused("Failed SDK switch has inconsistent execution evidence")
            self.save(switch_failure=service)
            if state["timer"]["ActiveState"] != "inactive":
                if self.external_direction:
                    if self.doc.get("settle_request"):
                        raise Refused(
                            "Uncertain settlement is not quiescent; inspect without replay"
                        )
                    self._native("settle", plan=self.doc["switch"])
                else:
                    submit(
                        self.doc["switch"],
                        "settle",
                        self.folder / "switch",
                        lambda _request, script: dict(
                            exit_code=0,
                            timed_out=False,
                            stdout=self.external().root(script),
                            stderr="",
                        ),
                    )
                state = self._inspect_unit("switch")
                service = state["service"]
            if (
                state["timer"]["ActiveState"] != "inactive"
                or service.get("Job") != ""
                or service["MainPID"] != "0"
                or service["ActiveState"] != "failed"
            ):
                raise Refused(
                    "Failed SDK switch is not quiescent; inspect without replay"
                )
            return False
        states = {"switch": state}
        if states["switch"]["state"] == "armed":
            if self.external_direction:
                raise Refused(
                    "Forward timer still armed after rollback; inspect without replay"
                )
            submit(
                self.doc["switch"],
                "retire",
                self.folder / "switch",
                lambda _request, script: dict(
                    exit_code=0,
                    timed_out=False,
                    stdout=self.external().root(script),
                    stderr="",
                ),
            )
            states["switch"] = self._inspect_unit("switch")
        if states["switch"]["state"] in ("missing", "inactive"):
            return False
        self._wait_fired("switch")
        return True


def _print_plan(doc, as_json):
    external = doc["scope"] == "sdk-host-external"
    before = "127.0.0.1" if external else doc["management_host"]
    after = doc["management_host"] if external else "127.0.0.1"
    value = dict(
        run=doc["run"],
        device=doc["device"],
        phase=doc["phase"],
        change=before + " -> " + after,
        rollback="Restore "
        + before
        + " after "
        + str(ROLLBACK_DELAY)
        + " seconds unless finalization retires it",
        switch_delay_seconds=SWITCH_DELAY,
        rollback_rehearsal=bool(doc.get("rollback_rehearsal")),
    )
    print(
        json.dumps(value, indent=2)
        if as_json
        else value["device"]
        + ": change Developer Mode "
        + value["change"]
        + "\nSwitch in "
        + str(SWITCH_DELAY)
        + "s; "
        + value["rollback"]
        + ".\nNo package install, reboot, public-shell change or automatic deployment."
        + (
            " The agent is left disabled for SDB maintenance."
            if external and not doc.get("rollback_rehearsal")
            else ""
        )
        + (
            " Rollback will deliberately fire and be verified."
            if doc.get("rollback_rehearsal")
            else ""
        ),
        file=sys.stderr if as_json else sys.stdout,
    )


def cli_main(args):
    from .cli import accept
    from .native_cli import agent_binding

    if args.non_interactive and not args.yes or args.json and not args.yes:
        raise Refused("SDK-host repair mutations require --yes; review the plan first")
    if getattr(args, "test_rollback", False) and args.command != "external-sdk-host":
        raise Refused("Rollback rehearsal is available only for external-sdk-host")
    site = load_site(args.site)
    profile = configured_profile(args.device, site)
    credentials = read_json(args.agent)
    agent_binding(site, args.device, args.agent)
    with lock(STATE / (args.device + ".lock")):
        if args.resume:
            folder = STATE / "sdk-host-repairs" / safe_id(args.resume)
            doc = read_json(folder / "journal.json")
            expected_scope = (
                "sdk-host-external"
                if args.command == "external-sdk-host"
                else "sdk-host-repair"
            )
            if (
                not doc
                or doc.get("scope") != expected_scope
                or doc.get("device") != args.device
            ):
                raise Refused("Not an SDK-host transition for this device and command")
        else:
            unfinished = pending(STATE, args.device) + pending_repairs(
                STATE, args.device
            )
            if unfinished:
                raise Refused("Reconcile the pending setup or SDK-host repair first")
            folder = STATE / "sdk-host-repairs" / run_id()
        repair = Repair(
            args.device,
            profile,
            credentials,
            folder,
            direction="external" if args.command == "external-sdk-host" else "loopback",
            rollback_rehearsal=getattr(args, "test_rollback", False),
        )
        try:
            doc = repair.doc if args.resume else repair.prepare()
            _print_plan(doc, args.json)
            accept(args)
            result = repair.resume() if args.resume else repair.apply()
        except BaseException:
            if (
                repair.doc
                and repair.doc.get("phase") == "prepared"
                and not list((folder / "agent").glob("disable*-intent.json"))
                and not (folder / "rollback/arm.json").exists()
                and not (folder / "switch/arm.json").exists()
            ):
                repair.save("cancelled")
            repair.close_external()
            raise
        repair.close_external()
        if args.json:
            print(json.dumps(result, indent=2))
        elif result["phase"] == "rollback-verified":
            print(
                "Rollback fired successfully; loopback and the native worker were verified."
            )
        elif result["phase"] == "fallback-restored":
            if args.command == "external-sdk-host":
                print(
                    "Loopback and the native worker were restored; the external transition was not accepted."
                )
            else:
                print(
                    "External SDK access restored; worker recovery is not verified. Inspect before a fresh repair."
                )
        elif result["phase"] == "complete":
            if args.command == "external-sdk-host":
                print(
                    "External SDB maintenance is ready; rollback retired unfired and the agent is disabled."
                )
            else:
                print(
                    "SDK loopback restored, worker verified and rollback retired unfired."
                )
        else:
            print("SDK-host repair was cancelled before changes.")
        return 0 if result["phase"] in ("complete", "rollback-verified") else 3
