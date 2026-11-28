/* Shared browser/test fixtures. This file is never packaged for the TV. */
(function (root) {
  'use strict';
  function catalog(kind) {
    var apps = [
      { id: 'kIciSQlYEM.plex', name: 'Plex', show: true },
      { id: '9Ur5IzDKqV.TizenYouTube', name: 'YouTube', show: true }
    ];
    if (kind === 'third-party') {
      apps.push({ id: 'xvvl3S1TT1.TizenTubeStandalone', packageId: 'xvvl3S1TT1', name: 'TizenTube (simulation)', show: true, iconPath: '' });
      return apps;
    }
    if (kind === 'test') {
      for (var i = 0; i < 12; i++) apps.push({ id: 'Store00001.app' + i, name: 'App ' + String(i).padStart(2, '0'), show: true, iconPath: '' });
    } else {
      [
        ['org.tizen.netflix-app', 'Netflix'], ['org.tizen.primevideo', 'Prime Video'],
        ['MCmYXNxgcu.DisneyPlus', 'Disney+'], ['LBUAQX1exg.Hulu', 'Hulu'],
        ['rJeHak5zRg.Spotify', 'Spotify'], ['gzcc4LRFBF.Peacock', 'Peacock'],
        ['OGLLvqej7u.CrunchyrollWebApp', 'Crunchyroll'], ['XtU8fQk2gN.ESPN', 'ESPN'],
        ['3KA0pm7a7V.TubiTV', 'Tubi'], ['Store00001.local', 'Local Cinema']
      ].forEach(function (app) { apps.push({ id: app[0], name: app[1], show: true, iconPath: '' }); });
    }
    return apps;
  }
  function inputs(kind) {
    if (kind === 'consoles') {
      return {
        connected: [
          { type: 'HDMI', number: 1 },
          { type: 'HDMI', number: 2 },
          { type: 'HDMI', number: 3 },
          { type: 'HDMI', number: 4 }
        ],
        metadata: [
          { sourceType: 13, connectionState: true, detectedName: 'PlayStation 5' },
          { sourceType: 14, connectionState: true, detectedName: 'Nintendo Switch 2' },
          { sourceType: 15, connectionState: true, detectedName: 'Xbox Series X' }
        ]
      };
    }
    if (kind === 'mixed') {
      return {
        connected: [
          { type: 'HDMI', number: 1 },
          { type: 'HDMI', number: 2 }
        ],
        metadata: [
          { sourceType: 13, connectionState: true, detectedName: 'Apple TV 4K' }
        ]
      };
    }
    return { connected: [], metadata: [] };
  }
  // Self-contained so Playwright can pass this function to addInitScript.
  function install(options) {
    options = options || {};
    window.launches = [];
    window.inputLaunches = [];
    window.videoSourceCalls = 0;
    window.inputMetadataCalls = 0;
    window.discoveryFail = !!options.discoveryFail;
    window.launchFail = !!options.launchFail;
    window.inputsFail = !!options.inputsFail;
    window.inputMetadataFail = !!options.inputMetadataFail;
    window.testApps = options.apps;
    window.testInputs = Array.isArray(options.inputs) ? options.inputs.slice() : [];
    window.testInputMetadata = Array.isArray(options.inputMetadata) ? options.inputMetadata.slice() : [];
    var fileKey = 'hub-preview.telemetry';
    var files = { 'telemetry.json': localStorage.getItem(fileKey) || JSON.stringify({
      schema: 1, enabled: false, endpoint: 'https://receiver.example:20490/v1/s90d'
    }) };
    function file(name) {
      return {
        fullPath: 'wgt-private/' + name,
        readAsText: function (ok) { ok(files[name]); },
        openStream: function (mode, ok) { ok({ write: function (text) { files[name] = text; }, close: function () {} }); }
      };
    }
    function ApplicationControlData(key, value) { this.key = key; this.value = value; }
    function ApplicationControl(operation, uri, mime, category, data, launchMode) {
      this.operation = operation; this.uri = uri; this.mime = mime;
      this.category = category; this.data = data || []; this.launchMode = launchMode;
    }
    window.tizen = {
      ApplicationControl: ApplicationControl,
      ApplicationControlData: ApplicationControlData,
      systeminfo: {
        getPropertyValue: function (name, ok, fail) {
          if (name === 'BUILD') { ok({ model: options.model || 'QN55S90DAFXZA' }); return; }
          if (name === 'VIDEOSOURCE') {
            window.videoSourceCalls += 1;
            function deliver() {
              if (window.inputsFail) { if (fail) fail({ name: 'UnknownError' }); return; }
              ok({ connected: window.testInputs.slice() });
            }
            if (options.inputsDelay) { setTimeout(deliver, options.inputsDelay); } else { deliver(); }
            return;
          }
          throw new Error('Unexpected system information request');
        }
      },
      application: {
        getAppInfo: function () {
          if (options.versionUnavailable) { throw new Error('Application information unavailable'); }
          return { id: 'MiniHub001.Hub', version: options.installedVersion || 'Preview' };
        },
        getAppsInfo: function (ok, fail) {
          setTimeout(function () { window.discoveryFail ? fail({ name: 'SecurityError' }) : ok(window.testApps); }, options.discoveryDelay || 20);
        },
        launchAppControl: function (control, id, ok, fail, reply) {
          if (id === 'MiniTelemetry.Start') {
            if (control && control.operation === 'https://couchroot.local/operation/inputs') {
              window.inputMetadataCalls += 1;
              if (ok) ok();
              if (reply) {
                if (window.inputMetadataFail) { if (reply.onfailure) reply.onfailure(); }
                else if (reply.onsuccess) {
                  reply.onsuccess([{ key: 'couchroot.inputs', value: [JSON.stringify(window.testInputMetadata)] }]);
                }
              }
              return;
            }
            if (ok) ok();
            return;
          }
          if (id === 'org.tizen.tv-viewer') {
            var data = (control && Array.isArray(control.data)) ? control.data : [];
            var discrete = '';
            data.forEach(function (item) { if (item && item.key === 'discrete' && item.value && item.value[0]) discrete = item.value[0]; });
            window.inputLaunches.push({ id: id, operation: control && control.operation, data: data, discrete: discrete });
            var detail = id + (discrete ? ':' + discrete : '');
            window.launches.push(detail);
            window.dispatchEvent(new CustomEvent('hub-preview-launch', { detail: detail }));
            function finishInput() {
              if (window.launchFail) { if (fail) fail({ name: 'NotFoundError' }); return; }
              if (ok) ok();
              if (options.launchHandoff) {
                Object.defineProperty(document, 'hidden', { configurable: true, value: true });
                document.dispatchEvent(new Event('visibilitychange'));
                setTimeout(function () {
                  delete document.hidden; document.dispatchEvent(new Event('visibilitychange'));
                }, 500);
              }
            }
            if (options.launchDelay) { setTimeout(finishInput, options.launchDelay); } else { finishInput(); }
            return;
          }
          if (fail) fail({ name: 'NotSupportedError' });
        },
        launch: function (id, ok, fail) {
          window.launches.push(id);
          window.dispatchEvent(new CustomEvent('hub-preview-launch', { detail: id }));
          function complete() {
            if (window.launchFail) { fail({ name: 'NotFoundError' }); return; }
            ok();
            if (options.launchHandoff) {
              Object.defineProperty(document, 'hidden', { configurable: true, value: true });
              document.dispatchEvent(new Event('visibilitychange'));
              setTimeout(function () {
                delete document.hidden; document.dispatchEvent(new Event('visibilitychange'));
              }, 500);
            }
          }
          if (options.launchDelay) { setTimeout(complete, options.launchDelay); } else { complete(); }
        }
      },
      tvaudiocontrol: { playSound: function () {} },
      filesystem: { resolve: function (name, ok) {
        ok({
          fullPath: 'wgt-private',
          resolve: function (name) { if (!(name in files)) throw { name: 'NotFoundError' }; return file(name); },
          createFile: function (name) { files[name] = ''; return file(name); },
          moveTo: function (from, to, overwrite, ok, fail) {
            try {
              var text = files[from.split('/').pop()];
              localStorage.setItem(fileKey, text);
              files[to.split('/').pop()] = text;
              delete files[from.split('/').pop()];
              ok();
            } catch (error) { fail(error); }
          }
        });
      } }
    };
    if (options.badStorage) localStorage.setItem('minimal-hub.shortcuts.v1', 'broken');
  }
  var api = { catalog: catalog, inputs: inputs, install: install };
  if (typeof module !== 'undefined') module.exports = api;
  else root.HubFixtures = api;
}(typeof window !== 'undefined' ? window : globalThis));
