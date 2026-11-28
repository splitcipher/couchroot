"""Real systemd, generated shell, fake TV hardware; disposable container only."""
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import time
import unittest
import uuid
from unittest.mock import patch

from tvsetup import native_rescue as rescue
from tvsetup.config import profile


@unittest.skipUnless(os.environ.get("COUCHROOT_SYSTEMD_CONTAINER") == "1",
                     "Explicit disposable systemd container required")
class SystemdSdkTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(Path('/proc/1/comm').read_text().strip(), 'systemd')
        self.root = Path('/run/couchroot-sdk-test')
        self.root.mkdir(exist_ok=True)
        (self.root/'host').write_text('127.0.0.1')
        self.code = Path('/opt/couchroot-native-recovery')/uuid.uuid4().hex/'code'
        self.code.mkdir(parents=True, mode=0o700)
        self.code.parent.chmod(0o700)
        self.code.parent.parent.chmod(0o700)
        self.units = []
        self.addCleanup(self.cleanup)
        Path('/etc/prd_info.ini').write_text('Version=T-NKM2AKUC-2310.0;\n')
        Path('/usr/bin/vconftool').write_text('#!/bin/sh\nprintf "db/sdk/develop/ip, value = %s (String)\\n" "$(cat /run/couchroot-sdk-test/host)"\n')
        Path('/usr/bin/vconftool').chmod(0o755)
        helper = self.code/'sdk-host-recovery'
        helper.write_text('#!/bin/sh\nset -eu\nhost=$(cat /run/couchroot-sdk-test/host)\ntest "$host" = "$2" || test "$host" = "$3"\nprintf %s "$3" > /run/couchroot-sdk-test/host\n')
        helper.chmod(0o500)
        Path('/run/systemd/system/sdbd.service').write_text('[Service]\nType=oneshot\nExecStart=/bin/true\n')
        self.command('systemctl', 'daemon-reload')
        fixture = {**profile('qn90a'), 'architecture': platform.machine(),
                   'firmware_file_sha256': rescue.sha(Path('/etc/prd_info.ini').read_bytes())}
        self.enterContext(patch.object(rescue, 'profile', return_value=fixture))
        self.rollback = rescue.plan('qn90a', Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
            str(self.code), rescue.sha(helper.read_bytes()), '192.0.2.75', '127.0.0.1', delay_seconds=60)
        self.forward = rescue.plan('qn90a', self.rollback['boot_id'], str(self.code), self.rollback['binary_sha256'],
            '127.0.0.1', '192.0.2.75', delay_seconds=5, rollback=self.rollback)
        self.units = ['couchroot-native-rescue-'+p['tag'] for p in (self.rollback,self.forward)]

    def command(self, *args, check=True):
        result = subprocess.run(args, capture_output=True, text=True, timeout=15)
        if check: self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def cleanup(self):
        for unit in self.units:
            self.command('systemctl', 'stop', unit+'.timer', check=False)
            self.command('systemctl', 'stop', unit+'.service', check=False)
            self.command('systemctl', 'reset-failed', unit+'.service', check=False)
        shutil.rmtree(self.code.parent, ignore_errors=True)

    def generated(self, generator, plan, action):
        if generator == 'python':
            script = rescue.commands(plan)[action]
        else:
            request = dict(id='systemd-test-request', action=action, plan=plan,
                plan_sha256=rescue.plan_sha256(plan), worker_sha256=rescue.sha(Path('/proc/self/exe').read_bytes()))
            js = """const r=require('./agent/service/native-rescue');
const request=JSON.parse(process.argv[1]);r.validateRequest(request,'qn90a');
r.run({request,workerPid:Number(process.argv[2]),bootId:request.plan.boot_id,
execute:async script=>{process.stdout.write(script);return {exit_code:0,timed_out:false,stderr:'',stdout:({arm:'NATIVE_RESCUE_ARMED',retire:'NATIVE_RESCUE_RETIRED_UNFIRED',settle:'NATIVE_RESCUE_SETTLED_FAILED'})[request.action]+'\\n'};}}).catch(e=>{console.error(e);process.exitCode=1;});"""
            script = self.command('node', '-e', js, json.dumps(request), str(os.getpid())).stdout
        # Only the TV's bus transport is replaced. Firmware/architecture files and
        # the helper are explicit fixtures; systemd and every generated guard run.
        return script.replace('kernel:path=/sys/fs/kdbus/0-system/bus', 'unix:path=/run/dbus/system_bus_socket')

    def run_script(self, generator, plan, action, success=True):
        script = self.generated(generator, plan, action)
        syntax = subprocess.run(['sh','-n'], input=script, capture_output=True, text=True)
        self.assertEqual(syntax.returncode, 0, syntax.stderr)
        result = subprocess.run(['sh','-x'], input=script, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode == 0, success, result.stderr + result.stdout)

    def wait_service(self, plan, success):
        unit = 'couchroot-native-rescue-'+plan['tag']+'.service'
        deadline = time.monotonic()+12
        while time.monotonic()<deadline:
            data = self.command('systemctl','show','-p','ActiveState','-p','Result','-p','MainPID',unit).stdout
            if 'MainPID=0\n' in data and ('ActiveState=active\n' in data or 'ActiveState=failed\n' in data):
                self.assertEqual('Result=success\n' in data, success, data)
                return
            time.sleep(.1)
        self.fail('Timed service did not settle: '+data)

    def test_python_success(self):
        self.success('python')

    def test_javascript_success(self):
        self.success('javascript')

    def success(self, generator):
        # Real timers render formatted monotonic durations and expand ExecStart.
        self.run_script(generator,self.rollback,'arm')
        self.run_script(generator,self.forward,'arm')
        self.wait_service(self.forward,True)
        self.assertEqual((self.root/'host').read_text(),'192.0.2.75')
        self.run_script(generator,self.rollback,'retire')
        # The helper refuses an unrelated host without overwriting it.
        (self.root/'host').write_text('192.0.2.99')
        refused = self.command(str(self.code/'sdk-host-recovery'),'set','127.0.0.1','192.0.2.75','0',check=False)
        self.assertNotEqual(refused.returncode, 0)
        self.assertEqual((self.root/'host').read_text(),'192.0.2.99')

    def test_python_failed_forward_settlement(self):
        self.failed('python')

    def test_javascript_failed_forward_settlement(self):
        self.failed('javascript')

    def failed(self, generator):
        # Fire the inverse before forward execution. The forward guard must
        # reject the expired protection; settlement preserves the failure.
        self.run_script(generator,self.rollback,'arm')
        self.run_script(generator,self.forward,'arm')
        self.run_script(generator,self.forward,'settle',success=False)
        self.command('systemctl','start',self.units[0]+'.service')
        self.command('systemctl','stop',self.units[0]+'.timer')
        self.wait_service(self.forward,False)
        self.assertEqual((self.root/'host').read_text(),'127.0.0.1')
        (self.root/'host').write_text('192.0.2.99')
        self.run_script(generator,self.forward,'settle',success=False)
        (self.root/'host').write_text('127.0.0.1')
        self.run_script(generator,self.forward,'settle')
        self.assertIn('ActiveState=inactive',self.command('systemctl','show','-p','ActiveState',self.units[1]+'.timer').stdout)


if __name__ == '__main__':
    unittest.main()
