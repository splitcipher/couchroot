'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const os = require('os');
const path = require('path');
const { AuditLog } = require('../agent/service/audit');
const { hash } = require('../agent/service/policy');

function fixture(run) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'root-audit-'));
  try {
    run({ dir, file: path.join(dir, 'audit.log') });
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}

function event(n, extra = {}) {
  return {
    arguments_sha256: hash('arguments-' + n),
    at: Date.now() + n,
    caller_sha256: hash('caller'),
    completion: 'confirmed',
    duration_ms: n,
    operation: 'operation.job.status',
    outcome: 'completed',
    reason: null,
    request_id: 'audit-request-' + String(n).padStart(4, '0'),
    ...extra,
  };
}

test('audit records are append-only, hash chained and reloadable', () =>
  fixture(({ file }) => {
    const audit = new AuditLog(file);
    const first = audit.record(event(1));
    const second = audit.record(event(2));
    assert.equal(first.sequence, 1);
    assert.equal(first.previous_sha256, '0'.repeat(64));
    assert.equal(second.sequence, 2);
    assert.equal(second.previous_sha256, first.sha256);
    const bytes = fs.readFileSync(file, 'utf8');
    assert.equal(bytes.trim().split('\n').length, 2);
    assert.equal(bytes.includes('sensitive-command'), false);

    const restarted = new AuditLog(file);
    assert.equal(restarted.sequence, 2);
    assert.equal(restarted.head, second.sha256);
    assert.deepEqual(restarted.rows, audit.rows);
    assert.equal(restarted.status().healthy, true);
  }));

test('rotation preserves immutable segments and every prior event', () =>
  fixture(({ file }) => {
    const audit = new AuditLog(file, { maxEvents: 2, maxArchives: 4 });
    for (let i = 1; i <= 5; i++) audit.record(event(i));
    assert.equal(audit.sequence, 5);
    assert.equal(audit.rows.length, 1);
    assert.equal(audit.archives, 2);
    assert.equal(audit.archivedEvents, 4);
    assert.equal(fs.readdirSync(file + '.archives').length, 2);

    const restarted = new AuditLog(file, { maxEvents: 2, maxArchives: 4 });
    assert.equal(restarted.sequence, 5);
    assert.equal(restarted.archives, 2);
    assert.equal(restarted.archivedEvents, 4);
    assert.equal(restarted.rows.length, 1);
    assert.equal(restarted.head, audit.head);
    for (const name of fs.readdirSync(file + '.archives')) {
      const bytes = fs.readFileSync(path.join(file + '.archives', name));
      assert.equal(hash(bytes) + '.log', name);
    }
  }));

test('corrupt chains, truncated records and symlinks fail closed', () =>
  fixture(({ dir, file }) => {
    const audit = new AuditLog(file);
    audit.record(event(1));
    audit.record(event(2));
    const rows = fs.readFileSync(file, 'utf8').trim().split('\n');
    const changed = JSON.parse(rows[0]);
    changed.operation = 'operation.job.cancel';
    fs.writeFileSync(file, JSON.stringify(changed) + '\n' + rows[1] + '\n');
    assert.throws(() => new AuditLog(file), /hash chain mismatch/);

    fs.writeFileSync(file, rows.join('\n'));
    assert.throws(() => new AuditLog(file), /Truncated audit event/);

    fs.chmodSync(file, 0o644);
    assert.throws(() => new AuditLog(file), /file permissions/);
    fs.chmodSync(file, 0o600);

    fs.unlinkSync(file);
    fs.symlinkSync(path.join(dir, 'missing'), file);
    assert.throws(() => new AuditLog(file), /Invalid audit file/);
  }));

test('append failures poison the writer without advancing in-memory state', () =>
  fixture(({ file }) => {
    const audit = new AuditLog(file);
    const sync = fs.fsyncSync;
    fs.fsyncSync = () => {
      throw Error('injected audit sync failure');
    };
    try {
      assert.throws(() => audit.record(event(1)), /audit sync failure/);
    } finally {
      fs.fsyncSync = sync;
    }
    assert.equal(audit.failed, true);
    assert.equal(audit.rows.length, 0);
    assert.equal(audit.sequence, 0);
    assert.throws(() => audit.record(event(2)), /storage failed/);
    assert.equal(new AuditLog(file).sequence, 1);
  }));

test('archive retention limit rejects new events instead of dropping evidence', () =>
  fixture(({ file }) => {
    const audit = new AuditLog(file, { maxEvents: 1, maxArchives: 1 });
    audit.record(event(1));
    audit.record(event(2));
    assert.throws(() => audit.record(event(3)), /retention limit/);
    assert.equal(audit.failed, false);
    assert.equal(audit.archives, 1);
    assert.equal(audit.rows.length, 1);
    const status = audit.status();
    audit.retireArchives({caller_sha256: hash('operator'), expected_head_sha256: status.head_sha256,
      expected_sequence: status.sequence, request_id: 'audit-retirement-0001', through_sequence: 1});
    audit.record(event(3));
    assert.equal(audit.sequence, 3);
    assert.equal(new AuditLog(file).sequence, 3);
  }));

