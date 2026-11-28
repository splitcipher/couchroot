"""Global observation budgets, lost reboot replies and actual host process cleanup."""
import copy
import errno
import os
import signal
import subprocess
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
from tvsetup.cli import reboot_verify, verification
from tvsetup.common import DeadlineExpired, Refused, read_json, run
from tvsetup.config import profile
from tv_setup_planner_test import accepted


class Clock:
    def __init__(self):self.now=0
    def monotonic(self):return self.now
    def sleep(self,seconds):self.now+=seconds


class RebootDeadlineTests(unittest.TestCase):
    def initial(self,device):
        state=accepted(device);calls=[]
        class Initial:
            def snapshot(self,**kwargs):return state
            def root(self,script):calls.append(script)
        return state,calls,Initial()

    def test_nested_inspections_share_remaining_budget_and_cannot_return_late_success(self):
        for device in ('qn90a','s90d'):
            for failure in ('timeout','late-success','unavailable'):
                with self.subTest(device=device,failure=failure),tempfile.TemporaryDirectory() as tmp:
                    clock=Clock();state,calls,tv=self.initial(device);budgets=[]
                    def observe(p,evidence,nas,remaining):
                        budgets.append(remaining)
                        if failure=='unavailable':clock.now+=8;raise Refused('disconnected')
                        clock.now+=remaining+1
                        if failure=='timeout':raise DeadlineExpired('nested root inspection blocked')
                        return {'boot':'new','verification':{'startup':'confirmed','telemetry':'fresh','scope':'test'}}
                    with patch('tvsetup.cli.time.monotonic',clock.monotonic),patch('tvsetup.cli.time.sleep',clock.sleep),patch('tvsetup.cli.observe',side_effect=observe):
                        with self.assertRaisesRegex(Refused,'not verified within deadline'):
                            reboot_verify(profile(device),tv,Path(tmp),30)
                    self.assertEqual(len(calls),1)
                    self.assertEqual(read_json(Path(tmp)/'reboot-verification.json')['phase'],'unverified')
                    self.assertLessEqual(max(budgets),25)
                    self.assertEqual(budgets,sorted(budgets,reverse=True))
                    self.assertNotIn('app_launcher',calls[0]);self.assertNotIn('systemctl start',calls[0])

    def test_new_boot_and_fresh_evidence_both_models(self):
        for device in ('qn90a','s90d'):
            with tempfile.TemporaryDirectory() as tmp:
                clock=Clock();before,calls,tv=self.initial(device);after=copy.deepcopy(before);after['boot']='new-boot'
                after['boot_status']=json.dumps(dict(boot='new-boot',accepted=True,outcome='foreground-confirmed',entered=10)) if device=='qn90a' else 'boot_id=new-boot ack=True resume=True'
                after['telemetry_status']=json.dumps(dict(boot='new-boot',sent=5,uptime=99,monitoring=True))
                observations=[dict(boot=before['boot'],verification=verification(profile(device),after)),dict(boot='new-boot',verification=verification(profile(device),after))]
                with patch('tvsetup.cli.time.monotonic',clock.monotonic),patch('tvsetup.cli.time.sleep',clock.sleep),patch('tvsetup.cli.observe',side_effect=observations):
                    result=reboot_verify(profile(device),tv,Path(tmp),30)
                self.assertEqual(len(calls),1);self.assertEqual(clock.now,10)
                self.assertNotIn('not established',result['startup'])

    def test_lost_reboot_request_reply_is_never_retried_or_followed_by_observation(self):
        with tempfile.TemporaryDirectory() as tmp:
            state,calls,tv=self.initial('qn90a')
            def lost(script):calls.append(script);raise Refused('request reply lost')
            tv.root=lost
            with patch('tvsetup.cli.observe',side_effect=AssertionError('observed uncertain request')):
                with self.assertRaisesRegex(Refused,'request reply lost'):reboot_verify(profile('qn90a'),tv,Path(tmp),30)
            self.assertEqual(len(calls),1)
            self.assertEqual(read_json(Path(tmp)/'reboot-verification.json')['phase'],'requesting')

    def test_interruption_records_unverified_without_reboot_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            clock=Clock();state,calls,tv=self.initial('s90d')
            with patch('tvsetup.cli.time.monotonic',clock.monotonic),patch('tvsetup.cli.time.sleep',clock.sleep),patch('tvsetup.cli.observe',side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):reboot_verify(profile('s90d'),tv,Path(tmp),30)
            self.assertEqual(len(calls),1)
            self.assertEqual(read_json(Path(tmp)/'reboot-verification.json')['phase'],'unverified')

    def test_reboot_verify_scoped_components_does_not_hang_on_drifted_telemetry(self):
        from tvsetup import observation
        with tempfile.TemporaryDirectory() as tmp:
            clock = Clock()
            before, calls, tv = self.initial('qn90a')
            after = copy.deepcopy(before)
            after['boot'] = 'new-boot'
            after['boot_status'] = json.dumps(dict(boot='new-boot', accepted=True, outcome='foreground-confirmed', entered=12))
            # Telemetry is drifted / not sending on the new boot.
            after['telemetry_status'] = ''
            nas = Mock(settings={'host': 'nas.invalid'})
            nas.verify.side_effect = AssertionError('NAS must not be queried when telemetry/dashboard are unselected')

            def run_subproc(cmd, **kwargs):
                # Execute observation.main() logic in-process using fake transport.
                req_path, resp_path = Path(cmd[3]), Path(cmd[4])
                data = read_json(req_path)
                ver = verification(data['profile'], after, data.get('components'))
                if data.get('nas') is not None:
                    nas.verify('qn90a', after['boot'], True)
                resp_path.write_text(json.dumps(dict(boot=after['boot'], verification=ver)))
                return ''

            with (
                patch('tvsetup.cli.time.monotonic', clock.monotonic),
                patch('tvsetup.cli.time.sleep', clock.sleep),
                patch('tvsetup.observation.run', side_effect=run_subproc),
            ):
                result = reboot_verify(profile('qn90a'), tv, Path(tmp), 60, nas=nas, components=['startup'])
            self.assertEqual(len(calls), 1)
            self.assertEqual(clock.now, 5)  # returned on first poll, did NOT hang until 60s
            self.assertIn('startup', result)
            self.assertNotIn('telemetry', result)
            nas.verify.assert_not_called()

    def test_reboot_verify_bounds_single_attempt_and_reports_specific_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            clock = Clock()
            before, calls, tv = self.initial('qn90a')
            budgets = []
            def obs_fail(p, evidence, nas, remaining, components=None):
                budgets.append(remaining)
                clock.now += 10
                return {
                    'boot': 'new-boot',
                    'verification': {
                        'startup': 'autonomous startup not established',
                        'scope': 'test',
                    },
                }
            with (
                patch('tvsetup.cli.time.monotonic', clock.monotonic),
                patch('tvsetup.cli.time.sleep', clock.sleep),
                patch('tvsetup.cli.observe', side_effect=obs_fail),
            ):
                with self.assertRaisesRegex(Refused, r'not verified within deadline.*startup: autonomous startup not established'):
                    reboot_verify(profile('qn90a'), tv, Path(tmp), 120, components=['startup'])
            # Single observation attempt is bounded below full 120s budget.
            self.assertTrue(all(b <= 45 for b in budgets), budgets)

    def test_reboot_verify_checks_ad_markers_when_selected(self):
        from tvsetup import qn90a_markers as markers
        with tempfile.TemporaryDirectory() as tmp:
            clock = Clock()
            before, calls, tv = self.initial('qn90a')
            after = copy.deepcopy(before)
            after['boot'] = 'new-boot'
            after['boot_status'] = json.dumps(dict(boot='new-boot', accepted=True, outcome='foreground-confirmed', entered=12))
            for fam, spec in markers.FAMILIES.items():
                after['files'][spec['marker']] = markers.marker_sha256(fam)
            after['ad_marker_units'] = {
                svc: {'active': 'inactive', 'sub': 'dead', 'condition': 'no', 'pid': '0'}
                for fam in markers.FAMILIES
                for svc in markers.FAMILIES[fam]['service_names']
            }
            def run_subproc(cmd, **kwargs):
                req_path, resp_path = Path(cmd[3]), Path(cmd[4])
                data = read_json(req_path)
                ver = verification(data['profile'], after, data.get('components'))
                resp_path.write_text(json.dumps(dict(boot=after['boot'], verification=ver)))
                return ''
            with (
                patch('tvsetup.cli.time.monotonic', clock.monotonic),
                patch('tvsetup.cli.time.sleep', clock.sleep),
                patch('tvsetup.observation.run', side_effect=run_subproc),
            ):
                result = reboot_verify(profile('qn90a'), tv, Path(tmp), 60, components=['startup', 'ad-markers'])
            self.assertIn('excluded', result['ad-markers'])
            self.assertNotIn('telemetry', result)
            rec = read_json(Path(tmp) / 'reboot-verification.json')
            self.assertEqual(rec['phase'], 'verified')
            self.assertEqual(rec['connection'], 'connected')
            self.assertEqual(rec['components'], ['startup', 'ad-markers'])

    def test_reboot_verify_refuses_non_reboot_verifiable_components_before_reboot(self):
        with tempfile.TemporaryDirectory() as tmp:
            before, calls, tv = self.initial('qn90a')
            for bad in (['hub'], ['home', 'airplay'], []):
                with self.assertRaisesRegex(Refused, 'no post-reboot verification checks'):
                    reboot_verify(profile('qn90a'), tv, Path(tmp), 60, components=bad)
            self.assertEqual(calls, [])

    def test_reboot_verify_recovers_after_single_attempt_timeout_and_clears_connection(self):
        with tempfile.TemporaryDirectory() as tmp:
            clock = Clock()
            before, calls, tv = self.initial('qn90a')
            attempt = [0]
            def obs_flaky(p, evidence, nas, remaining, components=None):
                attempt[0] += 1
                if attempt[0] == 1:
                    clock.now += remaining
                    raise DeadlineExpired('first poll timed out while rebooting')
                return {
                    'boot': 'new-boot',
                    'verification': {'startup': 'confirmed', 'scope': 'test'},
                }
            with (
                patch('tvsetup.cli.time.monotonic', clock.monotonic),
                patch('tvsetup.cli.time.sleep', clock.sleep),
                patch('tvsetup.cli.observe', side_effect=obs_flaky),
            ):
                result = reboot_verify(profile('qn90a'), tv, Path(tmp), 120, components=['startup'])
            self.assertEqual(attempt[0], 2)
            self.assertEqual(result['startup'], 'confirmed')
            rec = read_json(Path(tmp) / 'reboot-verification.json')
            self.assertEqual(rec['connection'], 'connected')

    def test_reboot_verify_reports_still_on_pre_reboot_boot_when_tv_never_reboots(self):
        with tempfile.TemporaryDirectory() as tmp:
            clock = Clock()
            before, calls, tv = self.initial('qn90a')
            obs = lambda p, ev, nas, rem, components=None: {'boot': before['boot'], 'verification': {'startup': 'ok', 'scope': 'test'}}
            with (
                patch('tvsetup.cli.time.monotonic', clock.monotonic),
                patch('tvsetup.cli.time.sleep', clock.sleep),
                patch('tvsetup.cli.observe', side_effect=obs),
            ):
                with self.assertRaisesRegex(Refused, 'still on pre-reboot boot'):
                    reboot_verify(profile('qn90a'), tv, Path(tmp), 30, components=['startup'])

    def test_observation_main_filters_nas_keys_by_selected_component(self):
        from tvsetup import observation
        with tempfile.TemporaryDirectory() as tmp:
            req = Path(tmp) / 'req.json'
            resp = Path(tmp) / 'resp.json'
            after = accepted('qn90a')
            after['boot'] = 'new-boot'
            after['telemetry_status'] = json.dumps(dict(boot='new-boot', sent=5, uptime=99, monitoring=True))
            req.write_text(json.dumps(dict(profile=profile('qn90a'), nas={'host': 'nas.invalid'}, components=['dashboard'])))

            class FakeTransport:
                def __init__(self, p, ev): pass
                def __enter__(self): return self
                def __exit__(self, *a): return False
                def snapshot(self, privileged=False): return after

            class FakeNAS:
                def __init__(self, ev, cfg): pass
                def verify(self, dev, boot, enabled):
                    return {'receiver': 'current-boot ingestion not verified', 'dashboard': 'history ok'}

            prev_umask = os.umask(0o022)
            os.umask(prev_umask)
            try:
                with (
                    patch.dict(os.environ, {}, clear=False),
                    patch.object(sys, 'argv', ['observation', str(req), str(resp)]),
                    patch('tvsetup.cli.default_transport', FakeTransport),
                    patch('tvsetup.nas.NAS', FakeNAS),
                ):
                    observation.main()
            finally:
                os.umask(prev_umask)
            out = read_json(resp)
            self.assertEqual(set(out['verification']), {'dashboard', 'scope'})
            self.assertNotIn('receiver', out['verification'])


