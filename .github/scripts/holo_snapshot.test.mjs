import test from 'node:test';
import assert from 'node:assert/strict';
import { openSync, fstatSync, readSync, closeSync, constants } from 'node:fs';
import { createHash } from 'node:crypto';
import { runInNewContext } from 'node:vm';
// Independent pins bind application dependencies to this reviewed test entrypoint.
// Verify complete bounded buffers before either script is executed.
const APP_SHA256 = 'b3b75266a48f58f8a5caf46020c911cfa5b35471c4c6b3b2a6771647a20438fc';
const SNAPSHOT_SHA256 = '0c620d0d52ba52cefde942dbc14714ba556b00f7d8809b093609019c9276ab74';
const MAX_SCRIPT_BYTES = 128 * 1024;
function verifiedScript(path, expected) {
  const fd = openSync(path, constants.O_RDONLY | (constants.O_NOFOLLOW || 0));
  try {
    const stat = fstatSync(fd);
    assert.ok(stat.isFile() && stat.size <= MAX_SCRIPT_BYTES, 'Script must be a bounded regular file');
    const buffer = Buffer.alloc(MAX_SCRIPT_BYTES + 1);
    let length = 0;
    while (length < buffer.length) {
      const count = readSync(fd, buffer, length, buffer.length - length, null);
      if (count === 0) break;
      length += count;
    }
    assert.ok(length <= MAX_SCRIPT_BYTES, 'Script exceeds the byte limit');
    const bytes = buffer.subarray(0, length);
    assert.equal(createHash('sha256').update(bytes).digest('hex'), expected, path.pathname + ' source digest mismatch');
    return bytes;
  } finally { closeSync(fd); }
}
const appBytes = verifiedScript(new URL('../../huggingface/org-card/holo/app.js', import.meta.url), APP_SHA256);
const snapshotBytes = verifiedScript(new URL('../../huggingface/org-card/holo/snapshot.mjs', import.meta.url), SNAPSHOT_SHA256);
const { timestampMs, ageMinutes, isSourceLive, validateSnapshot, createSnapshotPoller } =
  await import('data:text/javascript;base64,' + snapshotBytes.toString('base64'));

const NOW = Date.parse('2026-12-26T23:00:00Z');
function fixture() {
  const group = () => ({ status: 'ok', fetched_at: '2026-12-26T23:00:00Z', items: [] });
  return {
    schema: 'szl.holo-live/v1', generated_at: '2026-12-26T23:00:00Z',
    hf: { groups: Object.fromEntries(['models', 'datasets', 'spaces', 'kernels'].map((key) => [key, group()])) },
    pypi: { packages: [] }, cloudflare: {}, flags: {}, github: group(),
  };
}
const response = (data, status = 200) => ({ ok: status >= 200 && status < 300, status, async json() { return data; } });
function harness(fetcher, extras = {}) {
  const applied = [], states = [];
  const poller = createSnapshotPoller({ fetcher, now: () => NOW, onData: (data) => applied.push(data), onState: (state) => states.push(state), ...extras });
  return { poller, applied, states };
}

test('LIVE expires at fifteen minutes and never accepts a future timestamp', () => {
  assert.equal(isSourceLive('ok', '2026-12-26T22:45:00Z', NOW), true);
  assert.equal(isSourceLive('ok', '2026-12-26T22:44:59Z', NOW), false);
  assert.equal(isSourceLive('ok', '2026-12-26T23:00:01Z', NOW), false);
  assert.equal(isSourceLive('partial', '2026-12-26T23:00:00Z', NOW), false);
});

test('missing and malformed observation times are never LIVE', () => {
  for (const value of [undefined, null, '', 'not-a-time', 1, {}]) {
    assert.equal(isSourceLive('ok', value, NOW), false);
    assert.equal(ageMinutes(value, NOW), Infinity);
  }
});

test('timestamp validation rejects impossible calendar dates and ambiguous local times', () => {
  for (const value of ['2026-02-31T23:00:00Z', '2025-02-29T23:00:00Z', '1900-02-29T23:00:00Z', '0000-01-01T00:00:00Z', '2026-12-26', '2026-12-26T23:00:00', '2026-12-26T23:00:00-00:00', '2026-12-26T24:00:00Z']) {
    assert.equal(Number.isNaN(timestampMs(value)), true, value);
  }
  assert.equal(Number.isFinite(timestampMs('2000-02-29T23:00:00.123Z')), true);
  assert.equal(timestampMs('2026-12-26T18:00:00-05:00'), NOW);
  assert.equal(isSourceLive('ok', '2026-12-26T23:00:00Z', Infinity), false);
});

