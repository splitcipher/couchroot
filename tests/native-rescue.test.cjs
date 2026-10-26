'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const {
  json,
  validatePlan,
  validateRequest,
  run,
} = require('../agent/service/native-rescue');
const { hash } = require('../agent/service/policy');

function fixture() {
  const plan = {
    schema: 1,
    model: 'qn90a',
    firmware: 'T-NKM2AKUC-2310.0',
    firmware_file_sha256:
      '3293b43134db7a5bb84fee803d4f68091c1fdb2aa3b2273b565fae12ea851db9',
    architecture: 'armv7l',
    boot_id: '00000000-0000-4000-8000-000000000001',
    code_directory:
      '/opt/couchroot-native-recovery/' + 'a'.repeat(32) + '/code',
    binary_sha256: 'b'.repeat(64),
    expected: '127.0.0.1',
    target: '192.0.2.30',
    tag: 'c'.repeat(32),
    delay_seconds: 120,
  };
  return {
    id: 'sdk-rescue-request-0001',
    action: 'retire',
    plan,
    plan_sha256: hash(json(plan)),
    worker_sha256: 'd'.repeat(64),
  };
}

test('SDK rescue accepts only a closed, digest-bound loopback rollback plan', () => {
  const request = fixture();
  assert.equal(validateRequest(request, 'qn90a'), request);
  assert.equal(
    request.plan_sha256,
    'ded6d116eb56fcd17781d1ff7ad09ea7cc08a3352587be488ea86f7e3cf5d1f1'
  );
  for (const wrong of [
    { ...request, plan_sha256: '0'.repeat(64) },
    { ...request, worker_sha256: 'bad' },
    { ...request, action: 'exec' },
    { ...request, command: 'id' },
    { ...request, plan: { ...request.plan, model: 's90d' } },
    { ...request, plan: { ...request.plan, expected: '192.0.2.30' } },
    { ...request, plan: { ...request.plan, delay_seconds: 4 } },
    { ...request, plan: { ...request.plan, code_directory: '/tmp/foreign' } },
  ])
    assert.throws(() => validateRequest(wrong, 'qn90a'));
  assert.throws(() => validatePlan(request.plan, 's90d'));
  assert.throws(() =>
    validatePlan(
      { ...request.plan, expected: '192.0.2.30', target: '192.0.2.31' },
      'qn90a'
    )
  );
});

test('agent arming accepts either loopback direction with fixed rollback commands', async () => {
  for (const plan of [
    fixture().plan,
    { ...fixture().plan, expected: '192.0.2.30', target: '127.0.0.1' },
  ]) {
    const request = {
      ...fixture(),
      action: 'arm',
      plan,
      plan_sha256: hash(json(plan)),
    };
    let command;
    const result = await run({
      request,
      workerPid: 1234,
      bootId: plan.boot_id,
      execute: async (value) => {
        command = value;
        return {
          exit_code: 0,
          timed_out: false,
          stderr: '',
          stdout: 'NATIVE_RESCUE_ARMED\n',
        };
      },
    });
    assert.equal(result.tag, plan.tag);
    assert.match(command, /systemd-run --unit=couchroot-native-rescue-/);
    assert.ok(command.includes(plan.expected));
    assert.ok(command.includes(plan.target));
    assert.ok(
      command.includes(' >/dev/null 2>&1\n'),
      'systemd-run stdout/stderr chatter cannot obscure the completion marker'
    );
    assert.match(command, /\/usr\/bin\/env -i PATH=\/usr\/bin:\/bin /);
    assert.ok(command.includes('sha256sum /proc/1234/exe'));
    assert.ok(
      !command.includes('\n ||'),
      'host alternatives stay in one shell command'
    );
  }
});