test('audit export pages across archives and live events', () =>
  fixture(({ file }) => {
    const audit = new AuditLog(file, { maxEvents: 2, maxArchives: 4 });
    for (let i = 1; i <= 5; i++) audit.record(event(i));
    const first = audit.exportEvents(0, 2);
    assert.deepEqual(first.events.map((row) => row.sequence), [1, 2]);
    assert.equal(first.next_after, 2);
    assert.equal(first.has_more, true);
    const second = audit.exportEvents(first.next_after, 2);
    assert.deepEqual(second.events.map((row) => row.sequence), [3, 4]);
    const third = audit.exportEvents(second.next_after, 2);
    assert.deepEqual(third.events.map((row) => row.sequence), [5]);
    assert.equal(third.has_more, false);
    assert.deepEqual(
      audit.eventsForRequest('audit-request-0003').map((row) => row.sequence),
      [3]
    );
  }));

test('retirement checkpoints verified boundaries and survives restart', () =>
  fixture(({ file }) => {
    const audit = new AuditLog(file, { maxEvents: 2, maxArchives: 4 });
    for (let i = 1; i <= 5; i++) audit.record(event(i));
    let status = audit.status();
    assert.throws(
      () =>
        audit.retireArchives({
          caller_sha256: hash('operator'),
          expected_head_sha256: '0'.repeat(64),
          expected_sequence: status.sequence,
          request_id: 'audit-retirement-0001',
          through_sequence: 2,
        }),
      /head changed/
    );
    const retired = audit.retireArchives({
      caller_sha256: hash('operator'),
      expected_head_sha256: status.head_sha256,
      expected_sequence: status.sequence,
      request_id: 'audit-retirement-0001',
      through_sequence: 2,
    });
    assert.equal(retired.retired_events, 2);
    assert.equal(retired.retired_through_sequence, 2);
    assert.equal(audit.archives, 1);
    assert.equal(audit.archivedEvents, 2);
    assert.equal(audit.status().retirable_through_sequence, 4);
    assert.equal(fs.readdirSync(file + '.archives').length, 1);
    assert.equal(fs.statSync(file + '.checkpoint').mode & 0o077, 0);

    const restarted = new AuditLog(file, { maxEvents: 2, maxArchives: 4 });
    status = restarted.status();
    assert.equal(status.sequence, 5);
    assert.equal(status.retired_sequence, 2);
    assert.equal(status.oldest_retained_sequence, 3);
    assert.deepEqual(
      restarted.exportEvents(0, 2).events.map((row) => row.sequence),
      [3, 4]
    );

    restarted.record(event(6));
    status = restarted.status();
    restarted.retireArchives({
      caller_sha256: hash('operator'),
      expected_head_sha256: status.head_sha256,
      expected_sequence: status.sequence,
      request_id: 'audit-retirement-0002',
      through_sequence: 4,
    });
    assert.equal(restarted.archives, 0);
    assert.equal(restarted.archivedEvents, 0);
    const final = new AuditLog(file, { maxEvents: 2, maxArchives: 4 });
    assert.equal(final.status().retired_sequence, 4);
    assert.equal(final.status().oldest_retained_sequence, 5);
    assert.deepEqual(
      final.exportEvents(0, 10).events.map((row) => row.sequence),
      [5, 6]
    );
  }));

test('interrupted retirement converges from its durable checkpoint', () =>
  fixture(({ file }) => {
    const audit = new AuditLog(file, { maxEvents: 2, maxArchives: 4 });
    for (let i = 1; i <= 5; i++) audit.record(event(i));
    const status = audit.status();
    const unlink = fs.unlinkSync;
    fs.unlinkSync = () => {
      throw Error('injected retirement unlink failure');
    };
    try {
      assert.throws(
        () =>
          audit.retireArchives({
            caller_sha256: hash('operator'),
            expected_head_sha256: status.head_sha256,
            expected_sequence: status.sequence,
            request_id: 'audit-retirement-0003',
            through_sequence: 2,
          }),
        /unlink failure/
      );
    } finally {
      fs.unlinkSync = unlink;
    }
    assert.equal(audit.failed, true);
    assert.equal(fs.readdirSync(file + '.archives').length, 2);
    const restarted = new AuditLog(file, { maxEvents: 2, maxArchives: 4 });
    assert.equal(restarted.status().retired_sequence, 2);
    assert.equal(restarted.status().sequence, 5);
    assert.equal(fs.readdirSync(file + '.archives').length, 1);
  }));

test('checkpoint corruption fails closed', () =>
  fixture(({ file }) => {
    const audit = new AuditLog(file, { maxEvents: 2, maxArchives: 4 });
    for (let i = 1; i <= 3; i++) audit.record(event(i));
    const status = audit.status();
    audit.retireArchives({
      caller_sha256: hash('operator'),
      expected_head_sha256: status.head_sha256,
      expected_sequence: status.sequence,
      request_id: 'audit-retirement-0004',
      through_sequence: 2,
    });
    const checkpointFile = file + '.checkpoint';
    const checkpoint = JSON.parse(fs.readFileSync(checkpointFile));
    checkpoint.retired_head_sha256 = '0'.repeat(64);
    fs.writeFileSync(checkpointFile, JSON.stringify(checkpoint));
    assert.throws(() => new AuditLog(file), /hash chain mismatch/);
  }));
