'use strict';
const https = require('https'),
  crypto = require('crypto');
const {
  hash,
  validateRequest,
  validateOperation,
  publicShellOperation,
} = require('./policy');
const { operationDeadline, HTTP_MARGIN_MS } = require('./operation-deadlines');
const { createNativeTasks } = require('./native-api-task');
const AUDIT_ROUTES = Object.freeze({
  '/v1/exec': 'exec',
  '/v1/disable': 'agent.disable',
  '/v1/enable': 'agent.enable',
  '/v1/journal/archive': 'journal.archive',
  '/v1/audit/retire': 'audit.retire',
  '/v1/observer/probe': 'observer.probe',
  '/v1/native/upgrade': 'native.upgrade',
  '/v1/native/upgrade/recover': 'native.upgrade-recover',
  '/v1/native/sdk-host': 'native.sdk-host',
  '/v1/native/hub': 'native.hub',
  '/v1/native/rehearse': 'native.rehearse',
  '/v1/native/resume-managed': 'native.resume-managed',
  '/v1/native/cleanup-restart': 'native.cleanup-restart',
  '/v1/native/migrate': 'native.migrate',
  '/v1/native/resume-native': 'native.resume-native',
  '/v1/native/return-managed': 'native.return-managed',
});
const OPERATION_ROUTES = new Set([
  '/v1/op',
  '/v1/files/read',
  '/v1/files/write',
]);
const POST_ROUTES = new Set([
  ...Object.keys(AUDIT_ROUTES),
  ...OPERATION_ROUTES,
]);
function query(route, pathname) {
  if (route === pathname) return new Map();
  if (!route.startsWith(pathname + '?')) return null;
  const values = new Map();
  for (const part of route.slice(pathname.length + 1).split('&')) {
    const split = part.indexOf('=');
    if (split < 1 || values.has(part.slice(0, split))) return null;
    const key = part.slice(0, split),
      value = part.slice(split + 1);
    if (!/^[a-z][a-z0-9_-]*$/.test(key) || !/^[a-zA-Z0-9._-]*$/.test(value))
      return null;
    values.set(key, value);
  }
  return values;
}
function auditIdentity(route, value) {
  const safe =
    value && typeof value === 'object' && !Array.isArray(value) ? value : {};
  if (OPERATION_ROUTES.has(route)) {
    const operation = safe.operation;
    return {
      operation:
        operation && typeof operation.op === 'string'
          ? 'operation.' + operation.op
          : 'operation.request',
      arguments: operation || null,
    };
  }
  if (route === '/v1/exec')
    return {
      operation: AUDIT_ROUTES[route],
      arguments: { command: safe.command, timeout_ms: safe.timeout_ms },
    };
  if (route === '/v1/observer/probe')
    return {
      operation: AUDIT_ROUTES[route],
      arguments: { manifest_sha256: safe.manifest_sha256 },
    };
  return {
    operation: AUDIT_ROUTES[route] || 'request',
    arguments: Object.keys(safe).length ? safe : null,
  };
}
function createApi(options) {
  const { credentials, clientPin, agent, journal, setEnabled } = options;
  const allowPublicShell = options.allowPublicShell === true;
  const audit = options.audit || null;
  let busy = false;
  const nativeTasks = createNativeTasks({ agent, journal });
  const requestsPerSocket = new WeakMap();
  const server = https.createServer(
    Object.assign({}, credentials, {
      requestCert: true,
      rejectUnauthorized: true,
      minVersion: 'TLSv1.2',
    }),
    async (req, res) => {
      const requestStarted = process.hrtime();
      let timing = null;
      const elapsed = (start) => {
        const d = process.hrtime(start);
        return d[0] * 1000 + d[1] / 1e6;
      };
      // Request-local, fixed-name durations only. Failed phases remain measured;
      // instrumentation never changes journal ordering or retries an operation.
      const beginPhase = (name) => {
        const start = process.hrtime();
        return () => {
          if (timing) timing[name] = (timing[name] || 0) + elapsed(start);
        };
      };
      const timed = (name, run) => {
        const end = beginPhase(name);
        try {
          return run();
        } finally {
          end();
        }
      };
      const timedAsync = async (name, run) => {
        const end = beginPhase(name);
        try {
          return await run();
        } finally {
          end();
        }
      };
      const timedJournal = (name, run) => {
        const syncs = {};
        try {
          return timed(name, () => run(syncs));
        } finally {
          if (timing)
            for (const kind of ['file_sync', 'directory_sync'])
              if (syncs[kind]) timing[name + '_' + kind] = syncs[kind];
        }
      };
      // Reset on every request so keep-alive cannot inherit a longer prior budget.
      req.setTimeout(35000);
      let auditDegraded = false;
      const count = (requestsPerSocket.get(req.socket) || 0) + 1;
      requestsPerSocket.set(req.socket, count);
      const reuse =
        String(req.headers.connection || '').toLowerCase() === 'keep-alive' &&
        count < 128;
      const responseHeaders = (status, type, length) => ({
        'Content-Type': type,
        'Content-Length': length,
        'Cache-Control': 'no-store',
        'Connection': status === 200 && reuse ? 'keep-alive' : 'close',
        ...(auditDegraded ? { 'X-Audit-Degraded': 'true' } : {}),
        ...(timing
          ? {
              'Server-Timing': Object.keys(timing)
                .map(
                  (k) =>
                    k +
                    ';dur=' +
                    (typeof timing[k] === 'number'
                      ? timing[k]
                      : timing[k].ms
                    ).toFixed(3) +
                    (typeof timing[k] === 'number'
                      ? ''
                      : ';desc="' + timing[k].calls + ' calls"')
                )
                .concat('handler;dur=' + elapsed(requestStarted).toFixed(3))
                .join(', '),
            }
          : {}),
        ...(status === 200 && reuse
          ? { 'Keep-Alive': 'timeout=5, max=' + (128 - count) }
          : {}),
      });
      const cert = req.socket.getPeerCertificate();
      const callerSha256 = cert.raw ? hash(cert.raw) : null;
      const apiStatus = () => {
        const value = agent.status();
        return audit && typeof audit.status === 'function'
          ? Object.assign({}, value, { audit: audit.status() })
          : value;
      };
      const reply = (status, value) => {
        const data = JSON.stringify(value);
        res.writeHead(
          status,
          responseHeaders(status, 'application/json', Buffer.byteLength(data))
        );
        res.end(data);
      };
      if (
        !req.socket.authorized ||
        !cert.raw ||
        !crypto.timingSafeEqual(
          Buffer.from(hash(cert.raw), 'hex'),
          Buffer.from(clientPin, 'hex')
        )
      ) {
        reply(403, { error: 'Client not enrolled' });
        return;
      }
      const auditStarted = process.hrtime();
      let auditId = null,
        auditOperation =
          AUDIT_ROUTES[req.url] ||
          (OPERATION_ROUTES.has(req.url) ? 'operation.request' : 'request'),
        auditArguments = null;
      const writeAudit = (outcome, completion, reason = null) => {
        if (!audit) return;
        if (!callerSha256 || !auditOperation)
          throw Error('Audit identity unavailable');
        audit.record({
          arguments_sha256: auditArguments,
          at: Date.now(),
          caller_sha256: callerSha256,
          completion,
          duration_ms: elapsed(auditStarted),
          operation: auditOperation,
          outcome,
          reason,
          request_id: auditId,
        });
      };
      const tryAudit = (outcome, completion, reason = null) => {
        try {
          writeAudit(outcome, completion, reason);
          return true;
        } catch (_) {
          auditDegraded = true;
          return false;
        }
      };
      if (req.headers.origin) {
        reply(403, { error: 'Browser access is disabled' });
        return;
      }
      if (count > 128) {
        reply(429, { error: 'Connection request limit reached' });
        return;
      }
      if (req.method === 'GET' && req.url === '/v1/status') {
        reply(200, apiStatus());
        return;
      }
      if (req.method === 'GET' && req.url === '/v1/native/status') {
        reply(200, {
          operation: nativeTasks.status(),
          migration: agent.status().native_migration || null,
          audit:
            audit && typeof audit.status === 'function'
              ? audit.status()
              : undefined,
          durable:
            typeof agent.restartInventory === 'function'
              ? agent.restartInventory()
              : null,
        });
        return;
      }
      if (
        req.method === 'GET' &&
        ['/v1/native/upgrade', '/v1/native/upgrade?target=previous'].includes(
          req.url
        )
      ) {
        try {
          reply(
            200,
            agent.upgradeReview(
              req.url.endsWith('?target=previous') ? 'previous' : 'package'
            )
          );
        } catch (e) {
          reply(409, { error: String(e.message) });
        }
        return;
      }
      if (req.method === 'GET' && req.url === '/v1/requests') {
        reply(200, { requests: journal.rows, sha256: journal.digest() });
        return;
      }
      const requestMatch = /^\/v1\/requests\/([-a-zA-Z0-9]{16,64})$/.exec(
        req.url
      );
      if (req.method === 'GET' && requestMatch) {
        try {
          const request = journal.find(requestMatch[1]);
          const events =
            audit && typeof audit.eventsForRequest === 'function'
              ? audit.eventsForRequest(requestMatch[1])
              : [];
          if (!request && !events.length) {
            reply(404, { error: 'Unknown request' });
            return;
          }
          reply(200, {
            request,
            audit: {
              events,
              status:
                audit && typeof audit.status === 'function'
                  ? audit.status()
                  : null,
            },
          });
        } catch (e) {
          reply(409, { error: String(e.message).slice(0, 200) });
        }
        return;
      }
      const auditQuery = query(req.url, '/v1/audit');
      if (req.method === 'GET' && auditQuery) {
        if (!audit || typeof audit.exportEvents !== 'function') {
          reply(410, { error: 'Audit export is unavailable' });
          return;
        }
        if (
          [...auditQuery.keys()].some(
            (key) => key !== 'after' && key !== 'limit'
          ) ||
          (auditQuery.has('after') &&
            !/^(0|[1-9][0-9]{0,9})$/.test(auditQuery.get('after'))) ||
          (auditQuery.has('limit') &&
            (!/^[1-9][0-9]{0,2}$/.test(auditQuery.get('limit')) ||
              Number(auditQuery.get('limit')) > 500))
        ) {
          reply(400, { error: 'Invalid audit export query' });
          return;
        }
        try {
          reply(
            200,
            audit.exportEvents(
              Number(auditQuery.get('after') || 0),
              Number(auditQuery.get('limit') || 100)
            )
          );
        } catch (e) {
          reply(409, { error: String(e.message).slice(0, 200) });
        }
        return;
      }
      if (req.method !== 'POST' || !POST_ROUTES.has(req.url)) {
        reply(404, { error: 'Unknown operation' });
        return;
      }
      if (busy || nativeTasks.busy()) {
        reply(409, {
          error: 'Another administrative operation is in progress',
        });
        return;
      }
      busy = true;
      let submitted = false,
        operationId = null;
      try {
        let bytes = 0,
          chunks = [];
        for await (const part of req) {
          bytes += part.length;
          if (bytes > (req.url === '/v1/files/write' ? 1048576 : 20000)) {
            tryAudit('rejected', 'not_started', 'request-too-large');
            reply(413, { error: 'Request too large' });
            req.destroy();
            return;
          }
          chunks.push(part);
        }
        const raw = Buffer.concat(chunks);
        const value = JSON.parse(
          req.url === '/v1/files/write'
            ? req.headers['x-operation'] || '{}'
            : raw.toString() || '{}'
        );
        if (value && typeof value === 'object' && !Array.isArray(value))
          auditId =
            typeof value.id === 'string' &&
            /^[-a-zA-Z0-9]{16,64}$/.test(value.id)
              ? value.id
              : null;
        const identity = auditIdentity(req.url, value);
        auditOperation = identity.operation;
        auditArguments = identity.arguments
          ? hash(JSON.stringify(identity.arguments))
          : null;
        const nativeRoutes = {
          '/v1/native/upgrade': 'upgrade',
          '/v1/native/upgrade/recover': 'recoverUpgrade',
          '/v1/native/sdk-host': 'sdkHost',
          '/v1/native/hub': 'hub',
          '/v1/native/rehearse': 'rehearse',
          '/v1/native/resume-managed': 'resume',
          '/v1/native/cleanup-restart': 'cleanupRestart',
          '/v1/native/migrate': 'migrate',
          '/v1/native/resume-native': 'resumeNative',
          '/v1/native/return-managed': 'returnManaged',
        };
        if (Object.prototype.hasOwnProperty.call(nativeRoutes, req.url)) {
          const result = nativeTasks[nativeRoutes[req.url]](value, {
            beforeStart: () => writeAudit('accepted', 'pending'),
            settled: (outcome) =>
              tryAudit(
                outcome,
                outcome === 'unknown' ? 'unknown' : 'confirmed',
                outcome === 'completed' ? null : 'native-task-' + outcome
              ),
          });
          submitted = true;
          reply(202, result);
          return;
        }
        if (req.url === '/v1/audit/retire') {
          if (!audit || typeof audit.retireArchives !== 'function') {
            reply(410, { error: 'Audit retirement is unavailable' });
            return;
          }
          if (
            !value ||
            Array.isArray(value) ||
            Object.keys(value).sort().join('|') !==
              'expected_head_sha256|expected_sequence|id|through_sequence' ||
            !/^[-a-zA-Z0-9]{16,64}$/.test(value.id) ||
            !/^[a-f0-9]{64}$/.test(value.expected_head_sha256) ||
            !Number.isSafeInteger(value.expected_sequence) ||
            value.expected_sequence < 0 ||
            !Number.isSafeInteger(value.through_sequence) ||
            value.through_sequence < 1
          )
            throw Error('Invalid audit retirement request');
          const result = audit.retireArchives({
            caller_sha256: callerSha256,
            expected_head_sha256: value.expected_head_sha256,
            expected_sequence: value.expected_sequence,
            request_id: value.id,
            through_sequence: value.through_sequence,
          });
          submitted = true;
          tryAudit('completed', 'confirmed');
          reply(200, Object.assign(result, { status: audit.status() }));
          return;
        }
        if (req.url === '/v1/exec') {
          validateRequest(value);
          if (!allowPublicShell) {
            writeAudit(
              'rejected',
              'not_started',
              'public-diagnostic-shell-disabled'
            );
            reply(403, {
              id: value.id,
              outcome: 'rejected',
              error: 'Public diagnostic shell is disabled',
            });
            return;
          }
        }
        if (req.url === '/v1/observer/probe') {
          if (typeof agent.probeObserver !== 'function') {
            reply(410, {
              outcome: 'rejected',
              error: 'Legacy handoff probe retired',
            });
            return;
          }
          if (
            !value ||
            Array.isArray(value) ||
            Object.keys(value).sort().join('|') !== 'id|manifest_sha256' ||
            typeof value.id !== 'string' ||
            value.id.length < 16 ||
            value.id.length > 64 ||
            !/^[-a-zA-Z0-9]+$/.test(value.id) ||
            typeof value.manifest_sha256 !== 'string' ||
            value.manifest_sha256.length !== 64 ||
            !/^[a-f0-9]{64}$/.test(value.manifest_sha256)
          )
            throw Error('Observer probe identity required');
          if (
            !agent.status().connected ||
            agent.status().worker_ready === false
          ) {
            reply(503, {
              outcome: 'rejected',
              error: 'Root agent unavailable',
            });
            return;
          }
          writeAudit('accepted', 'pending');
          journal.begin({
            id: value.id,
            command: 'observer.probe:' + value.manifest_sha256,
            timeout_ms: 25000,
          });
          operationId = value.id;
          submitted = true;
          req.setTimeout(120000);
          const result = await agent.probeObserver(
            value.manifest_sha256,
            value.id
          );
          journal.finish(operationId, { exit_code: 0, timed_out: false });
          tryAudit('completed', 'confirmed');
          reply(200, { id: value.id, ...result });
          return;
        }
        if (['/v1/op', '/v1/files/read', '/v1/files/write'].includes(req.url)) {
          const operation = value.operation;
          if (
            !/^[-a-zA-Z0-9]{16,64}$/.test(value.id) ||
            !operation ||
            typeof operation !== 'object' ||
            Array.isArray(operation)
          )
            throw Error('Invalid operation envelope');
          validateOperation(operation);
          if (publicShellOperation(operation) && !allowPublicShell) {
            writeAudit(
              'rejected',
              'not_started',
              'public-command-operations-disabled'
            );
            reply(403, {
              id: value.id,
              outcome: 'rejected',
              error: 'Public command operations are disabled',
            });
            return;
          }
          if (req.url === '/v1/files/write') {
            if (operation.op !== 'file.write' || !raw.length)
              throw Error('Expected file.write bytes');
            if (operation.data !== undefined)
              throw Error('Upload data belongs in the body');
            if (hash(raw) !== operation.sha256)
              throw Error('Invalid chunk digest');
          } else if (operation.op === 'file.write')
            throw Error('Use the binary upload endpoint');
          if ((req.url === '/v1/files/read') !== (operation.op === 'file.read'))
            throw Error('Use the binary download endpoint');
          if (
            !agent.status().connected ||
            agent.status().worker_ready === false
          ) {
            writeAudit('rejected', 'not_started', 'worker-unavailable');
            reply(503, {
              outcome: 'rejected',
              error: 'Root agent unavailable',
            });
            return;
          }
          writeAudit('accepted', 'pending');
          timing = {};
          const readOnly = [
            'file.read',
            'file.status',
            'job.status',
            'job.output',
          ].includes(operation.op);
          if (!readOnly) {
            timedJournal('journal_begin', (syncs) =>
              journal.begin(
                {
                  id: value.id,
                  command: 'operation:' + hash(JSON.stringify(operation)),
                  timeout_ms: 25000,
                },
                syncs
              )
            );
            operationId = value.id;
          }
          req.setTimeout(operationDeadline(operation.op) + HTTP_MARGIN_MS);
          submitted = true;
          const result = await timedAsync('worker', () =>
            agent.operation(
              operation,
              operation.op === 'file.write' ? raw : undefined
            )
          );
          if (operationId)
            timedJournal('journal_finish', (syncs) =>
              journal.finish(
                operationId,
                {
                  exit_code: Number.isInteger(result.exit_code)
                    ? result.exit_code
                    : 0,
                  timed_out: !!result.timed_out,
                },
                syncs
              )
            );
          if (operation.op === 'file.read') {
            const data = Buffer.isBuffer(result.data)
              ? result.data
              : Buffer.from(result.data, 'base64');
            if (data.length > 1048576 || hash(data) !== result.sha256)
              throw Error('Invalid worker chunk digest');
            tryAudit(result.timed_out ? 'timed_out' : 'completed', 'confirmed');
            res.writeHead(200, {
              ...responseHeaders(200, 'application/octet-stream', data.length),
              'X-SHA256': result.sha256,
              'X-Offset': String(result.offset),
            });
            res.end(data);
          } else {
            tryAudit(result.timed_out ? 'timed_out' : 'completed', 'confirmed');
            reply(200, { id: value.id, ...result });
          }
          return;
        }
        if (req.url === '/v1/disable' || req.url === '/v1/enable') {
          if (Object.keys(value).length)
            throw Error('This operation takes no arguments');
          writeAudit('accepted', 'pending');
          const enabled = req.url === '/v1/enable';
          setEnabled(enabled);
          if (enabled) agent.start();
          else agent.stop();
          tryAudit('completed', 'confirmed');
          reply(200, { enabled });
          return;
        }
        if (req.url === '/v1/journal/archive') {
          if (
            !value ||
            Object.keys(value).length !== 1 ||
            !/^[a-f0-9]{64}$/.test(value.expected_sha256)
          )
            throw Error('Expected journal digest required');
          writeAudit('accepted', 'pending');
          const result = journal.archive(value.expected_sha256);
          tryAudit('completed', 'confirmed');
          reply(200, result);
          return;
        }
        validateRequest(value);
        if (
          !agent.status().connected ||
          agent.status().worker_ready === false
        ) {
          writeAudit('rejected', 'not_started', 'worker-unavailable');
          reply(503, { error: 'Root agent unavailable' });
          return;
        }
        writeAudit('accepted', 'pending');
        timing = {};
        timedJournal('journal_begin', (syncs) => journal.begin(value, syncs));
        submitted = true;
        const result = await timedAsync('worker', () =>
          agent.execute(value.command, value.timeout_ms)
        );
        timedJournal('journal_finish', (syncs) =>
          journal.finish(value.id, result, syncs)
        );
        tryAudit(result.timed_out ? 'timed_out' : 'completed', 'confirmed');
        reply(200, Object.assign({ id: value.id }, result));
      } catch (e) {
        let outcome = submitted ? e.outcome || 'unknown' : 'rejected';
        if (operationId && ['failed', 'rejected'].includes(e.outcome)) {
          try {
            timedJournal('journal_finish', (syncs) =>
              journal.finish(
                operationId,
                { exit_code: 1, timed_out: false },
                syncs
              )
            );
          } catch (_) {
            outcome = 'unknown';
          }
        }
        tryAudit(
          outcome,
          outcome === 'unknown' ? 'unknown' : 'confirmed',
          outcome === 'unknown'
            ? 'operation-outcome-unknown'
            : 'operation-error'
        );
        reply(409, {
          outcome,
          error:
            outcome === 'unknown'
              ? 'Command outcome unknown; inspect request journal'
              : 'Operation ' + outcome,
          detail: String(e.message).slice(0, 200),
        });
      } finally {
        busy = false;
      }
    }
  );
  server.keepAliveTimeout = 5000;
  server.timeout = 35000;
  server.headersTimeout = 10000;
  server.maxHeadersCount = 20;
  server.maxConnections = 8;
  server.on('clientError', (_, socket) => socket.destroy());
  server.on('tlsClientError', () => {});
  return server;
}
module.exports = { createApi };