class ProcessSupervisorTests(unittest.TestCase):
    def test_deadline_kills_nested_helpers_instead_of_leaving_them_running(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker=Path(tmp)/'heartbeat'
            leaf='import pathlib,sys,time\np=pathlib.Path(sys.argv[1]);end=time.monotonic()+8\nwhile time.monotonic()<end:\n p.write_text(str(time.monotonic()));time.sleep(0.03)\n'
            parent='import os,sys\nfrom tvsetup.common import run\nos.environ["TV_SETUP_SUPERVISED_PGID"]=str(os.getpgrp())\nrun([sys.executable,"-c",sys.argv[1],sys.argv[2]],timeout=20)\n'
            started=time.monotonic()
            with self.assertRaises(DeadlineExpired):run([sys.executable,'-c',parent,leaf,marker],timeout=0.8,supervise=True)
            self.assertLess(time.monotonic()-started,4)
            self.assertTrue(marker.exists())
            last=marker.read_text();time.sleep(0.15);self.assertEqual(last,marker.read_text())
    def test_exhausted_budget_never_starts_a_process(self):
        with patch('tvsetup.common.subprocess.Popen',side_effect=AssertionError('spawned')):
            with self.assertRaises(DeadlineExpired):run(['unused'],timeout=0,supervise=True)

    def test_darwin_zombie_group_eperm_preserves_deadline(self):
        child = Mock(pid=123, returncode=None)
        def reap(**kwargs):
            child.returncode = -9
            return b'', None
        # Reap on the second communicate, as the real Popen does.
        def communicate(**kwargs):
            if child.returncode is None and not child.signalled:
                raise subprocess.TimeoutExpired('helper', 1)
            return reap(**kwargs)
        child.signalled = False
        child.communicate.side_effect = communicate
        def gone(*args):
            child.signalled = True
            raise PermissionError(errno.EPERM, 'zombie group')
        with patch('tvsetup.common.subprocess.Popen') as popen, patch('tvsetup.common.sys.platform', 'darwin'), patch('tvsetup.common.os.killpg', side_effect=gone) as killpg, patch.dict('os.environ', TV_SETUP_SUPERVISED_PGID=''):
            popen.return_value.__enter__.return_value = child
            with self.assertRaises(DeadlineExpired):run(['helper'], timeout=1, supervise=True)
        self.assertEqual(killpg.call_count,2)
        killpg.assert_called_with(child.pid,signal.SIGKILL)

    def test_reaped_leader_group_is_killed_after_success_and_failure(self):
        for code in (0, 1):
            child = Mock(pid=123, returncode=None)
            def reap(**kwargs):
                child.returncode = code
                return b'output', None
            child.communicate.side_effect = reap
            with self.subTest(code=code), patch('tvsetup.common.subprocess.Popen') as popen, patch('tvsetup.common.os.killpg') as killpg, patch.dict('os.environ', TV_SETUP_SUPERVISED_PGID=''):
                popen.return_value.__enter__.return_value = child
                if code:
                    with self.assertRaises(Refused):run(['helper'], supervise=True)
                else:self.assertEqual(run(['helper'], supervise=True), 'output')
                killpg.assert_called_once_with(child.pid,signal.SIGKILL)

    def test_failed_reaped_leader_does_not_leave_background_helper(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict('os.environ', TV_SETUP_SUPERVISED_PGID=''):
            marker=Path(tmp)/'orphan-marker'
            with self.assertRaises(Refused):
                run(['sh','-c','(sleep 2; touch "$1") >/dev/null 2>&1 & exit 1','sh',marker],timeout=10,supervise=True)
            time.sleep(3)
            self.assertFalse(marker.exists(),'Background helper survived supervised cleanup')

    def test_linux_permission_errors_are_not_suppressed(self):
        child = Mock(pid=123, returncode=None)
        child.communicate.side_effect = subprocess.TimeoutExpired('helper', 1)
        with patch('tvsetup.common.subprocess.Popen') as popen, patch('tvsetup.common.sys.platform', 'linux'), patch('tvsetup.common.os.killpg', side_effect=PermissionError(errno.EPERM, 'denied')), patch.dict('os.environ', TV_SETUP_SUPERVISED_PGID=''):
            popen.return_value.__enter__.return_value = child
            with self.assertRaises(PermissionError):run(['helper'], timeout=1, supervise=True)
