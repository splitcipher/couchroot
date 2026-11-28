"""Keep each snapshot's query and result inventory consistent without stale caching."""

import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from tvsetup.config import profile
from tvsetup.planner import hub_sources
from tvsetup.transport import (Transport, paths, native_startup_owner_probe,
                               decode_native_startup_owner)


class SnapshotInventoryTests(unittest.TestCase):
    def test_nonzero_systemctl_keeps_only_explicit_properties(self):
        with tempfile.TemporaryDirectory() as temp:
            systemctl = Path(temp) / "systemctl"
            systemctl.write_text("#!/bin/sh\nprintf 'LoadState=not-found\\nActiveState=inactive\\n'\nexit 1\n")
            systemctl.chmod(0o755)
            env = {**os.environ, "PATH": temp + os.pathsep + os.environ.get("PATH", "")}
            def probe():
                return subprocess.run(["/bin/sh", "-ec", native_startup_owner_probe()],
                                      env=env, capture_output=True, text=True, check=True).stdout
            self.assertEqual(decode_native_startup_owner(probe()),
                             {"LoadState": "not-found", "ActiveState": "inactive"})
            systemctl.write_text("#!/bin/sh\necho permission-denied >&2\nexit 1\n")
            self.assertIsNone(decode_native_startup_owner(probe()))
            systemctl.write_text("#!/bin/sh\necho LoadState=not-found\nexit 1\n")
            self.assertIsNone(decode_native_startup_owner(probe()))

    def test_signed_dispatcher_inputs_are_snapshotted_only_for_qn90a(self):
        for path in ('/opt/etc/parseinfo.sh', '/opt/couchroot-signed-handoff/dispatch.sh',
                     '/opt/couchroot-signed-handoff/vendor-parseinfo.sh'):
            self.assertEqual(paths('qn90a').count(path), 1)
        self.assertNotIn('/opt/couchroot-signed-handoff/dispatch.sh', paths('s90d'))
        self.assertNotIn('/opt/couchroot-signed-handoff/vendor-parseinfo.sh', paths('s90d'))

    def test_each_snapshot_reads_hub_sources_once_and_reuses_its_inventory(self):
        for device in ("qn90a", "s90d"):
            with self.subTest(device=device):
                tv = Transport.__new__(Transport)
                tv.profile = profile(device)

                def sdk(script, timeout):
                    blocks = []
                    for name in re.findall(r"TVSETUP_BEGIN:([a-zA-Z0-9_.]+)", script):
                        value = {
                            "boot": "00000000-0000-4000-8000-000000000001",
                            "uptime": "42.0 0.0",
                            "integrity": "ok",
                            "settings": "db/sdk/develop/ip, value = 127.0.0.1 (String)",
                        }.get(name, "")
                        if name.startswith("file"):
                            value = "%064x" % int(name[4:])
                        blocks.append(
                            "\nTVSETUP_BEGIN:"
                            + name
                            + "\n"
                            + value
                            + "\nTVSETUP_END:"
                            + name
                            + "\n"
                        )
                    return "".join(blocks)

                tv.sdk = Mock(side_effect=sdk)
                with (
                    patch("tvsetup.planner.hub_sources", wraps=hub_sources) as sources,
                    patch("tvsetup.transport.paths", wraps=paths) as inventory,
                ):
                    first = tv.snapshot()
                    inventory.assert_called_once_with(device)
                    sources.assert_called_once_with(device)
                    second = tv.snapshot()
                    self.assertEqual(inventory.call_count, 2)
                    self.assertEqual(sources.call_count, 2)
                expected = {path: "%064x" % n for n, path in enumerate(paths(device))}
                self.assertEqual(first["developer_host"], "127.0.0.1")
                self.assertEqual(second["developer_host"], "127.0.0.1")
                self.assertEqual(first["files"], expected)
                self.assertEqual(second["files"], expected)


if __name__ == "__main__":
    unittest.main()
