"""The shared Driver uses structured agent install/backup/recovery for MiniHub001."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from tvsetup.common import Refused, sha
from tvsetup.config import profile
from tvsetup.hub_agent import HubAgentTransport
from tvsetup.operations import Driver
from tvsetup.planner import Action


PREFIX = "/opt/usr/apps/MiniHub001/res/wgt/"
ROW = [
    "MiniHub001",
    "MiniHub001.Hub",
    "wgt",
    "1.2.3",
    "true",
    "false",
    "false",
    "false",
]


class HubAgentDriverTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name) / "run"
        self.folder.mkdir()
        self.tv = object.__new__(HubAgentTransport)
        self.tv.backup_package = Mock()
        self.tv.install_package = Mock(return_value="installed")
        self.tv.verify_backup = Mock()
        self.driver = Driver(self.tv, profile("s90d"), {}, self.folder)
        self.action = Action(
            "001-hub",
            "hub",
            "package",
            {PREFIX + "hub.js": "a" * 64},
            {PREFIX + "hub.js": "b" * 64},
            {"package": "MiniHub001", "previous_version": "1.2.2"},
        )
        self.package = self.folder / "new.wgt"
        self.package.write_bytes(b"new signed package")

    def test_backup_and_apply_use_agent_without_sdb_install(self):
        where = "/opt/minimal-tv-setup/run/001-hub-deadbeef"
        self.tv.backup_package.return_value = {
            "database_backup": where + "/packages.db",
            "installed_file_archive": where + "/installed-files.tar",
            "backup_files": {
                where + "/packages.db": "c" * 64,
                where + "/installed-files.tar": "d" * 64,
            },
            "output": "hashes\n",
        }
        info = {"attempt": "deadbeef"}
        returned = self.driver.backup(self.action, info, {})
        self.assertEqual(returned["database_backup"], where + "/packages.db")
        self.assertTrue((self.folder / "001-hub-backup.log").exists())
        info.update(
            artifact=str(self.package),
            sha256=sha(self.package.read_bytes()),
            recovery_package=str(self.package),
            recovery_sha256=sha(self.package.read_bytes()),
        )
        with (
            patch("tvsetup.operations.verify_package", return_value=({}, "1.2.3")),
            patch("tvsetup.operations.run") as sdb_install,
        ):
            self.driver.execute(
                self.action,
                info,
                {"packages": [ROW], "files": self.action.before},
            )
        sdb_install.assert_not_called()
        self.tv.install_package.assert_called_once_with(
            self.package,
            expected_version="1.2.2",
            target_version="1.2.3",
            before_files=self.action.before,
            after_files=self.action.after,
        )

    def test_forward_recovery_uses_current_and_recovery_versions(self):
        recovery = self.folder / "recovery.wgt"
        recovery.write_bytes(b"forward recovery")
        info = {
            "artifact": str(self.package),
            "forward_recovery": {
                "artifact": str(recovery),
                "files": self.action.before,
            },
        }
        with (
            patch.object(self.driver, "recovery_target", return_value=self.action.before),
            patch(
                "tvsetup.operations.verify_package",
                side_effect=[({}, "1.2.3"), ({}, "1.2.4")],
            ),
            patch("tvsetup.operations.run") as sdb_install,
        ):
            self.driver.reinstall_recovery(self.action, info)
        sdb_install.assert_not_called()
        self.tv.install_package.assert_called_once_with(
            recovery,
            expected_version="1.2.3",
            target_version="1.2.4",
            before_files=self.action.after,
            after_files=self.action.before,
        )

    def test_missing_recovery_refuses_before_install_even_for_old_prepared_runs(self):
        info = dict(artifact=str(self.package), sha256=sha(self.package.read_bytes()))
        with self.assertRaisesRegex(Refused, "enrolled signed recovery"):
            self.driver.execute(self.action, info, {"packages": [ROW], "files": self.action.before})
        self.tv.install_package.assert_not_called()
        with patch.object(self.driver.builder, "package", return_value=(self.package, {"hub.js": b"new"})), patch.object(self.driver, "find_recovery_package", return_value=None):
            with self.assertRaisesRegex(Refused, "verified signed recovery"):
                self.driver.prepare(self.action)
        self.tv.install_package.assert_not_called()

    def test_rollback_verifies_backup_through_agent(self):
        where = "/opt/minimal-tv-setup/run/001-hub-deadbeef"
        info = {
            "attempt": "deadbeef",
            "backup_files": {
                where + "/packages.db": "c" * 64,
                where + "/installed-files.tar": "d" * 64,
            },
            "recovery_package": "retained.wgt",
        }
        state = {"packages": [ROW], "files": self.action.after}
        with patch.object(self.driver, "reinstall_recovery") as reinstall:
            self.driver.rollback(self.action, info, state)
        self.tv.verify_backup.assert_called_once_with(self.action, info, "run")
        reinstall.assert_called_once_with(self.action, info)


if __name__ == "__main__":
    unittest.main()
