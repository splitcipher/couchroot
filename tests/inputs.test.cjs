const { test, describe } = require('node:test');
const assert = require('node:assert/strict');
const HubConsoleArt = require('../web/console-art.js');
globalThis.HubConsoleArt = HubConsoleArt;
const HubInputs = require('../web/inputs.js');

function makePlatform(opts) {
  opts = opts || {};
  const launches = [];
  let videoSourceCalls = 0, metadataCalls = 0;
  function ApplicationControlData(key, value) { this.key = key; this.value = value; }
  function ApplicationControl(operation, uri, mime, category, data, launchMode) {
    this.operation = operation; this.uri = uri; this.mime = mime;
    this.category = category; this.data = data || []; this.launchMode = launchMode;
  }
  return {
    ApplicationControl,
    ApplicationControlData,
    get videoSourceCalls() { return videoSourceCalls; },
    get metadataCalls() { return metadataCalls; },
    launches,
    systeminfo: {
      getPropertyValue(name, ok, fail) {
        assert.equal(name, 'VIDEOSOURCE');
        videoSourceCalls += 1;
        if (opts.videoSourceError) { fail(opts.videoSourceError); return; }
        ok({ connected: opts.connected || [] });
      }
    },
    application: {
      launchAppControl(control, id, ok, fail, reply) {
        if (id === 'MiniTelemetry.Start') {
          metadataCalls += 1;
          if (ok) ok();
          if (opts.metadataFail) { if (reply && reply.onfailure) reply.onfailure(); return; }
          if (reply && reply.onsuccess) {
            reply.onsuccess([{ key: 'couchroot.inputs', value: [JSON.stringify(opts.metadata || [])] }]);
          }
          return;
        }
        launches.push({ control, id });
        if (opts.launchFail) { fail(new Error('launch denied')); return; }
        ok();
      }
    }
  };
}

describe('HubConsoleArt', () => {
  test('recognizes console families, caches SVG data URIs, and falls back for unknown names', () => {
    for (const [name, expectedFamily, expectedName] of [
      ['PlayStation 5', 'playstation', 'PlayStation 5'],
      ['PS4', 'playstation', 'PlayStation 4'],
      ['Nintendo Switch 2', 'nintendo', 'Nintendo Switch 2'],
      ['Switch OLED', 'nintendo', 'Nintendo Switch OLED'],
      ['Xbox Series X', 'xbox', 'Xbox Series X'],
      ['Steam Deck', 'steam', 'Steam Deck'],
      ['Dreamcast', 'sega', 'Sega Dreamcast'],
      ['PlayStation%205', 'playstation', 'PlayStation 5'],
    ]) {
      const hit = HubConsoleArt.get(name);
      assert.ok(hit, name);
      assert.equal(hit.family, expectedFamily, name);
      assert.equal(hit.name, expectedName, name);
      assert.match(hit.src, /^data:image\/svg\+xml;charset=utf-8,/);
    }
    assert.equal(HubConsoleArt.get('PlayStation 5').src, HubConsoleArt.get('PlayStation 5').src);
    assert.equal(HubConsoleArt.get('Apple TV 4K'), null);
    assert.match(HubConsoleArt.fallback().src, /^data:image\/svg\+xml;charset=utf-8,/);
    assert.equal(HubConsoleArt.clean('  Apple%20TV\u0007  '), 'Apple TV');
    assert.equal(HubConsoleArt.clean('%E0%A4%A'), '%E0%A4%A');
    assert.ok(Array.isArray(HubConsoleArt.models) && HubConsoleArt.models.length > 5);
  });
});

