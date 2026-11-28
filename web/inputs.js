/* Connected HDMI shortcuts. Native viewer handoff is limited to the S90D candidate. */
(function (root) {
  'use strict';
  function port(value) { return typeof value === 'number' && value >= 1 && value <= 4 && Math.floor(value) === value; }
  function metadata(value) {
    if (typeof value !== 'string' || value.length > 32768) { return {}; }
    var rows;
    try { rows = JSON.parse(value); } catch (_) { return {}; }
    if (!Array.isArray(rows) || rows.length > 32) { return {}; }
    var names = {};
    rows.forEach(function (row) {
      if (!row || row.connectionState !== true || !port(row.sourceType - 12) || typeof row.sourceType !== 'number') { return; }
      var name = root.HubConsoleArt.clean(row.detectedName);
      if (name) { names[row.sourceType - 12] = name; }
    });
    return names;
  }
  function normalize(value, names) {
    if (!value || !Array.isArray(value.connected)) { throw new Error('Input inventory is unavailable.'); }
    var seen = {}, result = [];
    value.connected.forEach(function (source) {
      if (!source || source.type !== 'HDMI' || !port(source.number) || seen[source.number]) { return; }
      seen[source.number] = true;
      var input = { id: 'input.hdmi.' + source.number, name: 'HDMI ' + source.number, kind: 'input', number: source.number };
      if (names && names[source.number]) {
        input.detectedName = names[source.number];
        var art = root.HubConsoleArt.get(input.detectedName);
        input.name = art ? art.name : input.detectedName;
      }
      result.push(input);
    });
    return result.sort(function (a, b) { return a.number - b.number; });
  }
  function create(platform, identify) {
    var cached = {}, expires = 0, inventoryKey = '', metaRequest = 0;
    function namesFor(value, done) {
      var key = JSON.stringify(normalize(value).map(function (input) { return input.number; }));
      if (key === inventoryKey && Date.now() < expires) { done(cached); return; }
      inventoryKey = key; cached = {}; expires = 0;
      if (key === '[]' || !platform.application || !platform.application.launchAppControl) { done(cached); return; }
      var request = ++metaRequest, settled = false, timer = setTimeout(function () { finish({}, false); }, 2200);
      function finish(names, cacheable) {
        if (settled) { return; }
        settled = true; clearTimeout(timer);
        if (request === metaRequest && key === inventoryKey) {
          cached = names; expires = cacheable ? Date.now() + 30000 : 0;
        }
        done(names);
      }
      try {
        var control = new platform.ApplicationControl('https://couchroot.local/operation/inputs', null, null, null, [], 'SINGLE');
        platform.application.launchAppControl(control, 'MiniTelemetry.Start', function () {}, function () { finish({}, false); }, {
          onsuccess: function (data) {
            var names = {};
            try {
              if (Array.isArray(data)) {
                data.forEach(function (item) {
                  if (item && item.key === 'couchroot.inputs' && Array.isArray(item.value) && item.value.length === 1) { names = metadata(item.value[0]); }
                });
              }
            } catch (_) { names = {}; }
            finish(names, true);
          },
          onfailure: function () { finish({}, false); }
        });
      } catch (_) { finish({}, false); }
    }
    function unsupportedError() {
      var error = new Error('Direct input switching is not available on this TV.');
      error.unsupported = true;
      error.code = 'unsupported';
      return error;
    }
    function supported(ok, fail) {
      identify(function (id) {
        if (id === 's90d') { ok(); }
        else { fail(unsupportedError()); }
      }, fail);
    }
    return {
      discover: function (ok, fail) {
        supported(function () {
          if (!platform) { ok([]); return; }
          try {
            platform.systeminfo.getPropertyValue('VIDEOSOURCE', function (value) {
              var inputs;
              try { inputs = normalize(value); } catch (error) { fail(error); return; }
              namesFor(value, function (names) { ok(normalize(value, names)); });
            }, fail);
          } catch (error) { fail(error); }
        }, fail);
      },
      launch: function (input, ok, fail) {
        if (!input || input.kind !== 'input' || !port(input.number) || input.id !== 'input.hdmi.' + input.number) {
          fail(new Error('Unknown HDMI input.')); return;
        }
        supported(function () {
          if (!platform) { ok({ preview: true, name: input.name }); return; }
          try {
            var data = [
              new platform.ApplicationControlData('discrete', ['XF86DiscretHDMI' + input.number]),
              new platform.ApplicationControlData('set_source_before_visible', ['1'])
            ];
            var control = new platform.ApplicationControl('http://tizen.org/appcontrol/operation/default', null, null, null, data, 'SINGLE');
            platform.application.launchAppControl(control, 'org.tizen.tv-viewer', function () {
              ok({ preview: false, name: input.name });
            }, fail);
          } catch (error) { fail(error); }
        }, fail);
      }
    };
  }
  root.HubInputs = { create: create, normalize: normalize, metadata: metadata };
  if (typeof module !== 'undefined') { module.exports = root.HubInputs; }
}(typeof window !== 'undefined' ? window : globalThis));
