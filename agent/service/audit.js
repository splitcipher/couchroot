'use strict';
// Durable, secret-free audit events for administrative requests. Raw command
// text and file contents are never stored: only the request ID, enrolled-caller
// fingerprint, operation name, argument digest, outcome, completion certainty
// and duration are retained. Records form a hash chain across live-file rotation.
const fs = require('fs');
const path = require('path');
const { atomic, hash } = require('./policy');

const GENESIS = '0'.repeat(64);
const MAX_LIVE_EVENTS = 1000;
const MAX_ARCHIVES = 32;
const MAX_EVENT_BYTES = 16384;
const MAX_ACTIVE_BYTES = MAX_LIVE_EVENTS * MAX_EVENT_BYTES;
const MAX_EXPORT_EVENTS = 500;
const OUTCOMES = new Set([
  'accepted',
  'completed',
  'failed',
  'timed_out',
  'unknown',
  'rejected',
]);
const COMPLETION = new Set(['not_started', 'pending', 'confirmed', 'unknown']);
const EVENT_KEYS = [
  'arguments_sha256',
  'at',
  'caller_sha256',
  'completion',
  'duration_ms',
  'operation',
  'outcome',
  'reason',
  'request_id',
].sort();
const ROW_KEYS = EVENT_KEYS.concat([
  'previous_sha256',
  'sequence',
  'sha256',
]).sort();
const CHECKPOINT_KEYS = [
  'operator_sha256',
  'request_id',
  'retired_at',
  'retired_head_sha256',
  'retired_sequence',
  'schema',
].sort();

const requestIdValid = (value) =>
  value === null || /^[-a-zA-Z0-9]{16,64}$/.test(value);

function present(file) {
  try {
    fs.lstatSync(file);
    return true;
  } catch (e) {
    if (e.code === 'ENOENT') return false;
    throw e;
  }
}

function fields(value, keys) {
  return (
    value &&
    typeof value === 'object' &&
    !Array.isArray(value) &&
    Object.keys(value).sort().join('|') === keys.join('|')
  );
}

function eventValuesValid(row) {
  return (
    Number.isSafeInteger(row.at) &&
    row.at > 0 &&
    requestIdValid(row.request_id) &&
    /^[a-f0-9]{64}$/.test(row.caller_sha256) &&
    /^[a-z][a-z0-9._-]{0,79}$/.test(row.operation) &&
    (row.arguments_sha256 === null ||
      /^[a-f0-9]{64}$/.test(row.arguments_sha256)) &&
    OUTCOMES.has(row.outcome) &&
    COMPLETION.has(row.completion) &&
    Number.isFinite(row.duration_ms) &&
    row.duration_ms >= 0 &&
    row.duration_ms <= 86400000 &&
    (row.reason === null || /^[a-z0-9-]{1,64}$/.test(row.reason))
  );
}

function eventValid(row) {
  return fields(row, EVENT_KEYS) && eventValuesValid(row);
}

function payload(row) {
  return {
    arguments_sha256: row.arguments_sha256,
    at: row.at,
    caller_sha256: row.caller_sha256,
    completion: row.completion,
    duration_ms: row.duration_ms,
    operation: row.operation,
    outcome: row.outcome,
    previous_sha256: row.previous_sha256,
    reason: row.reason,
    request_id: row.request_id,
    sequence: row.sequence,
  };
}

function rowValid(row, sequence, previous) {
  return (
    fields(row, ROW_KEYS) &&
    eventValuesValid(row) &&
    row.sequence === sequence &&
    row.previous_sha256 === previous &&
    /^[a-f0-9]{64}$/.test(row.sha256) &&
    row.sha256 === hash(JSON.stringify(payload(row)))
  );
}

function parse(bytes) {
  if (!bytes.length) return [];
  if (bytes[bytes.length - 1] !== 10) throw Error('Truncated audit event');
  return bytes
    .toString('utf8')
    .split('\n')
    .slice(0, -1)
    .map((line) => {
      if (!line || Buffer.byteLength(line) > MAX_EVENT_BYTES)
        throw Error('Invalid audit event size');
      return JSON.parse(line);
    });
}

function validateFile(file, limit) {
  const stat = fs.lstatSync(file);
  if (!stat.isFile() || stat.isSymbolicLink() || stat.size > limit)
    throw Error('Invalid audit file');
  if (stat.mode & 0o077) throw Error('Invalid audit file permissions');
  return stat;
}

