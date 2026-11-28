"""Tests for native/qn90a-early/launch.sh.in. Local fakes only; no TV access."""
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TEMPLATE = REPO / 'native/qn90a-early/launch.sh.in'

FAKE_BUXTON = '''#!/bin/sh
# Fake buxton2ctl: reads per-key control files from $STORE.
# Files per sanitized key (<layer>__<key with / replaced by _>):
#   .rc   optional exit code (default 0)
#   .raw  optional verbatim output (if present, printed as-is)
#   .val  formatted value; type from .type (default String)
#   .notrail  if present and .val is empty, omit space after "String:"
if [ -n "$STDIN_CHECK" ]; then
  got=$(cat)
  if [ -n "$got" ]; then printf '%s' "$got" >>"$STDIN_CHECK"; fi
fi
[ "$1" = get ] || exit 2
layer=$2
key=$3
base="$STORE/${layer}__$(printf %s "$key" | tr / _)"
rc=0
if [ -f "$base.rc" ]; then rc=$(cat "$base.rc"); fi
if [ -f "$base.raw" ]; then
  cat "$base.raw"
  exit "$rc"
fi
if [ -f "$base.val" ]; then
  val=$(cat "$base.val")
  typ=String
  if [ -f "$base.type" ]; then typ=$(cat "$base.type"); fi
  if [ -z "$val" ] && [ -f "$base.notrail" ]; then
    printf '[%s] %s = %s:\n' "$layer" "$key" "$typ"
  else
    printf '[%s] %s = %s: %s\n' "$layer" "$key" "$typ" "$val"
  fi
  exit "$rc"
fi
printf 'Error: key %s not found\n' "$key"
exit 1
'''

FAKE_SLEEP = '''#!/bin/sh
# Instant fake sleep: advances $UPTIME_FILE by $1 seconds, records call count
# in $SLEEP_COUNT, and executes optional hook $SLEEP_HOOKS/<count>.sh.
if [ -n "$STDIN_CHECK" ]; then
  got=$(cat)
  if [ -n "$got" ]; then printf '%s' "$got" >>"$STDIN_CHECK"; fi
fi
inc=${1:-0}
count=0
if [ -f "$SLEEP_COUNT" ]; then count=$(cat "$SLEEP_COUNT"); fi
count=$((count + 1))
printf '%s\n' "$count" >"$SLEEP_COUNT"
if [ -r "$UPTIME_FILE" ]; then
  awk -v d="$inc" '{
    if ($1 ~ /^[0-9]+(\\.[0-9]+)?$/) {
      printf "%.2f %s\\n", $1 + d, ($2 == "" ? "0.00" : $2)
    } else {
      print $0
    }
  }' "$UPTIME_FILE" >"$UPTIME_FILE.tmp" && mv "$UPTIME_FILE.tmp" "$UPTIME_FILE"
fi
if [ -x "$SLEEP_HOOKS/$count.sh" ]; then
  "$SLEEP_HOOKS/$count.sh" "$count" </dev/null
fi
exit 0
'''

FAKE_SUBMIT = '''#!/bin/sh
# Configurable fake launch submission command.
if [ -n "$SUBMIT_STDIN_DUMP" ]; then
  cat >"$SUBMIT_STDIN_DUMP"
fi
printf 'submitted\n' >>"$SUBMIT_LOG"
if [ -n "$SUBMIT_SET_FG" ]; then
  printf '%s' "$SUBMIT_SET_FG" >"$STORE/memory__memory_appfw_current_fullscreen_appid.val"
fi
if [ -n "$SUBMIT_OUT" ]; then
  printf '%b' "$SUBMIT_OUT"
fi
if [ -n "$SUBMIT_ERR" ]; then
  printf '%b' "$SUBMIT_ERR" >&2
fi
exit "${SUBMIT_RC:-0}"
'''


def render_launch(values):
    text = TEMPLATE.read_text()
    for key, value in values.items():
        text = text.replace('@' + key.upper() + '@', shlex.quote(str(value)))
    return text


class EarlyLaunchWorkerTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='qn90a-launch-'))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.store = self.dir / 'store'
        self.markers = self.dir / 'markers'
        self.run_dir = self.dir / 'run'
        self.hooks = self.dir / 'hooks'
        self.bin_dir = self.dir / 'bin'
        for path in (self.store, self.markers, self.run_dir, self.hooks, self.bin_dir):
            path.mkdir()
        self.log = self.dir / 'log'
        self.uptime = self.dir / 'uptime'
        self.sleep_count = self.dir / 'sleep_count'
        self.submit_log = self.dir / 'submit_log'
        self.stdin_dump = self.dir / 'submit_stdin'
        self.stdin_check = self.dir / 'child_stdin'

        self._install_script(self.bin_dir / 'buxton2ctl', FAKE_BUXTON)
        self._install_script(self.bin_dir / 'sleep', FAKE_SLEEP)
        self.submit_bin = self._install_script(self.bin_dir / 'fake-submit', FAKE_SUBMIT)

        self.set_uptime('5.00')
        self.set_all_markers()
        self.set_default_settings()
        self.env = dict(
            os.environ,
            STORE=str(self.store),
            UPTIME_FILE=str(self.uptime),
            SLEEP_COUNT=str(self.sleep_count),
            SLEEP_HOOKS=str(self.hooks),
            SUBMIT_LOG=str(self.submit_log),
            SUBMIT_SET_FG='MiniHub001.Hub',
            SUBMIT_OUT='Running as unit: hub-launch.service\nsecond line ignored\n',
            SUBMIT_RC='0',
        )

    def _install_script(self, path, content):
        path.write_text(content)
        path.chmod(0o755)
        return path

    def set_uptime(self, seconds_text):
        self.uptime.write_text(f'{seconds_text} 0.00\n')

    def set_all_markers(self, mode='background'):
        for name in ('init_mode_normal', 'init_mode_background', 'amd_ready'):
            (self.markers / name).unlink(missing_ok=True)
        (self.run_dir / '.wm_ready').unlink(missing_ok=True)
        user_dir = self.run_dir / 'user/5001'
        if user_dir.is_symlink() or user_dir.is_file():
            user_dir.unlink()
        elif user_dir.exists():
            shutil.rmtree(user_dir)
        if mode == 'background':
            (self.markers / 'init_mode_background').touch()
        elif mode == 'normal':
            (self.markers / 'init_mode_normal').touch()
        elif mode == 'both':
            (self.markers / 'init_mode_normal').touch()
            (self.markers / 'init_mode_background').touch()
        (self.markers / 'amd_ready').touch()
        (self.run_dir / '.wm_ready').touch()
        user_dir.mkdir(parents=True, exist_ok=True)

    def _key_base(self, layer, key):
        return self.store / f"{layer}__{key.replace('/', '_')}"

    def clear_key(self, layer, key):
        base = self._key_base(layer, key)
        for suffix in ('.val', '.type', '.rc', '.raw', '.notrail'):
            Path(str(base) + suffix).unlink(missing_ok=True)

    def set_key(self, layer, key, value=None, typ='String', rc=0, raw=None, notrail=False):
        self.clear_key(layer, key)
        base = self._key_base(layer, key)
        if rc != 0:
            Path(str(base) + '.rc').write_text(str(rc))
        if raw is not None:
            Path(str(base) + '.raw').write_text(raw)
            return
        if value is not None:
            Path(str(base) + '.val').write_text(value)
            Path(str(base) + '.type').write_text(typ)
            if notrail:
                Path(str(base) + '.notrail').touch()

    def set_default_settings(self):
        self.set_key('system', 'db/was/isp_app_id', 'MiniHub001.Hub', 'String')
        self.set_key('memory', 'memory/appfw/current_fullscreen_appid', '', 'String')
        self.set_key('memory', 'memory/pm/state', '1', 'Int32')

    def add_sleep_hook(self, poll_number, body):
        script = self.hooks / f'{poll_number}.sh'
        self._install_script(script, '#!/bin/sh\n' + body + '\n')

    def render_worker(self, submit=None, deadline='40', log=None, uptime=None):
        script = render_launch(dict(
            path=f'{self.bin_dir}:/usr/bin:/bin',
            log=log if log is not None else self.log,
            markers=self.markers,
            run=self.run_dir,
            uptime=uptime if uptime is not None else self.uptime,
            submit=submit if submit is not None else str(self.submit_bin),
            deadline=deadline,
        ))
        self.assertIsNone(re.search(r'@[A-Z0-9_]+@', script), 'Unreplaced placeholder in worker')
        worker = self.dir / 'launch.sh'
        worker.write_text(script)
        return worker

    def run_worker(self, mode='boot', worker=None, env_overrides=None):
        worker = worker or self.render_worker()
        env = dict(self.env)
        if env_overrides:
            env.update(env_overrides)
        args = ['/bin/sh', '-s'] if mode is None else ['/bin/sh', '-s', mode]
        t0 = time.monotonic()
        with worker.open('rb') as stream:
            result = subprocess.run(args, stdin=stream, env=env, capture_output=True, text=True, timeout=10)
        self.assertLess(time.monotonic() - t0, 3.0)
        return result

    def submissions(self):
        if not self.submit_log.exists():
            return 0
        return len(self.submit_log.read_text().splitlines())

    def sleeps(self):
        if not self.sleep_count.exists():
            return 0
        return int(self.sleep_count.read_text().strip())

    def log_text(self):
        return (self.log / 'log').read_text()

    def test_template_passes_posix_syntax_check_and_line_budget(self):
        worker = self.render_worker()
        check = subprocess.run(['/bin/sh', '-n', str(worker)], capture_output=True, text=True)
        self.assertEqual(check.returncode, 0, check.stderr)
        line_count = len(TEMPLATE.read_text().splitlines())
        self.assertLessEqual(line_count, 90)

    def test_happy_path_submits_once_and_observes_hub_foreground(self):
        res = self.run_worker()
        self.assertEqual(res.returncode, 0)
        self.assertEqual(self.submissions(), 1)
        log = self.log_text()
        self.assertIn('5.00 entered mode=boot', log)
        self.assertIn('markers-ready waited=0', log)
        self.assertIn('5.00 submit ', log)
        self.assertIn('submit-result rc=0 [Running as unit: hub-launch.service]', log)
        self.assertNotIn('second line ignored', log)
        self.assertIn('hub-foreground polls=0', log)

    def test_accepts_empty_foreground_without_trailing_space_and_delayed_observation(self):
        self.set_key('memory', 'memory/appfw/current_fullscreen_appid', '', 'String', notrail=True)
        fg_file = self._key_base('memory', 'memory/appfw/current_fullscreen_appid')
        self.add_sleep_hook(3, f"printf '%s' MiniHub001.Hub >{shlex.quote(str(fg_file) + '.val')}")
        res = self.run_worker(env_overrides=dict(SUBMIT_SET_FG=''))
        self.assertEqual(res.returncode, 0)
        self.assertEqual(self.submissions(), 1)
        log = self.log_text()
        self.assertIn('5.75 hub-foreground polls=3', log)
        self.assertEqual(self.sleeps(), 3)

    def test_observation_stops_after_15s_with_hub_not_observed(self):
        res = self.run_worker(env_overrides=dict(SUBMIT_SET_FG=''))
        self.assertEqual(res.returncode, 0)
        self.assertEqual(self.submissions(), 1)
        log = self.log_text()
        self.assertIn('20.00 hub-not-observed polls=60', log)
        self.assertEqual(self.sleeps(), 60)

    def test_each_missing_readiness_marker_delays_submission_until_present(self):
        cases = (
            ('init_mode_background',
             lambda: (self.markers / 'init_mode_background').unlink(),
             f": >{shlex.quote(str(self.markers / 'init_mode_background'))}"),
            ('amd_ready',
             lambda: (self.markers / 'amd_ready').unlink(),
             f": >{shlex.quote(str(self.markers / 'amd_ready'))}"),
            ('.wm_ready',
             lambda: (self.run_dir / '.wm_ready').unlink(),
             f": >{shlex.quote(str(self.run_dir / '.wm_ready'))}"),
            ('run/user/5001',
             lambda: shutil.rmtree(self.run_dir / 'user/5001'),
             f"mkdir -p {shlex.quote(str(self.run_dir / 'user/5001'))}"),
            ('run/user/5001-file-not-dir',
             lambda: (shutil.rmtree(self.run_dir / 'user/5001'), (self.run_dir / 'user/5001').touch()),
             f"rm -f {shlex.quote(str(self.run_dir / 'user/5001'))} && mkdir -p {shlex.quote(str(self.run_dir / 'user/5001'))}"),
        )
        for name, remove_fn, restore_cmd in cases:
            with self.subTest(marker=name):
                shutil.rmtree(self.log, True)
                self.submit_log.unlink(missing_ok=True)
                self.sleep_count.unlink(missing_ok=True)
                for f in self.hooks.iterdir():
                    f.unlink()
                self.set_uptime('2.00')
                self.set_all_markers()
                self.set_default_settings()
                remove_fn()
                self.add_sleep_hook(4, restore_cmd)
                res = self.run_worker()
                self.assertEqual(res.returncode, 0)
                self.assertEqual(self.submissions(), 1)
                self.assertEqual(self.sleeps(), 4)
                log = self.log_text()
                self.assertIn('2.20 markers-ready waited=4', log)
                self.assertIn('2.20 hub-foreground polls=0', log)

    def test_deadline_reached_while_waiting_skips_submission(self):
        (self.markers / 'amd_ready').unlink()
        self.set_uptime('39.85')
        res = self.run_worker(worker=self.render_worker(deadline='40'))
        self.assertEqual(res.returncode, 0)
        self.assertEqual(self.submissions(), 0)
        self.assertEqual(self.sleeps(), 3)
        self.assertIn('40.00 deadline waited=3', self.log_text())

    def test_deadline_reached_before_submit_and_unreadable_uptime_skip_submission(self):
        for label, setup_fn in (
            ('at-deadline', lambda: self.set_uptime('40.00')),
            ('past-deadline', lambda: self.set_uptime('45.10')),
            ('non-numeric', lambda: self.uptime.write_text('not-a-number 0\n')),
            ('empty-uptime', lambda: self.uptime.write_text('')),
            ('missing-uptime', lambda: self.uptime.unlink(missing_ok=True)),
        ):
            with self.subTest(case=label):
                shutil.rmtree(self.log, True)
                self.submit_log.unlink(missing_ok=True)
                self.set_uptime('5.00')
                setup_fn()
                res = self.run_worker(worker=self.render_worker(deadline='40'))
                self.assertEqual(res.returncode, 0)
                self.assertEqual(self.submissions(), 0)
                self.assertIn('deadline', self.log_text())

    def test_normal_mode_skips_submission_even_when_both_markers_exist(self):
        for mode in ('normal', 'both'):
            with self.subTest(mode=mode):
                shutil.rmtree(self.log, True)
                self.submit_log.unlink(missing_ok=True)
                self.set_all_markers(mode=mode)
                res = self.run_worker()
                self.assertEqual(res.returncode, 0)
                self.assertEqual(self.submissions(), 0)
                self.assertIn('skipped normal-mode', self.log_text())

    def test_setting_gates_reject_invalid_or_unreadable_values(self):
        cases = (
            ('not-owner-other', lambda: self.set_key('system', 'db/was/isp_app_id', 'Other.App'), 'skipped not-owner'),
            ('not-owner-empty', lambda: self.set_key('system', 'db/was/isp_app_id', ''), 'skipped not-owner'),
            ('not-owner-err', lambda: self.clear_key('system', 'db/was/isp_app_id'), 'skipped not-owner'),
            ('not-owner-rc1', lambda: self.set_key('system', 'db/was/isp_app_id', 'MiniHub001.Hub', rc=1), 'skipped not-owner'),
            ('fg-tv', lambda: self.set_key('memory', 'memory/appfw/current_fullscreen_appid', 'org.tizen.tv-viewer'),
             'skipped foreground-org.tizen.tv-viewer'),
            ('fg-hub', lambda: self.set_key('memory', 'memory/appfw/current_fullscreen_appid', 'MiniHub001.Hub'),
             'skipped foreground-MiniHub001.Hub'),
            ('fg-err', lambda: self.clear_key('memory', 'memory/appfw/current_fullscreen_appid'),
             'skipped foreground-unreadable'),
            ('fg-empty-out', lambda: self.set_key('memory', 'memory/appfw/current_fullscreen_appid', raw=''),
             'skipped foreground-unreadable'),
            ('fg-rc1', lambda: self.set_key('memory', 'memory/appfw/current_fullscreen_appid', '', rc=1),
             'skipped foreground-unreadable'),
            ('fg-wrong-type', lambda: self.set_key('memory', 'memory/appfw/current_fullscreen_appid', '0', 'Int32'),
             'skipped foreground-unreadable'),
            ('display-off', lambda: self.set_key('memory', 'memory/pm/state', '0', 'Int32'), 'skipped display-0'),
            ('display-standby', lambda: self.set_key('memory', 'memory/pm/state', '2', 'Int32'), 'skipped display-2'),
            ('display-err', lambda: self.clear_key('memory', 'memory/pm/state'), 'skipped display-unreadable'),
            ('display-empty-out', lambda: self.set_key('memory', 'memory/pm/state', raw=''),
             'skipped display-unreadable'),
            ('display-rc1', lambda: self.set_key('memory', 'memory/pm/state', '1', 'Int32', rc=1),
             'skipped display-unreadable'),
            ('display-wrong-type', lambda: self.set_key('memory', 'memory/pm/state', '1', 'String'),
             'skipped display-unreadable'),
        )
        for name, mutate, expected in cases:
            with self.subTest(case=name):
                shutil.rmtree(self.log, True)
                self.submit_log.unlink(missing_ok=True)
                self.set_default_settings()
                mutate()
                res = self.run_worker()
                self.assertEqual(res.returncode, 0)
                self.assertEqual(self.submissions(), 0)
                self.assertIn(expected, self.log_text())

    def test_failing_submit_is_recorded_and_not_retried(self):
        res = self.run_worker(env_overrides=dict(
            SUBMIT_RC='7',
            SUBMIT_SET_FG='',
            SUBMIT_OUT='',
            SUBMIT_ERR='failed to connect to bus\ndetail line\n',
        ))
        self.assertEqual(res.returncode, 0)
        self.assertEqual(self.submissions(), 1)
        log = self.log_text()
        self.assertIn('submit-result rc=7 [failed to connect to bus]', log)
        self.assertNotIn('detail line', log)
        self.assertIn('hub-not-observed', log)

    def test_second_run_in_same_boot_does_nothing(self):
        self.assertEqual(self.run_worker().returncode, 0)
        first_log = self.log_text()
        self.assertEqual(self.submissions(), 1)
        self.assertEqual(self.run_worker().returncode, 0)
        self.assertEqual(self.submissions(), 1)
        self.assertEqual(self.log_text(), first_log)

    def test_symlinked_log_directory_is_refused(self):
        target = self.dir / 'elsewhere'
        target.mkdir()
        self.log.symlink_to(target)
        res = self.run_worker()
        self.assertEqual(res.returncode, 0)
        self.assertEqual(self.submissions(), 0)
        self.assertEqual(list(target.iterdir()), [])
        self.log.unlink()
        self.log.symlink_to(self.dir / 'nonexistent-target')
        res = self.run_worker()
        self.assertEqual(res.returncode, 0)
        self.assertEqual(self.submissions(), 0)
        self.assertFalse((self.dir / 'nonexistent-target').exists())

    def test_probe_mode_never_submits_waits_or_creates_log_dir(self):
        res = self.run_worker('probe')
        self.assertEqual(res.returncode, 0)
        self.assertEqual(self.submissions(), 0)
        self.assertEqual(self.sleeps(), 0)
        self.assertFalse(self.log.exists())
        self.assertIn('probe would-submit', res.stdout)

        (self.markers / 'amd_ready').unlink()
        res = self.run_worker('probe')
        self.assertEqual(res.returncode, 0)
        self.assertEqual(self.submissions(), 0)
        self.assertEqual(self.sleeps(), 0)
        self.assertFalse(self.log.exists())
        self.assertIn('probe would-wait', res.stdout)

        self.set_all_markers(mode='normal')
        res = self.run_worker('probe')
        self.assertEqual(res.returncode, 0)
        self.assertIn('probe skipped normal-mode', res.stdout)
        self.assertFalse(self.log.exists())

        self.set_all_markers(mode='background')
        self.set_uptime('50.00')
        res = self.run_worker('probe')
        self.assertEqual(res.returncode, 0)
        self.assertIn('probe deadline', res.stdout)
        self.assertEqual(self.submissions(), 0)
        self.assertFalse(self.log.exists())

    def test_worker_never_reads_its_own_stdin(self):
        res = self.run_worker(env_overrides=dict(
            SUBMIT_STDIN_DUMP=str(self.stdin_dump),
            STDIN_CHECK=str(self.stdin_check),
        ))
        self.assertEqual(res.returncode, 0)
        self.assertEqual(self.submissions(), 1)
        self.assertTrue(self.stdin_dump.exists())
        self.assertEqual(self.stdin_dump.read_bytes(), b'')
        self.assertFalse(self.stdin_check.exists())
        log = self.log_text()
        self.assertIn('submit-result rc=0', log)
        self.assertIn('hub-foreground polls=0', log)


if __name__ == '__main__':
    unittest.main()
