"""Offline behavioral tests for QN90A vendor ConditionPathExists marker control."""

import contextlib
import hashlib
import io
import json
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

from tvsetup import early_hook as hook
from tvsetup import qn90a_markers as markers
from tvsetup.common import Refused


def sha(data):
    return hashlib.sha256(data).hexdigest()


class Qn90aMarkersTest(unittest.TestCase):
    def setUp(self):
        # Resolve so ancestor symlink checks pass on macOS (/var -> /private/var).
        self.tmp = Path(tempfile.mkdtemp(prefix="qn90a-markers-test-")).resolve()
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(self.tmp)], check=False))
        self.root = self.tmp / "fs"
        self.marker_dir = self.root / "opt/usr/share/systemd/system"
        self.unit_dir = self.root / "usr/lib/systemd/system"
        self.etc = self.root / "etc"
        self.marker_dir.mkdir(parents=True)
        self.unit_dir.mkdir(parents=True)
        self.etc.mkdir(parents=True)
        (self.etc / "prd_info.ini").write_text(
            "Model=T-NKM2AKUC;\nVersion=" + markers.FIRMWARE + ";\n"
        )
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.call_log = self.tmp / "calls.log"
        for tool in ("chsmack", "chown", "sync"):
            p = self.bin / tool
            p.write_text(
                f"#!/bin/sh\nprintf '%s %s\\n' {tool} \"$*\" >> {self.call_log}\nexit 0\n"
            )
            p.chmod(0o755)
        # Stub systemctl for behavioral status_script tests.
        sc = self.bin / "systemctl"
        sc.write_text("#!/bin/sh\nprintf 'inactive\\ndead\\nno\\n0\\n'\n")
        sc.chmod(0o755)
        # Portable stat -c '%a:%u:%g' shim with optional fake uid/gid override.
        stat_bin = self.bin / "stat"
        stat_bin.write_text(
            "#!/bin/sh\n"
            "if [ \"$1\" = '-c' ] && [ \"$2\" = '%a:%u:%g' ]; then\n"
            "  python3 -c 'import os,stat,sys; s=os.lstat(sys.argv[1]); "
            "ug=os.environ.get(\"FAKE_UG\",\"0:0\"); "
            "print(f\"{stat.S_IMODE(s.st_mode):o}:{ug}\")' \"$3\"\n"
            "  exit $?\n"
            "fi\n"
            "exec /usr/bin/stat \"$@\"\n"
        )
        stat_bin.chmod(0o755)
        self.unit_hashes = {}
        for fam, spec in markers.FAMILIES.items():
            for unit_path in spec["units"]:
                name = Path(unit_path).name
                body = (
                    f"[Unit]\nDescription={name}\n"
                    f"ConditionPathExists=!{spec['marker']}\n"
                ).encode()
                (self.unit_dir / name).write_bytes(body)
                self.unit_hashes[str(self.unit_dir / name)] = sha(body)

    def _run(self, script, extra_env=None, cwd=None):
        env = dict(os.environ)
        env["PATH"] = str(self.bin) + ":" + env.get("PATH", "")
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            ["/bin/sh"], input=script, text=True, capture_output=True, env=env, cwd=cwd
        )

    def _paths(self, family):
        spec = markers.FAMILIES[family]
        marker_name = Path(spec["marker"]).name
        unit_map = {
            str(self.unit_dir / Path(u).name): self.unit_hashes[
                str(self.unit_dir / Path(u).name)
            ]
            for u in spec["units"]
        }
        return dict(
            prd_info=str(self.etc / "prd_info.ini"),
            marker_dir=str(self.marker_dir),
            marker=str(self.marker_dir / marker_name),
            units=unit_map,
        )

    def test_apply_and_exact_hash_remove_round_trip(self):
        for family in ("advertising", "canalysis"):
            with self.subTest(family=family):
                paths = self._paths(family)
                marker_path = Path(paths["marker"])
                self.assertFalse(marker_path.exists())

                res = self._run(markers.apply_script(family, paths=paths))
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertTrue(marker_path.is_file())
                self.assertFalse(marker_path.is_symlink())
                expected = markers.marker_content(family).encode()
                self.assertEqual(marker_path.read_bytes(), expected)
                self.assertEqual(stat.S_IMODE(marker_path.stat().st_mode), 0o644)
                calls = self.call_log.read_text()
                self.assertIn("chown root:root ", calls)
                self.assertIn("chsmack -a _ ", calls)

                # Idempotent re-apply succeeds when exact owned bytes, mode & owner match.
                res2 = self._run(markers.apply_script(family, paths=paths))
                self.assertEqual(res2.returncode, 0, res2.stderr)

                # Wrong mode or owner on existing marker must refuse idempotent re-apply.
                marker_path.chmod(0o600)
                self.assertNotEqual(self._run(markers.apply_script(family, paths=paths)).returncode, 0)
                marker_path.chmod(0o644)
                self.assertNotEqual(
                    self._run(markers.apply_script(family, paths=paths), extra_env={"FAKE_UG": "5001:100"}).returncode,
                    0,
                )

                # Exact-hash inverse removes our owned marker cleanly.
                rem = self._run(markers.remove_script(family, paths=paths))
                self.assertEqual(rem.returncode, 0, rem.stderr)
                self.assertFalse(marker_path.exists())

                # Idempotent re-remove succeeds when already absent.
                rem2 = self._run(markers.remove_script(family, paths=paths))
                self.assertEqual(rem2.returncode, 0, rem2.stderr)

    def test_apply_and_remove_refuse_foreign_marker_file(self):
        paths = self._paths("advertising")
        marker_path = Path(paths["marker"])
        marker_path.write_text("foreign-owned-content\n")

        self.assertNotEqual(self._run(markers.apply_script("advertising", paths=paths)).returncode, 0)
        self.assertEqual(marker_path.read_text(), "foreign-owned-content\n")
        self.assertNotEqual(self._run(markers.remove_script("advertising", paths=paths)).returncode, 0)
        self.assertEqual(marker_path.read_text(), "foreign-owned-content\n")

    def test_apply_and_remove_refuse_unit_mismatch_and_firmware_regex_dot(self):
        paths = self._paths("advertising")
        second_unit = Path(sorted(paths["units"])[1])
        orig_bytes = second_unit.read_bytes()
        second_unit.write_text("[Unit]\nDescription=tampered\n")
        self.assertNotEqual(self._run(markers.apply_script("advertising", paths=paths)).returncode, 0)
        self.assertNotEqual(self._run(markers.remove_script("advertising", paths=paths)).returncode, 0)
        second_unit.write_bytes(orig_bytes)

        # Regex wildcard '.' in firmware (2310X0 must NOT match 2310.0).
        (self.etc / "prd_info.ini").write_text(
            "Version=" + markers.FIRMWARE.replace(".", "X") + ";\n"
        )
        self.assertNotEqual(self._run(markers.apply_script("advertising", paths=paths)).returncode, 0)
        self.assertNotEqual(self._run(markers.remove_script("advertising", paths=paths)).returncode, 0)

    def test_symlinks_non_regular_files_and_mid_write_cleanup(self):
        paths = self._paths("advertising")
        # 1. Dangling symlink at marker
        Path(paths["marker"]).symlink_to(self.tmp / "nonexistent")
        self.assertNotEqual(self._run(markers.apply_script("advertising", paths=paths)).returncode, 0)
        self.assertNotEqual(self._run(markers.remove_script("advertising", paths=paths)).returncode, 0)
        Path(paths["marker"]).unlink()

        # 2. Live symlink pointing to valid owned-content file must still be refused
        owned_copy = self.tmp / "owned-copy"
        owned_copy.write_text(markers.marker_content("advertising"))
        Path(paths["marker"]).symlink_to(owned_copy)
        self.assertNotEqual(self._run(markers.apply_script("advertising", paths=paths)).returncode, 0)
        self.assertNotEqual(self._run(markers.remove_script("advertising", paths=paths)).returncode, 0)
        self.assertTrue(owned_copy.exists())
        Path(paths["marker"]).unlink()

        # 3. Directory at marker
        Path(paths["marker"]).mkdir()
        self.assertNotEqual(self._run(markers.apply_script("advertising", paths=paths)).returncode, 0)
        self.assertNotEqual(self._run(markers.remove_script("advertising", paths=paths)).returncode, 0)
        Path(paths["marker"]).rmdir()

        # 4. Ancestor directory symlink must fail closed
        sym_parent = self.tmp / "sym_opt"
        sym_parent.symlink_to(self.root / "opt")
        bad_paths = dict(paths)
        bad_paths["marker_dir"] = str(sym_parent / "usr/share/systemd/system")
        bad_paths["marker"] = bad_paths["marker_dir"] + "/pisa-service"
        self.assertNotEqual(self._run(markers.apply_script("advertising", paths=bad_paths)).returncode, 0)
        self.assertNotEqual(self._run(markers.remove_script("advertising", paths=bad_paths)).returncode, 0)

        # 5. Pre-existing staging file blocks apply cleanly
        staging = Path(paths["marker"] + ".couchroot-new")
        staging.write_text("leftover")
        self.assertNotEqual(self._run(markers.apply_script("advertising", paths=paths)).returncode, 0)
        staging.unlink()

        # 6. Mid-write failure (chsmack fails) cleans up staging file so retry works
        (self.bin / "chsmack").write_text("#!/bin/sh\nexit 1\n")
        (self.bin / "chsmack").chmod(0o755)
        self.assertNotEqual(self._run(markers.apply_script("advertising", paths=paths)).returncode, 0)
        self.assertFalse(Path(paths["marker"]).exists())
        self.assertFalse(staging.exists())
        (self.bin / "chsmack").write_text("#!/bin/sh\nexit 0\n")
        (self.bin / "chsmack").chmod(0o755)
        res2 = self._run(markers.apply_script("advertising", paths=paths))
        self.assertEqual(res2.returncode, 0, res2.stderr)

    def test_publish_file_exclusive_metacharacters_and_existing_directories(self):
        # Spaces and shell metacharacters in path must NOT execute injected commands,
        # including when EXIT trap fires on mid-write failure!
        pwn = self.tmp / "pwned"
        weird_dir = self.tmp / "dir with spaces"
        weird_dir.mkdir()
        weird = weird_dir / "a;touch pwned;#"

        # 1. Trigger EXIT trap via failing chsmack -> staging cleaned, no injection.
        (self.bin / "chsmack").write_text("#!/bin/sh\nexit 1\n")
        (self.bin / "chsmack").chmod(0o755)
        res_fail = self._run(
            "set -eu\n" + hook.publish_file(str(weird), "hello\n", mode="644", exclusive=True),
            cwd=self.tmp,
        )
        self.assertNotEqual(res_fail.returncode, 0)
        self.assertFalse(pwn.exists())
        self.assertFalse(weird.exists())
        self.assertFalse(Path(str(weird) + ".couchroot-new").exists())

        # 2. Restore chsmack -> succeeds cleanly with no injection.
        (self.bin / "chsmack").write_text("#!/bin/sh\nexit 0\n")
        (self.bin / "chsmack").chmod(0o755)
        res = self._run(
            "set -eu\n" + hook.publish_file(str(weird), "hello\n", mode="644", exclusive=True),
            cwd=self.tmp,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertFalse(pwn.exists())
        self.assertEqual(weird.read_text(), "hello\n")

        # 3. exclusive=True against an existing directory or symlink-to-directory must fail
        # and leave ZERO files inside the directory.
        target_dir = self.tmp / "existing_dir"
        target_dir.mkdir()
        res_dir = self._run("set -eu\n" + hook.publish_file(str(target_dir), "x\n", mode="644", exclusive=True))
        self.assertNotEqual(res_dir.returncode, 0)
        self.assertEqual(list(target_dir.iterdir()), [])

        sym_dir = self.tmp / "sym_to_dir"
        sym_dir.symlink_to(target_dir)
        res_sym = self._run("set -eu\n" + hook.publish_file(str(sym_dir), "x\n", mode="644", exclusive=True))
        self.assertNotEqual(res_sym.returncode, 0)
        self.assertEqual(list(target_dir.iterdir()), [])

    def test_ad_marker_units_probe_and_parser(self):
        probe = markers.ad_marker_units_probe()
        self.assertIn("adagent-service.service", probe)
        self.assertIn("pisa-service.service", probe)
        self.assertIn("canalysis-service.service", probe)
        sample = (
            "UNIT:adagent-service.service\n"
            "MainPID=0\nActiveState=inactive\nSubState=dead\nConditionResult=no\n"
            "UNIT:pisa-service.service\n"
            "MainPID=2419\nActiveState=active\nSubState=running\nConditionResult=yes\n"
            "UNIT:canalysis-service.service\n"
            "MainPID=0\nActiveState=inactive\nSubState=dead\nConditionResult=no\n"
        )
        parsed = markers.parse_ad_marker_units(sample)
        self.assertEqual(
            parsed["adagent-service.service"],
            {"pid": "0", "active": "inactive", "sub": "dead", "condition": "no"},
        )
        self.assertEqual(parsed["pisa-service.service"]["pid"], "2419")
        self.assertEqual(parsed["canalysis-service.service"]["condition"], "no")

    def test_early_hook_digest_mode_and_path_validation(self):
        with self.assertRaises(ValueError):
            hook.expect("/opt/a", "*")
        with self.assertRaises(ValueError):
            hook.expect_any("/opt/a", [])
        with self.assertRaises(ValueError):
            hook.expect_any("/opt/a", ["*"])
        with self.assertRaises(ValueError):
            hook.publish_file("/opt/a", "x", mode="644; rm -rf /")
        with self.assertRaises(ValueError):
            hook.publish_file("/opt/a", "x", mode=0o644)
        for bad_path in ("relative/path", "/", "//opt/a", "/opt/a/", "/opt/../etc/passwd"):
            with self.assertRaises(ValueError):
                hook.publish_file(bad_path, "x")

    def test_status_script_behavioral_and_plan_doc(self):
        doc = markers.plan_doc(["advertising", "canalysis"])
        self.assertEqual(doc["firmware"], markers.FIRMWARE)
        self.assertEqual(set(doc["families"]), {"advertising", "canalysis"})
        p_adv = self._paths("advertising")
        res = self._run(markers.status_script("advertising", paths_by_family={"advertising": p_adv}))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("=== family=advertising ===", res.stdout)
        self.assertIn("marker=absent", res.stdout)
        self.assertIn("unit=adagent-service.service inactive,dead,no,0,", res.stdout)

        # Apply then verify status reports exact sha256
        self.assertEqual(self._run(markers.apply_script("advertising", paths=p_adv)).returncode, 0)
        res2 = self._run(markers.status_script("advertising", paths_by_family={"advertising": p_adv}))
        self.assertIn("marker=" + markers.marker_sha256("advertising"), res2.stdout)

    def test_main_cli_is_read_only_plan_and_status(self):
        state = self.tmp / "state"
        seen_cmds = []

        class FakeTV:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def root_reads(self, queries):
                seen_cmds.append(("reads", sorted(queries)))
                return {k: "ok" for k in queries}

        loader = lambda: {"firmware": markers.FIRMWARE}
        conn = lambda p, d: FakeTV()

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = markers.main(["status"], state_dir=state, connector=conn, profile_loader=loader)
        self.assertEqual(rc, 0)
        self.assertEqual(buf.getvalue().strip(), "ok")
        self.assertEqual(seen_cmds, [("reads", ["status"])])

        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(markers.main(["plan"]), 0)

        with self.assertRaisesRegex(Refused, "pinned"):
            markers.main(["status"], state_dir=state, connector=conn, profile_loader=lambda: {"firmware": "T-OTHER-1.0"})

    def test_unknown_family_and_path_traversal_refused(self):
        with self.assertRaises(Refused):
            markers.apply_script("voice")
        with self.assertRaises(Refused):
            markers.remove_script("smartthings")
        bad = self._paths("advertising")
        bad["marker"] = str(self.tmp / "elsewhere/pisa-service")
        with self.assertRaisesRegex(Refused, "direct child"):
            markers.apply_script("advertising", paths=bad)
        bad2 = self._paths("advertising")
        bad2["units"] = {}
        with self.assertRaisesRegex(Refused, "unit hash"):
            markers.apply_script("advertising", paths=bad2)


if __name__ == "__main__":
    unittest.main()