function readFile(file, limit) {
  validateFile(file, limit);
  return fs.readFileSync(file);
}

function syncDirectory(directory) {
  const fd = fs.openSync(directory, 'r');
  try {
    fs.fsyncSync(fd);
  } finally {
    fs.closeSync(fd);
  }
}

function checkpointValid(value) {
  return (
    fields(value, CHECKPOINT_KEYS) &&
    value.schema === 1 &&
    Number.isSafeInteger(value.retired_sequence) &&
    value.retired_sequence > 0 &&
    /^[a-f0-9]{64}$/.test(value.retired_head_sha256) &&
    Number.isSafeInteger(value.retired_at) &&
    value.retired_at > 0 &&
    /^[a-f0-9]{64}$/.test(value.operator_sha256) &&
    requestIdValid(value.request_id)
  );
}

class AuditLog {
  constructor(file, options = {}) {
    if (typeof file !== 'string' || !path.isAbsolute(file))
      throw Error('Audit path must be absolute');
    this.file = file;
    this.archiveDir = file + '.archives';
    this.checkpointFile = file + '.checkpoint';
    this.maxEvents = options.maxEvents || MAX_LIVE_EVENTS;
    this.maxArchives = options.maxArchives || MAX_ARCHIVES;
    if (
      !Number.isInteger(this.maxEvents) ||
      this.maxEvents < 1 ||
      this.maxEvents > MAX_LIVE_EVENTS ||
      !Number.isInteger(this.maxArchives) ||
      this.maxArchives < 1 ||
      this.maxArchives > MAX_ARCHIVES
    )
      throw Error('Invalid audit retention limits');
    this.rows = [];
    this.segments = [];
    this.sequence = 0;
    this.head = GENESIS;
    this.retiredSequence = 0;
    this.checkpoint = null;
    this.archivedEvents = 0;
    this.archives = 0;
    this.failed = false;
    this.lastError = null;
    this.loadCheckpoint();
    this.load();
  }

  fail(error) {
    this.failed = true;
    this.lastError = String((error && error.message) || error).slice(0, 160);
  }

  status() {
    const oldest = this.segments.length
      ? this.segments[0].first
      : this.rows.length
        ? this.rows[0].sequence
        : null;
    return {
      healthy: !this.failed,
      sequence: this.sequence,
      head_sha256: this.head,
      retired_sequence: this.retiredSequence,
      oldest_retained_sequence: oldest,
      retirable_through_sequence: this.segments.length
        ? this.segments[this.segments.length - 1].last
        : null,
      live_events: this.rows.length,
      archived_events: this.archivedEvents,
      archived_segments: this.archives,
      last_error: this.lastError,
    };
  }

  loadCheckpoint() {
    if (!present(this.checkpointFile)) return;
    const value = JSON.parse(readFile(this.checkpointFile, 65536));
    if (!checkpointValid(value)) throw Error('Invalid audit checkpoint');
    this.checkpoint = value;
    this.sequence = value.retired_sequence;
    this.retiredSequence = value.retired_sequence;
    this.head = value.retired_head_sha256;
  }

  ensureArchiveDir() {
    if (!present(this.archiveDir)) {
      fs.mkdirSync(this.archiveDir, 0o700);
      syncDirectory(path.dirname(this.archiveDir));
    }
    const stat = fs.lstatSync(this.archiveDir);
    if (!stat.isDirectory() || stat.isSymbolicLink())
      throw Error('Invalid audit archive directory');
    if (stat.mode & 0o077)
      throw Error('Invalid audit archive directory permissions');
  }

