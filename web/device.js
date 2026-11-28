/* Exact runtime identity for the unified TV package; unknown models fail closed. */
(function (root) {
  'use strict';
  var models = {
    QN85QN90AAFXZA: 'qn90a',
    QN55S90DAFXZA: 's90d'
  };
  var selected = root.HUB_DEVICE_ID || null, pending = false, waiting = [];
  function current() { return selected; }
  function finish(error, id) {
    var callbacks = waiting;
    waiting = []; pending = false;
    if (!error) { selected = id; }
    callbacks.forEach(function (callback) {
      if (error) { callback.fail(error); } else { callback.ok(id); }
    });
  }
  function identify(platform, ok, fail) {
    if (selected) { ok(selected); return; }
    if (!platform) { ok('s90d'); return; }
    waiting.push({ ok: ok, fail: fail });
    if (pending) { return; }
    if (!platform.systeminfo || typeof platform.systeminfo.getPropertyValue !== 'function') {
      finish(new Error('TV model identification is unavailable.'));
      return;
    }
    pending = true;
    try {
      platform.systeminfo.getPropertyValue('BUILD', function (info) {
        var id = info && models[info.model];
        if (!id) { finish(new Error('This Hub does not support the detected TV model.')); return; }
        finish(null, id);
      }, function () {
        finish(new Error('TV model identification failed.'));
      });
    } catch (_) {
      finish(new Error('TV model identification failed.'));
    }
  }
  root.HubDevice = { current: current, identify: identify };
  if (typeof module !== 'undefined') { module.exports = root.HubDevice; }
}(typeof window !== 'undefined' ? window : globalThis));