describe('HubInputs', () => {
  test('metadata and normalize filter, deduplicate, sort, and resolve detected names', () => {
    const names = HubInputs.metadata(JSON.stringify([
      { sourceType: 13, connectionState: true, detectedName: 'PlayStation 5' },
      { sourceType: 14, connectionState: false, detectedName: 'Xbox Series X' },
      { sourceType: 15, connectionState: true, detectedName: 'Apple TV 4K' },
      { sourceType: 99, connectionState: true, detectedName: 'Invalid' },
    ]));
    assert.deepEqual(names, { 1: 'PlayStation 5', 3: 'Apple TV 4K' });
    assert.deepEqual(HubInputs.metadata('not-json'), {});
    const list = HubInputs.normalize({
      connected: [
        { type: 'HDMI', number: 3 },
        { type: 'HDMI', number: 1 },
        { type: 'HDMI', number: 1 },
        { type: 'VGA', number: 2 },
        { type: 'HDMI', number: 5 },
      ]
    }, names);
    assert.deepEqual(list, [
      { id: 'input.hdmi.1', name: 'PlayStation 5', kind: 'input', number: 1, detectedName: 'PlayStation 5' },
      { id: 'input.hdmi.3', name: 'Apple TV 4K', kind: 'input', number: 3, detectedName: 'Apple TV 4K' },
    ]);
  });

  test('S90D discovers HDMI inputs, caches metadata, falls back on metadata failure, and launches via tv-viewer', async () => {
    const platform = makePlatform({
      connected: [{ type: 'HDMI', number: 2 }, { type: 'HDMI', number: 1 }],
      metadata: [{ sourceType: 13, connectionState: true, detectedName: 'PlayStation 5' }],
    });
    const bridge = HubInputs.create(platform, ok => ok('s90d'));
    const first = await new Promise((resolve, reject) => bridge.discover(resolve, reject));
    assert.equal(first.length, 2);
    assert.equal(first[0].name, 'PlayStation 5');
    assert.equal(first[1].name, 'HDMI 2');
    assert.equal(platform.metadataCalls, 1);

    await new Promise((resolve, reject) => bridge.discover(resolve, reject));
    assert.equal(platform.metadataCalls, 1, 'metadata should be cached while connected ports are unchanged');

    const launched = await new Promise((resolve, reject) => bridge.launch(first[0], resolve, reject));
    assert.deepEqual(launched, { preview: false, name: 'PlayStation 5' });
    assert.equal(platform.launches.length, 1);
    assert.equal(platform.launches[0].id, 'org.tizen.tv-viewer');
    assert.deepEqual(platform.launches[0].control.data.map(d => [d.key, d.value]), [
      ['discrete', ['XF86DiscretHDMI1']],
      ['set_source_before_visible', ['1']],
    ]);

    await assert.rejects(
      () => new Promise((resolve, reject) => bridge.launch({ id: 'input.hdmi.9', kind: 'input', number: 9 }, resolve, reject)),
      /Unknown HDMI input/
    );

    const failingMeta = makePlatform({
      connected: [{ type: 'HDMI', number: 1 }],
      metadataFail: true,
    });
    const fallbackBridge = HubInputs.create(failingMeta, ok => ok('s90d'));
    const fallbackList = await new Promise((resolve, reject) => fallbackBridge.discover(resolve, reject));
    assert.deepEqual(fallbackList, [{ id: 'input.hdmi.1', name: 'HDMI 1', kind: 'input', number: 1 }]);
    // Transient metadata failure must not be negative-cached for 30s.
    await new Promise((resolve, reject) => fallbackBridge.discover(resolve, reject));
    assert.equal(failingMeta.metadataCalls, 2);
  });

  test('S90D transient VIDEOSOURCE error is not tagged unsupported', async () => {
    const platform = makePlatform({ videoSourceError: new Error('Temporary IPC failure') });
    const bridge = HubInputs.create(platform, ok => ok('s90d'));
    const err = await new Promise(resolve => bridge.discover(() => resolve(null), resolve));
    assert.ok(err instanceof Error);
    assert.notEqual(err.unsupported, true);
    assert.notEqual(err.code, 'unsupported');
  });

  test('non-S90D TV tags discover and launch refusal as unsupported without calling VIDEOSOURCE', async () => {
    const platform = makePlatform({ connected: [{ type: 'HDMI', number: 1 }] });
    const bridge = HubInputs.create(platform, ok => ok('qn90a'));
    const discoverErr = await new Promise(resolve => bridge.discover(() => resolve(null), resolve));
    assert.ok(discoverErr instanceof Error);
    assert.equal(discoverErr.unsupported, true);
    assert.equal(discoverErr.code, 'unsupported');
    assert.equal(platform.videoSourceCalls, 0);

    const launchErr = await new Promise(resolve => bridge.launch(
      { id: 'input.hdmi.1', name: 'HDMI 1', kind: 'input', number: 1 },
      () => resolve(null),
      resolve
    ));
    assert.ok(launchErr instanceof Error);
    assert.equal(launchErr.unsupported, true);
    assert.equal(launchErr.code, 'unsupported');
    assert.equal(platform.launches.length, 0);
  });
});
