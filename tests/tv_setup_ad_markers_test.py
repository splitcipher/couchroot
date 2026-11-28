"""Tests for QN90A opt-in ad-markers integration into bin/tv-setup."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tvsetup import cli
from tvsetup import qn90a_markers as markers
from tvsetup.cli import verification
from tvsetup.common import Refused
from tvsetup.config import COMPONENTS, FIRST_RUN_COMPONENTS, profile, resolve, selected
from tvsetup.engine import Engine
from tvsetup.operations import Driver
from tvsetup.planner import Action, plan


def _qn90a_state(marker_hashes=None, unit_overrides=None, unit_states=None):
    files = {}
    for fam, spec in markers.FAMILIES.items():
        for unit_path, digest in spec["units"].items():
            files[unit_path] = (unit_overrides or {}).get(unit_path, digest)
        files[spec["marker"]] = (marker_hashes or {}).get(fam)
    return {
        "device": "qn90a",
        "boot": "boot-1",
        "uptime": 65.0,
        "files": files,
        "packages": [
            ["MiniHub001", "MiniHub001.Hub", "wgt", "0.5.6", "true", "false", "false", "false"],
        ],
        "apps": [],
        "dependencies": [],
        "catalog": [],
        "key_filter": [],
        "task_filter": [],
        "managed_app": [],
        "home_operation": [],
        "settings": {},
        "preferences": None,
        "telemetry_status": "",
        "boot_status": "",
        "ad_marker_units": (
            {
                "adagent-service.service": {"active": "inactive", "sub": "dead", "condition": "no", "pid": "0"},
                "pisa-service.service": {"active": "inactive", "sub": "dead", "condition": "no", "pid": "0"},
                "canalysis-service.service": {"active": "inactive", "sub": "dead", "condition": "no", "pid": "0"},
            }
            if unit_states is None
            else unit_states
        ),
    }


class AdMarkersTvSetupTest(unittest.TestCase):
    def test_opt_in_off_by_default_and_refused_for_s90d_everywhere(self):
        self.assertNotIn("ad-markers", COMPONENTS)
        self.assertNotIn("ad-markers", FIRST_RUN_COMPONENTS)
        self.assertNotIn("ad-markers", selected(resolve("qn90a")))
        self.assertNotIn("ad-markers", selected(resolve("qn90a", first_run=True)))
        self.assertEqual(
            selected(resolve("qn90a", overrides={"components": ["ad-markers"]})),
            ["ad-markers"],
        )
        with self.assertRaisesRegex(Refused, "QN90A-only"):
            resolve("s90d", overrides={"components": ["ad-markers"]})

        # Defense in depth: planner & Driver refuse S90D even if called directly.
        s90d_p = profile("s90d")
        s90d_plan = plan(
            s90d_p,
            {"components": ["ad-markers"], "exclude": [], "keep": [], "remove": [], "telemetry_enabled": None, "endpoint": None, "artifacts": {}},
            _qn90a_state(),
        )
        self.assertEqual(s90d_plan.states["ad-markers"], "unsupported")
        self.assertEqual(s90d_plan.actions, [])

        action = Action(
            "001-ad-markers",
            "ad-markers",
            "marker",
            None,
            markers.marker_sha256("advertising"),
            {"family": "advertising", "path": markers.FAMILIES["advertising"]["marker"]},
        )
        with tempfile.TemporaryDirectory() as td:
            drv = Driver(object(), s90d_p, {}, Path(td))
            for fn in (
                lambda: drv.prepare(action),
                lambda: drv.backup(action, {}, {}),
                lambda: drv.execute(action, {}, _qn90a_state()),
                lambda: drv.rollback(action, {}, _qn90a_state(marker_hashes={"advertising": action.after})),
            ):
                with self.assertRaisesRegex(Refused, "QN90A-only"):
                    fn()

    def test_planner_missing_adopt_partial_and_guards(self):
        p = profile("qn90a")
        choices = resolve("qn90a", overrides={"components": ["ad-markers"]})

        # Absent markers -> 2 marker actions
        missing = plan(p, choices, _qn90a_state())
        self.assertEqual(missing.states["ad-markers"], "missing")
        self.assertEqual(missing.issues, [])
        self.assertEqual([a.kind for a in missing.actions], ["marker", "marker"])
        self.assertEqual(
            [a.options["family"] for a in missing.actions],
            ["advertising", "canalysis"],
        )

        # Already installed exact-hash markers -> adopted with 0 actions
        installed_hashes = {fam: markers.marker_sha256(fam) for fam in markers.FAMILIES}
        adopted = plan(p, choices, _qn90a_state(marker_hashes=installed_hashes))
        self.assertEqual(adopted.states["ad-markers"], "already correct")
        self.assertEqual(adopted.actions, [])
        self.assertEqual(adopted.issues, [])

        # Partial adoption (advertising pre-installed, canalysis absent) -> 1 action only
        partial = plan(
            p,
            choices,
            _qn90a_state(marker_hashes={"advertising": markers.marker_sha256("advertising"), "canalysis": None}),
        )
        self.assertEqual([a.options["family"] for a in partial.actions], ["canalysis"])

        # Foreign, symlink, or NON_REGULAR marker -> unsupported with 0 actions
        for bad_val in ("0" * 64, "SYMLINK", "NON_REGULAR", "UNREADABLE"):
            bad = plan(p, choices, _qn90a_state(marker_hashes={"advertising": bad_val, "canalysis": None}))
            self.assertEqual(bad.states["ad-markers"], "unsupported")
            self.assertEqual(bad.actions, [])

        # Unit file hash mismatch -> unsupported with 0 actions
        bad_unit = next(iter(markers.FAMILIES["advertising"]["units"]))
        tampered = plan(p, choices, _qn90a_state(unit_overrides={bad_unit: "f" * 64}))
        self.assertEqual(tampered.states["ad-markers"], "unsupported")
        self.assertEqual(tampered.actions, [])

        # Firmware mismatch -> unsupported with 0 actions
        wrong_fw = plan({**p, "firmware": "T-NKM2AKUC-9999.0"}, choices, _qn90a_state())
        self.assertEqual(wrong_fw.states["ad-markers"], "unsupported")
        self.assertEqual(wrong_fw.actions, [])

    def test_engine_apply_rollback_drift_reconcile_and_adopt(self):
        p = profile("qn90a")
        choices = resolve("qn90a", overrides={"components": ["ad-markers"]})
        live_markers = {"advertising": None, "canalysis": None}
        root_calls = []

        class FakeTransport:
            def snapshot(self, privileged=False):
                return _qn90a_state(marker_hashes=dict(live_markers))

            def root(self, script, **kwargs):
                root_calls.append(script)
                for fam, spec in markers.FAMILIES.items():
                    if "COUCHROOT_B64" in script and spec["marker"] in script:
                        live_markers[fam] = markers.marker_sha256(fam)
                    elif f"rm -f {spec['marker']}" in script:
                        live_markers[fam] = None
                return ""

        with tempfile.TemporaryDirectory() as td:
            state_dir = Path(td) / "state"
            state_dir.mkdir()
            tv = FakeTransport()

            # 1. Apply creates both markers via tv-setup engine
            run1 = state_dir / "runs/run1"
            driver1 = Driver(tv, p, choices, run1)
            eng1 = Engine(driver1, run1, "qn90a", choices, state_dir=state_dir)
            st0 = tv.snapshot(privileged=True)
            prop1 = plan(p, choices, st0)
            eng1.start(prop1, st0)
            eng1.finalize()
            self.assertEqual(eng1.doc["phase"], "complete")
            self.assertEqual(live_markers["advertising"], markers.marker_sha256("advertising"))
            self.assertEqual(live_markers["canalysis"], markers.marker_sha256("canalysis"))
            ledger = json.loads((state_dir / "qn90a-ledger.json").read_text())
            self.assertIn(markers.FAMILIES["advertising"]["marker"], ledger["files"])
            self.assertIn(markers.FAMILIES["canalysis"]["marker"], ledger["files"])

            # 2. Drift before rollback -> rollback refuses without deleting drifted marker
            live_markers["canalysis"] = "e" * 64
            with self.assertRaisesRegex(Refused, "drift"):
                eng1.rollback()
            self.assertEqual(live_markers["canalysis"], "e" * 64)

            # 3. Restore expected hash -> rollback removes both markers cleanly
            live_markers["canalysis"] = markers.marker_sha256("canalysis")
            eng1.rollback()
            self.assertEqual(eng1.doc["phase"], "rolled-back")
            self.assertEqual(live_markers, {"advertising": None, "canalysis": None})

            # 4. Fresh apply restores both markers
            run2 = state_dir / "runs/run2"
            driver2 = Driver(tv, p, choices, run2)
            eng2 = Engine(driver2, run2, "qn90a", choices, state_dir=state_dir)
            st1 = tv.snapshot(privileged=True)
            prop2 = plan(p, choices, st1)
            eng2.start(prop2, st1)
            eng2.finalize()
            self.assertEqual(live_markers["advertising"], markers.marker_sha256("advertising"))
            self.assertEqual(live_markers["canalysis"], markers.marker_sha256("canalysis"))

            # 5. Adopting already-installed markers performs ZERO root mutations
            root_calls.clear()
            run3 = state_dir / "runs/run3"
            driver3 = Driver(tv, p, choices, run3)
            eng3 = Engine(driver3, run3, "qn90a", choices, state_dir=state_dir)
            st2 = tv.snapshot(privileged=True)
            prop3 = plan(p, choices, st2)
            self.assertEqual(prop3.actions, [])
            eng3.start(prop3, st2)
            eng3.finalize()
            self.assertEqual(root_calls, [])

            # 6. Reconcile handles uncertain marker action cleanly
            live_markers["canalysis"] = None
            run4 = state_dir / "runs/run4"
            driver4 = Driver(tv, p, choices, run4)
            eng4 = Engine(driver4, run4, "qn90a", choices, state_dir=state_dir)
            st3 = tv.snapshot(privileged=True)
            eng4.prepare(plan(p, choices, st3), st3)
            eng4.doc["phase"] = "partial"
            eng4.doc["actions"][0]["phase"] = "uncertain"
            eng4.doc["actions"][0]["before_state"] = st3
            eng4.save()
            # Unchanged without retry_unchanged -> Refused
            with self.assertRaisesRegex(Refused, "uncertain"):
                eng4.reconcile(retry_unchanged=False)
            # Observed after -> reconciled as applied
            live_markers["canalysis"] = markers.marker_sha256("canalysis")
            eng4.reconcile(retry_unchanged=False)
            self.assertEqual(eng4.doc["actions"][0]["phase"], "applied")

    def test_verification_status_and_failure_terms(self):
        p = profile("qn90a")
        installed_hashes = {fam: markers.marker_sha256(fam) for fam in markers.FAMILIES}
        st_excluded = _qn90a_state(marker_hashes=installed_hashes)
        # Not reported when unselected
        self.assertNotIn("ad-markers", verification(p, st_excluded, components=["startup"]))

        fail_terms = ("not established", "not observed", "not verified", "unavailable")
        # Excluded -> passes (no fail term)
        v_ok = verification(p, st_excluded, components=["ad-markers"])
        self.assertIn("excluded", v_ok["ad-markers"])
        self.assertFalse(any(t in v_ok["ad-markers"] for t in fail_terms))

        # Installed but still running (before reboot) -> fails with "not established"
        st_pre_reboot = _qn90a_state(
            marker_hashes=installed_hashes,
            unit_states={
                "adagent-service.service": {"active": "active", "sub": "running", "condition": "yes", "pid": "662"},
                "pisa-service.service": {"active": "active", "sub": "running", "condition": "yes", "pid": "2419"},
                "canalysis-service.service": {"active": "active", "sub": "running", "condition": "yes", "pid": "2383"},
            },
        )
        v_pre = verification(p, st_pre_reboot, components=["ad-markers"])
        self.assertIn("not established", v_pre["ad-markers"])
        self.assertIn("reboot required", v_pre["ad-markers"])

        # Missing/empty unit probe -> fails with "unavailable"
        st_unavail = _qn90a_state(marker_hashes=installed_hashes, unit_states={})
        v_unavail = verification(p, st_unavail, components=["ad-markers"])
        self.assertIn("unavailable", v_unavail["ad-markers"])

        # Absent markers -> fails with "not established"
        v_missing = verification(p, _qn90a_state(), components=["ad-markers"])
        self.assertIn("not established", v_missing["ad-markers"])

    def test_standalone_module_refuses_split_brain_mutations(self):
        with self.assertRaises(SystemExit):
            markers.main(["apply", "--family", "advertising"])
        with self.assertRaises(SystemExit):
            markers.main(["remove", "--family", "advertising"])


if __name__ == "__main__":
    unittest.main()
