'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const {
  files,
  installScript,
  run,
  snapshotScript,
  validateRequest,
} = require('../agent/service/hub-deployment');

const boot = '00000000-0000-4000-8000-000000000001';
const firmware = 'T-NKM2AKUC-2310.0';
const digest = 'a'.repeat(64);
const otherDigest = 'b'.repeat(64);
function request(action = 'snapshot') {
  return {
    id: 'hub-request-00000001',
    action,
    model: 'qn90a',
    firmware,
    architecture: 'armv7l',
    boot_id: boot,
  };
}
function output(version = '1.2.3', fileDigest = digest) {
  const sections = {
    boot: boot + '\n',
    uptime: '123.45 0.0\n',
    packages:
      [
        'MiniHub001',
        'MiniHub001.Hub',
        'wgt',
        version,
        'true',
        'false',
        'false',
        'false',
      ].join('|') + '\n',
    files: files('qn90a')
      .map((path) => path + '|' + fileDigest + '\n')
      .join(''),
    foreground:
      'memory/appfw/current_fullscreen_appid, value = MiniHub001.Hub (String)\n',
    developer: 'db/sdk/develop/ip, value = 127.0.0.1 (String)\n',
    installer: 'idle\n',
  };
  return Object.entries(sections)
    .map(
      ([name, value]) =>
        'COUCHROOT_HUB:BEGIN:' +
        name +
        '\n' +
        value +
        'COUCHROOT_HUB:END:' +
        name +
        '\n'
    )
    .join('');
}
const success = (stdout = '') => ({
  exit_code: 0,
  timed_out: false,
  stdout,
  stderr: '',
});

test('unified inventory accepts previous packages and adds the same new files on both models', () => {
  assert.deepEqual(files('s90d'), files('qn90a'));
  assert.ok(files('s90d').some((path) => path.endsWith('/device.js')));
  assert.ok(files('s90d').some((path) => path.endsWith('/qn90a-idle.js')));
});

test('Hub schemas are closed and permit only fixed MiniHub001 evidence paths', () => {
  const snapshot = request();
  assert.equal(validateRequest(snapshot, 'qn90a'), snapshot);
  for (const wrong of [
    { ...snapshot, command: 'id' },
    { ...snapshot, model: 's90d' },
    { ...snapshot, boot_id: 'other' },
    { ...snapshot, action: 'exec' },
    {
      ...request('install'),
      expected_version: '1.2.2',
      target_version: '1.2.3',
      package_sha256: digest,
      before_files: { '/etc/passwd': digest },
      after_files: { [files('qn90a')[0]]: digest },
    },
  ])
    assert.throws(() => validateRequest(wrong, 'qn90a'));
});

test('snapshot and install commands are fixed, guarded and loopback-bound', () => {
  const snapshot = snapshotScript(request(), firmware, 'qn90a');
  assert.match(snapshot, /value = 127\.0\.0\.1/);
  assert.match(snapshot, /pragma quick_check/);
  assert.match(snapshot, /MiniHub001/);
  const install = {
    ...request('install'),
    expected_version: '1.2.2',
    target_version: '1.2.3',
    package_sha256: digest,
    before_files: { [files('qn90a')[0]]: otherDigest },
    after_files: { [files('qn90a')[0]]: digest },
  };
  const script = installScript(install, firmware).script;
  assert.match(script, /\/usr\/bin\/pkgcmd -i -t wgt -p/);
  assert.match(script, / -q -G\n/);
  assert.match(script, /hub-hub-request-00000001\.wgt/);
  assert.match(
    script,
    /\/opt\/usr\/home\/owner\/share\/tmp\/sdk_tools\/hub-hub-request-00000001\.wgt/
  );
  assert.ok(!script.includes('/sdk_tools/tmp'));
  assert.match(script, /chmod 444/);
  assert.match(script, /chsmack -a User/);
  assert.match(script, /stat -c %u:%g/);
  assert.ok(!script.includes('chown'));
  assert.ok(!script.includes('/opt/couchroot-agent/files'));
  assert.match(script, /COUCHROOT_HUB:EVENT:INSTALL_START/);
  assert.ok(!script.includes('/etc/passwd'));
});

