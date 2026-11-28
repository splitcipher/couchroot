"""Cross-component arbitration tests: early launch worker vs dispatcher vs signed relay.

Proves that MiniHubBoot.Start is the sole Hub launch owner per boot and that
exactly one MiniHub001.Hub launch request is sent in every ordering, including
when the early worker declines, fails, races concurrently, or is disabled.
Local stand-in binaries only; no TV or network access.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from tvsetup import early_hook, qn90a_dispatch, qn90a_early  # noqa: E402

FAKE_BUXTON = """#!/bin/sh
[ "$1" = get ] || exit 2
base="$STORE/${2}__$(printf %s "$3" | tr / _)"
[ -f "$base.val" ] || exit 1
typ=String
[ -f "$base.type" ] && typ=$(cat "$base.type")
printf '[%s] %s = %s: %s\\n' "$2" "$3" "$typ" "$(cat "$base.val")"
"""

FAKE_SYSTEMD_RUN = """#!/bin/sh
# Stand-in for systemd-run: finds the command after options and executes it.
if [ -n "$FAIL_EARLY_SYSTEMD_RUN" ]; then
  echo "systemd-run refused" >&2
  exit 1
fi
while [ "$#" -gt 0 ]; do
  case "$1" in
    --no-block|--unit=*|--service-type=*|--setenv=*) shift ;;
    -p) shift 2 ;;
    *) break ;;
  esac
