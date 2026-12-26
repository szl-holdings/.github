// Snapshot transport and freshness contract shared by the Holo UI and offline tests.
export const LIVE_MAX_MIN = 15;

export function timestampMs(value) {
  if (typeof value !== 'string') return NaN;
  const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.\d{1,6})?(Z|[+-]\d{2}:\d{2})$/.exec(value);
  if (!match) return NaN;
  const [, yearText, monthText, dayText, hourText, minuteText, secondText, zone] = match;
  const [year, month, day, hour, minute, second] = [yearText, monthText, dayText, hourText, minuteText, secondText].map(Number);
  const leap = year % 4 === 0 && (year % 100 !== 0 || year % 400 === 0);
  const days = [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
  if (year < 1 || month < 1 || month > 12 || day < 1 || day > days[month - 1] || hour > 23 || minute > 59 || second > 59) return NaN;
  if (zone !== 'Z' && (Number(zone.slice(1, 3)) > 23 || Number(zone.slice(4, 6)) > 59 || zone === '-00:00')) return NaN;
  return Date.parse(value);
}

export function ageMinutes(value, now = Date.now()) {
  const timestamp = timestampMs(value);
  return Number.isFinite(timestamp) && Number.isFinite(now)
    ? (now - timestamp) / 60000 : Infinity;
}

export function isSourceLive(status, fetchedAt, now = Date.now()) {
  const age = ageMinutes(fetchedAt, now);
  return status === 'ok' && age >= 0 && age <= LIVE_MAX_MIN;
}

const object = (value) => value !== null && typeof value === 'object' && !Array.isArray(value);
const optionalObject = (value) => value == null || object(value);
const optionalArray = (value, valid = () => true) => value == null || (Array.isArray(value) && value.every(valid));

export function validateSnapshot(data) {
  if (!object(data) || data.schema !== 'szl.holo-live/v1') throw new Error('Snapshot schema is invalid');
  for (const key of ['hf', 'pypi', 'cloudflare', 'flags']) {
    if (!object(data[key])) throw new Error('Snapshot source is missing');
  }
  if (!object(data.hf.groups)) throw new Error('Hub groups are missing');
  const collections = [];
  for (const name of ['models', 'datasets', 'spaces', 'kernels']) {
    const group = data.hf.groups[name];
    if (!object(group) || !Array.isArray(group.items)) throw new Error('Hub group is invalid');
    collections.push(group.items);
  }
  if (!Array.isArray(data.pypi.packages)) throw new Error('Package inventory is invalid');
  collections.push(data.pypi.packages);
  if (data.github !== undefined) {
    if (!object(data.github) || !Array.isArray(data.github.items)) throw new Error('GitHub inventory is invalid');
    collections.push(data.github.items);
  }
  for (const items of collections) {
    for (const item of items) {
      if (!object(item) || typeof (item.id || item.name) !== 'string' || !(item.id || item.name).trim()) throw new Error('Inventory item is invalid');
      if ((item.private !== undefined && item.private !== false) || (item.visibility !== undefined && item.visibility !== 'public')) {
        throw new Error('Non-public inventory cannot be rendered');
      }
      if (!optionalArray(item.tags, (tag) => typeof tag === 'string') ||
          !optionalArray(item.daily, (row) => Array.isArray(row) && row.length === 2 && typeof row[0] === 'string' && Number.isFinite(row[1]) && row[1] >= 0)) {
        throw new Error('Inventory details are invalid');
      }
    }
  }
  const flags = data.flags;
  for (const key of ['readiness', 'front_door_claims', 'platform_feature_flags']) {
    if (!optionalObject(flags[key])) throw new Error('Flag details are invalid');
  }
  const ready = flags.readiness || {};
  if (!optionalArray(ready.ready_tiles, (tile) => typeof tile === 'string') ||
      !optionalArray(ready.blocked_tiles, (tile) => object(tile) && optionalArray(tile.reasons)) ||
      !optionalArray(flags.governance, object) ||
      !optionalArray(flags.platform_feature_flags?.flags, object) ||
      !optionalObject(flags.front_door_claims?.claims)) throw new Error('Flag collections are invalid');
  if (!optionalObject(data.cloudflare.zones)) throw new Error('Edge zones are invalid');
  for (const zone of Object.values(data.cloudflare.zones || {})) {
    if (!object(zone) || (zone.status === 'ok' && (!object(zone.last_24h) || !object(zone.last_7d) ||
        !Array.isArray(zone.hourly) || !zone.hourly.every(object) || !Array.isArray(zone.daily) || !zone.daily.every(object)))) {
      throw new Error('Edge measurements are invalid');
    }
  }
  if (data.github && (!optionalObject(data.github.domains) || !optionalObject(data.github.quartet_audit))) throw new Error('GitHub details are invalid');
  return data;
}

export function createSnapshotPoller({ fetcher = fetch, onData, onState, now = Date.now, timeoutMs = 10000 }) {
  let snapshot = null, serialized = '', error = null, inFlight = false;
  const state = () => ({ snapshot, error });
  const tick = () => onState(state());

  async function refresh() {
    if (inFlight) return false;
    inFlight = true;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const response = await fetcher('data.json?t=' + now(), { cache: 'no-store', signal: controller.signal });
      if (!response.ok) throw new Error('Snapshot HTTP ' + response.status);
      const candidate = validateSnapshot(await response.json());
      // Sources may be refreshed independently without changing generated_at.
      const nextSerialized = JSON.stringify(candidate);
      if (nextSerialized !== serialized) await onData(candidate);
      snapshot = candidate;
      serialized = nextSerialized;
      error = null;
    } catch (failure) {
      // Preserve the last valid snapshot; report failure without untrusted details.
      error = failure?.name === 'AbortError' ? 'Snapshot refresh timed out' : 'Snapshot refresh unavailable';
    } finally {
      clearTimeout(timer);
      inFlight = false;
      tick();
    }
    return error === null;
  }

  return { refresh, tick, state };
}