test('valid public snapshot is accepted without inventing missing observations', () => {
  const data = fixture();
  assert.equal(validateSnapshot(data), data);
  assert.equal(data.github.fetched_at, '2026-12-26T23:00:00Z');
});

test('invalid schema and missing rendering structures are refused', () => {
  for (const value of [null, [], {}, { ...fixture(), schema: 'other' }, { ...fixture(), hf: {} }]) {
    assert.throws(() => validateSnapshot(value));
  }
});

test('private or internal inventory never reaches the public renderer', () => {
  for (const visibility of [{ private: true }, { private: 'true' }, { visibility: 'private' }, { visibility: 'internal' }]) {
    const data = fixture();
    data.github.items.push({ id: 'not-public', ...visibility });
    assert.throws(() => validateSnapshot(data), /Non-public/);
  }
});

test('malformed nested source collections are rejected before rendering', () => {
  const invalid = [
    (data) => { data.pypi.packages = [{name: 'example', daily: 'invalid'}]; },
    (data) => { data.github.items = [{id: 'example', tags: 42}]; },
    (data) => { data.flags.governance = 'invalid'; },
    (data) => { data.flags.readiness = {blocked_tiles: [{reasons: 42}]}; },
    (data) => { data.cloudflare.zones = {example: {status: 'ok'}}; },
  ];
  for (const mutate of invalid) {
    const data = fixture(); mutate(data);
    assert.throws(() => validateSnapshot(data));
  }
});

test('HTTP failure with valid JSON cannot replace the last valid snapshot', async () => {
  const first = fixture(), bad = fixture();
  bad.github.items.push({ id: 'must-not-render' });
  let calls = 0;
  const { poller, applied } = harness(async () => response(calls++ ? bad : first, calls === 1 ? 200 : 503));
  assert.equal(await poller.refresh(), true);
  assert.equal(await poller.refresh(), false);
  assert.deepEqual(applied, [first]);
  assert.equal(poller.state().snapshot, first);
  assert.equal(poller.state().error, 'Snapshot refresh unavailable');
});

test('initial transport failure recovers and applies the first valid snapshot', async () => {
  let calls = 0;
  const data = fixture();
  const { poller, applied } = harness(async () => { if (!calls++) throw new Error('offline'); return response(data); });
  assert.equal(await poller.refresh(), false);
  assert.equal(poller.state().snapshot, null);
  assert.equal(await poller.refresh(), true);
  assert.deepEqual(applied, [data]);
  assert.equal(poller.state().error, null);
});

test('GitHub-only update with unchanged generated_at still updates renderer', async () => {
  const first = fixture(), next = fixture();
  next.github.items.push({ id: 'new-public-repo' });
  let calls = 0;
  const { poller, applied } = harness(async () => response(calls++ ? next : first));
  await poller.refresh();
  await poller.refresh();
  assert.equal(applied.length, 2);
  assert.equal(poller.state().snapshot.github.items[0].id, 'new-public-repo');
});

test('unchanged bytes do not rebuild geometry but still update freshness state', async () => {
  const { poller, applied, states } = harness(async () => response(fixture()));
  await poller.refresh();
  await poller.refresh();
  poller.tick();
  assert.equal(applied.length, 1);
  assert.equal(states.length, 3);
});

test('refresh failure retains observation time and tick continues during outage', async () => {
  const first = fixture();
  let calls = 0;
  const { poller, states } = harness(async () => { if (calls++) throw new Error('offline'); return response(first); });
  await poller.refresh();
  await poller.refresh();
  poller.tick();
  assert.equal(states.at(-1).snapshot.generated_at, first.generated_at);
  assert.equal(states.at(-1).error, 'Snapshot refresh unavailable');
  assert.equal(isSourceLive('ok', first.generated_at, NOW + 16 * 60000), false);
});

test('malformed subsequent payload cannot erase a valid public view', async () => {
  const first = fixture();
  let calls = 0;
  const { poller, applied } = harness(async () => response(calls++ ? { schema: first.schema } : first));
  await poller.refresh();
  assert.equal(await poller.refresh(), false);
  assert.deepEqual(applied, [first]);
  assert.equal(poller.state().snapshot, first);
});

