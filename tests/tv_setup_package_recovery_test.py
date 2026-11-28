from service_registration_test import expected_registration
"""Exercise the real journal/driver path; only signing and installation are fixtures."""

import copy
import json
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

from tvsetup.autonomous_root_trial import PilotDriver, PACKAGE, PREFIX, package_files
from tvsetup.common import Refused, read_json, sha
from tvsetup.engine import Engine
from tvsetup.operations import Driver
from tvsetup.planner import Action, Plan


def archive(path, members):
    with zipfile.ZipFile(path, "w") as z:
        for name, data in members.items():
            z.writestr(name, data)


def verified(path, profile, package):
    with zipfile.ZipFile(path) as z:
        members = {name: z.read(name) for name in z.namelist()}
    name = "config.xml" if "config.xml" in members else "tizen-manifest.xml"
    return members, ET.fromstring(members[name]).get("version")


class PackageRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.folder = self.base / "run"
        self.old = self.base / "old.wgt"
        self.new = self.base / "new.wgt"
        self.prior = {
            "config.xml": b'<widget xmlns="http://www.w3.org/ns/widgets" version="0.7.52"/>',
            "author-signature.xml": b"old author",
            "signature1.xml": b"old distributor",
            "old.js": b"old code",
            "shared.js": b"prior code",
        }
        self.desired = {
            "config.xml": b'<widget xmlns="http://www.w3.org/ns/widgets" version="0.7.53"/>',
            "author-signature.xml": b"new author",
            "signature1.xml": b"new distributor",
            "new.js": b"new code",
            "shared.js": b"updated code",
        }
        archive(self.old, self.prior)
        archive(self.new, self.desired)
        before, after = package_files(self.prior), package_files(self.desired)
        keys = set(before) | set(after)
        before = {k: before.get(k) for k in keys}
        after = {k: after.get(k) for k in keys}
        self.action = Action(
            "001-update",
            "autonomous-root",
            "package",
            before,
            after,
            dict(package=PACKAGE, source=str(self.new)),
        )
        self.original_before = copy.deepcopy(before)
        self.driver = PilotDriver(
            None, {"host": "192.0.2.1", "signing_profile": "fixture"}, {}, self.folder
        )
        self.state = self.state_for(self.desired, "0.7.53")
        self.driver.ensure_installer_idle = Mock()
        self.driver.snapshot = lambda: copy.deepcopy(self.state)
        self.engine = Engine(self.driver, self.folder, "s90d", {})
        self.enterContext(
            patch("tvsetup.operations.verify_package", side_effect=verified)
        )
        self.enterContext(
            patch("tvsetup.autonomous_root_trial.verify_package", side_effect=verified)
        )
        self.driver.prepare = lambda action: dict(
            artifact=str(self.new),
            sha256=sha(self.new.read_bytes()),
            recovery_package=str(self.old),
            recovery_sha256=sha(self.old.read_bytes()),
        )
        self.engine.prepare(
            Plan("s90d", actions=[self.action]), self.state_for(self.prior, "0.7.52")
        )
        self.engine.doc["actions"][0]["phase"] = "applied"
        self.engine.doc["phase"] = "configuration-applied"
        self.engine.save()
        self.installs = 0
        self.signs = 0
        self.failure = None
        self.signer_drift = False
        self.enterContext(
            patch.object(self.driver.builder, "command", side_effect=self.sign)
        )
        self.enterContext(patch("tvsetup.operations.run", side_effect=self.install))
        self.enterContext(
            patch("tvsetup.service_registration.finalize_startup", side_effect=self.finalize)
        )

    def finalize(self, tv):
        if self.failure == "flags":
            raise Refused("startup finalize failed")
        self.state["agent_registration"] = expected_registration()

    def state_for(self, members, version):
        files = package_files(members)
        return dict(
            agent_registration=expected_registration(),
            files={k: files.get(k) for k in self.action.after},
            packages=[
                [
                    PACKAGE,
                    PACKAGE + ".App",
                    "wgt",
                    version,
                    "true",
                    "false",
                    "false",
                    "false",
                ]
            ],
        )

    def sign(self, argv):
        self.signs += 1
        folder = Path(argv[-1])
        members = {
            p.relative_to(folder).as_posix(): p.read_bytes()
            for p in folder.rglob("*")
            if p.is_file()
        }
        members.update(
            {
                "author-signature.xml": b"recovery author",
                "signature1.xml": b"recovery distributor",
            }
        )
        if self.signer_drift:
            members["old.js"] = b"unexpected code"
        archive(folder / "recovery.wgt", members)

    def install(self, argv, **kwargs):
        self.installs += 1
        self.assertEqual(argv[1], "install")
        # The full recovery identity and expected hashes must be durable BEFORE submission.
        row = read_json(self.engine.path)["actions"][0]
        self.assertEqual(row["phase"], "rolling-back")
        record = row["info"]["forward_recovery"]
        source = Path(argv[-1]) / argv[argv.index("-n") + 1]
        self.assertEqual(record["sha256"], sha(source.read_bytes()))
        if self.failure == "before":
            raise Refused("lost install reply")
        members, version = verified(source, {}, PACKAGE)
        self.state = self.state_for(members, version)
        if self.failure == "flags":
            self.state["agent_registration"]["status"] = "disabled"
        if self.failure == "drift":
            self.state["files"][PREFIX + "old.js"] = sha(b"foreign")
        if self.failure == "version":
            self.state["packages"][0][3] = "0.7.53"
        if self.failure == "after":
            raise Refused("lost install reply")
        return "installed"

    def failed_apply(self, *, damage=True):
        self.state = self.state_for(self.prior, "0.7.52")
        self.engine.doc["phase"] = "prepared"
        self.engine.doc["actions"][0]["phase"] = "prepared"
        self.driver.backup = lambda a, info, state: info
        def execute(a, info, state):
            self.driver.install_attempt = a.id
            self.state = self.state_for(self.desired, "0.7.53")
            if damage:
                self.state["files"][PREFIX + "new.js"] = sha(b"partial installation")
            raise Refused("installer/readback failed")
        self.driver.execute = execute
        self.engine.save()

    def test_immediate_partial_install_restores_signed_recovery(self):
        self.failed_apply()
        with self.assertRaisesRegex(Refused, "recovery was restored and verified"):
            self.engine.apply_with_recovery()
        self.assertEqual(self.engine.doc["phase"], "rolled-back")
        self.assertEqual(self.installs, 1)
        self.assertEqual(self.state["files"][PREFIX + "shared.js"], sha(self.prior["shared.js"]))
        self.assertEqual(self.state["files"][PREFIX + "new.js"], None)
        self.driver.ensure_installer_idle.assert_called()

    def test_partial_install_after_process_restart_does_not_grant_recovery(self):
        self.failed_apply()
        with self.assertRaises(Refused):
            self.engine.apply()
        with self.assertRaisesRegex(Refused, "drift"):
            self.engine.rollback()
        self.assertEqual(self.installs, 0)

    def test_busy_installer_blocks_automatic_recovery(self):
        self.failed_apply()
        self.driver.ensure_installer_idle.side_effect = Refused("installer busy")
        with self.assertRaisesRegex(Refused, "do not repeat installation"):
            self.engine.apply_with_recovery()
        self.assertEqual(self.installs, 0)

    def test_drift_during_recovery_signing_is_not_overwritten(self):
        self.failed_apply()
        original = self.sign
        def sign(argv):
            original(argv)
            self.state["files"][PREFIX + "shared.js"] = sha(b"later change")
        with patch.object(self.driver.builder, "command", side_effect=sign):
            with self.assertRaisesRegex(Refused, "do not repeat installation"):
                self.engine.apply_with_recovery()
        self.assertEqual(self.installs, 0)

    def test_forward_version_and_signatures_are_verified_without_changing_original(
        self,
    ):
        self.assertEqual(self.engine.rollback(), [])
        row = read_json(self.engine.path)["actions"][0]
        record = row["info"]["forward_recovery"]
        self.assertEqual(record["version"], "0.7.54")
        self.assertEqual(row["action"]["before"], self.original_before)
        self.assertNotEqual(
            record["files"][PREFIX + "config.xml"],
            self.original_before[PREFIX + "config.xml"],
        )
        self.assertNotEqual(
            record["files"][PREFIX + "author-signature.xml"],
            self.original_before[PREFIX + "author-signature.xml"],
        )
        self.assertEqual(record["files"][PREFIX + "old.js"], sha(self.prior["old.js"]))
        self.assertIsNone(record["files"][PREFIX + "new.js"])
        self.assertEqual(self.state["files"], record["files"])
        self.assertEqual(row["phase"], "rolled-back")
        self.assertEqual((self.signs, self.installs), (1, 1))

    def test_lost_reply_after_install_reconciles_without_resigning_or_reinstalling(
        self,
    ):
        self.failure = "after"
        with self.assertRaisesRegex(Refused, "lost install reply"):
            self.engine.rollback()
        self.engine.load()
        self.assertEqual(self.engine.rollback(), [])
        self.assertEqual((self.signs, self.installs), (1, 1))

    def test_unchanged_uncertain_install_is_not_replayed(self):
        self.failure = "before"
        with self.assertRaisesRegex(Refused, "lost install reply"):
            self.engine.rollback()
        self.engine.load()
        with self.assertRaisesRegex(Refused, "unconfirmed"):
            self.engine.rollback()
        self.assertEqual((self.signs, self.installs), (1, 1))

    def test_wrong_payload_still_fails_readback(self):
        self.failure = "drift"
        with self.assertRaisesRegex(Refused, "readback"):
            self.engine.rollback()
        self.engine.load()
        with self.assertRaisesRegex(Refused, "drift"):
            self.engine.rollback()
        self.assertEqual(self.installs, 1)

    def test_wrong_registration_fails_readback(self):
        self.failure = "version"
        with self.assertRaisesRegex(Refused, "registration"):
            self.engine.rollback()
        self.engine.load()
        with self.assertRaisesRegex(Refused, "registration"):
            self.engine.rollback()
        self.assertEqual(self.installs, 1)

    def test_recovery_finalize_failure_remains_pending_without_reinstall(self):
        self.failure = "flags"
        with self.assertRaisesRegex(Refused, "startup finalize failed"):
            self.engine.rollback()
        self.assertEqual(self.engine.doc['phase'], 'rollback-partial')
        self.engine.load()
        with self.assertRaisesRegex(Refused, "startup registration"):
            self.engine.rollback()
        self.assertEqual(self.installs, 1)
        self.state['agent_registration'] = expected_registration()
        self.assertEqual(self.engine.rollback(), [])
        self.assertEqual(self.installs, 1)

    def test_signer_cannot_change_recovered_payload(self):
        self.signer_drift = True
        with self.assertRaisesRegex(Refused, "Recovery content"):
            self.engine.rollback()
        self.assertEqual(self.installs, 0)

    def test_archive_and_record_tampering_refused_on_reconcile(self):
        self.failure = "after"
        with self.assertRaises(Refused):
            self.engine.rollback()
        record = self.engine.doc["actions"][0]["info"]["forward_recovery"]
        original = copy.deepcopy(record)
        record["files"][PREFIX + "old.js"] = sha(b"foreign")
        self.engine.save()
        with self.assertRaisesRegex(Refused, "Recovery record"):
            self.engine.rollback()
        record.clear()
        record.update(original)
        Path(record["artifact"]).write_bytes(b"changed")
        self.engine.save()
        with self.assertRaisesRegex(Refused, "Recovery archive"):
            self.engine.rollback()
        self.assertEqual(self.installs, 1)

    def test_external_drift_is_not_overwritten(self):
        self.state["files"][PREFIX + "shared.js"] = sha(b"foreign")
        with self.assertRaisesRegex(Refused, "drift"):
            self.engine.rollback()
        self.assertEqual((self.signs, self.installs), (0, 0))

    def test_agent_identity_exception_does_not_accept_other_apps_or_protection_flags(
        self,
    ):
        original = copy.deepcopy(self.state["packages"])
        for index, value in ((1, "Other.App"), (2, "tpk"), (4, "false"), (5, "true")):
            self.state["packages"] = copy.deepcopy(original)
            self.state["packages"][0][index] = value
            with self.assertRaises(Refused):
                self.driver.rollback(
                    self.action, self.engine.doc["actions"][0]["info"], self.state
                )
        self.assertEqual(self.installs, 0)
        self.assertFalse(Driver.package_identity_ok(self.driver, original[0]))

    def test_already_original_needs_no_signing_or_install(self):
        self.state = self.state_for(self.prior, "0.7.52")
        self.assertEqual(self.engine.rollback(), [])
        self.assertEqual((self.signs, self.installs), (0, 0))

    def test_legacy_uncertain_recovery_cannot_be_resubmitted(self):
        self.engine.doc["actions"][0]["phase"] = "rolling-back"
        self.engine.save()
        with self.assertRaisesRegex(Refused, "unconfirmed"):
            self.engine.rollback()
        self.assertEqual((self.signs, self.installs), (0, 0))

    def test_partial_build_is_not_reused(self):
        folder = self.folder / (self.action.id + "-forward-recovery")
        folder.mkdir()
        (folder / "foreign").write_text("keep")
        with self.assertRaisesRegex(Refused, "partial output"):
            self.engine.rollback()
        self.assertEqual((folder / "foreign").read_text(), "keep")
        self.assertEqual((self.signs, self.installs), (0, 0))

    def test_tpk_recovery_uses_verified_version_and_runtime_guard(self):
        folder = self.base / "native-run"
        profile = {"host": "192.0.2.1", "signing_profile": "fixture"}
        tv = Mock()
        driver = Driver(tv, profile, {}, folder)
        pkg = "MiniTelemetry"
        prefix = "/opt/usr/apps/" + pkg + "/"
        old = self.base / "old.tpk"
        new = self.base / "new.tpk"
        manifest = b'<manifest xmlns="http://tizen.org/ns/packages" package="MiniTelemetry" version="1.0.%d"/>'
        previous = {
            "tizen-manifest.xml": manifest % 0,
            "bin/old": b"old",
            "signature1.xml": b"sig",
            "author-signature.xml": b"sig",
        }
        desired = {**previous, "tizen-manifest.xml": manifest % 1, "bin/new": b"new"}
        archive(old, previous)
        archive(new, desired)

        def hashes(members):
            return {
                prefix + n: (
                    None
                    if n == "signature1.xml" or n not in members
                    else sha(members[n])
                )
                for n in desired
            }

        action = Action(
            "001-native",
            "telemetry",
            "package",
            hashes(previous),
            hashes(desired),
            {"package": pkg},
        )
        info = dict(
            artifact=str(new),
            sha256=sha(new.read_bytes()),
            recovery_package=str(old),
            recovery_sha256=sha(old.read_bytes()),
        )

        def sign(argv):
            path = Path(argv[-1])
            members, _ = verified(path, {}, pkg)
            members.update(
                {"signature1.xml": b"recovery", "author-signature.xml": b"recovery"}
            )
            archive(path, members)

        with (
            patch.object(driver.builder, "command", side_effect=sign),
            patch("tvsetup.operations.managed_guard", return_value="runtime guard"),
            patch("tvsetup.operations.run", return_value="installed") as install,
        ):
            info["forward_recovery"] = driver.prepare_recovery(action, info)
            driver.reinstall_recovery(action, info)
            self.assertEqual(info["forward_recovery"]["version"], "1.0.2")
            self.assertIsNone(info["forward_recovery"]["files"][prefix + "bin/new"])
            tv.sdk.assert_called_once_with("runtime guard")
            install.assert_called_once()

    def _hub_runtime_only_setup(self, name):
        folder = self.base / name
        old = self.base / (name + "-old.wgt")
        new = self.base / (name + "-new.wgt")
        cfg = b'<widget xmlns="http://www.w3.org/ns/widgets" version="%b"/>'
        prior = {
            "config.xml": cfg % b"0.5.3",
            "author-signature.xml": b"old-auth",
            "signature1.xml": b"old-dist",
            "index.html": b"old-html",
            "hub.js": b"old-js",
        }
        desired = {
            "config.xml": cfg % b"0.5.4",
            "author-signature.xml": b"new-auth",
            "signature1.xml": b"new-dist",
            "index.html": b"new-html",
            "hub.js": b"new-js",
        }
        archive(old, prior)
        archive(new, desired)
        pfx = "/opt/usr/apps/MiniHub001/res/wgt/"
        before = {pfx + n: sha(prior[n]) for n in ("index.html", "hub.js")}
        after = {pfx + n: sha(desired[n]) for n in ("index.html", "hub.js")}
        action = Action(
            "001-hub", "hub", "package", before, after,
            dict(package="MiniHub001", artifact="hub", previous_version="0.5.3"),
        )

        def make_state(members, version, extra_files=None):
            files = {
                pfx + n: sha(members[n])
                for n in ("config.xml", "index.html", "hub.js")
            }
            files["/opt/etc/parseinfo.sh"] = sha(b"vendor")
            if extra_files:
                files.update(extra_files)
            return dict(
                files=files,
                packages=[["MiniHub001", "MiniHub001.Hub", "wgt", version, "true", "false", "false", "false"]],
                key_filter=[], task_filter=[], managed_app=[], developer_host="127.0.0.1", boot="b1",
            )

        driver = Driver(None, {"id": "qn90a", "host": "192.0.2.11", "signing_profile": "fixture"}, {}, folder)
        driver.ensure_installer_idle = Mock()
        driver.backup = lambda a, i, s: i
        driver.prepare = lambda a: dict(
            artifact=str(new), sha256=sha(new.read_bytes()),
            recovery_package=str(old), recovery_sha256=sha(old.read_bytes()),
        )

        def sign_wgt(argv):
            stage = Path(argv[-1])
            members = {p.name: p.read_bytes() for p in stage.iterdir() if p.is_file()}
            members["author-signature.xml"] = b"rec-auth"
            members["signature1.xml"] = b"rec-dist"
            archive(stage / "MinimalHub.wgt", members)

        driver.builder.command = sign_wgt
        return folder, action, prior, desired, make_state, driver

    def test_runtime_only_rollback_and_reconcile_verify_forward_recovery_registration(self):
        folder, action, prior, desired, make_state, driver = self._hub_runtime_only_setup("hub-rb")
        state = make_state(desired, "0.5.4")
        driver.snapshot = lambda: copy.deepcopy(state)
        installs = 0

        def fake_reinstall(a, info):
            nonlocal installs
            installs += 1
            # Restores runtime files matching action.before/target, but leaves wrong version 0.5.4!
            pfx = "/opt/usr/apps/MiniHub001/res/wgt/"
            state["files"][pfx + "index.html"] = sha(prior["index.html"])
            state["files"][pfx + "hub.js"] = sha(prior["hub.js"])

        driver.reinstall_recovery = fake_reinstall
        engine = Engine(driver, folder, "qn90a", {})
        engine.prepare(Plan("qn90a", actions=[action]), make_state(prior, "0.5.3"))
        engine.doc["phase"] = "applied"
        engine.doc["actions"][0]["phase"] = "applied"
        engine.save()

        # 1. Normal rollback must still call verify_recovery even though target == a.before.
        with self.assertRaisesRegex(Refused, "Recovery registration mismatch"):
            engine.rollback()
        self.assertEqual(installs, 1)

        # 2. Lost-reply / resumed rollback reconcile must also verify_recovery, not skip it!
        resumed = Engine(driver, folder, "qn90a", {})
        resumed.load()
        with self.assertRaisesRegex(Refused, "Recovery registration mismatch"):
            resumed.rollback()
        self.assertEqual(installs, 1)

        # Once registration actually shows forward-recovery version 0.5.5, reconcile succeeds.
        state["packages"][0][3] = "0.5.5"
        resumed2 = Engine(driver, folder, "qn90a", {})
        resumed2.load()
        self.assertEqual(resumed2.rollback(), [])
        self.assertEqual(installs, 1)

    def test_failed_install_state_allows_own_config_xml_change_but_blocks_unrelated_files(self):
        folder, action, prior, desired, make_state, driver = self._hub_runtime_only_setup("hub-partial")
        before_state = make_state(prior, "0.5.3")
        # Partial install wrote new config.xml (version 0.5.4) and partial index.html, then failed.
        pfx = "/opt/usr/apps/MiniHub001/res/wgt/"
        partial_state = make_state(prior, "0.5.4", {
            pfx + "config.xml": sha(desired["config.xml"]),
            pfx + "index.html": sha(b"partial-bytes"),
        })
        current = copy.deepcopy(before_state)
        driver.snapshot = lambda: copy.deepcopy(current)

        def fail_execute(a, info, s):
            driver.install_attempt = a.id
            current.clear()
            current.update(copy.deepcopy(partial_state))
            raise Refused("pkgcmd failed mid-install")

        installs = 0

        def fake_reinstall(a, info):
            nonlocal installs
            installs += 1
            rec = info["forward_recovery"]
            current["files"][pfx + "index.html"] = sha(prior["index.html"])
            current["files"][pfx + "hub.js"] = sha(prior["hub.js"])
            current["files"][pfx + "config.xml"] = sha(b"recovery-config")
            current["packages"][0][3] = rec["version"]

        driver.execute = fail_execute
        driver.reinstall_recovery = fake_reinstall
        engine = Engine(driver, folder, "qn90a", {})
        engine.prepare(Plan("qn90a", actions=[action]), before_state)

        with self.assertRaisesRegex(Refused, "recovery was restored and verified"):
            engine.apply_with_recovery()
        self.assertEqual(installs, 1)
        self.assertEqual(read_json(folder / "journal.json")["phase"], "rolled-back")

        # Unrelated file change outside MiniHub001's own config.xml is still refused.
        info = engine.doc["actions"][0]["info"]
        drifted = copy.deepcopy(partial_state)
        drifted["files"]["/opt/etc/parseinfo.sh"] = sha(b"tampered")
        with self.assertRaisesRegex(Refused, "Unrelated files changed"):
            driver.failed_install_state(action, info, before_state, drifted)

        # Unsafe sentinels or missing key on own config.xml are refused; None (deleted) is accepted.
        for bad in ("SYMLINK", "UNREADABLE"):
            unsafe_cfg = copy.deepcopy(partial_state)
            unsafe_cfg["files"][pfx + "config.xml"] = bad
            with self.assertRaisesRegex(Refused, "unsafe or incomplete"):
                driver.failed_install_state(action, info, before_state, unsafe_cfg)
        missing_cfg = copy.deepcopy(partial_state)
        del missing_cfg["files"][pfx + "config.xml"]
        with self.assertRaisesRegex(Refused, "unsafe or incomplete"):
            driver.failed_install_state(action, info, before_state, missing_cfg)
        deleted_cfg = copy.deepcopy(partial_state)
        deleted_cfg["files"][pfx + "config.xml"] = None
        self.assertIsNone(driver.failed_install_state(action, info, before_state, deleted_cfg)["config"])

        # Another package's config.xml changing is still refused as unrelated.
        other_cfg = "/opt/usr/apps/MiniSave01/res/wgt/config.xml"
        b_other = copy.deepcopy(before_state); b_other["files"][other_cfg] = sha(b"saver-cfg")
        p_other = copy.deepcopy(partial_state); p_other["files"][other_cfg] = sha(b"saver-changed")
        with self.assertRaisesRegex(Refused, "Unrelated files changed"):
            driver.failed_install_state(action, info, b_other, p_other)

        # Config.xml changing while preparing recovery is detected via returned dict.
        first_obs = driver.failed_install_state(action, info, before_state, partial_state)
        changed_cfg = copy.deepcopy(partial_state)
        changed_cfg["files"][pfx + "config.xml"] = sha(b"drifted-mid-signing")
        second_obs = driver.failed_install_state(action, info, before_state, changed_cfg)
        self.assertNotEqual(first_obs, second_obs)


if __name__ == "__main__":
    unittest.main()