done
# Strip /usr/bin/ prefix so our fake app_launcher on PATH is invoked.
cmd="$1"; shift
case "$cmd" in /usr/bin/*) cmd=${cmd#/usr/bin/} ;; esac
exec "$cmd" "$@"
"""

FAKE_APP_LAUNCHER = """#!/bin/sh
# Stand-in for Tizen app_launcher + signed MiniHubBoot.Start single-claim relay.
if [ "$1" = "-r" ] && [ "$2" = "MiniHubBoot.Start" ]; then
  if [ -e "$RELAY_RUNNING" ]; then
    echo "result: running"
  else
    echo "result: not running"
  fi
  exit 0
fi
if [ "$1" = "-s" ]; then
  target="$2"
  printf '%s\\n' "$target" >>"$APP_LAUNCHER_LOG"
  if [ "$target" = "MiniHub001.Hub" ]; then
    # Direct Hub launch bypasses the relay claim!
    printf 'direct:%s\\n' "$*" >>"$HUB_LAUNCH_LOG"
    if [ -n "$HUB_SET_FG_IMMEDIATELY" ]; then
      printf 'MiniHub001.Hub' >"$STORE/memory__memory_appfw_current_fullscreen_appid.val"
    fi
    exit 0
  fi
  if [ "$target" = "MiniHubBoot.Start" ]; then
    if [ -n "$FAIL_RELAY_START" ]; then
      exit 1
    fi
    # Models MiniHubBoot.Start's exclusive /tmp/minimal-hub-boot/claimed + single send.
    if [ -e "$RELAY_RUNNING" ]; then
      exit 0
    fi
    mkdir -p "$RELAY_ROOT" 2>/dev/null || true
    # Atomic exclusive claim (mkdir lock models FileMode.CreateNew on claimed).
    if mkdir "$RELAY_ROOT/claimed" 2>/dev/null; then
      if [ -n "$RELAY_HOLD_RUNNING" ]; then
        : >"$RELAY_RUNNING"
      fi
      fg=""
      [ -f "$STORE/memory__memory_appfw_current_fullscreen_appid.val" ] && \
        fg=$(cat "$STORE/memory__memory_appfw_current_fullscreen_appid.val")
      if [ "$fg" != "MiniHub001.Hub" ]; then
        printf 'relay:MiniHub001.Hub\\n' >>"$HUB_LAUNCH_LOG"
        if [ -n "$RELAY_SET_FG" ]; then
          printf 'MiniHub001.Hub' >"$STORE/memory__memory_appfw_current_fullscreen_appid.val"
        fi
      fi
    fi
    exit 0
  fi
fi
exit 2
"""

FAKE_UNAME = """#!/bin/sh
if [ "$1" = "-m" ]; then echo armv7l; else /usr/bin/uname "$@"; fi
"""


class LaunchArbitrationTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='qn90a-arb-'))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.store = self.dir / 'store'
        self.markers = self.dir / 'markers'
        self.run_dir = self.dir / 'run'
        self.bin_dir = self.dir / 'bin'
        for d in (self.store, self.markers, self.run_dir, self.bin_dir):
            d.mkdir()
        (self.run_dir / 'user' / '5001').mkdir(parents=True)
        (self.markers / 'init_mode_background').touch()
        (self.markers / 'amd_ready').touch()
        (self.run_dir / '.wm_ready').touch()

        self.identity = self.dir / 'prd_info.ini'
        self.identity.write_text('Model=T-NKM2AKUC;\nVersion=T-NKM2AKUC-2310.0;\n')
        self.boot_id = self.dir / 'boot_id'
        self.boot_id.write_text('00000000-0000-4000-8000-000000000011\n')
        self.uptime = self.dir / 'uptime'
        self.uptime.write_text('4.39 0.00\n')

        for name, body in (
            ('buxton2ctl', FAKE_BUXTON),
            ('systemd-run', FAKE_SYSTEMD_RUN),
            ('app_launcher', FAKE_APP_LAUNCHER),
            ('uname', FAKE_UNAME),
            ('sleep', '#!/bin/sh\nexit 0\n'),
        ):
            p = self.bin_dir / name
            p.write_text(body)
            p.chmod(0o755)

        self.set_setting('system', 'db/was/isp_app_id', 'MiniHub001.Hub')
        self.set_setting('memory', 'memory/appfw/current_fullscreen_appid', '')
        self.set_setting('memory', 'memory/pm/state', '1', typ='Int32')

        self.launch_log = self.dir / 'early-launch'
        self.dispatch_log = self.dir / 'dispatch-log'
        self.hub_launches = self.dir / 'hub_launches.log'
        self.app_launcher_log = self.dir / 'app_launcher.log'
        self.relay_root = self.markers / 'minimal-hub-boot'
        self.relay_running = self.dir / 'relay.running'

        self.early_script = self.dir / 'launch.sh'
        self.early_script.write_text(qn90a_early.render_launch(dict(
            path=str(self.bin_dir) + ':/usr/bin:/bin',
            log=self.launch_log,
            markers=self.markers,
            run=self.run_dir,
            uptime=self.uptime,
            deadline='40',
        )))
        self.dispatch_script = self.dir / 'dispatch.sh'
        self.dispatch_script.write_text(qn90a_dispatch.render_dispatch(dict(
            identity=self.identity,
            boot=self.boot_id,
            uptime=self.uptime,
            session=self.run_dir / 'user' / '5001',
            logdir=self.dispatch_log,
        )))

    def set_setting(self, layer, key, value, typ='String'):
        base = self.store / f"{layer}__{key.replace('/', '_')}"
        base.with_suffix('.val').write_text(value)
        base.with_suffix('.type').write_text(typ)

    def env(self, **extra):
        out = dict(
            os.environ,
            PATH=str(self.bin_dir) + ':/usr/bin:/bin',
            STORE=str(self.store),
            HUB_LAUNCH_LOG=str(self.hub_launches),
            APP_LAUNCHER_LOG=str(self.app_launcher_log),
            RELAY_ROOT=str(self.relay_root),
            RELAY_RUNNING=str(self.relay_running),
        )
        out.update(extra)
        return out

    def run_early(self, mode='boot', **extra):
        with self.early_script.open() as fh:
            return subprocess.run(
                ['/bin/sh', '-s', mode],
                stdin=fh,
                env=self.env(**extra),
                capture_output=True, text=True, timeout=15,
            )

    def run_welcome_rule(self, **extra):
        return subprocess.run(
            [str(self.bin_dir / 'app_launcher'), '-s', 'MiniHubBoot.Start'],
            env=self.env(**extra),
            capture_output=True, text=True, timeout=15,
        )

    def run_dispatch(self, **extra):
        # Dispatch script uses hardcoded PATH=/usr/bin:/bin; inject bin_dir via wrapper.
        patched = self.dispatch_script.read_text().replace(
            'PATH=/usr/bin:/bin',
            f'PATH={self.bin_dir}:/usr/bin:/bin',
            1,
        )
        return subprocess.run(
            ['/bin/sh'],
            input=patched,
            env=self.env(**extra),
            capture_output=True, text=True, timeout=15,
        )

    def hub_launch_lines(self):
        if not self.hub_launches.exists():
            return []
        return [l for l in self.hub_launches.read_text().splitlines() if l.strip()]

    def test_early_worker_then_dispatcher_while_hub_starting_sends_one_hub_launch(self):
        # Reproduces the 2026-11-28 duplicate-launch bug: Hub process is starting so
        # current_fullscreen_appid is still empty when dispatch.sh runs at ~12 s.
        self.assertEqual(self.run_early().returncode, 0)
        self.uptime.write_text('11.87 0.00\n')
        self.assertEqual(self.run_dispatch().returncode, 0)
        self.assertEqual(self.hub_launch_lines(), ['relay:MiniHub001.Hub'])

    def test_early_worker_while_relay_still_running_causes_dispatcher_to_skip(self):
        self.assertEqual(self.run_early(RELAY_HOLD_RUNNING='1').returncode, 0)
        self.uptime.write_text('11.87 0.00\n')
        self.assertEqual(self.run_dispatch().returncode, 0)
        self.assertEqual(self.hub_launch_lines(), ['relay:MiniHub001.Hub'])
        self.assertIn('event=already-running', (self.dispatch_log / 'dispatch.log').read_text())

    def test_dispatcher_first_then_early_worker_sends_one_hub_launch(self):
        self.uptime.write_text('11.87 0.00\n')
        self.assertEqual(self.run_dispatch().returncode, 0)
        self.assertEqual(self.run_early().returncode, 0)
        self.assertEqual(self.hub_launch_lines(), ['relay:MiniHub001.Hub'])
        self.assertIn('skipped relay-claimed', (self.launch_log / 'log').read_text())

    def test_concurrent_early_worker_dispatcher_and_welcome_rule_send_one_hub_launch(self):
        barrier = threading.Barrier(3)
        results = []

        def run_with_barrier(fn):
            barrier.wait()
            results.append(fn().returncode)

        threads = [
            threading.Thread(target=run_with_barrier, args=(self.run_early,)),
            threading.Thread(target=run_with_barrier, args=(self.run_dispatch,)),
            threading.Thread(target=run_with_barrier, args=(self.run_welcome_rule,)),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(results, [0, 0, 0])
        self.assertEqual(self.hub_launch_lines(), ['relay:MiniHub001.Hub'])
        # Confirm none of the three paths ever directly called app_launcher -s MiniHub001.Hub.
        targets = [l.strip() for l in self.app_launcher_log.read_text().splitlines() if l.strip()]
        self.assertTrue(all(t == 'MiniHubBoot.Start' for t in targets), targets)

    def test_early_worker_declines_and_dispatcher_falls_back_once(self):
        cases = (
            ('normal-mode', lambda: ((self.markers / 'init_mode_background').unlink(), (self.markers / 'init_mode_normal').touch()), 'skipped normal-mode'),
            ('tv-viewer-fg', lambda: self.set_setting('memory', 'memory/appfw/current_fullscreen_appid', 'org.tizen.tv-viewer'), 'skipped foreground-org.tizen.tv-viewer'),
            ('display-off', lambda: self.set_setting('memory', 'memory/pm/state', '4', typ='Int32'), 'skipped display-4'),
            ('deadline', lambda: self.uptime.write_text('45.00 0.00\n'), 'deadline before-submit'),
        )
        for name, mutate, expected in cases:
            with self.subTest(case=name):
                shutil.rmtree(self.launch_log, True)
                shutil.rmtree(self.dispatch_log, True)
                shutil.rmtree(self.relay_root, True)
                self.hub_launches.unlink(missing_ok=True)
                (self.markers / 'init_mode_normal').unlink(missing_ok=True)
                (self.markers / 'init_mode_background').touch()
                self.set_setting('memory', 'memory/appfw/current_fullscreen_appid', '')
                self.set_setting('memory', 'memory/pm/state', '1', typ='Int32')
                self.uptime.write_text('4.39 0.00\n')
                mutate()
                self.assertEqual(self.run_early().returncode, 0)
                self.assertIn(expected, (self.launch_log / 'log').read_text())
                self.assertEqual(self.hub_launch_lines(), [])
                self.set_setting('memory', 'memory/pm/state', '1', typ='Int32')
                self.uptime.write_text('11.87 0.00\n')
                self.assertEqual(self.run_dispatch().returncode, 0)
                self.assertEqual(self.hub_launch_lines(), ['relay:MiniHub001.Hub'])

    def test_early_worker_submit_or_relay_start_failure_falls_back_to_dispatcher_once(self):
        for flag in ('FAIL_EARLY_SYSTEMD_RUN', 'FAIL_RELAY_START'):
            with self.subTest(flag=flag):
                shutil.rmtree(self.launch_log, True)
                shutil.rmtree(self.dispatch_log, True)
                shutil.rmtree(self.relay_root, True)
                self.hub_launches.unlink(missing_ok=True)
                self.assertEqual(self.run_early(**{flag: '1'}).returncode, 0)
                self.assertIn('submit-result rc=1', (self.launch_log / 'log').read_text())
                self.assertEqual(self.hub_launch_lines(), [])
                self.uptime.write_text('11.87 0.00\n')
                self.assertEqual(self.run_dispatch().returncode, 0)
                self.assertEqual(self.hub_launch_lines(), ['relay:MiniHub001.Hub'])

    def test_probe_reports_relay_claimed_without_creating_log(self):
        (self.relay_root / 'claimed').mkdir(parents=True)
        res = self.run_early('probe')
        self.assertEqual(res.returncode, 0)
        self.assertIn('probe skipped relay-claimed', res.stdout)
        self.assertFalse(self.launch_log.exists())

    def test_early_launch_worker_is_opt_in_and_default_install_retires_it(self):
        default_entry = qn90a_early.render_entry()
        self.assertNotIn('/opt/couchroot-early/launch.sh', default_entry)
        self.assertIn('/opt/couchroot-early/source.sh', default_entry)

        optin_entry = qn90a_early.render_entry(include_launch=True)
        self.assertIn('/opt/couchroot-early/launch.sh', optin_entry)
        self.assertIn(early_hook.digest(qn90a_early.render_launch()), optin_entry)

        default_install = qn90a_early.install_script()
        self.assertIn('rm -f /opt/couchroot-early/launch.sh', default_install)
        optin_install = qn90a_early.install_script(include_launch=True)
        self.assertIn('/opt/couchroot-early/launch.sh', optin_install)
        self.assertNotIn('rm -f /opt/couchroot-early/launch.sh', optin_install)


if __name__ == '__main__':
    unittest.main()