test('invalid JSON cannot erase a valid public view', async () => {
  let calls = 0;
  const { poller } = harness(async () => calls++ ? { ok: true, async json() { throw new SyntaxError('bad'); } } : response(fixture()));
  await poller.refresh();
  const first = poller.state().snapshot;
  assert.equal(await poller.refresh(), false);
  assert.equal(poller.state().snapshot, first);
});

test('concurrent ticks cannot race and overwrite a newer result', async () => {
  let resolve, calls = 0;
  const { poller } = harness(() => { calls++; return new Promise((done) => { resolve = done; }); });
  const first = poller.refresh();
  assert.equal(await poller.refresh(), false);
  assert.equal(calls, 1);
  resolve(response(fixture()));
  assert.equal(await first, true);
});

test('request deadline cancels a stalled fetch and permits subsequent recovery', async () => {
  let calls = 0;
  const { poller } = harness(async (url, options) => {
    if (calls++) return response(fixture());
    return new Promise((resolve, reject) => options.signal.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError'))));
  }, { timeoutMs: 10 });
  assert.equal(await poller.refresh(), false);
  assert.equal(poller.state().error, 'Snapshot refresh timed out');
  assert.equal(await poller.refresh(), true);
});

test('renderer failure does not commit a candidate and the same candidate can retry', async () => {
  const first = fixture(), next = fixture();
  next.github.items.push({id: 'next-public'});
  let reads = 0, renders = 0;
  const { poller } = harness(async () => response(reads++ ? next : first), {
    onData() { if (++renders === 2) throw new Error('renderer unavailable'); },
  });
  assert.equal(await poller.refresh(), true);
  assert.equal(await poller.refresh(), false);
  assert.equal(poller.state().snapshot, first);
  assert.equal(await poller.refresh(), true);
  assert.equal(poller.state().snapshot, next);
  assert.equal(renders, 3);
});

// Run the shipped app functions, not a reimplementation, using a small DOM/RAF
// adapter. Real pinned Three/WebGL integration has a separate Chromium smoke.
const appSource = appBytes.toString('utf8')
  .replace(/^import .* from '\.\/snapshot\.mjs';\n/m, '');
function applicationHarness() {
  const elements = new Map(), listeners = new Map(), pending = new Map();
  let nextFrame = 0, probeContexts = 0, releasedProbes = 0;
  const element = (selector) => {
    if (!elements.has(selector)) {
      const attrs = new Map();
      elements.set(selector, { innerHTML: '', style: {}, hidden: false, disabled: false, textContent: '',
        addEventListener() {}, querySelectorAll: () => [],
        setAttribute: (name, value) => attrs.set(name, String(value)), removeAttribute: (name) => attrs.delete(name),
        hasAttribute: (name) => attrs.has(name), getAttribute: (name) => attrs.get(name) ?? null,
        replaceChildren() { this.innerHTML = ''; },
      });
    }
    return elements.get(selector);
  };
  const document = { hidden: false, querySelector: element,
    createElement(name) { assert.equal(name, 'canvas'); return { getContext() { probeContexts++; return { getExtension: () => ({ loseContext() { releasedProbes++; } }) }; } }; },
    addEventListener(name, callback) { if (!listeners.has(name)) listeners.set(name, new Set()); listeners.get(name).add(callback); },
    removeEventListener(name, callback) { listeners.get(name)?.delete(callback); },
  };
  const api = runInNewContext(appSource + `\n({
    createAnimationLoop: typeof createAnimationLoop === 'function' ? createAnimationLoop : undefined,
    renderHUD, make2D, setMode, webglOK,
    replaceFactories(three, two) { make3D = three; make2D = two; },
    setView(value) { view = value; }, getView() { return view; }
  })`, { document, window: { WebGLRenderingContext: function WebGLRenderingContext() {} },
    requestAnimationFrame(callback) { const id = ++nextFrame; pending.set(id, callback); return id; }, cancelAnimationFrame(id) { pending.delete(id); },
    setInterval() {}, URLSearchParams, location: { search: '?mode=2d' }, matchMedia: () => ({ matches: false }), console: { warn() {} },
    timestampMs, ageMinutes, isSourceLive, LIVE_MAX_MIN: 15, createSnapshotPoller: () => ({ refresh() {}, tick() {} }),
  }, { filename: 'holo/app.js', timeout: 1000 });
  return { api, element, pending,
    visibilityListeners: () => listeners.get('visibilitychange')?.size || 0, probes: () => ({ created: probeContexts, released: releasedProbes }),
    setHidden(value) { document.hidden = value; for (const callback of [...(listeners.get('visibilitychange') || [])]) callback(); },
    frame() { const entry = pending.entries().next().value; assert.ok(entry, 'a frame is scheduled'); pending.delete(entry[0]); entry[1](0); },
  };
}
function hudFixture() {
  const d = fixture(); d.hf.status = 'ok';
  for (const [key, group] of Object.entries(d.hf.groups)) Object.assign(group, { inventory_complete: true, public_count: 2, items: [
    { id: 'SZLHOLDINGS/' + key + '-a', downloads_30d: 10, downloads_all_time: 100, likes: 1, runtime_stage: 'RUNNING' },
    { id: 'SZLHOLDINGS/' + key + '-b', downloads_30d: 20, downloads_all_time: 200, likes: 2, runtime_stage: 'RUNNING' },
  ] });
  return d;
}
function hudKpis(h) {
  return new Map([...h.element('#hud').innerHTML.matchAll(/<div class="kpi"[^>]*><div class="v(?: unk)?">([^<]*)<\/div><div class="l">([^<]*)<\/div><\/div>/g)].map(m => [m[2], m[1]]));
}

test('HF complete inventories retain their observed download totals', () => {
  const h = applicationHarness(); h.api.renderHUD(hudFixture()); const kpis = hudKpis(h);
  assert.equal(kpis.get('public model downloads · 30d'), '30'); assert.equal(kpis.get('public dataset downloads · 30d'), '30');
  assert.equal(kpis.get('public all-time downloads (models + datasets)'), '600'); assert.equal(kpis.get('public kernels · 30 downloads'), '2'); assert.equal(kpis.get('likes, all public repos'), '12');
});

test('HF aggregates require successful status and explicit complete inventory', () => {
  for (const [status, complete] of [['partial', false], ['error', false], ['ok', false], ['ok', undefined], ['ok', 1], ['error', true], ['partial', true]]) {
    const h = applicationHarness(), d = hudFixture();
    for (const group of Object.values(d.hf.groups)) Object.assign(group, { status, inventory_complete: complete });
    h.api.renderHUD(d); const kpis = hudKpis(h);
    for (const label of ['public model downloads · 30d', 'public dataset downloads · 30d', 'public all-time downloads (models + datasets)', 'likes, all public repos']) assert.equal(kpis.get(label), 'UNKNOWN', `${status}/${complete}: ${label}`);
    assert.ok(kpis.has('public kernels · UNKNOWN downloads'));
  }
});

test('an incomplete constituent cannot hide inside a cross-group aggregate', () => {
  for (const group of ['models', 'datasets', 'spaces', 'kernels']) {
    const h = applicationHarness(), d = hudFixture(); d.hf.groups[group].inventory_complete = false; h.api.renderHUD(d); const kpis = hudKpis(h);
    assert.equal(kpis.get('likes, all public repos'), 'UNKNOWN', group);
    if (['models', 'datasets'].includes(group)) assert.equal(kpis.get('public all-time downloads (models + datasets)'), 'UNKNOWN', group);
  }
});

test('missing metrics stay unknown after complete inventory collection', () => {
  const h = applicationHarness(), d = hudFixture();
  d.hf.groups.models.items[1].downloads_30d = null; d.hf.groups.datasets.items[0].downloads_all_time = null; d.hf.groups.kernels.items[0].downloads_30d = null; d.hf.groups.spaces.items[0].likes = null;
  h.api.renderHUD(d); const kpis = hudKpis(h);
  assert.equal(kpis.get('public model downloads · 30d'), 'UNKNOWN'); assert.equal(kpis.get('public all-time downloads (models + datasets)'), 'UNKNOWN'); assert.equal(kpis.get('likes, all public repos'), 'UNKNOWN'); assert.ok(kpis.has('public kernels · UNKNOWN downloads'));
});

test('an inactive renderer cannot render or schedule another frame', () => {
  const h = applicationHarness(); let active = 'first', firstRenders = 0, nextRenders = 0;
  const first = h.api.createAnimationLoop(() => active === 'first', () => firstRenders++); first.start(); active = 'next';
  const next = h.api.createAnimationLoop(() => active === 'next', () => nextRenders++); next.start();
  h.frame(); first.start(); h.frame(); assert.equal(firstRenders, 0); assert.equal(nextRenders, 1); assert.equal(h.pending.size, 1); first.dispose(); next.dispose();
});

test('mode initialization is serialized while imports are pending', async () => {
  const h = applicationHarness(); let resolve, creations = 0, starts = 0, disposals = 0;
  h.api.setView({ kind: '2d', dispose() { disposals++; } });
  const renderer = { kind: '3d', start() { starts++; }, dispose() {} };
  h.api.replaceFactories(() => { creations++; return new Promise(done => { resolve = done; }); }, () => { throw new Error('unexpected fallback'); });
  const first = h.api.setMode('3d'); assert.equal(h.element('#modeBtn').disabled, true); const overlap = h.api.setMode('3d');
  assert.equal(creations, 1); assert.equal(disposals, 1); resolve(renderer); await first; await overlap;
  assert.equal(h.api.getView(), renderer); assert.equal(starts, 1); assert.equal(h.element('#modeBtn').disabled, false);
});

test('failed mode initialization releases the transition and shows the fallback', async () => {
  const h = applicationHarness(), fallback = { kind: '2d', dispose() {} };
  h.api.replaceFactories(async () => { throw new Error('controlled initialization failure'); }, () => fallback);
  await h.api.setMode('3d'); assert.equal(h.api.getView(), fallback); assert.equal(h.element('#modeBtn').disabled, false); assert.equal(h.element('#modeBtn').textContent, '3D view');
});

test('the separate WebGL capability probe is cached and released', () => {
  const h = applicationHarness(); assert.equal(h.api.webglOK(), true); assert.equal(h.api.webglOK(), true); assert.equal(h.api.webglOK(), true); assert.deepEqual(h.probes(), { created: 1, released: 1 });
});

test('2D visibility updates the actual SVG attribute and disposal removes handlers', () => {
  const h = applicationHarness(), svg = h.element('#flat'); svg.setAttribute('hidden', ''); const view2D = h.api.make2D();
  assert.equal(svg.hasAttribute('hidden'), false); assert.equal(typeof svg.onclick, 'function'); assert.equal(typeof svg.onkeydown, 'function');
  view2D.dispose(); assert.equal(svg.hasAttribute('hidden'), true); assert.equal(svg.onclick, null); assert.equal(svg.onkeydown, null);
});

// These two regression bodies were supplied by Kimi Pro and independently run.

test("duplicate visibility events keep a single frame chain", () => {
const h = applicationHarness();
let renders = 0;
const loop = h.api.createAnimationLoop(() => true, () => { renders++; });
loop.start();
loop.start();
assert.strictEqual(h.pending.size, 1);
h.setHidden(true);
h.setHidden(true);
assert.strictEqual(h.pending.size, 0);
h.setHidden(false);
h.setHidden(false);
assert.strictEqual(h.pending.size, 1);
h.frame();
assert.strictEqual(renders, 1);
assert.strictEqual(h.pending.size, 1);
h.setHidden(true);
h.setHidden(false);
assert.strictEqual(h.pending.size, 1);
h.frame();
assert.strictEqual(renders, 2);
assert.strictEqual(h.pending.size, 1);
loop.dispose();
assert.strictEqual(h.pending.size, 0);
assert.strictEqual(h.visibilityListeners(), 0);
});

test("saved callback is inert after disposal", () => {
const h = applicationHarness();
let renders = 0;
const loop = h.api.createAnimationLoop(() => true, () => { renders++; });
loop.start();
const [saved] = h.pending.values();
assert.strictEqual(typeof saved, 'function');
loop.dispose();
assert.strictEqual(h.pending.size, 0);
assert.strictEqual(h.visibilityListeners(), 0);
saved();
assert.strictEqual(renders, 0);
assert.strictEqual(h.pending.size, 0);
h.setHidden(true);
h.setHidden(false);
assert.strictEqual(h.pending.size, 0);
saved();
assert.strictEqual(renders, 0);
assert.strictEqual(h.pending.size, 0);
});