  load() {
    const segments = [],
      retiredFiles = [];
    if (present(this.archiveDir)) {
      this.ensureArchiveDir();
      for (const name of fs.readdirSync(this.archiveDir)) {
        if (!/^[a-f0-9]{64}\.log$/.test(name))
          throw Error('Unexpected audit archive file');
        const bytes = readFile(
          path.join(this.archiveDir, name),
          this.maxEvents * MAX_EVENT_BYTES
        );
        if (hash(bytes) !== name.slice(0, 64))
          throw Error('Audit archive hash mismatch');
        const rows = parse(bytes);
        if (!rows.length) throw Error('Empty audit archive');
        segments.push({
          file: path.join(this.archiveDir, name),
          first: rows[0].sequence,
          head: rows[rows.length - 1].sha256,
          last: rows[rows.length - 1].sequence,
          previous: rows[0].previous_sha256,
          rows,
        });
      }
    }
    segments.sort((a, b) => a.first - b.first);
    for (const segment of segments) {
      if (segment.rows.length > this.maxEvents)
        throw Error('Oversized audit archive');
      if (segment.last <= this.retiredSequence) {
        retiredFiles.push(segment.file);
        continue;
      }
      if (segment.first <= this.retiredSequence)
        throw Error('Audit checkpoint splits an archive segment');
      this.acceptRows(segment.rows);
      this.segments.push({
        file: segment.file,
        first: segment.first,
        head: segment.head,
        last: segment.last,
        previous: segment.previous,
      });
      this.archivedEvents += segment.rows.length;
    }
    this.archives = this.segments.length;
    if (present(this.file)) {
      const rows = parse(readFile(this.file, MAX_ACTIVE_BYTES));
      if (rows.length > this.maxEvents) throw Error('Oversized audit journal');
      this.acceptRows(rows);
      this.rows = rows;
    }
    if (retiredFiles.length) {
      for (const file of retiredFiles)
        try {
          fs.unlinkSync(file);
        } catch (error) {
          if (error.code !== 'ENOENT') throw error;
        }
      syncDirectory(this.archiveDir);
    }
  }

  readSegment(segment) {
    const bytes = readFile(segment.file, this.maxEvents * MAX_EVENT_BYTES);
    if (hash(bytes) !== path.basename(segment.file).slice(0, 64))
      throw Error('Audit archive hash mismatch');
    const rows = parse(bytes);
    if (
      !rows.length ||
      rows.length > this.maxEvents ||
      rows[0].sequence !== segment.first ||
      rows[rows.length - 1].sequence !== segment.last ||
      rows[rows.length - 1].sha256 !== segment.head
    )
      throw Error('Audit archive changed');
    let sequence = segment.first - 1,
      previous = segment.previous;
    for (const row of rows) {
      if (!rowValid(row, sequence + 1, previous))
        throw Error('Audit archive chain mismatch');
      sequence = row.sequence;
      previous = row.sha256;
    }
    return rows;
  }

  exportEvents(after = 0, limit = 100) {
    if (
      !Number.isSafeInteger(after) ||
      after < 0 ||
      !Number.isSafeInteger(limit) ||
      limit < 1 ||
      limit > MAX_EXPORT_EVENTS
    )
      throw Error('Invalid audit export range');
    const events = [];
    for (const segment of this.segments) {
      if (events.length >= limit) break;
      if (segment.last <= after) continue;
      for (const row of this.readSegment(segment))
        if (row.sequence > after) {
          if (events.length >= limit) break;
          events.push(row);
        }
    }
    for (const row of this.rows) {
      if (events.length >= limit) break;
      if (row.sequence > after) events.push(row);
    }
    const nextAfter = events.length
      ? events[events.length - 1].sequence
      : after;
    return {
      schema: 1,
      events,
      next_after: nextAfter,
      has_more: events.length > 0 && nextAfter < this.sequence,
      status: this.status(),
    };
  }

  eventsForRequest(requestId) {
    if (!requestIdValid(requestId) || requestId === null)
      throw Error('Invalid audit request ID');
    const events = [];
    for (const segment of this.segments)
      for (const row of this.readSegment(segment))
        if (row.request_id === requestId) events.push(row);
    for (const row of this.rows)
      if (row.request_id === requestId) events.push(row);
    return events;
  }

