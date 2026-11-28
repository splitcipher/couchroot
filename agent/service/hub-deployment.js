'use strict';
// Authenticated MiniHub001 administration with internally generated commands.
// Request data selects bounded evidence and digests; it never supplies shell or paths.
const { bootGuard } = require('./worker-processes');

const DIGEST = /^[a-f0-9]{64}$/;
const BOOT = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/;
const ID = /^[-a-zA-Z0-9]{16,64}$/;
const NAME = /^[-a-zA-Z0-9]{1,64}$/;
const VERSION = /^[0-9A-Za-z][0-9A-Za-z.-]{0,63}$/;
const PKG_DB = '/opt/dbspace/.pkgmgr_parser.db';
const WAS_DB = '/opt/dbspace/.webappservice.db';
const PREFIX = '/opt/usr/apps/MiniHub001/res/wgt/';
const COMMON_FILES = [
  'index.html',
  'style.css',
  'bridge.js',
  'presentation.js',
  'model.js',
  'feedback.js',
  'device.js',
  'telemetry.js',
  'hub.js',
  'icon.png',
  'config.xml',
  'telemetry-service.js',
  'qn90a-idle.js',
];
const quote = (value) => "'" + value.replace(/'/g, "'\\''") + "'";
const files = () => COMMON_FILES.map((name) => PREFIX + name);
const marker = (kind, name) => 'COUCHROOT_HUB:' + kind + ':' + name;

function check(ok, message = 'Invalid Hub administration request') {
  if (!ok) throw Error(message);
}

function validFiles(value, device) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false;
  const allowed = new Set(files(device));
  const entries = Object.entries(value);
  return (
    entries.length > 0 &&
    entries.length <= allowed.size &&
    entries.every(
      ([path, digest]) =>
        allowed.has(path) && (digest === null || DIGEST.test(digest || ''))
    )
  );
}

function validateRequest(value, device) {
  check(value && typeof value === 'object' && !Array.isArray(value));
  const common = [
      'action',
      'architecture',
      'boot_id',
      'firmware',
      'id',
      'model',
    ],
    fields = {
      snapshot: common,
      launch: common,
      backup: common.concat([
        'action_id',
        'attempt',
        'expected_files',
        'expected_version',
        'run_id',
      ]),
      'verify-backup': common.concat([
        'action_id',
        'archive_sha256',
        'attempt',
        'catalog_sha256',
        'database_sha256',
        'run_id',
      ]),
      install: common.concat([
        'after_files',
        'before_files',
        'expected_version',
        'package_sha256',
        'target_version',
      ]),
    };
  check(Object.prototype.hasOwnProperty.call(fields, value.action));
  check(
    Object.keys(value).sort().join('|') ===
      fields[value.action].sort().join('|')
  );
  check(
    ['qn90a', 's90d'].includes(value.model) &&
      value.model === device &&
      value.architecture === 'armv7l' &&
      typeof value.firmware === 'string' &&
      /^[A-Z0-9.-]+$/.test(value.firmware) &&
      BOOT.test(value.boot_id || '') &&
      ID.test(value.id || '')
  );
  if (value.action === 'backup') {
    check(
      ID.test(value.run_id || '') &&
        NAME.test(value.action_id || '') &&
        /^[a-f0-9]{8}$/.test(value.attempt || '') &&
        VERSION.test(value.expected_version || '') &&
        validFiles(value.expected_files, device)
    );
  }
  if (value.action === 'install') {
    check(
      DIGEST.test(value.package_sha256 || '') &&
        VERSION.test(value.expected_version || '') &&
        VERSION.test(value.target_version || '') &&
        validFiles(value.before_files, device) &&
        validFiles(value.after_files, device)
    );
  }
  if (value.action === 'verify-backup') {
    check(
      ID.test(value.run_id || '') &&
        NAME.test(value.action_id || '') &&
        /^[a-f0-9]{8}$/.test(value.attempt || '') &&
        DIGEST.test(value.database_sha256 || '') &&
        DIGEST.test(value.archive_sha256 || '') &&
        (device === 'qn90a'
          ? DIGEST.test(value.catalog_sha256 || '')
          : value.catalog_sha256 === null)
    );
  }
  return value;
}

