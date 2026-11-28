"""Offline integration tests driving Driver operations over SshTransport."""

import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from tvsetup import operations, ssh_transport  # noqa: E402
from tvsetup.common import Refused, sha  # noqa: E402
from tvsetup.operations import Driver  # noqa: E402
from tvsetup.planner import Action  # noqa: E402

PROFILE = dict(
    id="qn90a", host="192.0.2.11", runtime="3.1.3", firmware="T-TEST-1.0",
    architecture="armv7l", model="M", platform="P",
    host_sha256="a" * 64, launcher_sha256="b" * 64,
)

# Local ssh stand-in: redirects TV-hardcoded stage/DB/tool paths into temp dirs.
# For `/bin/sh` runs (script on stdin), sed rewrites the script and preserves exit status.
# For upload commands (`cat >...`), sed rewrites only the command line so binary stdin stays exact.
FAKE_SSH = """#!/bin/sh
printf '%s\\n' "$*" >>"$FAKE_LOG"
for last; do :; done
export PATH="$FAKE_DIR/bin:$PATH"
if [ "$last" = "/bin/sh" ]; then
    sed \\
        -e "s|/opt/usr/home/owner/share/tmp/sdk_tools|$FAKE_STAGE|g" \\
        -e "s|/home/owner/share/tmp/sdk_tools|$FAKE_STAGE|g" \\
        -e "s|/opt/dbspace/\\.app-context\\.db|$FAKE_CONTEXT_DB|g" \\
        -e "s|/usr/bin/dotnet|$FAKE_DIR/bin/dotnet|g" \\
        -e "s|/usr/bin/pkgcmd|$FAKE_DIR/bin/pkgcmd|g" \\
        -e "s|^PATH=/usr/bin:/bin;|PATH=$FAKE_DIR/bin:/usr/bin:/bin;|" \\
        -e "s|^test ! -L /opt[a-z/]*$|true|" -e "s|^test -d /opt[a-z/]*$|true|" \\
        | /bin/sh
    exit $?
fi
cmd=$(printf '%s' "$last" | sed \\
    -e "s|/opt/usr/home/owner/share/tmp/sdk_tools|$FAKE_STAGE|g" \\
    -e "s|/home/owner/share/tmp/sdk_tools|$FAKE_STAGE|g")
exec /bin/sh -c "$cmd"
"""

FAKE_DOTNET = """#!/bin/sh
"$FAKE_PYTHON" - "$@" <<'PY'
import json, os, shutil, sys
args = sys.argv[1:]
with open(os.environ["FAKE_DOTNET_LOG"], "a") as f: f.write(json.dumps(args) + "\\n")
if args and os.path.exists(args[0]): shutil.copyfile(args[0], os.environ["FAKE_DOTNET_CAPTURED"])
PY
test ! -e "$FAKE_DIR/dotnet_fail" || exit 1
"""

FAKE_PKGCMD = """#!/bin/sh
"$FAKE_PYTHON" - "$@" <<'PY'
import json, os, shutil, stat, sys
args = sys.argv[1:]
with open(os.environ["FAKE_PKGCMD_LOG"], "a") as f: f.write(json.dumps(args) + "\\n")
if "-p" in args:
    stage = args[args.index("-p") + 1]
    shutil.copyfile(stage, os.environ["FAKE_PKGCMD_CAPTURED"])
    mode = stat.S_IMODE(os.stat(stage).st_mode)
    open(os.environ["FAKE_PKGCMD_MODE"], "w").write(f"{mode:o}\\n")
PY
test ! -e "$FAKE_DIR/pkgcmd_fail" || exit 1
printf 'install ok\\n'
"""

FAKE_CHSMACK = """#!/bin/sh
"$FAKE_PYTHON" - "$@" <<'PY'
import json, os, sys
with open(os.environ["FAKE_CHSMACK_LOG"], "a") as f: f.write(json.dumps(sys.argv[1:]) + "\\n")
PY
"""


class SshTransportEngineTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="ssh-engine-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.stage = self.dir / "stage"
        self.stage.mkdir()
        self.state = self.dir / "state"
        self.state.mkdir(mode=0o700)
        (self.state / "client_rsa").write_text("key")
        (self.state / "client_rsa").chmod(0o600)
        (self.state / "known_hosts").write_text("192.0.2.11 ssh-rsa AAAA\n")

        self.bin = self.dir / "bin"
        self.bin.mkdir()
        self._write_exec(self.dir / "ssh", FAKE_SSH)
        self._write_exec(self.bin / "id", "#!/bin/sh\necho 0\n")
        # The guarded install checks root ownership and an idle installer.
        self._write_exec(self.bin / "stat", "#!/bin/sh\necho 0:0\n")
        self._write_exec(self.bin / "ps", "#!/bin/sh\nexit 0\n")
        self._write_exec(self.bin / "sha256sum", '#!/bin/sh\nexec /usr/bin/shasum -a 256 "$@"\n')
        self._write_exec(self.bin / "dotnet", FAKE_DOTNET)
        self._write_exec(self.bin / "pkgcmd", FAKE_PKGCMD)
        self._write_exec(self.bin / "chsmack", FAKE_CHSMACK)

        self.context_db = self.dir / "context.db"
        env = dict(
            FAKE_DIR=str(self.dir), FAKE_LOG=str(self.dir / "ssh.log"),
            FAKE_STAGE=str(self.stage), FAKE_CONTEXT_DB=str(self.context_db),
            FAKE_PYTHON=sys.executable,
            FAKE_DOTNET_LOG=str(self.dir / "dotnet.jsonl"),
            FAKE_DOTNET_CAPTURED=str(self.dir / "dotnet.captured"),
            FAKE_PKGCMD_LOG=str(self.dir / "pkgcmd.jsonl"),
            FAKE_PKGCMD_CAPTURED=str(self.dir / "pkgcmd.captured"),
            FAKE_PKGCMD_MODE=str(self.dir / "pkgcmd.mode"),
            FAKE_CHSMACK_LOG=str(self.dir / "chsmack.jsonl"),
        )
        self.enterContext(patch.dict(os.environ, env))
        self.enterContext(patch.object(ssh_transport.SshTransport, "program", str(self.dir / "ssh")))
        self.enterContext(patch.object(ssh_transport, "identity_probe_script", lambda: "true\n"))
        self.enterContext(patch.object(ssh_transport, "compare_identity_probe", lambda p, o: []))
        self.enterContext(patch.object(ssh_transport, "managed_guard", lambda p: "GUARD=1\n"))
        self.enterContext(patch.object(operations, "managed_guard", lambda p: "GUARD=1\n"))

        self.tv = ssh_transport.SshTransport(PROFILE, self.dir / "evidence", self.state)
        self.folder = self.dir / "run-1"
        self.folder.mkdir()
        self.control_bytes = b"MZ\x00fake-control-dll-bytes\xff"
        self.control_file = self.dir / "Control.dll"
        self.control_file.write_bytes(self.control_bytes)

    def _write_exec(self, path, content):
        path.write_text(content)
        path.chmod(0o755)

    def _make_driver(self):
        # Construct via __new__ to avoid Builder SDK setup; populate only attributes used under test.
        driver = Driver.__new__(Driver)
        driver.tv, driver.profile, driver.choices, driver.folder = self.tv, PROFILE, {}, self.folder
        driver.remote = "/opt/minimal-tv-setup/" + self.folder.name
        driver.control = self.control_file
        driver.shared = None
        driver.builder = SimpleNamespace(cli=str(self.dir / "nonexistent-tizen-cli"))
        driver.prepare_control = lambda: None
        return driver

    def _jsonl(self, name):
        path = self.dir / name
        return [json.loads(line) for line in path.read_text().splitlines() if line] if path.exists() else []

    def test_control_call_reload_pushes_invokes_dotnet_and_cleans_stage(self):
        driver = self._make_driver()
        with patch("time.sleep") as mock_sleep:
            driver.control_call("reload", root=True)
        mock_sleep.assert_called_once_with(6)
        calls = self._jsonl("dotnet.jsonl")
        self.assertEqual(len(calls), 1)
        self.assertRegex(calls[0][0], "^" + str(self.stage) + "/tv-setup-run-1-[0-9a-f]{32}-control[.]dll$")
        self.assertEqual(calls[0][1:], ["reload", PROFILE["id"]])
        self.assertEqual((self.dir / "dotnet.captured").read_bytes(), self.control_bytes)
        self.assertEqual(list(self.stage.iterdir()), [])

    def test_control_call_twice_in_same_run_succeeds(self):
        driver = self._make_driver()
        with patch("time.sleep"):
            driver.control_call("reload", root=True)
            driver.control_call("reload", root=True)
        calls = self._jsonl("dotnet.jsonl")
        self.assertEqual(len(calls), 2)
        for call in calls:
            self.assertEqual(call[1:], ["reload", PROFILE["id"]])
        self.assertEqual(list(self.stage.iterdir()), [])

    def test_control_call_failure_raises_refused_and_cleans_stage(self):
        driver = self._make_driver()
        (self.dir / "dotnet_fail").touch()
        with patch("time.sleep") as mock_sleep:
            with self.assertRaises(Refused):
                driver.control_call("reload", root=True)
        mock_sleep.assert_not_called()
        self.assertEqual(len(self._jsonl("dotnet.jsonl")), 1)
        self.assertEqual(list(self.stage.iterdir()), [])

    def test_install_local_wgt_tpk_and_failure_cleanup(self):
        for suffix, kind, payload in (
            (".wgt", "wgt", b"PK\x03\x04wgt-bytes\x00\xfe"),
            (".tpk", "tpk", b"PK\x03\x04tpk-bytes\x00\xfd"),
        ):
            pkg = self.dir / ("app" + suffix)
            pkg.write_bytes(payload)
            self.assertEqual(self.tv.install_local(pkg), "TVSETUP_INSTALL_START\ninstall ok\n")
            call = self._jsonl("pkgcmd.jsonl")[-1]
            self.assertEqual(call[:4], ["-i", "-t", kind, "-p"])
            self.assertTrue(call[4].startswith(str(self.stage) + "/tv-setup-ssh-"))
            self.assertTrue(call[4].endswith(suffix))
            self.assertEqual(call[5:], ["-q", "-G"])
            self.assertEqual((self.dir / "pkgcmd.captured").read_bytes(), payload)
            self.assertEqual((self.dir / "pkgcmd.mode").read_text().strip(), "444")
            self.assertEqual(self._jsonl("chsmack.jsonl")[-1][:2], ["-a", "User"])
            self.assertEqual(list(self.stage.iterdir()), [])

        (self.dir / "pkgcmd_fail").touch()
        with self.assertRaises(Refused):
            self.tv.install_local(self.dir / "app.wgt")
        self.assertEqual(list(self.stage.iterdir()), [])

    def test_driver_install_dispatches_to_ssh_install_local(self):
        driver = self._make_driver()
        self.assertFalse(Path(driver.builder.cli).exists())
        pkg = self.dir / "hub.wgt"
        payload = b"PK\x03\x04driver-wgt"
        pkg.write_bytes(payload)
        self.assertEqual(driver.install(pkg), "TVSETUP_INSTALL_START\ninstall ok\n")
        calls = self._jsonl("pkgcmd.jsonl")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][:3], ["-i", "-t", "wgt"])
        self.assertEqual(calls[0][5:], ["-q", "-G"])
        self.assertEqual((self.dir / "pkgcmd.captured").read_bytes(), payload)
        self.assertEqual(list(self.stage.iterdir()), [])

    def test_execute_routes_updates_context_db_and_reloads(self):
        before = [["com.samsung.tv.csfs", "XF86Home", "0", "0", None, "old", None, None]]
        after = [["com.samsung.tv.csfs", "XF86Home", "0", "1", None, "MiniHub001.Hub", None, None]]
        with sqlite3.connect(self.context_db) as db:
            db.execute(
                "CREATE TABLE key_filter (appid TEXT, key TEXT, longpress TEXT, "
                "override TEXT, on_selector TEXT, request TEXT, target_selector TEXT, args TEXT)"
            )
            db.execute("INSERT INTO key_filter VALUES (?,?,?,?,?,?,?,?)", before[0])
        action = Action("001-routes", "home", "routes", before, after, dict(table="key_filter", scope="home"))
        driver = self._make_driver()
        with patch("time.sleep"):
            driver.execute(action, {}, {"key_filter": before})
        with sqlite3.connect(self.context_db) as db:
            rows = [list(r) for r in db.execute("SELECT * FROM key_filter").fetchall()]
        self.assertEqual(rows, after)
        self.assertEqual(len(self._jsonl("dotnet.jsonl")), 1)
        self.assertEqual(list(self.stage.iterdir()), [])

    def test_execute_package_installs_via_ssh_and_writes_install_log(self):
        pkg = self.dir / "MiniHub001.wgt"
        payload = b"PK\x03\x04minihub-package"
        pkg.write_bytes(payload)
        after = {"/opt/usr/apps/MiniHub001/res/wgt/index.html": "c" * 64}
        action = Action("002-pkg", "hub", "package", None, after, dict(package="MiniHub001"))
        info = dict(artifact=str(pkg), sha256=sha(payload))
        driver = self._make_driver()
        with patch.object(operations, "verify_package", return_value=({}, "1.0.0")):
            driver.execute(action, info, dict(packages=[], files={k: None for k in after}))
        self.assertEqual((self.folder / "002-pkg-install.log").read_text(), "TVSETUP_INSTALL_START\ninstall ok\n")
        self.assertEqual((self.dir / "pkgcmd.captured").read_bytes(), payload)
        self.assertEqual(list(self.stage.iterdir()), [])

    def test_install_local_managed_guard_failure_maps_structured_refusal_and_cleans_stage(self):
        pkg = self.dir / "app.wgt"
        pkg.write_bytes(b"PK\x03\x04wgt")
        with patch.object(ssh_transport, "managed_guard", lambda p: "set -eu\necho guard-failed >&2\nfalse\n"):
            self.tv.identity_diagnostics = []
            with self.assertRaisesRegex(Refused, "state changed since preflight") as ctx1:
                self.tv.install_local(pkg)
            self.assertEqual(self._jsonl("pkgcmd.jsonl"), [])
            self.assertEqual(list(self.stage.iterdir()), [])
            self.assertIn("guard-failed", ctx1.exception.output)

            self.tv.identity_diagnostics = [("dotnet_sha256", "a" * 64, "c" * 64)]
            with self.assertRaises(Refused) as ctx2:
                self.tv.install_local(pkg)
            self.assertEqual(ctx2.exception.code, "CR-ID-HASH")
            self.assertEqual(
                ctx2.exception.fields,
                [{"field": "dotnet_sha256", "expected": "a" * 64, "found": "c" * 64}],
            )
            self.assertIn("guard-failed", ctx2.exception.output)
            self.assertEqual(self._jsonl("pkgcmd.jsonl"), [])
            self.assertEqual(list(self.stage.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
