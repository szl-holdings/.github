import test from 'node:test';
import assert from 'node:assert/strict';
import { timestampMs, ageMinutes, isSourceLive, validateSnapshot, createSnapshotPoller } from '../../huggingface/org-card/holo/snapshot.mjs';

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