function baseGuard(request, firmware) {
  return (
    'set -eu\nexport PATH=/usr/bin:/bin\n' +
    'test "$(id -u)" = 0\n' +
    bootGuard(request.boot_id) +
    'grep -qx ' +
    quote('Version=' + firmware + ';') +
    ' /etc/prd_info.ini\n' +
    'test "$(uname -m)" = armv7l\n' +
    'vconftool get db/sdk/develop/ip | grep -Fx ' +
    quote('db/sdk/develop/ip, value = 127.0.0.1 (String)') +
    ' >/dev/null\n'
  );
}

function idleGuard() {
  return '! ps -eo comm | grep -E "^(pkgcmd|pkgmgr|wrt-installer|wgt-installer)$"\n';
}

function registrationGuard(version) {
  const query =
    "SELECT count(*) FROM package_info WHERE package='MiniHub001' AND mainapp_id='MiniHub001.Hub' AND package_type='wgt' AND package_version='" +
    version +
    "' AND package_removable='true' AND package_preload='false' AND package_readonly='false' AND package_system='false';";
  return (
    'test "$(sqlite3 -readonly ' +
    quote(PKG_DB) +
    ' ' +
    quote(query) +
    ')" = 1\n'
  );
}

function hashGuard(path, digest) {
  if (digest === null)
    return 'test ! -e ' + quote(path) + ' && test ! -L ' + quote(path) + '\n';
  return (
    'test ! -L ' +
    quote(path) +
    '\ntest -f ' +
    quote(path) +
    '\ntest "$(sha256sum ' +
    quote(path) +
    ' | cut -d " " -f 1)" = ' +
    digest +
    '\n'
  );
}

function fileGuards(expected) {
  return Object.entries(expected)
    .map(([path, digest]) => hashGuard(path, digest))
    .join('');
}

function section(script, name, command) {
  return (
    script +
    "printf '" +
    marker('BEGIN', name) +
    "\\n'\n" +
    command +
    "printf '" +
    marker('END', name) +
    "\\n'\n"
  );
}

function snapshotScript(request, firmware, device) {
  let script = baseGuard(request, firmware);
  script +=
    'test "$(sqlite3 -readonly ' +
    quote(PKG_DB) +
    " 'pragma quick_check;')\" = ok\n";
  script = section(script, 'boot', 'cat /proc/sys/kernel/random/boot_id\n');
  script = section(script, 'uptime', 'cat /proc/uptime\n');
  const query =
    "SELECT package,mainapp_id,package_type,package_version,package_removable,package_preload,package_readonly,package_system FROM package_info WHERE package='MiniHub001';";
  script = section(
    script,
    'packages',
    'sqlite3 -readonly -separator "|" ' +
      quote(PKG_DB) +
      ' ' +
      quote(query) +
      '\n'
  );
  let fileCommands = '';
  for (const path of files(device)) {
    fileCommands +=
      'if test -L ' +
      quote(path) +
      '; then exit 82; elif test -e ' +
      quote(path) +
      '; then test -f ' +
      quote(path) +
      '; printf ' +
      quote(path + '|') +
      '; sha256sum ' +
      quote(path) +
      ' | cut -d " " -f 1; else printf ' +
      quote(path + '|-\\n') +
      '; fi\n';
  }
  script = section(script, 'files', fileCommands);
  for (const [name, key] of [
    ['foreground', 'memory/appfw/current_fullscreen_appid'],
    ['developer', 'db/sdk/develop/ip'],
  ])
    script = section(script, name, 'vconftool get ' + key + '\n');
  script = section(
    script,
    'installer',
    'if ps -eo comm | grep -E "^(pkgcmd|pkgmgr|wrt-installer|wgt-installer)$" >/dev/null; then echo busy; else echo idle; fi\n'
  );
  return script;
}