test('snapshot returns normalized state and install verifies version and bytes', async () => {
  const inspected = await run({
    request: request(),
    firmware,
    bootId: boot,
    execute: async () => success(output()),
  });
  assert.equal(inspected.snapshot.packages[0][3], '1.2.3');
  assert.equal(inspected.snapshot.developer_host, '127.0.0.1');
  assert.equal(inspected.snapshot.installer_idle, true);
  const install = {
    ...request('install'),
    expected_version: '1.2.2',
    target_version: '1.2.3',
    package_sha256: digest,
    before_files: { [files('qn90a')[0]]: otherDigest },
    after_files: { [files('qn90a')[0]]: digest },
  };
  const result = await run({
    request: install,
    firmware,
    bootId: boot,
    execute: async (command) =>
      success(
        command.includes('pkgcmd -i')
          ? 'COUCHROOT_HUB:EVENT:INSTALL_START\ninstalled\n'
          : output()
      ),
  });
  assert.equal(result.install.verified, true);
  assert.deepEqual(result.install.mismatches, []);
});

test('readback drift is reported without hiding the installed snapshot', async () => {
  const install = {
    ...request('install'),
    expected_version: '1.2.2',
    target_version: '1.2.3',
    package_sha256: digest,
    before_files: { [files('qn90a')[0]]: otherDigest },
    after_files: { [files('qn90a')[0]]: digest },
  };
  const result = await run({
    request: install,
    firmware,
    bootId: boot,
    execute: async (command) =>
      success(
        command.includes('pkgcmd -i')
          ? 'COUCHROOT_HUB:EVENT:INSTALL_START\n'
          : output('1.2.2', otherDigest)
      ),
  });
  assert.equal(result.install.verified, false);
  assert.ok(result.install.mismatches.includes('registration'));
  assert.ok(result.install.mismatches.includes(files('qn90a')[0]));
  assert.equal(result.install.snapshot.packages[0][3], '1.2.2');
});

test('only a failure after the install marker is uncertain', async () => {
  const install = {
    ...request('install'),
    expected_version: '1.2.2',
    target_version: '1.2.3',
    package_sha256: digest,
    before_files: { [files('qn90a')[0]]: otherDigest },
    after_files: { [files('qn90a')[0]]: digest },
  };
  for (const [stdout, outcome] of [
    ['guard refused\n', 'failed'],
    ['COUCHROOT_HUB:EVENT:INSTALL_START\nlost\n', 'unknown'],
  ])
    await assert.rejects(
      run({
        request: install,
        firmware,
        bootId: boot,
        execute: async () => ({
          exit_code: 1,
          timed_out: false,
          stdout,
          stderr: '',
        }),
      }),
      (error) =>
        error.outcome === outcome &&
        error.message.includes(outcome === 'unknown' ? 'lost' : 'guard refused')
    );
});

test('backup uses derived paths and requires complete hash evidence', async () => {
  const backup = {
    ...request('backup'),
    run_id: '20261025T000000Z-deadbeef',
    action_id: '001-hub',
    attempt: '0123abcd',
    expected_version: '1.2.3',
    expected_files: { [files('qn90a')[0]]: digest },
  };
  const where = '/opt/minimal-tv-setup/' + backup.run_id + '/001-hub-0123abcd';
  const manifest =
    digest +
    '  ' +
    where +
    '/packages.db\n' +
    otherDigest +
    '  ' +
    where +
    '/installed-files.tar\n' +
    otherDigest +
    '  ' +
    where +
    '/catalog.db\n';
  const result = await run({
    request: backup,
    firmware,
    bootId: boot,
    execute: async (command) => {
      assert.ok(command.includes('.backup ' + where + '/packages.db'));
      assert.ok(
        command.includes("tar -cf '" + where + "/installed-files.tar'")
      );
      return success(manifest);
    },
  });
  assert.equal(result.backup.database_backup, where + '/packages.db');
  assert.equal(Object.keys(result.backup.backup_files).length, 3);
  await assert.rejects(
    run({
      request: backup,
      firmware,
      bootId: boot,
      execute: async () => success(manifest.replace(where, '/tmp/foreign')),
    })
  );
});

test('recovery verifies retained backup hashes through fixed derived paths', async () => {
  const verify = {
    ...request('verify-backup'),
    run_id: '20261025T000000Z-deadbeef',
    action_id: '001-hub',
    attempt: '0123abcd',
    database_sha256: digest,
    archive_sha256: otherDigest,
    catalog_sha256: digest,
  };
  assert.equal(validateRequest(verify, 'qn90a'), verify);
  const result = await run({
    request: verify,
    firmware,
    bootId: boot,
    execute: async (command) => {
      assert.ok(
        command.includes(
          '/opt/minimal-tv-setup/20261025T000000Z-deadbeef/001-hub-0123abcd/packages.db'
        )
      );
      assert.ok(command.includes(digest));
      assert.ok(command.includes(otherDigest));
      assert.ok(!command.includes('pkgcmd'));
      return success('');
    },
  });
  assert.equal(result['verify-backup'].verified, true);
  assert.throws(() =>
    validateRequest({ ...verify, command: 'cat /etc/passwd' }, 'qn90a')
  );
});
