"""Certificate-pinned, structured MiniHub001 deployment over the root agent.

This is deliberately not a generic Transport: the enrolled agent exposes fixed
Hub operations while Developer Mode remains on loopback. Mutations are submitted
once and reconciled through read-only status/request endpoints.
"""

import json
from pathlib import Path
import re
import time
import uuid

from agent import client as agent_client

from .common import Refused, atomic_json, read_json, sha


HUB_PREFIX = "/opt/usr/apps/MiniHub001/res/wgt/"
HUB_FILES = {
    HUB_PREFIX + name
    for name in (
        "index.html",
        "style.css",
        "bridge.js",
        "presentation.js",
        "model.js",
        "feedback.js",
        "device.js",
        "telemetry.js",
        "hub.js",
        "icon.png",
        "config.xml",
        "telemetry-service.js",
        "qn90a-idle.js",
    )
}


class HubAgentTransport:
    """Minimal UI-only transport; unsupported full-setup methods do not exist."""

    def __init__(self, profile, evidence, credentials):
        self.profile = profile
        self.evidence = Path(evidence)
        self.evidence.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.credentials = json.loads(Path(credentials).read_text())
        self.api = agent_client
        if (
            self.credentials.get("device") != profile["id"]
            or self.credentials.get("host") != profile["host"]
        ):
            raise Refused("Agent enrollment differs from selected device")
        status = self.api.request(self.credentials, "GET", "/v1/status")
        if (
            status.get("device") != profile["id"]
            or not status.get("connected")
            or status.get("worker_ready") is not True
            or status.get("selected_implementation") != "native-prototype"
            or status.get("identity", {}).get("uid") != 0
            or status.get("hub_deployment") != {"schema": 1, "package": "MiniHub001"}
        ):
            raise Refused(
                "Enrolled agent lacks ready native Hub deployment support; update and verify the agent first"
            )
        self.boot = status.get("boot_id")
        if not isinstance(self.boot, str) or len(self.boot) != 36:
            raise Refused("Agent boot identity is unavailable")

    def close(self):
        return None

    def _common(self, action, request_id):
        return {
            "id": request_id,
            "action": action,
            "model": self.profile["id"],
            "firmware": self.profile["firmware"],
            "architecture": self.profile["architecture"],
            "boot_id": self.boot,
        }

    def _wait(self, request_id, path, timeout):
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise Refused(
                    "Agent Hub operation remains pending; inspect private evidence before retrying: "
                    + str(path)
                )
            try:
                status = self.api.request(
                    self.credentials,
                    "GET",
                    "/v1/native/status",
                    timeout=min(40, remaining),
                )
            except self.api.OperationError:
                raise
            except Exception:
                time.sleep(min(0.25, remaining))
                continue
            operation = status.get("operation")
            if isinstance(operation, dict) and operation.get("id") == request_id:
                state = operation.get("state")
                if state == "submitted":
                    time.sleep(min(0.2, max(0, deadline - time.monotonic())))
                    continue
                record = read_json(path) or {}
                record.update(
                    state=state,
                    request_id=request_id,
                    detail=operation.get("detail"),
                )
                if state == "completed" and isinstance(operation.get("result"), dict):
                    record["result"] = operation["result"]
                    atomic_json(path, record)
                    return operation["result"]
                atomic_json(path, record)
                raise Refused(
                    "Agent Hub operation "
                    + str(state)
                    + "; inspect private evidence before retrying: "
                    + str(path)
                )
            if isinstance(operation, dict) and operation.get("state") == "submitted":
                raise Refused("Another agent operation is still in progress")
            # A journaled request without its live result means the coordinator
            # restarted or advanced. Never recreate the mutation with a new ID.
            try:
                retained = self.api.request(
                    self.credentials, "GET", "/v1/requests/" + request_id
                )
            except Exception as error:
                raise Refused(
                    "Agent Hub submission has no reconcilable live result; inspect "
                    + str(path)
                ) from error
            record = read_json(path) or {}
            record.update(
                state="unresolved",
                request_id=request_id,
                retained_request=retained.get("request"),
            )
            atomic_json(path, record)
            raise Refused(
                "Agent Hub request is journaled but its result is unavailable; inspect without replaying: "
                + str(path)
            )

    def _call(self, action, *, request_id=None, timeout=150, **fields):
        request_id = request_id or str(uuid.uuid4())
        request = self._common(action, request_id)
        request.update(fields)
        path = self.evidence / ("hub-request-" + request_id + ".json")
        atomic_json(path, {"state": "submitted", "request": request})
        try:
            accepted = self.api.request(
                self.credentials, "POST", "/v1/native/hub", request
            )
        except self.api.OperationError:
            atomic_json(
                path,
                {"state": "rejected", "request": request},
            )
            raise
        except Exception:
            atomic_json(
                path,
                {"state": "submission-uncertain", "request": request},
            )
            # Only read-only reconciliation follows. The POST is never repeated.
            result = self._wait(request_id, path, timeout)
            if set(result) != {action}:
                raise Refused("Agent Hub response type mismatch; inspect " + str(path))
            return result[action]
        if accepted.get("id") != request_id or accepted.get("state") != "submitted":
            raise Refused("Invalid agent submission response; inspect " + str(path))
        atomic_json(path, {"state": "accepted", "request": request})
        result = self._wait(request_id, path, timeout)
        if set(result) != {action}:
            raise Refused("Agent Hub response type mismatch; inspect " + str(path))
        return result[action]

    def _snapshot(self, value):
        expected_files = HUB_FILES
        if (
            not isinstance(value, dict)
            or value.get("device") != self.profile["id"]
            or value.get("boot") != self.boot
            or not isinstance(value.get("uptime"), (int, float))
            or value.get("uptime") < 0
            or not isinstance(value.get("packages"), list)
            or any(
                not isinstance(row, list) or len(row) != 8 for row in value["packages"]
            )
            or len(value["packages"]) > 1
            or any(row[0] != "MiniHub001" for row in value["packages"])
            or not isinstance(value.get("files"), dict)
            or set(value["files"]) != expected_files
            or not isinstance(value.get("settings"), dict)
            or not {
                "memory/appfw/current_fullscreen_appid",
                "db/sdk/develop/ip",
            }.issubset(value["settings"])
            or not isinstance(value.get("installer_idle"), bool)
        ):
            raise Refused("Invalid agent Hub snapshot")
        if any(
            digest is not None
            and (
                not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest)
            )
            for digest in value["files"].values()
        ):
            raise Refused("Invalid agent Hub file evidence")
        value.setdefault("telemetry_status", "{}")
        value.setdefault("boot_status", "{}")
        value.setdefault("preferences", {})
        return value

    def snapshot(self, privileged=False):
        return self._snapshot(self._call("snapshot", timeout=30))

    def ensure_installer_idle(self):
        if not self.snapshot()["installer_idle"]:
            raise Refused("Samsung package installer is still active")

    def backup_package(self, action, info, run_id):
        rows = [
            row
            for row in self.snapshot()["packages"]
            if row[0] == action.options["package"]
        ]
        if len(rows) != 1:
            raise Refused("Hub registration changed before backup")
        backup = self._call(
            "backup",
            timeout=45,
            run_id=run_id,
            action_id=action.id,
            attempt=info["attempt"],
            expected_version=rows[0][3],
            expected_files=action.before,
        )
        required = (backup.get("database_backup"), backup.get("installed_file_archive"))
        if (
            not isinstance(backup.get("backup_files"), dict)
            or any(path not in backup["backup_files"] for path in required)
            or not isinstance(backup.get("output"), str)
        ):
            raise Refused("Incomplete agent Hub backup evidence")
        return backup

    def install_package(
        self,
        source,
        *,
        expected_version,
        target_version,
        before_files,
        after_files,
    ):
        source = Path(source)
        data = source.read_bytes()
        digest = sha(data)
        request_id = str(uuid.uuid4())
        stage = "/opt/usr/home/owner/share/tmp/sdk_tools/hub-" + request_id + ".wgt"
        evidence = self.evidence / ("hub-upload-" + request_id + ".json")
        atomic_json(
            evidence,
            {
                "state": "upload-submitted",
                "target": stage,
                "size": len(data),
                "sha256": digest,
            },
        )
        self.api.upload(self.credentials, source, stage)
        atomic_json(
            evidence,
            {
                "state": "upload-completed",
                "target": stage,
                "size": len(data),
                "sha256": digest,
            },
        )
        result = self._call(
            "install",
            request_id=request_id,
            timeout=150,
            package_sha256=digest,
            expected_version=expected_version,
            target_version=target_version,
            before_files=before_files,
            after_files=after_files,
        )
        if result.get("verified") is not True:
            raise Refused(
                "Agent Hub installed-byte/version readback failed: "
                + ", ".join(result.get("mismatches", ["unknown"]))
            )
        return result.get("output", "")

    def launch_hub(self):
        result = self._call("launch", timeout=30)
        if result.get("foreground") != "MiniHub001.Hub":
            raise Refused(
                "Hub launch submitted but foreground not confirmed; inspect the TV before retrying"
            )
        return result

    def verify_backup(self, action, info, run_id):
        where = (
            "/opt/minimal-tv-setup/" + run_id + "/" + action.id + "-" + info["attempt"]
        )
        hashes = info["backup_files"]
        result = self._call(
            "verify-backup",
            timeout=30,
            run_id=run_id,
            action_id=action.id,
            attempt=info["attempt"],
            database_sha256=hashes[where + "/packages.db"],
            archive_sha256=hashes[where + "/installed-files.tar"],
            catalog_sha256=hashes.get(where + "/catalog.db"),
        )
        if result.get("verified") is not True:
            raise Refused("Agent Hub backup verification failed")