function block(output, name) {
  const begin = marker('BEGIN', name) + '\n',
    end = '\n' + marker('END', name),
    start = output.indexOf(begin);
  check(start >= 0, 'Incomplete Hub snapshot: ' + name);
  const stop = output.indexOf(end, start + begin.length);
  check(stop >= 0, 'Incomplete Hub snapshot: ' + name);
  return output.slice(start + begin.length, stop);
}

function parseSnapshot(output, request) {
  check(typeof output === 'string' && output.length <= 65536);
  const boot = block(output, 'boot').trim(),
    uptime = Number(block(output, 'uptime').trim().split(/\s+/)[0]);
  check(boot === request.boot_id && Number.isFinite(uptime) && uptime >= 0);
  const packageText = block(output, 'packages').trim();
  const packages = packageText
    ? packageText.split('\n').map((line) => {
        const row = line.split('|');
        check(
          row.length === 8 &&
            row.every(
              (value) =>
                typeof value === 'string' &&
                value.length <= 128 &&
                !/[\u0000-\u001f\u007f]/.test(value)
            ),
          'Invalid Hub package registration'
        );
        return row;
      })
    : [];
  check(
    packages.length <= 1 &&
      (!packages.length || packages[0][0] === 'MiniHub001')
  );
  const installed = {};
  const fileText = block(output, 'files');
  for (const line of fileText.split('\n')) {
    if (!line) continue;
    const split = line.lastIndexOf('|'),
      path = line.slice(0, split),
      digest = line.slice(split + 1);
    check(
      files(request.model).includes(path) &&
        !Object.prototype.hasOwnProperty.call(installed, path) &&
        (digest === '-' || DIGEST.test(digest)),
      'Invalid Hub file evidence'
    );
    installed[path] = digest === '-' ? null : digest;
  }
  check(Object.keys(installed).length === files(request.model).length);
  const settings = {};
  for (const [name, key] of [
    ['foreground', 'memory/appfw/current_fullscreen_appid'],
    ['developer', 'db/sdk/develop/ip'],
  ]) {
    const match = new RegExp(
      '^' + key.replace(/\//g, '\\/') + ', value = (.*) \\(String\\)$'
    ).exec(block(output, name).trim());
    check(match && match[1].length <= 256, 'Invalid Hub setting evidence');
    settings[key] = match[1];
  }
  const installer = block(output, 'installer').trim();
  check(installer === 'idle' || installer === 'busy');
  return {
    schema: 1,
    device: request.model,
    boot,
    uptime,
    packages,
    files: installed,
    settings,
    developer_host: settings['db/sdk/develop/ip'],
    installer_idle: installer === 'idle',
  };
}

function backupScript(request, firmware, device) {
  const where =
    '/opt/minimal-tv-setup/' +
    request.run_id +
    '/' +
    request.action_id +
    '-' +
    request.attempt;
  let script =
    baseGuard(request, firmware) +
    idleGuard() +
    registrationGuard(request.expected_version) +
    fileGuards(request.expected_files) +
    'test ! -L /opt/minimal-tv-setup\n' +
    'test ! -L ' +
    quote('/opt/minimal-tv-setup/' + request.run_id) +
    '\nmkdir -p ' +
    quote('/opt/minimal-tv-setup/' + request.run_id) +
    '\nchmod 700 /opt/minimal-tv-setup ' +
    quote('/opt/minimal-tv-setup/' + request.run_id) +
    '\ntest ! -e ' +
    quote(where) +
    '\nmkdir -m 700 ' +
    quote(where) +
    '\n';
  script +=
    'sqlite3 -cmd ".timeout 2000" ' +
    quote(PKG_DB) +
    ' ' +
    quote('.backup ' + where + '/packages.db') +
    '\ntest "$(sqlite3 -readonly ' +
    quote(where + '/packages.db') +
    " 'pragma quick_check;')\" = ok\n";
  if (device === 'qn90a')
    script +=
      'sqlite3 -cmd ".timeout 2000" ' +
      quote(WAS_DB) +
      ' ' +
      quote('.backup ' + where + '/catalog.db') +
      '\ntest "$(sqlite3 -readonly ' +
      quote(where + '/catalog.db') +
      " 'pragma quick_check;')\" = ok\n";
  script +=
    'test ! -L /opt/usr/home/owner/apps_rw/MiniHub001\n' +
    "paths='opt/usr/apps/MiniHub001 opt/share/packages/MiniHub001.xml'\n" +
    'if test -d /opt/usr/home/owner/apps_rw/MiniHub001; then paths="$paths opt/usr/home/owner/apps_rw/MiniHub001"; fi\n' +
    'tar -cf ' +
    quote(where + '/installed-files.tar') +
    ' -C / $paths\ntar -tf ' +
    quote(where + '/installed-files.tar') +
    ' >/dev/null\n' +
    'find ' +
    quote(where) +
    ' -type f -exec sha256sum {} \\;\n';
  return { script, where };
}

function parseBackup(output, where) {
  const backupFiles = {};
  for (const match of output.matchAll(/^([a-f0-9]{64})  (\S+)$/gm)) {
    check(match[2].startsWith(where + '/'), 'Foreign Hub backup path');
    backupFiles[match[2]] = match[1];
  }
  const database = where + '/packages.db',
    archive = where + '/installed-files.tar';
  check(backupFiles[database] && backupFiles[archive], 'Incomplete Hub backup');
  return {
    where,
    database_backup: database,
    installed_file_archive: archive,
    backup_files: backupFiles,
    output,
  };
}

function installScript(request, firmware) {
  const stage =
    '/opt/usr/home/owner/share/tmp/sdk_tools/hub-' + request.id + '.wgt';
  let script =
    baseGuard(request, firmware) +
    idleGuard() +
    registrationGuard(request.expected_version) +
    fileGuards(request.before_files);
  for (const directory of [
    '/opt',
    '/opt/usr',
    '/opt/usr/home',
    '/opt/usr/home/owner',
    '/opt/usr/home/owner/share',
    '/opt/usr/home/owner/share/tmp',
    '/opt/usr/home/owner/share/tmp/sdk_tools',
  ])
    script +=
      'test ! -L ' + quote(directory) + '; test -d ' + quote(directory) + '\n';
  script +=
    'test ! -L ' +
    quote(stage) +
    '; test -f ' +
    quote(stage) +
    '\ntest "$(stat -c %u:%g ' +
    quote(stage) +
    ')" = 0:0\n' +
    'case "$(stat -c %a ' +
    quote(stage) +
    ')" in 400|500|600|700) ;; *) exit 83;; esac\n' +
    hashGuard(stage, request.package_sha256) +
    // Match Samsung's SDK staging contract without making the package writable
    // by the app user. The package manager runs outside this root-only upload's
    // original /opt directory and needs an ordinary User-labeled readable file.
    'chmod 444 ' +
    quote(stage) +
    '\nchsmack -a User ' +
    quote(stage) +
    '\n' +
    hashGuard(stage, request.package_sha256) +
    "printf '" +
    marker('EVENT', 'INSTALL_START') +
    "\\n'\n" +
    '/usr/bin/pkgcmd -i -t wgt -p ' +
    quote(stage) +
    ' -q -G\n';
  return { script, stage };
}

function verifyBackupScript(request, firmware) {
  const where =
    '/opt/minimal-tv-setup/' +
    request.run_id +
    '/' +
    request.action_id +
    '-' +
    request.attempt;
  const script =
    baseGuard(request, firmware) +
    'test ! -L /opt/minimal-tv-setup\n' +
    'test ! -L ' +
    quote('/opt/minimal-tv-setup/' + request.run_id) +
    '\n' +
    'test ! -L ' +
    quote(where) +
    '; test -d ' +
    quote(where) +
    '\n' +
    hashGuard(where + '/packages.db', request.database_sha256) +
    hashGuard(where + '/installed-files.tar', request.archive_sha256) +
    (request.catalog_sha256
      ? hashGuard(where + '/catalog.db', request.catalog_sha256)
      : '');
  return { script, where };
}

async function checked(execute, script, timeout, action) {
  const result = await execute(script, timeout);
  if (
    !result ||
    result.exit_code !== 0 ||
    result.timed_out !== false ||
    typeof result.stdout !== 'string'
  ) {
    const started =
      result &&
      typeof result.stdout === 'string' &&
      result.stdout.includes(
        marker('EVENT', action === 'install' ? 'INSTALL_START' : 'LAUNCH_START')
      );
    const diagnostic = String(
      ((result && result.stderr) || '') +
        '\n' +
        ((result && result.stdout) || '')
    )
      .replace(/[\u0000-\u001f\u007f]+/g, ' ')
      .trim();
    const error = Error(
      'Hub operation outcome requires inspection' +
        (diagnostic ? ': ' + diagnostic.slice(-120) : '')
    );
    error.outcome = action === 'snapshot' || !started ? 'failed' : 'unknown';
    throw error;
  }
  return result;
}

function verified(snapshot, version, expected) {
  const rows = snapshot.packages.filter((row) => row[0] === 'MiniHub001');
  const mismatches = [];
  if (
    rows.length !== 1 ||
    rows[0][1] !== 'MiniHub001.Hub' ||
    rows[0][2] !== 'wgt' ||
    rows[0][3] !== version ||
    rows[0].slice(4).join('|') !== 'true|false|false|false'
  )
    mismatches.push('registration');
  for (const [path, digest] of Object.entries(expected))
    if (snapshot.files[path] !== digest) mismatches.push(path);
  return { verified: mismatches.length === 0, mismatches };
}

async function run({ request, execute, firmware, bootId }) {
  if (bootId !== request.boot_id) {
    const error = Error('Hub administration boot identity changed');
    error.outcome = 'rejected';
    throw error;
  }
  if (request.action === 'snapshot') {
    const result = await checked(
      execute,
      snapshotScript(request, firmware, request.model),
      15000,
      'snapshot'
    );
    return { snapshot: parseSnapshot(result.stdout, request) };
  }
  if (request.action === 'backup') {
    const backup = backupScript(request, firmware, request.model);
    const result = await checked(execute, backup.script, 30000, 'backup');
    return { backup: parseBackup(result.stdout, backup.where) };
  }
  if (request.action === 'verify-backup') {
    const backup = verifyBackupScript(request, firmware);
    await checked(execute, backup.script, 15000, 'verify-backup');
    return { 'verify-backup': { where: backup.where, verified: true } };
  }
  if (request.action === 'install') {
    const install = installScript(request, firmware);
    const result = await checked(execute, install.script, 120000, 'install');
    const after = await checked(
      execute,
      snapshotScript(request, firmware, request.model),
      15000,
      'install'
    );
    const snapshot = parseSnapshot(after.stdout, request);
    return {
      install: {
        stage: install.stage,
        output: (result.stdout + (result.stderr || '')).slice(-16384),
        snapshot,
        ...verified(snapshot, request.target_version, request.after_files),
      },
    };
  }
  let script =
    baseGuard(request, firmware) +
    "printf '" +
    marker('EVENT', 'LAUNCH_START') +
    "\\n'\n" +
    'app_launcher -k MiniHub001.Hub || true\n' +
    'app_launcher -s MiniHub001.Hub\n';
  const launched = await checked(execute, script, 15000, 'launch');
  const after = await checked(
    execute,
    snapshotScript(request, firmware, request.model),
    15000,
    'launch'
  );
  const snapshot = parseSnapshot(after.stdout, request);
  return {
    launch: {
      output: (launched.stdout + (launched.stderr || '')).slice(-16384),
      foreground: snapshot.settings['memory/appfw/current_fullscreen_appid'],
    },
  };
}

module.exports = {
  files,
  installScript,
  parseSnapshot,
  run,
  snapshotScript,
  validateRequest,
  verified,
};
