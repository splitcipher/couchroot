'use strict';
// Survey and execute closed SDK-host transitions created by tvsetup.native_rescue.
// Request bytes never become shell; every command below is generated locally.
const net = require('net');
const { hash } = require('./policy');
const { bootGuard } = require('./worker-processes');

const DIGEST = /^[a-f0-9]{64}$/;
const BOOT = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/;
const quote = (value) => "'" + value.replace(/'/g, "'\\''") + "'";
function json(value, spacing = false) {
  if (Array.isArray(value))
    return (
      '[' + value.map((v) => json(v, spacing)).join(spacing ? ', ' : ',') + ']'
    );
  if (value && typeof value === 'object')
    return (
      '{' +
      Object.keys(value)
        .sort()
        .map(
          (k) =>
            JSON.stringify(k) + (spacing ? ': ' : ':') + json(value[k], spacing)
        )
        .join(spacing ? ', ' : ',') +
      '}'
    );
  return JSON.stringify(value);
}
function address(value) {
  return (
    typeof value === 'string' &&
    net.isIPv4(value) &&
    value.split('.').map(Number).join('.') === value &&
    value !== '0.0.0.0'
  );
}
function validatePlan(value, device) {
  const required = [
      'architecture',
      'binary_sha256',
      'boot_id',
      'code_directory',
      'delay_seconds',
      'expected',
      'firmware',
      'model',
      'schema',
      'tag',
      'target',
    ],
    allowed = new Set([...required, 'firmware_file_sha256', 'rollback']);
  if (
    !value ||
    typeof value !== 'object' ||
    Array.isArray(value) ||
    Object.keys(value).some((k) => !allowed.has(k)) ||
    required.some((k) => !Object.prototype.hasOwnProperty.call(value, k)) ||
    value.schema !== 1 ||
    !['qn90a', 's90d'].includes(value.model) ||
    value.model !== device ||
    typeof value.firmware !== 'string' ||
    !/^[A-Z0-9.-]+$/.test(value.firmware) ||
    typeof value.architecture !== 'string' ||
    !/^[a-z0-9_]+$/.test(value.architecture) ||
    !BOOT.test(value.boot_id || '') ||
    !/^\/opt\/couchroot-native-recovery\/[a-f0-9]{32}\/code$/.test(
      value.code_directory || ''
    ) ||
    !DIGEST.test(value.binary_sha256 || '') ||
    (value.firmware_file_sha256 !== undefined &&
      !DIGEST.test(value.firmware_file_sha256)) ||
    !address(value.expected) ||
    !address(value.target) ||
    (value.expected !== '127.0.0.1' && value.target !== '127.0.0.1') ||
    value.expected === value.target ||
    !/^[a-f0-9]{32}$/.test(value.tag || '') ||
    !Number.isInteger(value.delay_seconds) ||
    value.delay_seconds < 5 ||
    value.delay_seconds > 300
  )
    throw Error('Invalid SDK rescue plan');
  if (value.rollback !== undefined) {
    const peer = value.rollback;
    if (!peer || typeof peer !== 'object' || 'rollback' in peer)
      throw Error('Invalid paired rollback');
    validatePlan(peer, device);
    if (
      [
        'model',
        'boot_id',
        'code_directory',
        'binary_sha256',
        'firmware',
        'architecture',
        'firmware_file_sha256',
      ].some((key) => peer[key] !== value[key]) ||
      peer.expected !== value.target ||
      peer.target !== value.expected ||
      peer.tag === value.tag ||
      peer.delay_seconds <= value.delay_seconds + 30
    )
      throw Error('Paired rollback does not protect this switch');
  }
  return value;
}
function validateRequest(value, device) {
  if (
    value &&
    typeof value === 'object' &&
    !Array.isArray(value) &&
    value.action === 'survey'
  ) {
    if (
      Object.keys(value).sort().join('|') !==
        'action|architecture|boot_id|firmware|id|model|worker_sha256' ||
      value.model !== device ||
      !['qn90a', 's90d'].includes(device) ||
      typeof value.firmware !== 'string' ||
      !/^[A-Z0-9.-]+$/.test(value.firmware) ||
      typeof value.architecture !== 'string' ||
      !/^[a-z0-9_]+$/.test(value.architecture) ||
      !BOOT.test(value.boot_id || '') ||
      !DIGEST.test(value.worker_sha256 || '')
    )
      throw Error('Invalid SDK rescue survey');
    return value;
  }
  if (
    !value ||
    typeof value !== 'object' ||
    Array.isArray(value) ||
    Object.keys(value).sort().join('|') !==
      'action|id|plan|plan_sha256|worker_sha256' ||
    !['arm', 'inspect', 'retire', 'settle'].includes(value.action) ||
    !DIGEST.test(value.worker_sha256 || '')
  )
    throw Error('Invalid SDK rescue request');
  validatePlan(value.plan, device);
  if (value.action === 'settle' && !value.plan.rollback)
    throw Error('Settlement requires a paired forward plan');
  if (value.plan_sha256 !== hash(json(value.plan)))
    throw Error('SDK rescue plan digest mismatch');
  return value;
}
function identityGuards(plan) {
  let script =
    'set -eu\nexport PATH=/usr/bin:/bin\n' +
    'export DBUS_SYSTEM_BUS_ADDRESS=kernel:path=/sys/fs/kdbus/0-system/bus\n' +
    'test "$(id -u)" = 0\n' +
    bootGuard(plan.boot_id) +
    'grep -qx ' +
    quote('Version=' + plan.firmware + ';') +
    ' /etc/prd_info.ini\n' +
    'test "$(uname -m)" = ' +
    quote(plan.architecture) +
    '\n';
  if (plan.firmware_file_sha256)
    script +=
      'test ! -L /etc/prd_info.ini\n' +
      'test "$(sha256sum /etc/prd_info.ini | cut -d " " -f 1)" = ' +
      plan.firmware_file_sha256 +
      '\n';
  return script;
}
function guards(plan, workerSha256, workerPid, action) {
  if (!Number.isInteger(workerPid) || workerPid <= 1)
    throw Error('Invalid native worker identity');
  const code = plan.code_directory,
    binary = code + '/sdk-host-recovery',
    unit = 'couchroot-native-rescue-' + plan.tag,
    description = 'couchroot-native-rescue:' + hash(json(plan, true));
  let script = identityGuards(plan);
  script += 'test "$(readlink -f ' + quote(code) + ')" = ' + quote(code) + '\n';
  for (const directory of [
    '/opt',
    '/opt/couchroot-native-recovery',
    code.slice(0, -'/code'.length),
    code,
  ])
    script +=
      'test ! -L ' +
      quote(directory) +
      '; test -d ' +
      quote(directory) +
      '\n' +
      'case "$(stat -c %u:%g:%a ' +
      quote(directory) +
      ')" in 0:0:700|0:0:755|0:0:500|0:0:555) ;; *) exit 1;; esac\n';
  script +=
    'test -f ' +
    quote(binary) +
    '\n' +
    'test ! -L ' +
    quote(binary) +
    '\n' +
    'test "$(stat -c %u:%g:%a ' +
    quote(binary) +
    ')" = 0:0:500\n' +
    'test "$(sha256sum ' +
    quote(binary) +
    ' | cut -d " " -f 1)" = ' +
    plan.binary_sha256 +
    '\n' +
    'test "$(sha256sum /proc/' +
    workerPid +
    '/exe | cut -d " " -f 1)" = ' +
    workerSha256 +
    '\n' +
    'current=$(vconftool get db/sdk/develop/ip)\n' +
    'test "$current" = ' +
    quote('db/sdk/develop/ip, value = ' + plan.expected + ' (String)');
  if (action === 'retire') script += '\n';
  else
    script +=
      ' || test "$current" = ' +
      quote('db/sdk/develop/ip, value = ' + plan.target + ' (String)') +
      '\n';
  if (action !== 'arm')
    script +=
      'test "$(systemctl show -p Description ' +
      unit +
      '.service)" = ' +
      quote('Description=' + description) +
      '\n' +
      'test "$(systemctl show -p RemainAfterExit ' +
      unit +
      '.service)" = RemainAfterExit=yes\n';
  return { script, unit, description };
}
const deadlineAwk =
  'BEGIN {ok=0; units["w"]=604800000000; units["d"]=86400000000; ' +
  'units["h"]=3600000000; units["min"]=60000000; units["s"]=1000000; ' +
  'units["ms"]=1000; units["us"]=1; ' +
  'if (deadline ~ /^[0-9]+$/) value=deadline+0; else { ' +
  'n=split(deadline,parts," "); previous=1e20; value=0; ' +
  'for (i=1;i<=n;i++) { token=parts[i]; ' +
  'if (token !~ /^[0-9]+([.][0-9]+)?(w|d|h|min|s|ms|us)$/) exit 1; ' +
  'unit=token; sub(/^[0-9]+([.][0-9]+)?/,"",unit); ' +
  'scale=units[unit]; if (!scale || scale>=previous) exit 1; ' +
  'value+=(token+0)*scale; previous=scale; } } } ';

function rollbackGuard(plan, margin) {
  const peer = plan.rollback;
  if (!peer) return '';
  const unit = 'couchroot-native-rescue-' + peer.tag;
  let script = '';
  for (const [suffix, property, expected] of [
    [
      'service',
      'Description',
      'couchroot-native-rescue:' + hash(json(peer, true)),
    ],
    ['service', 'RemainAfterExit', 'yes'],
    ['service', 'ActiveState', 'inactive'],
    ['service', 'ExecMainStartTimestampMonotonic', '0'],
    ['service', 'MainPID', '0'],
    ['timer', 'ActiveState', 'active'],
  ])
    script +=
      'test "$(systemctl show -p ' +
      property +
      ' ' +
      unit +
      '.' +
      suffix +
      ')" = ' +
      quote(property + '=' + expected) +
      '\n';
  // Uptime includes suspend: this comparison can refuse conservatively, but
  // cannot grant extra time. awk avoids 32-bit shell arithmetic overflow.
  return (
    script +
    'deadline=$(systemctl show -p NextElapseUSecMonotonic ' +
    unit +
    '.timer)\n' +
    'deadline=${deadline#NextElapseUSecMonotonic=}\n' +
    'awk -v deadline="$deadline" ' +
    quote(
      deadlineAwk +
        'NF == 2 && $1 ~ /^[0-9]+([.][0-9]+)?$/ {ok=(value > ($1 + ' +
        margin +
        ') * 1000000)} END {exit !ok}'
    ) +
    ' /proc/uptime\n'
  );
}
function settlementGuard(plan) {
  if (!plan.rollback) throw Error('Settlement requires a paired forward plan');
  const unit = 'couchroot-native-rescue-' + plan.tag;
  const rollback = 'couchroot-native-rescue-' + plan.rollback.tag;
  let script =
    'test "$(vconftool get db/sdk/develop/ip)" = ' +
    quote('db/sdk/develop/ip, value = ' + plan.expected + ' (String)') +
    '\n';
  for (const [name, value, active, result] of [
    [unit, plan, 'failed', null],
    [rollback, plan.rollback, 'active', 'success'],
  ]) {
    const properties = {
      Description: 'couchroot-native-rescue:' + hash(json(value, true)),
      RemainAfterExit: 'yes',
      ActiveState: active,
      MainPID: '0',
    };
    if (result)
      Object.assign(properties, { Result: result, ExecMainStatus: '0' });
    for (const [prop, expected] of Object.entries(properties))
      script +=
        'test "$(systemctl show -p ' +
        prop +
        ' ' +
        name +
        '.service)" = ' +
        quote(prop + '=' + expected) +
        '\n';
    script +=
      'started=$(systemctl show -p ExecMainStartTimestampMonotonic ' +
      name +
      '.service)\nstarted=${started#ExecMainStartTimestampMonotonic=}\ncase "$started" in ""|*[!0-9]*) exit 1;; esac\ntest "$started" != 0\n';
  }
  script +=
    'result=$(systemctl show -p Result ' +
    unit +
    '.service)\ntest "$result" != Result=success\ntest "$result" != Result=\n';
  script +=
    'test "$(systemctl show -p NextElapseUSecMonotonic ' +
    rollback +
    '.timer)" = NextElapseUSecMonotonic=infinity\n';
  script +=
    'test "$(systemctl show --all -p Job ' +
    unit +
    '.service)" = Job=\ncase "$(systemctl show -p ActiveState ' +
    unit +
    '.timer)" in\nActiveState=active) systemctl stop ' +
    unit +
    '.timer;;\nActiveState=inactive) :;;\n*) exit 1;;\nesac\n';
  for (const [prop, expected] of [
    ['MainPID', '0'],
    ['ActiveState', 'failed'],
  ])
    script +=
      'test "$(systemctl show -p ' +
      prop +
      ' ' +
      unit +
      '.service)" = ' +
      prop +
      '=' +
      expected +
      '\n';
  return (
    script +
    'test "$(systemctl show --all -p Job ' +
    unit +
    '.service)" = Job=\ntest "$(systemctl show -p ActiveState ' +
    unit +
    '.timer)" = ActiveState=inactive\necho NATIVE_RESCUE_SETTLED_FAILED\n'
  );
}
function armScript(plan, workerSha256, workerPid) {
  const guarded = guards(plan, workerSha256, workerPid, 'arm');
  const unit = guarded.unit,
    binary = plan.code_directory + '/sdk-host-recovery';
  let script = guarded.script + rollbackGuard(plan, plan.delay_seconds + 30);
  for (const suffix of ['.service', '.timer'])
    script +=
      'test "$(systemctl show -p LoadState ' +
      unit +
      suffix +
      ')" = LoadState=not-found\n';
  const invocation =
    identityGuards(plan) +
    'test ! -L ' +
    quote(binary) +
    '\ntest -f ' +
    quote(binary) +
    '\ntest "$(sha256sum ' +
    quote(binary) +
    ' | cut -d " " -f 1)" = ' +
    plan.binary_sha256 +
    '\n' +
    rollbackGuard(plan, 30) +
    '/usr/bin/env -i PATH=/usr/bin:/bin ' +
    quote(binary) +
    ' set ' +
    quote(plan.expected) +
    ' ' +
    quote(plan.target) +
    ' 0\n' +
    '/usr/bin/systemctl restart sdbd.service\n';
  script +=
    'systemd-run --unit=' +
    unit +
    ' --description=' +
    quote(guarded.description) +
    ' --on-active=' +
    plan.delay_seconds +
    's --timer-property=AccuracySec=1s ' +
    '-p Type=oneshot -p RemainAfterExit=yes -p User=0 -p Group=0 -p SmackProcessLabel=System ' +
    '-p PrivateMounts=yes -p BindReadOnlyPaths=' +
    quote(plan.code_directory) +
    ' /bin/sh -c ' +
    // Preserve shell parameter expansion through systemd's ExecStart expansion.
    quote(invocation.replace(/\$/g, '$$$$')) +
    // Samsung's systemd-run reports the new timer on stderr too. Neither
    // stream is operation evidence; the fixed marker and systemctl guards are.
    ' >/dev/null 2>&1\n' +
    'test "$(systemctl show -p ActiveState ' +
    unit +
    '.timer)" = ActiveState=active\n' +
    'test "$(systemctl show -p ExecMainStartTimestampMonotonic ' +
    unit +
    '.service)" = ExecMainStartTimestampMonotonic=0\n' +
    "printf 'NATIVE_RESCUE_ARMED\\n'\n";
  return script;
}
async function survey({ request, execute, workerPid, bootId }) {
  if (bootId !== request.boot_id)
    throw Object.assign(Error('SDK rescue boot identity changed'), {
      outcome: 'rejected',
    });
  let script = identityGuards(request);
  script +=
    'test "$(sha256sum /proc/' +
    workerPid +
    '/exe | cut -d " " -f 1)" = ' +
    request.worker_sha256 +
    '\n' +
    "printf 'NATIVE_RESCUE_SURVEY\\n'\n" +
    'vconftool get db/sdk/develop/ip\n' +
    'sha256sum /opt/couchroot-native-recovery/*/code/sdk-host-recovery\n';
  const result = await execute(script, 10000);
  if (
    !result ||
    result.exit_code !== 0 ||
    result.timed_out !== false ||
    result.stderr ||
    typeof result.stdout !== 'string' ||
    result.stdout.length > 8192
  )
    throw Object.assign(Error('SDK rescue survey failed'), {
      outcome: 'failed',
    });
  const lines = result.stdout.trim().split('\n');
  const match =
    lines[1] &&
    lines[1].match(/^db\/sdk\/develop\/ip, value = (\S+) \(String\)$/);
  if (lines[0] !== 'NATIVE_RESCUE_SURVEY' || !match || !address(match[1]))
    throw Error('SDK rescue survey response was malformed');
  const helpers = [];
  for (const line of lines.slice(2)) {
    const helper = line.match(
      /^([a-f0-9]{64})  (\/opt\/couchroot-native-recovery\/[a-f0-9]{32}\/code)\/sdk-host-recovery$/
    );
    if (!helper) throw Error('SDK rescue helper evidence was malformed');
    helpers.push({ binary_sha256: helper[1], code_directory: helper[2] });
  }
  if (helpers.length !== 1)
    throw Error('Expected exactly one retained SDK recovery helper');
  return { action: 'survey', developer_host: match[1], helpers };
}
async function run({ request, execute, workerPid, bootId }) {
  if (request.action === 'survey')
    return survey({ request, execute, workerPid, bootId });
  const plan = request.plan;
  if (bootId !== plan.boot_id) {
    const error = Error('SDK rescue boot identity changed');
    error.outcome = 'rejected';
    throw error;
  }
  const guarded = guards(
    plan,
    request.worker_sha256,
    workerPid,
    request.action
  );
  let script = guarded.script;
  const unit = guarded.unit;
  let marker;
  if (request.action === 'arm') {
    marker = 'NATIVE_RESCUE_ARMED';
    script = armScript(plan, request.worker_sha256, workerPid);
  } else if (request.action === 'inspect') {
    marker = 'NATIVE_RESCUE_INSPECTED';
    script +=
      "printf '" +
      marker +
      "\\n'\n" +
      'systemctl show -p ActiveState -p NextElapseUSecMonotonic ' +
      unit +
      '.timer\n' +
      'systemctl show -p ActiveState -p Result -p ExecMainStatus -p ExecMainStartTimestampMonotonic -p MainPID ' +
      unit +
      '.service\n' +
      'systemctl show --all -p Job ' +
      unit +
      '.service\n';
  } else if (request.action === 'settle') {
    marker = 'NATIVE_RESCUE_SETTLED_FAILED';
    script += settlementGuard(plan);
  } else {
    marker = 'NATIVE_RESCUE_RETIRED_UNFIRED';
    script +=
      'systemctl stop ' +
      unit +
      '.timer\n' +
      'test "$(systemctl show --all -p Job ' +
      unit +
      '.service)" = Job=\n';
    for (const [property, expected] of [
      ['ExecMainStartTimestampMonotonic', '0'],
      ['MainPID', '0'],
      ['ActiveState', 'inactive'],
    ])
      script +=
        'test "$(systemctl show -p ' +
        property +
        ' ' +
        unit +
        '.service)" = ' +
        property +
        '=' +
        expected +
        '\n';
    script +=
      'test "$(systemctl show -p ActiveState ' +
      unit +
      '.timer)" = ActiveState=inactive\n' +
      "printf '" +
      marker +
      "\\n'\n";
  }
  const result = await execute(script, 10000);
  if (
    !result ||
    result.exit_code !== 0 ||
    result.timed_out !== false ||
    result.stderr ||
    typeof result.stdout !== 'string'
  ) {
    // The retirement may have stopped the timer before a later guard failed.
    const error = Error('SDK rescue outcome requires inspection');
    error.outcome = 'unknown';
    throw error;
  }
  const lines = result.stdout.trim().split('\n');
  if (
    (['arm', 'retire', 'settle'].includes(request.action) &&
      result.stdout !== marker + '\n') ||
    (request.action === 'inspect' && lines[0] !== marker)
  ) {
    const error = Error('SDK rescue response was incomplete');
    error.outcome = 'unknown';
    throw error;
  }
  return {
    action: request.action,
    tag: plan.tag,
    ...(request.action === 'inspect' ? { output: result.stdout } : {}),
  };
}
module.exports = {
  json,
  validatePlan,
  validateRequest,
  run,
  rollbackGuard,
  settlementGuard,
};