test('native survey discovers the live host and one pinned recovery helper', async () => {
  const source = fixture();
  const request = {
    id: 'sdk-rescue-survey-0001',
    action: 'survey',
    model: 'qn90a',
    firmware: source.plan.firmware,
    architecture: 'armv7l',
    boot_id: source.plan.boot_id,
    worker_sha256: 'd'.repeat(64),
  };
  assert.equal(validateRequest(request, 'qn90a'), request);
  assert.throws(() => validateRequest({ ...request, command: 'id' }, 'qn90a'));
  const result = await run({
    request,
    workerPid: 1234,
    bootId: request.boot_id,
    execute: async (command) => {
      assert.ok(command.includes('sha256sum /proc/1234/exe'));
      assert.ok(
        command.includes(
          '/opt/couchroot-native-recovery/*/code/sdk-host-recovery'
        )
      );
      return {
        exit_code: 0,
        timed_out: false,
        stderr: '',
        stdout:
          'NATIVE_RESCUE_SURVEY\n' +
          'db/sdk/develop/ip, value = 127.0.0.1 (String)\n' +
          'b'.repeat(64) +
          '  /opt/couchroot-native-recovery/' +
          'a'.repeat(32) +
          '/code/sdk-host-recovery\n',
      };
    },
  });
  assert.deepEqual(result, {
    action: 'survey',
    developer_host: '127.0.0.1',
    helpers: [
      {
        binary_sha256: 'b'.repeat(64),
        code_directory:
          '/opt/couchroot-native-recovery/' + 'a'.repeat(32) + '/code',
      },
    ],
  });
});

test('retirement generates fixed guarded shell and never splices request script', async () => {
  const request = fixture();
  const calls = [];
  const result = await run({
    request,
    workerPid: 1234,
    bootId: request.plan.boot_id,
    execute: async (command, timeout) => {
      calls.push({ command, timeout });
      return {
        exit_code: 0,
        timed_out: false,
        stderr: '',
        stdout: 'NATIVE_RESCUE_RETIRED_UNFIRED\n',
      };
    },
  });
  assert.equal(result.tag, request.plan.tag);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].timeout, 10000);
  assert.match(calls[0].command, /systemctl stop couchroot-native-rescue-/);
  assert.match(calls[0].command, /sha256sum \/proc\/1234\/exe/);
  assert.match(calls[0].command, /value = 127\.0\.0\.1/);
  assert.match(calls[0].command, /ExecMainStartTimestampMonotonic/);
  assert.ok(
    !calls[0].command.includes('192.0.2.30'),
    'rollback target is never executed'
  );
  assert.ok(calls[0].command.includes(hash(json(request.plan, true))));
});

test('inspection is read-only and retirement races remain unknown', async () => {
  const request = { ...fixture(), action: 'inspect' };
  let command;
  const inspected = await run({
    request,
    workerPid: 1234,
    bootId: request.plan.boot_id,
    execute: async (value) => {
      command = value;
      return {
        exit_code: 0,
        timed_out: false,
        stderr: '',
        stdout:
          'NATIVE_RESCUE_INSPECTED\nActiveState=active\nNextElapseUSecMonotonic=1234\nActiveState=inactive\nResult=\nExecMainStatus=0\nExecMainStartTimestampMonotonic=0\nMainPID=0\n',
      };
    },
  });
  assert.match(inspected.output, /ActiveState=active/);
    assert.match(command, /NextElapseUSecMonotonic/);
    assert.match(command, /ExecMainStatus/);
    assert.match(command, /Result/);
  assert.ok(!command.includes('systemctl stop'));
  await assert.rejects(
    run({
      request: { ...request, action: 'retire' },
      workerPid: 1234,
      bootId: request.plan.boot_id,
      execute: async () => ({
        exit_code: 1,
        timed_out: false,
        stderr: '',
        stdout: '',
      }),
    }),
    (error) => error.outcome === 'unknown'
  );
  await assert.rejects(
    run({
      request,
      workerPid: 1234,
      bootId: '00000000-0000-4000-8000-000000000002',
      execute: async () => assert.fail('must not execute'),
    }),
    (error) => error.outcome === 'rejected'
  );
});

test('paired switches check the rollback at admission and delayed execution', async () => {
  const rollback = fixture().plan;
  const plan = {...rollback, tag:'e'.repeat(32), expected:rollback.target,
    target:rollback.expected, delay_seconds:10, rollback};
  const request = {...fixture(), action:'arm', plan, plan_sha256:hash(json(plan))};
  validateRequest(request, 'qn90a');
  await run({request, workerPid:1234, bootId:plan.boot_id, execute:async command => {
    assert.equal(command.split('deadline=$(systemctl show -p NextElapseUSecMonotonic').length - 1, 1);
    assert.equal(command.split('deadline=$$(systemctl show -p NextElapseUSecMonotonic').length - 1, 1);
    assert.ok(command.includes('$${deadline#NextElapseUSecMonotonic=}'));
    assert.ok(command.includes(hash(json(rollback, true))));
    assert.ok(command.includes('($1 + 40)'));
    assert.ok(command.includes('($$1 + 30)'));
    return {exit_code:0, timed_out:false, stdout:'NATIVE_RESCUE_ARMED\n', stderr:''};
  }});
});