  retireArchives(value) {
    if (this.failed)
      throw Error(
        'Audit storage failed; administrative operations are blocked'
      );
    if (
      !value ||
      typeof value !== 'object' ||
      Array.isArray(value) ||
      !fields(
        value,
        [
          'caller_sha256',
          'expected_head_sha256',
          'expected_sequence',
          'request_id',
          'through_sequence',
        ].sort()
      ) ||
      !/^[a-f0-9]{64}$/.test(value.caller_sha256) ||
      !/^[a-f0-9]{64}$/.test(value.expected_head_sha256) ||
      !Number.isSafeInteger(value.expected_sequence) ||
      !Number.isSafeInteger(value.through_sequence) ||
      !requestIdValid(value.request_id)
    )
      throw Error('Invalid audit retirement request');
    if (
      value.expected_sequence !== this.sequence ||
      value.expected_head_sha256 !== this.head
    )
      throw Error('Audit head changed; refresh before retiring');
    const last = this.segments.findIndex(
      (segment) => segment.last === value.through_sequence
    );
    if (last < 0)
      throw Error('Retirement boundary must end a retained audit segment');
    const retiring = this.segments.slice(0, last + 1);
    const target = retiring[retiring.length - 1];
    const checkpoint = {
      operator_sha256: value.caller_sha256,
      request_id: value.request_id,
      retired_at: Date.now(),
      retired_head_sha256: target.head,
      retired_sequence: value.through_sequence,
      schema: 1,
    };
    try {
      atomic(this.checkpointFile, checkpoint);
      for (const segment of retiring) fs.unlinkSync(segment.file);
      syncDirectory(this.archiveDir);
      this.segments = this.segments.slice(last + 1);
      this.archives = this.segments.length;
      this.archivedEvents = this.segments.reduce(
        (sum, segment) => sum + segment.last - segment.first + 1,
        0
      );
      this.retiredSequence = value.through_sequence;
      this.checkpoint = checkpoint;
      return {
        retired_events: retiring.reduce(
          (sum, segment) => sum + segment.last - segment.first + 1,
          0
        ),
        retired_through_sequence: value.through_sequence,
        retired_head_sha256: target.head,
        request_id: value.request_id,
        status: this.status(),
      };
    } catch (error) {
      this.fail(error);
      throw error;
    }
  }

  acceptRows(rows) {
    for (const row of rows) {
      const sequence = this.sequence + 1;
      if (!rowValid(row, sequence, this.head))
        throw Error('Audit hash chain mismatch');
      this.sequence = sequence;
      this.head = row.sha256;
    }
  }

  rotate() {
    if (this.rows.length < this.maxEvents) return;
    if (this.archives >= this.maxArchives)
      throw Object.assign(Error('Audit archive retention limit reached'), {
        code: 'AUDIT_FULL',
      });
    this.ensureArchiveDir();
    const bytes = Buffer.from(
      this.rows.map((row) => JSON.stringify(row) + '\n').join('')
    );
    if (bytes.length > MAX_ACTIVE_BYTES) throw Error('Oversized audit journal');
    const active = readFile(this.file, MAX_ACTIVE_BYTES);
    if (!active.equals(bytes))
      throw Error('Audit journal changed during rotation');
    const destination = path.join(this.archiveDir, hash(bytes) + '.log');
    if (present(destination)) {
      if (!readFile(destination, MAX_ACTIVE_BYTES).equals(bytes))
        throw Error('Audit archive conflict');
      fs.unlinkSync(this.file);
    } else fs.renameSync(this.file, destination);
    syncDirectory(this.archiveDir);
    syncDirectory(path.dirname(this.file));
    this.archivedEvents += this.rows.length;
    this.segments.push({
      file: destination,
      first: this.rows[0].sequence,
      head: this.rows[this.rows.length - 1].sha256,
      last: this.rows[this.rows.length - 1].sequence,
      previous: this.rows[0].previous_sha256,
    });
    this.archives = this.segments.length;
    this.rows = [];
  }

  append(line) {
    const existed = present(this.file);
    if (existed) validateFile(this.file, MAX_ACTIVE_BYTES);
    const noFollow = fs.constants.O_NOFOLLOW || 0;
    const flags =
      fs.constants.O_APPEND |
      fs.constants.O_CREAT |
      fs.constants.O_WRONLY |
      noFollow;
    const fd = fs.openSync(this.file, flags, 0o600);
    try {
      fs.writeFileSync(fd, line);
      fs.fsyncSync(fd);
    } finally {
      fs.closeSync(fd);
    }
    if (!existed) syncDirectory(path.dirname(this.file));
  }

  record(event) {
    if (this.failed)
      throw Error(
        'Audit storage failed; administrative operations are blocked'
      );
    if (!eventValid(event)) throw Error('Invalid audit event');
    try {
      this.rotate();
      const base = Object.assign({}, event, {
        previous_sha256: this.head,
        sequence: this.sequence + 1,
      });
      const row = Object.assign({}, base, {
        sha256: hash(JSON.stringify(payload(base))),
      });
      if (!rowValid(row, this.sequence + 1, this.head))
        throw Error('Invalid audit event value');
      const line = JSON.stringify(row) + '\n';
      if (Buffer.byteLength(line) > MAX_EVENT_BYTES)
        throw Error('Invalid audit event size');
      this.append(line);
      this.rows.push(row);
      this.sequence = row.sequence;
      this.head = row.sha256;
      return row;
    } catch (error) {
      if (error.code !== 'AUDIT_FULL') this.fail(error);
      throw error;
    }
  }
}

module.exports = { AuditLog };
