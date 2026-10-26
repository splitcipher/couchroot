"""Structured loopback Hub transport: submit once, reconcile, verify readback."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from agent.client import OperationError
from tvsetup.common import Refused, sha
from tvsetup.config import profile
from tvsetup.hub_agent import HUB_FILES, HubAgentTransport


BOOT = "00000000-0000-4000-8000-000000000001"


def snapshot(device="s90d"):
    return {
        "device": device,
        "boot": BOOT,
        "uptime": 10.0,
        "packages": [
            [
                "MiniHub001",
                "MiniHub001.Hub",
                "wgt",
                "1.2.3",
                "true",
                "false",
                "false",
                "false",
            ]
        ],
        "files": {
            path: "a" * 64 for path in HUB_FILES
        },
        "settings": {
            "memory/appfw/current_fullscreen_appid": "MiniHub001.Hub",
            "db/sdk/develop/ip": "127.0.0.1",
        },
        "developer_host": "127.0.0.1",
        "installer_idle": True,
    }


class HubAgentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.tv = object.__new__(HubAgentTransport)
        self.tv.profile = profile("s90d")
        self.tv.evidence = Path(self.temp.name)
        self.tv.credentials = {}
        self.tv.boot = BOOT

    def test_snapshot_uses_structured_route_not_public_shell(self):
        calls = []

        def request(config, method, route, body=None, **kwargs):
            calls.append((method, route, body))
            if method == "POST":
                return {"id": body["id"], "state": "submitted"}
            return {
                "operation": {
                    "id": calls[0][2]["id"],
                    "state": "completed",
                    "result": {"snapshot": snapshot()},
                }
            }

        self.tv.api = Mock()
        self.tv.api.OperationError = OperationError
        self.tv.api.request.side_effect = request
        state = self.tv.snapshot()
        self.assertEqual(state["packages"][0][3], "1.2.3")
        self.assertEqual(calls[0][1], "/v1/native/hub")
        self.assertEqual(calls[0][2]["action"], "snapshot")
        self.assertFalse(any(route == "/v1/exec" for _, route, _ in calls))

    def test_lost_submission_is_reconciled_without_a_second_post(self):
        calls = []
        request_id = None

        def request(config, method, route, body=None, **kwargs):
            nonlocal request_id
            calls.append((method, route))
            if method == "POST":
                request_id = body["id"]
                raise TimeoutError("lost accepted response")
            return {
                "operation": {
                    "id": request_id,
                    "state": "completed",
                    "result": {"snapshot": snapshot()},
                }
            }

        self.tv.api = Mock()
        self.tv.api.OperationError = OperationError
        self.tv.api.request.side_effect = request
        self.assertEqual(self.tv.snapshot()["device"], "s90d")
        self.assertEqual([route for method, route in calls if method == "POST"].count("/v1/native/hub"), 1)
        evidence = json.loads(next(self.tv.evidence.glob("hub-request-*.json")).read_text())
        self.assertEqual(evidence["state"], "completed")
        self.assertEqual(evidence["request"]["action"], "snapshot")

    def test_unknown_result_never_replays_mutation(self):
        posts = []

        def request(config, method, route, body=None, **kwargs):
            if method == "POST":
                posts.append(body)
                return {"id": body["id"], "state": "submitted"}
            return {
                "operation": {
                    "id": posts[0]["id"],
                    "state": "unknown",
                    "detail": "reply lost",
                }
            }

        self.tv.api = Mock()
        self.tv.api.OperationError = OperationError
        self.tv.api.request.side_effect = request
        with self.assertRaisesRegex(Refused, "unknown"):
            self.tv.launch_hub()
        self.assertEqual(len(posts), 1)

    def test_install_uploads_fixed_stage_and_requires_agent_readback(self):
        source = Path(self.temp.name) / "MinimalHub.wgt"
        source.write_bytes(b"signed package")
        posts = []

        def request(config, method, route, body=None, **kwargs):
            if method == "POST":
                posts.append(body)
                return {"id": body["id"], "state": "submitted"}
            return {
                "operation": {
                    "id": posts[0]["id"],
                    "state": "completed",
                    "result": {"install": {"verified": True, "output": "installed"}},
                }
            }

        self.tv.api = Mock()
        self.tv.api.OperationError = OperationError
        self.tv.api.request.side_effect = request
        self.tv.api.upload.return_value = {"sha256": sha(source.read_bytes())}
        before = {next(iter(HUB_FILES)): "b" * 64}
        after = {next(iter(HUB_FILES)): "a" * 64}
        self.assertEqual(
            self.tv.install_package(
                source,
                expected_version="1.2.2",
                target_version="1.2.3",
                before_files=before,
                after_files=after,
            ),
            "installed",
        )
        target = self.tv.api.upload.call_args.args[2]
        self.assertEqual(
            target,
            "/opt/usr/home/owner/share/tmp/sdk_tools/hub-"
            + posts[0]["id"]
            + ".wgt",
        )
        self.assertEqual(posts[0]["package_sha256"], sha(source.read_bytes()))
        self.assertEqual(posts[0]["before_files"], before)
        self.assertEqual(posts[0]["after_files"], after)

    def test_failed_agent_readback_is_not_accepted(self):
        source = Path(self.temp.name) / "MinimalHub.wgt"
        source.write_bytes(b"signed package")
        posts = []

        def request(config, method, route, body=None, **kwargs):
            if method == "POST":
                posts.append(body)
                return {"id": body["id"], "state": "submitted"}
            return {
                "operation": {
                    "id": posts[0]["id"],
                    "state": "completed",
                    "result": {
                        "install": {"verified": False, "mismatches": ["registration"]}
                    },
                }
            }

        self.tv.api = Mock()
        self.tv.api.OperationError = OperationError
        self.tv.api.request.side_effect = request
        with self.assertRaisesRegex(Refused, "readback"):
            self.tv.install_package(
                source,
                expected_version="1.2.2",
                target_version="1.2.3",
                before_files={next(iter(HUB_FILES)): None},
                after_files={next(iter(HUB_FILES)): "a" * 64},
            )
        self.assertEqual(len(posts), 1)


if __name__ == "__main__":
    unittest.main()
