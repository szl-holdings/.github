// SZL Estate Holo-Live. Reads data.json only (public numbers written by collect.py). No tokens in the browser.
import { LIVE_MAX_MIN, timestampMs, ageMinutes, isSourceLive, createSnapshotPoller } from './snapshot.mjs';
const TZ = 'America/New_York';
const ETF = new Intl.DateTimeFormat('en-US', { timeZone: TZ, month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
const fmtT = (iso) => Number.isFinite(timestampMs(iso)) ? ETF.format(new Date(iso)) + ' ET' : 'UNKNOWN';
const nf = (n) => n == null ? 'UNKNOWN' : n >= 1e6 ? (n / 1e6).toFixed(2) + 'M' : n >= 1e4 ? (n / 1e3).toFixed(1) + 'k' : Number(n).toLocaleString('en-US');
const pct = (x) => x == null ? 'UNKNOWN' : (x * 100).toFixed(1) + '%';
const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const REFRESH_MS = 60000;
const $ = (s) => document.querySelector(s);

const GROUPS = [
  { key: 'kernels', label: 'KERNELS', color: '#f5c76b', r: 5.2, tilt: 0.42, yaw: 0.3, metricName: 'downloads (30d, Hub)', metric: (i) => i.downloads_30d, url: (i) => 'https://huggingface.co/kernels/' + i.id },
  { key: 'models', label: 'MODELS', color: '#5ff3ff', r: 8.8, tilt: -0.22, yaw: 1.1, metricName: 'downloads (30d, Hub)', metric: (i) => i.downloads_30d, url: (i) => 'https://huggingface.co/' + i.id },
  { key: 'datasets', label: 'DATASETS', color: '#78a6ff', r: 12.4, tilt: 0.16, yaw: 2.0, metricName: 'downloads (30d, Hub)', metric: (i) => i.downloads_30d, url: (i) => 'https://huggingface.co/datasets/' + i.id },
  { key: 'spaces', label: 'SPACES', color: '#8fffc1', r: 15.8, tilt: -0.34, yaw: 2.7, metricName: 'likes (Hub)', metric: (i) => i.likes, url: (i) => 'https://huggingface.co/spaces/' + i.id },
  { key: 'pypi', label: 'PYPI', color: '#ffb36b', r: 19.2, tilt: 0.24, yaw: 3.6, metricName: 'downloads (30d, pypistats)', metric: (i) => i.dl_last_month, url: (i) => i.url },
  { key: 'github', label: 'GITHUB', color: '#c9a3ff', r: 22.6, tilt: -0.12, yaw: 4.4, metricName: 'stars (GitHub)', metric: (i) => i.stars, url: (i) => i.url },
];
const GH_DOMAINS = [['python', 'Python'], ['rust', 'Rust'], ['coffee', 'COFFEE (materials language)'], ['material_science', 'Material science'], ['lean', 'Lean 4 projects'], ['mathlib', 'Lean + mathlib'], ['audit', 'Audit and verification'], ['pypi_mirror', 'PyPI mirror stubs (README-only)']];
const srcOf = (d, key) => key === 'pypi' ? d.pypi : key === 'github' ? (d.github || { status: 'unavailable', items: [] }) : d.hf.groups[key];

let DATA = null, NODES = [], view = null, selected = null, refreshError = null;
const visible = Object.fromEntries(GROUPS.map((g) => [g.key, true]));

function hash(s) { let h = 2166136261; for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 16777619); } return (h >>> 0) / 4294967295; }
function ageMin(iso) { return ageMinutes(iso); }
function ageStr(m) { if (!isFinite(m)) return 'age UNKNOWN'; if (m < 0) return 'future timestamp'; if (m < 1) return 'just now'; if (m < 90) return Math.round(m) + ' min ago'; if (m < 2880) return Math.round(m / 60) + ' h ago'; return Math.round(m / 1440) + ' d ago'; }
function srcBadge(status, fetched) {
  const m = ageMin(fetched);
  if (!Number.isFinite(m) || m < 0) return '<span class="pill err">TIME UNKNOWN</span>';
  if (refreshError) return '<span class="pill snap">CACHED · ' + ageStr(m) + '</span>';
  if (status === 'snapshot') return '<span class="pill snap" title="One-off read, not refreshed by the collector">SNAPSHOT · ' + ageStr(m) + '</span>';
  if (status !== 'ok' && status !== 'partial') return '<span class="pill err">UNAVAILABLE</span>';
  if (isSourceLive(status, fetched)) return '<span class="pill live" title="Fetched within ' + LIVE_MAX_MIN + ' minutes">LIVE · ' + ageStr(m) + '</span>';
  return '<span class="pill snap">' + (status === 'partial' ? 'PARTIAL · ' : 'STALE · ') + ageStr(m) + '</span>';
}

function buildNodes(d) {
  const out = [];
  for (const g of GROUPS) {
    const src = srcOf(d, g.key);
    const items = ((g.key === 'pypi' ? (src && src.packages) : (src && src.items)) || []).filter((i) => !i.archived);
    const sorted = items.slice().sort((a, b) => (g.metric(b) || 0) - (g.metric(a) || 0));
    const n = sorted.length;
    sorted.forEach((it, k) => {
      const id = it.id || it.name;
      const h = hash(id);
      const ang = (k / Math.max(n, 1)) * Math.PI * 2 + g.yaw;
      const rr = g.r + (h - 0.5) * 1.3;
      const m = g.metric(it);
      const lm = it.last_modified || it.last_release;
      const observedAge = ageMinutes(lm) / 1440;
      const ageD = Number.isFinite(observedAge) && observedAge >= 0 ? observedAge : 365;
      out.push({ id, g, item: it, metric: m, size: 0.11 + 0.085 * Math.log10((m || 0) + 1), fresh: Math.exp(-ageD / 21), ageD, lastMod: lm,
        ang, rr, y: Math.sin(ang * 3 + h * 6.28) * 0.35, rank: k + 1, of: n, source: src.source || src.name_source, fetched: src.fetched_at || d.pypi.fetched_at });
    });
  }
  return out;
}
function pos3(nd) {
  const x = Math.cos(nd.ang) * nd.rr, z = Math.sin(nd.ang) * nd.rr, y = nd.y;
  const c = Math.cos(nd.g.tilt), s = Math.sin(nd.g.tilt);
  return [x, y * c - z * s, y * s + z * c];
}

// ---------- HUD ----------
function spark(vals, color, label) {
  const v = vals.filter((x) => x != null);
  if (!v.length) return '<div class="sparkrow"><span>series UNKNOWN</span></div>';
  const max = Math.max(...v), min = Math.min(...v), W = 300, H = 38, n = vals.length;
  const pts = vals.map((x, i) => [(i / Math.max(n - 1, 1)) * W, H - 3 - ((x - min) / Math.max(max - min, 1)) * (H - 8)]);
  const d = pts.map((p, i) => (i ? 'L' : 'M') + p[0].toFixed(1) + ' ' + p[1].toFixed(1)).join(' ');
  return '<svg class="spark" viewBox="0 0 300 38" preserveAspectRatio="none" role="img" aria-label="' + esc(label + ': min ' + nf(min) + ', max ' + nf(max) + ', latest ' + nf(v[v.length - 1])) + '">' +
    '<path d="' + d + ' L300 38 L0 38 Z" fill="' + color + '" opacity=".12"/><path d="' + d + '" fill="none" stroke="' + color + '" stroke-width="1.6" vector-effect="non-scaling-stroke"/></svg>' +
    '<div class="sparkrow"><span>' + esc(label) + '</span><span>min ' + nf(min) + ' · max ' + nf(max) + '</span></div>';
}
const kpi = (v, l, title) => '<div class="kpi" title="' + esc(title || '') + '"><div class="v' + (v === 'UNKNOWN' ? ' unk' : '') + '">' + esc(v) + '</div><div class="l">' + esc(l) + '</div></div>';
const sum = (a, f) => a.reduce((s, x) => s + (f(x) || 0), 0);
const anyNull = (a, f) => !a.length || a.some((x) => f(x) == null);

// Totals are meaningful only after every contributing inventory is complete.
function completeMetric(sources, key) {
  if (!Array.isArray(sources) || sources.length === 0) return null;
  let total = 0;
  for (const source of sources) {
    if (source === null || typeof source !== 'object') return null;
    if (source.status !== 'ok' || source.inventory_complete !== true) return null;
    if (!Array.isArray(source.items)) return null;
    for (const item of source.items) {
      if (item === null || typeof item !== 'object') return null;
      const value = item[key];
      if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) return null;
      total += value;
      if (!Number.isFinite(total)) return null;
    }
  }
  return total;
}

function renderHUD(d) {
  const hf = d.hf, G = hf.groups, cf = d.cloudflare, py = d.pypi, fl = d.flags;
  const sp = G.spaces.items || [];
  const running = sp.filter((s) => s.runtime_stage === 'RUNNING').length;
  const hfCard = '<section class="card"><h2>HUGGING FACE · SZLHOLDINGS ' + srcBadge(hf.status, hf.fetched_at) + '</h2>' +
    '<div class="meta">Source: <a href="https://huggingface.co/SZLHOLDINGS" target="_blank" rel="noopener">Hub API</a> · fetched ' + fmtT(hf.fetched_at) + ' · public repos only; private repos are not counted or shown · Hub-reported counts, not receipts</div><div class="kpis">' +
    kpi(nf(G.models.public_count), 'public models') + kpi(nf(completeMetric([G.models], 'downloads_30d')), 'public model downloads · 30d') +
    kpi(nf(G.datasets.public_count), 'public datasets') + kpi(nf(completeMetric([G.datasets], 'downloads_30d')), 'public dataset downloads · 30d') +
    kpi(G.spaces.status === 'ok' && G.spaces.inventory_complete === true ? running + ' / ' + G.spaces.public_count : 'UNKNOWN', 'public Spaces RUNNING (runtime API)') + kpi(nf(G.kernels.public_count), 'public kernels · ' + nf(completeMetric([G.kernels], 'downloads_30d')) + ' downloads') +
    kpi(hf.status !== 'ok' ? 'UNKNOWN' : nf(completeMetric([G.models, G.datasets, G.spaces, G.kernels], 'likes')), 'likes, all public repos') +
    kpi(nf(completeMetric([G.models, G.datasets], 'downloads_all_time')), 'public all-time downloads (models + datasets)') +
    '</div>' + topList(['models', 'datasets'], 6) + '</section>';

  let cfBody = '';
  for (const [zn, z] of Object.entries(cf.zones || {})) {
    if (z.status !== 'ok') { cfBody += '<div class="zone"><h3>' + esc(zn) + '</h3><div class="kpis">' + kpi('UNKNOWN', 'requests · 24h', z.error) + kpi('UNKNOWN', 'threats · 24h', z.error) + '</div></div>'; continue; }
    cfBody += '<div class="zone"><h3>' + esc(zn) + '</h3><div class="kpis">' +
      kpi(nf(z.last_24h.requests), 'requests · 24h') + kpi(nf(z.last_24h.threats), 'threats mitigated · 24h') +
      kpi(nf(z.last_24h.uniques_sum_of_buckets), 'visitors · 24h (sum of hourly uniques)', z.note) + kpi(pct(z.last_24h.cache_ratio), 'cache ratio · 24h') +
      kpi(nf(z.last_7d.requests), 'requests · 7d') + kpi(nf(z.last_7d.threats), 'threats · 7d') + '</div>' +
      spark(z.hourly.map((h) => h.requests), '#e2bd62', 'requests / hour, last 24h') + spark(z.daily.map((h) => h.requests), '#5ff3ff', 'requests / day, last 7d (UTC; today partial)') + '</div>';
  }
  const cfCard = '<section class="card"><h2>EDGE · CLOUDFLARE ' + srcBadge(cf.status, cf.fetched_at) + '</h2><div class="meta">Source: ' + esc(cf.source) + ' · fetched ' + fmtT(cf.fetched_at) +
    (cf.env_token_error ? '<br>Collector token: <span class="fv bad">NO ANALYTICS PERMISSION</span> (needs Zone › Analytics › Read)' : '') + (cf.error ? '<br>Error: ' + esc(cf.error) : '') + '</div>' + cfBody + '</section>';

  const pk = py.packages || [];
  const byDate = {};
  pk.forEach((p) => (p.daily || []).forEach(([dte, n]) => { byDate[dte] = (byDate[dte] || 0) + n; }));
  const dates = Object.keys(byDate).sort().slice(-30);
  const pyCard = '<section class="card"><h2>PYPI · SZL-HOLDINGS ' + srcBadge(py.status, py.fetched_at) + '</h2><div class="meta">Source: <a href="https://pypi.org/org/szl-holdings/" target="_blank" rel="noopener">pypi.org</a> + <a href="https://pypistats.org" target="_blank" rel="noopener">pypistats.org</a> (without mirrors) · fetched ' + fmtT(py.fetched_at) + ' · org ownership verified per package</div><div class="kpis">' +
    kpi(py.inventory_complete === true ? nf(pk.length) : 'UNKNOWN', 'public packages in org') + kpi((!py.inventory_complete || anyNull(pk, (p) => p.dl_last_month)) ? 'UNKNOWN' : nf(sum(pk, (p) => p.dl_last_month)), 'downloads · 30d') +
    kpi((!py.inventory_complete || anyNull(pk, (p) => p.dl_last_week)) ? 'UNKNOWN' : nf(sum(pk, (p) => p.dl_last_week)), 'downloads · 7d') + kpi((!py.inventory_complete || anyNull(pk, (p) => p.dl_last_day)) ? 'UNKNOWN' : nf(sum(pk, (p) => p.dl_last_day)), 'downloads · last day') +
    '</div>' + spark(dates.map((k) => byDate[k]), '#ffb36b', 'org downloads / day, ' + dates.length + 'd') + topList(['pypi'], 6) + '</section>';

  const rd = fl.readiness || {};
  const sev = (v) => /NOT_|BLOCK|PENDING|HOLD|OFF|UNAVAIL/i.test(String(v)) ? 'warn' : /ok|READY|true/i.test(String(v)) ? 'ok' : 'mut';
  let flags = '<div class="meta">What "flags" means here: ' + esc(fl.definition) + '</div>';
  flags += '<div class="flag"><span>Service health <small class="fv mut">healthz</small></span><span class="fv ' + sev(rd.service_status) + '">' + esc(rd.service_status || 'UNKNOWN') + '</span></div>';
  flags += '<div class="flag"><span>Operational readiness</span><span class="fv ' + (rd.ready ? 'ok' : 'bad') + '">' + esc(rd.operational_readiness || 'UNKNOWN') + '</span></div>';
  (rd.ready_tiles || []).forEach((t) => { flags += '<div class="flag"><code>' + esc(t) + '</code><span class="fv ok">READY</span></div>'; });
  (rd.blocked_tiles || []).forEach((t) => { flags += '<div class="flag" title="' + esc((t.reasons || []).join(', ')) + '"><code>' + esc(t.name) + '</code><span class="fv bad">BLOCKED · ' + (t.reasons || []).length + '</span></div>'; });
  const cl = (fl.front_door_claims || {}).claims || {};
  Object.entries(cl).forEach(([k, v]) => { flags += '<div class="flag"><code>' + esc(k) + '</code><span class="fv ' + sev(v) + '">' + esc(v) + '</span></div>'; });
  (fl.governance || []).forEach((g) => { flags += '<div class="flag" title="' + esc(g.basis) + '"><code>' + esc(g.key) + '</code><span class="fv warn">' + esc(g.value) + '</span></div>'; });
  const pf = (fl.platform_feature_flags || {}).flags || [];
  flags += '<details><summary>Platform feature flags · ' + ((fl.platform_feature_flags || {}).status === 'unavailable' ? 'UNKNOWN' : pf.length) + ' seed defaults (live values NOT read)</summary>' + pf.map((f) => '<div class="flag"><code>' + esc(f.key) + '</code><span class="fv ' + (f.seed_enabled ? 'ok' : 'mut') + '">' + (f.seed_enabled ? 'ON' : 'OFF') + ' · ' + f.seed_rollout_pct + '%</span></div>').join('') + '</details>';
  const flCard = '<section class="card"><h2>FLAGS · HONESTY & READINESS ' + srcBadge(rd.status, rd.fetched_at) + '</h2><div class="meta">Sources: <a href="https://a-11-oy.com/api/a11oy/healthz" target="_blank" rel="noopener">a11oy healthz</a>, <a href="' + esc((fl.front_door_claims || {}).source || '#') + '" target="_blank" rel="noopener">HF front door deployment.json</a>, owner policy, <a href="' + esc((fl.platform_feature_flags || {}).source || '#') + '" target="_blank" rel="noopener">platform seed</a> · fetched ' + fmtT(fl.fetched_at) + '</div>' + flags + '</section>';

  const gh = d.github || { status: 'unavailable', domains: {}, items: [] };
  const gi = (gh.items || []).filter((i) => !i.archived);
  const ghLink = (n) => '<a href="https://github.com/szl-holdings/' + esc(n) + '" target="_blank" rel="noopener">' + esc(n) + '</a>';
  const inTag = (t) => gi.filter((i) => (i.tags || []).includes(t)).map((i) => i.id);
  const qa = gh.quartet_audit || {};
  const ghCard = '<section class="card"><h2>GITHUB · SZL-HOLDINGS · SOURCE OF TRUTH ' + srcBadge(gh.status, gh.fetched_at) + '</h2>' +
    '<div class="meta">Source: <a href="https://github.com/szl-holdings" target="_blank" rel="noopener">GitHub REST API</a> · fetched ' + fmtT(gh.fetched_at) + ' · ' + esc(gh.scope || 'public repos only') + ' · ' + esc(gh.classification_rule || 'Classification unavailable') + ' · classification observed ' + fmtT(gh.classification_fetched_at) + '</div><div class="kpis">' +
    kpi(nf(gh.public_active), 'public repos, active') + kpi(nf(gh.public_archived), 'public repos, archived') +
    GH_DOMAINS.map(([k, l]) => kpi(nf((gh.domains || {})[k]), l)).join('') + kpi(nf((gh.domains || {}).uncovered), 'unclassified') + '</div>' +
    '<details open><summary>The quartet: Python + Rust + COFFEE + Lean 4/mathlib</summary><div class="meta">Python orchestrates and writes receipts; Rust runs the numerical kernels; Lean 4 + mathlib states the contracts; COFFEE specifies material systems. Numerical certificates are not physical validation (PROPOSE-ONLY).</div>' +
    '<div class="flag"><span>Rust</span><span>' + inTag('rust').map(ghLink).join(' · ') + '</span></div>' +
    '<div class="flag"><span>COFFEE</span><span>' + inTag('coffee').map(ghLink).join(' · ') + '</span></div>' +
    '<div class="flag"><span>Lean + mathlib</span><span>' + inTag('mathlib').map(ghLink).join(' · ') + '</span></div>' +
    '<div class="flag"><span>Material science</span><span>' + inTag('material-science').map(ghLink).join(' · ') + '</span></div>' +
    '<div class="flag"><span>10-pass audit</span><span class="fv ' + (qa.status === 'ok' && qa.receipts_all_ok === qa.passes_expected ? 'ok' : 'warn') + '">' + (qa.status === 'ok' ? esc(qa.receipts_all_ok + ' / ' + qa.passes_expected + ' receipts all_ok') : 'UNKNOWN') + '</span></div>' +
    (qa.source ? '<div class="meta">Audit receipts: <a href="' + esc(qa.source) + '" target="_blank" rel="noopener">szl-verified-frontier/audit/receipts</a> · fetched ' + fmtT(qa.fetched_at) + ' · a receipt shows the pass ran and its checks exited 0; it is not a certification</div>' : '') +
    '</details>' + topList(['github'], 6) + '</section>';
  $('#hud').innerHTML = flCard + ghCard + cfCard + hfCard + pyCard;
  $('#hud').querySelectorAll('[data-node]').forEach((b) => b.addEventListener('click', () => select(NODES.find((n) => n.g.key + ':' + n.id === b.dataset.node))));

  const st = [['GITHUB', gh.status, gh.fetched_at], ['HF', hf.status, hf.fetched_at], ['EDGE', cf.status, cf.fetched_at], ['PYPI', py.status, py.fetched_at], ['FLAGS', rd.status, rd.fetched_at]];
  const sourceLive = (s, t) => !refreshError && isSourceLive(s, t);
  const allLive = st.every(([, s, t]) => sourceLive(s, t));
  $('#status').innerHTML = (refreshError ? '<span class="pill err">REFRESH UNAVAILABLE · LAST GOOD SNAPSHOT</span>' : '') + (allLive ? '<span class="pill live">ALL SOURCES LIVE</span>' : '<span class="pill snap">' + st.filter(([, s, t]) => sourceLive(s, t)).length + '/' + st.length + ' SOURCES LIVE</span>') +
    st.map(([n, s, t]) => '<span class="pill ' + (sourceLive(s, t) ? 'live' : s === 'ok' || s === 'snapshot' || s === 'partial' ? 'snap' : 'err') + '" title="' + esc(n + ' fetched ' + fmtT(t)) + '">' + n + '</span>').join('');
  $('#prov').innerHTML = 'data.json generated ' + fmtT(d.generated_at) + ' by ' + esc(d.collector || 'collector unreported') + ' (' + nf(d.collector_seconds) + ' s)' + (d.github ? ' · GitHub collector ' + esc(d.github.collector || 'unreported') + ' (' + nf(d.github.collector_seconds) + ' s, fetched ' + fmtT(d.github.fetched_at) + ')' : '') + ' · schema ' + esc(d.schema) + ' · missing values show UNKNOWN; nothing is sampled or filled in · GitHub, Hub and PyPI counts are reported metrics, not signed receipts · Lambda = Conjecture 1 (advisory) · <a href="data.json">raw data.json</a>';
}
function topList(keys, n) {
  const rows = NODES.filter((x) => keys.includes(x.g.key)).sort((a, b) => (b.metric || 0) - (a.metric || 0)).slice(0, n);
  return '<details open><summary>Top by ' + esc(rows[0] ? rows[0].g.metricName : 'metric') + '</summary><ul class="top">' + rows.map((r) => '<li><button type="button" data-node="' + esc(r.g.key + ':' + r.id) + '"><span>' + esc(r.id.replace('SZLHOLDINGS/', '')) + '</span><span>' + nf(r.metric) + '</span></button></li>').join('') + '</ul></details>';
}

// ---------- tooltip & drawer ----------
function tipHTML(nd) {
  return '<b>' + esc(nd.id) + '</b><div>' + esc(nd.g.metricName) + ': ' + nf(nd.metric) + ' · rank ' + nd.rank + '/' + nd.of + '</div><div>last update ' + (nd.lastMod ? fmtT(nd.lastMod) : 'UNKNOWN') + '</div>' +
    (nd.item.runtime_stage ? '<div>runtime: ' + esc(nd.item.runtime_stage) + '</div>' : '') + '<div class="src">src ' + esc(nd.source) + ' · fetched ' + fmtT(nd.fetched) + '</div>';
}
function showTip(nd, x, y) { const t = $('#tip'); if (!nd) { t.hidden = true; return; } t.innerHTML = tipHTML(nd); t.hidden = false; const r = $('#stage').getBoundingClientRect(); t.style.left = Math.min(x + 14, r.width - 310) + 'px'; t.style.top = Math.min(y + 14, r.height - 120) + 'px'; }
function select(nd) {
  selected = nd; const dr = $('#drawer');
  if (!nd) { dr.hidden = true; return; }
  const it = nd.item;
  const rows = [['type', nd.g.label], [nd.g.metricName, nf(nd.metric)], ['rank in layer', nd.rank + ' / ' + nd.of], ['likes', it.likes != null ? nf(it.likes) : null], ['all-time downloads', it.downloads_all_time != null ? nf(it.downloads_all_time) : null],
    ['downloads 7d / 1d', it.dl_last_week != null ? nf(it.dl_last_week) + ' / ' + nf(it.dl_last_day) : null], ['version', it.version], ['runtime', it.runtime_stage], ['hardware', it.hardware], ['task', it.pipeline_tag], ['sdk', it.sdk], ['language', it.primary_language], ['group', it.group], ['tags', it.tags && it.tags.length ? it.tags.join(', ') : null], ['stars', it.stars != null && nd.g.key === 'github' ? nf(it.stars) : null],
    ['last update', nd.lastMod ? fmtT(nd.lastMod) : 'UNKNOWN'], ['source', nd.source], ['fetched', fmtT(nd.fetched)]].filter((r) => r[1] != null);
  dr.innerHTML = '<button class="x" type="button" aria-label="Close">×</button><h2 id="dTitle">' + esc(nd.id) + '</h2>' + (it.summary ? '<div class="meta">' + esc(it.summary) + '</div>' : '') +
    '<dl>' + rows.map((r) => '<dt>' + esc(r[0]) + '</dt><dd>' + esc(r[1]) + '</dd>').join('') + '</dl><a href="' + esc(nd.g.url(it)) + '" target="_blank" rel="noopener">Open on ' + (nd.g.key === 'pypi' ? 'PyPI' : nd.g.key === 'github' ? 'GitHub' : 'Hugging Face') + ' ↗</a>' +
    '<div class="meta" style="margin-top:8px">Reported by the platform API. Not a signed receipt.</div>';
  dr.hidden = false; dr.querySelector('.x').onclick = () => select(null); dr.querySelector('.x').focus({ preventScroll: true });
  if (view && view.focus) view.focus(nd);
}
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') select(null); });

// ---------- 2D fallback ----------
function make2D() {
  const svg = $('#flat'); svg.removeAttribute('hidden'); $('#gl').setAttribute('hidden', ''); $('#gl').style.display = 'none';
  const S = 24.5;
  function draw() {
    let h = '<defs><filter id="gw"><feGaussianBlur stdDeviation="1.6" result="b"/><feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter></defs>';
    h += '<circle r="2.2" fill="none" stroke="#e2bd62" stroke-width=".25"/><text y=".6" text-anchor="middle" font-size="1.4" fill="#e2bd62" font-family="monospace">SZL</text>';
    for (const g of GROUPS) { if (!visible[g.key]) continue; h += '<circle r="' + g.r + '" fill="none" stroke="' + g.color + '" stroke-opacity=".22" stroke-width=".08"/><text x="0" y="' + (-g.r - .35) + '" text-anchor="middle" font-size=".7" fill="' + g.color + '" font-family="monospace" letter-spacing=".15">' + g.label + '</text>'; }
    NODES.forEach((nd, i) => { if (!visible[nd.g.key]) return; const x = Math.cos(nd.ang) * nd.rr, y = Math.sin(nd.ang) * nd.rr;
      h += '<circle data-i="' + i + '" tabindex="0" cx="' + x.toFixed(2) + '" cy="' + y.toFixed(2) + '" r="' + (nd.size * 1.25).toFixed(2) + '" fill="' + nd.g.color + '" fill-opacity="' + (0.35 + 0.65 * nd.fresh).toFixed(2) + '" filter="url(#gw)" style="cursor:pointer"><title>' + esc(nd.id + ' · ' + nd.g.metricName + ' ' + nf(nd.metric)) + '</title></circle>'; });
    svg.setAttribute('viewBox', (-S) + ' ' + (-S) + ' ' + (2 * S) + ' ' + (2 * S)); svg.innerHTML = h;
  }
  svg.onclick = (e) => { const i = e.target.getAttribute && e.target.getAttribute('data-i'); if (i != null) select(NODES[+i]); };
  svg.onkeydown = (e) => { if (e.key === 'Enter') { const i = e.target.getAttribute('data-i'); if (i != null) select(NODES[+i]); } };
  draw();
  return { kind: '2d', rebuild: draw, layers: draw, dispose() { svg.setAttribute('hidden', ''); svg.onclick = null; svg.onkeydown = null; svg.innerHTML = ''; } };
}

// ---------- 3D ----------
function createAnimationLoop(isActive, render) {
  let rafId = null, generation = 0, running = false, rendering = false, disposed = false;
  function pause() {
    running = false;
    generation++;
    if (rafId !== null) cancelAnimationFrame(rafId);
    rafId = null;
  }
  function schedule() {
    if (disposed || !running || rendering || rafId !== null || document.hidden || !isActive()) return;
    const scheduledGeneration = ++generation;
    rafId = requestAnimationFrame((timestamp) => {
      if (disposed || !running || scheduledGeneration !== generation) return;
      rafId = null;
      if (document.hidden || !isActive()) return;
      rendering = true;
      try { render(timestamp); }
      catch (error) { pause(); throw error; }
      finally { rendering = false; }
      schedule();
    });
  }
  function start() { if (!disposed) { running = true; schedule(); } }
  function onVisibilityChange() { if (document.hidden) pause(); else start(); }
  document.addEventListener('visibilitychange', onVisibilityChange);
  return {
    start, pause,
    dispose() {
      if (!disposed) {
        disposed = true; pause();
        document.removeEventListener('visibilitychange', onVisibilityChange);
      }
    },
  };
}

function disposeSceneResources(scene, retainedGeometry = null) {
  const geometries = new Set(), materials = new Set();
  scene.traverse((object) => {
    if (object.isInstancedMesh) object.dispose();
    if (object.geometry && object.geometry !== retainedGeometry) geometries.add(object.geometry);
    for (const material of Array.isArray(object.material) ? object.material : [object.material]) {
      if (material) materials.add(material);
    }
  });
  geometries.forEach((geometry) => geometry.dispose());
  materials.forEach((material) => material.dispose());
}

async function make3D() {
  const THREE = await import('three');
  const { OrbitControls } = await import('three/addons/controls/OrbitControls.js');
  const { EffectComposer } = await import('three/addons/postprocessing/EffectComposer.js');
  const { RenderPass } = await import('three/addons/postprocessing/RenderPass.js');
  const { UnrealBloomPass } = await import('three/addons/postprocessing/UnrealBloomPass.js');
  const { OutputPass } = await import('three/addons/postprocessing/OutputPass.js');
  const stage = $('#stage'), canvas = $('#gl');
  const cleanups = [];
  let disposed = false, api = null, sphere = null;
  const onDispose = (cleanup) => cleanups.push(cleanup);
  function dispose() {
    if (disposed) return;
    disposed = true;
    // Tear down callbacks before the resources they could use. Continue even
    // if one library disposer fails so the remaining resources are released.
    for (const cleanup of cleanups.reverse()) {
      try { cleanup(); } catch (error) { console.warn('3D cleanup failed', error); }
    }
    cleanups.length = 0;
    canvas.setAttribute('hidden', ''); canvas.style.display = 'none'; canvas.style.cursor = '';
    showTip(null);
  }
  try {
    $('#flat').setAttribute('hidden', ''); canvas.removeAttribute('hidden'); canvas.style.display = 'block';
    const lowPower = (navigator.hardwareConcurrency || 8) <= 4 || matchMedia('(max-width: 900px)').matches;
    const reduce = matchMedia('(prefers-reduced-motion: reduce)').matches;
    const renderer = new THREE.WebGLRenderer({ canvas, antialias: !lowPower, powerPreference: 'high-performance' });
    onDispose(() => renderer.dispose());
    renderer.setPixelRatio(Math.min(devicePixelRatio, lowPower ? 1 : 1.75));
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
    const scene = new THREE.Scene(); scene.fog = new THREE.FogExp2(0x04060c, 0.018);
    onDispose(() => disposeSceneResources(scene, sphere));
    const camera = new THREE.PerspectiveCamera(48, 1, 0.1, 400); camera.position.set(0, 20, 54);
    const controls = new OrbitControls(camera, canvas); controls.enableDamping = true; controls.autoRotate = !reduce; controls.autoRotateSpeed = 0.35; controls.maxDistance = 80; controls.minDistance = 6;
    onDispose(() => controls.dispose());
    const onControlStart = () => { controls.autoRotate = false; };
    controls.addEventListener('start', onControlStart);
    onDispose(() => controls.removeEventListener('start', onControlStart));
    const composer = new EffectComposer(renderer);
    onDispose(() => composer.dispose());
    function addPass(pass) { onDispose(() => pass.dispose()); composer.addPass(pass); }
    addPass(new RenderPass(scene, camera));
    const bloom = new UnrealBloomPass(new THREE.Vector2(512, 512), lowPower ? 0.45 : 0.7, 0.45, 0.32);
    addPass(bloom);
    // Three r170's pass disposer omits its high-pass shader material.
    onDispose(() => bloom.materialHighPassFilter.dispose());
    addPass(new OutputPass());
    const root = new THREE.Group(); scene.add(root);
    // floor grid + dust
    const grid = new THREE.PolarGridHelper(26, 24, 10, 96, 0x1d6f7a, 0x123a44); grid.position.y = -7; grid.material.transparent = true; grid.material.opacity = 0.35; scene.add(grid);
    // core
    const core = new THREE.Mesh(new THREE.IcosahedronGeometry(1.7, 1), new THREE.MeshBasicMaterial({ color: new THREE.Color('#e2bd62').multiplyScalar(1.15), wireframe: true }));
    const coreIn = new THREE.Mesh(new THREE.SphereGeometry(0.75, 24, 16), new THREE.MeshBasicMaterial({ color: new THREE.Color('#fff1c2').multiplyScalar(0.9) }));
    root.add(core, coreIn);
    let dyn = new THREE.Group(); root.add(dyn);
    const meshes = []; const labels = [];
    onDispose(() => { labels.forEach((label) => label.el.remove()); labels.length = 0; });
    let beams = [];
    sphere = new THREE.SphereGeometry(1, lowPower ? 10 : 16, lowPower ? 8 : 12);
    onDispose(() => sphere.dispose());
    function clearDyn() { root.remove(dyn); disposeSceneResources(dyn, sphere); dyn = new THREE.Group(); root.add(dyn); meshes.length = 0; labels.forEach((l) => l.el.remove()); labels.length = 0; beams = []; }
    function addLabel(html, p, cls) { const el = document.createElement('div'); el.className = 'glabel ' + (cls || ''); el.innerHTML = html; $('#labels').appendChild(el); labels.push({ el, p: new THREE.Vector3(...p) }); }
    function build() {
      clearDyn();
      for (const g of GROUPS) {
        const nodes = NODES.filter((n) => n.g === g);
        const ringPts = []; for (let i = 0; i <= 160; i++) { const a = i / 160 * Math.PI * 2; ringPts.push(new THREE.Vector3(...pos3({ ang: a, rr: g.r, y: 0, g }))); }
        const ring = new THREE.Line(new THREE.BufferGeometry().setFromPoints(ringPts), new THREE.LineBasicMaterial({ color: g.color, transparent: true, opacity: 0.22 })); ring.userData.group = g.key; dyn.add(ring);
        if (!nodes.length) continue;
        const mat = new THREE.MeshBasicMaterial({ toneMapped: false });
        const im = new THREE.InstancedMesh(sphere, mat, nodes.length); im.userData = { group: g.key, nodes }; dyn.add(im); meshes.push(im);
        const m4 = new THREE.Matrix4(), col = new THREE.Color();
        nodes.forEach((nd, i) => { const p = pos3(nd); nd.p3 = p; m4.makeScale(nd.size, nd.size, nd.size).setPosition(p[0], p[1], p[2]); im.setMatrixAt(i, m4); col.set(g.color).multiplyScalar(0.28 + 0.95 * nd.fresh); im.setColorAt(i, col); });
        // spokes to top 5
        const sp = []; nodes.slice(0, 5).forEach((nd) => { sp.push(new THREE.Vector3(0, 0, 0), new THREE.Vector3(...nd.p3)); });
        const sl = new THREE.LineSegments(new THREE.BufferGeometry().setFromPoints(sp), new THREE.LineBasicMaterial({ color: g.color, transparent: true, opacity: 0.18 })); sl.userData.group = g.key; dyn.add(sl);
        const lp = pos3({ ang: g.yaw - 0.25, rr: g.r + 0.9, y: 0.9, g }); addLabel(g.label + '<small>' + nodes.length + ' public</small>', lp, '');
      }
      // Cloudflare edge beacons
      const zones = Object.entries((DATA.cloudflare || {}).zones || {});
      const maxReq = Math.max(1, ...zones.map(([, z]) => (z.last_24h || {}).requests || 0));
      zones.forEach(([zn, z], zi) => {
        const ok = z.status === 'ok'; const req = ok ? z.last_24h.requests : 0;
        const bx = zi === 0 ? -22 : 22, bz = -4; const h = ok ? 2.5 + 11 * (req / maxReq) : 1.5;
        const pillar = new THREE.Mesh(new THREE.CylinderGeometry(0.35, 0.9, h, 6, 1, true), new THREE.MeshBasicMaterial({ color: new THREE.Color(ok ? '#e2bd62' : '#3a4656').multiplyScalar(ok ? 1.3 : 1), wireframe: true, transparent: true, opacity: 0.8 }));
        pillar.position.set(bx, -7 + h / 2, bz); dyn.add(pillar);
        addLabel(esc(zn) + '<small>' + (ok ? nf(req) + ' req · ' + nf(z.last_24h.threats) + ' threats / 24h' : 'UNKNOWN') + '</small>', [bx, -7 + h + 1.2, bz], 'edge');
        if (!ok) return;
        const perHour = req / 24; const N = Math.round(Math.min(lowPower ? 140 : 420, Math.max(30, perHour / 12)));
        const curve = new THREE.QuadraticBezierCurve3(new THREE.Vector3(bx, -7 + h, bz), new THREE.Vector3(bx * 0.45, 9, bz), new THREE.Vector3(0, 0, 0));
        const g2 = new THREE.BufferGeometry(); const arr = new Float32Array(N * 3); g2.setAttribute('position', new THREE.BufferAttribute(arr, 3));
        const pts = new THREE.Points(g2, new THREE.PointsMaterial({ color: new THREE.Color('#ffe2a0').multiplyScalar(1.4), size: 0.16, transparent: true, opacity: 0.85, depthWrite: false })); dyn.add(pts);
        const thr = z.last_24h.threats || 0; const TN = Math.min(60, Math.round(thr / 24));
        let tp = null; if (TN > 0) { const g3 = new THREE.BufferGeometry(); g3.setAttribute('position', new THREE.BufferAttribute(new Float32Array(TN * 3), 3)); tp = new THREE.Points(g3, new THREE.PointsMaterial({ color: new THREE.Color('#ff4d6a').multiplyScalar(1.6), size: 0.22, transparent: true, depthWrite: false })); dyn.add(tp); }
        beams.push({ curve, pts, N, seeds: Array.from({ length: N }, (_, i) => i / N), tp, TN, origin: new THREE.Vector3(bx, -7 + h, bz) });
      });
      applyLayers();
    }
    function applyLayers() { dyn.children.forEach((o) => { if (o.userData.group) o.visible = visible[o.userData.group]; }); }
    // interaction
    const ray = new THREE.Raycaster(), ptr = new THREE.Vector2(); let hover = null;
    function pick(e) { const r = canvas.getBoundingClientRect(); ptr.set(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1); ray.setFromCamera(ptr, camera);
      const hits = ray.intersectObjects(meshes.filter((m) => m.visible), false); return hits.length ? hits[0].object.userData.nodes[hits[0].instanceId] : null; }
    function listen(target, type, handler) { target.addEventListener(type, handler); onDispose(() => target.removeEventListener(type, handler)); }
    listen(canvas, 'pointermove', (e) => { if (disposed || view !== api) return; const nd = pick(e); hover = nd; canvas.style.cursor = nd ? 'pointer' : 'grab'; const r = canvas.getBoundingClientRect(); showTip(nd, e.clientX - r.left, e.clientY - r.top); });
    listen(canvas, 'pointerleave', () => showTip(null));
    let down = null; listen(canvas, 'pointerdown', (e) => { if (!disposed && view === api) down = [e.clientX, e.clientY]; });
    listen(canvas, 'pointerup', (e) => { if (disposed || view !== api) return; if (down && Math.hypot(e.clientX - down[0], e.clientY - down[1]) < 5) { const nd = pick(e); if (nd) select(nd); } down = null; });
    let tween = null;
    function focus(nd) { if (disposed || !nd.p3) return; controls.autoRotate = false; const t = new THREE.Vector3(...nd.p3); const dir = t.clone().normalize(); tween = { t0: performance.now(), fromT: controls.target.clone(), toT: t, fromC: camera.position.clone(), toC: t.clone().add(dir.multiplyScalar(15)).add(new THREE.Vector3(0, 9, 0)) }; }
    const halo = new THREE.Mesh(new THREE.RingGeometry(1.25, 1.45, 48), new THREE.MeshBasicMaterial({ color: new THREE.Color('#e2bd62').multiplyScalar(2), side: THREE.DoubleSide, transparent: true })); halo.visible = false; scene.add(halo);
    function resize() { if (disposed) return; const w = Math.max(1, stage.clientWidth), h = Math.max(1, stage.clientHeight); renderer.setSize(w, h, false); composer.setSize(w, h); camera.aspect = w / h; camera.updateProjectionMatrix(); }
    const observer = new ResizeObserver(resize);
    onDispose(() => observer.disconnect()); observer.observe(stage); resize();
    const v3 = new THREE.Vector3(); let last = performance.now();
    function renderFrame(now) {
      const dt = Math.min(0.05, (now - last) / 1000); last = now;
      if (!reduce) { core.rotation.y += dt * 0.25; core.rotation.x += dt * 0.08; }
      beams.forEach((b) => { const a = b.pts.geometry.attributes.position.array; for (let i = 0; i < b.N; i++) { if (!reduce) b.seeds[i] = (b.seeds[i] + dt * 0.18) % 1; b.curve.getPoint(b.seeds[i], v3); a[i * 3] = v3.x; a[i * 3 + 1] = v3.y; a[i * 3 + 2] = v3.z; } b.pts.geometry.attributes.position.needsUpdate = true;
        if (b.tp) { const ta = b.tp.geometry.attributes.position.array; for (let i = 0; i < b.TN; i++) { const ph = (now / 1000 * 0.6 + i / b.TN) % 1; ta[i * 3] = b.origin.x + Math.cos(i * 2.4) * ph * 3.5; ta[i * 3 + 1] = b.origin.y + ph * 1.5; ta[i * 3 + 2] = b.origin.z + Math.sin(i * 2.4) * ph * 3.5; } b.tp.geometry.attributes.position.needsUpdate = true; b.tp.material.opacity = 0.9 * (1 - ((now / 1000 * 0.6) % 1) * 0.3); } });
      if (tween) { const k = Math.min(1, (now - tween.t0) / 900), e = 1 - Math.pow(1 - k, 3); controls.target.lerpVectors(tween.fromT, tween.toT, e); camera.position.lerpVectors(tween.fromC, tween.toC, e); if (k >= 1) tween = null; }
      const tgt = selected || hover; if (tgt && tgt.p3 && visible[tgt.g.key]) { halo.visible = true; halo.position.set(...tgt.p3); halo.scale.setScalar(Math.max(0.35, tgt.size * 1.3)); halo.lookAt(camera.position); } else halo.visible = false;
      controls.update(); composer.render();
      const w = stage.clientWidth, h = stage.clientHeight;
      labels.forEach((l) => { v3.copy(l.p).project(camera); const vis = v3.z < 1; l.el.style.display = vis ? '' : 'none'; l.el.style.left = ((v3.x + 1) / 2 * w) + 'px'; l.el.style.top = ((1 - v3.y) / 2 * h) + 'px'; });
    }
    build();
    const animation = createAnimationLoop(() => !disposed && view === api && !document.hidden, renderFrame);
    onDispose(() => animation.dispose());
    api = { kind: '3d', rebuild: build, layers: applyLayers, focus, start: animation.start, dispose };
    return api;
  } catch (error) { dispose(); throw error; }
}

let webglSupport;
function webglOK() {
  if (webglSupport !== undefined) return webglSupport;
  const probe = document.createElement('canvas'); let context = null;
  try { context = probe.getContext('webgl2'); webglSupport = !!context; }
  catch { webglSupport = false; }
  finally {
    // Only the detached capability probe owns this context. The shared chart
    // canvas keeps its context across renderer instances and must not lose it.
    try { context?.getExtension('WEBGL_lose_context')?.loseContext(); } catch { /* optional extension */ }
    probe.width = 0; probe.height = 0;
  }
  return webglSupport;
}
let modeTransition = null;
function setMode(mode) {
  if (modeTransition) return modeTransition;
  const button = $('#modeBtn'); button.disabled = true; button.setAttribute('aria-busy', 'true');
  modeTransition = (async () => {
    const previousView = view; view = null;
    if (previousView) previousView.dispose();
    $('#labels').replaceChildren(); showTip(null);
    if (mode === '3d') {
      try { view = await make3D(); }
      catch (error) { console.warn('3D unavailable, falling back to 2D', error); mode = '2d'; }
    }
    if (mode !== '3d') view = make2D();
    if (view.start) view.start();
  })().finally(() => {
    modeTransition = null;
    const flat = view?.kind === '2d';
    button.textContent = flat ? '3D view' : '2D view'; button.setAttribute('aria-pressed', flat);
    button.removeAttribute('aria-busy'); button.disabled = !view || (flat && !webglOK());
    button.title = button.disabled && flat ? 'WebGL is not available in this browser' : '';
  });
  return modeTransition;
}

function buildLayers() {
  $('#layers').innerHTML = '<legend>LAYERS</legend>' + GROUPS.map((g) => '<label><input type="checkbox" data-g="' + g.key + '" checked><span class="sw" style="background:' + g.color + ';color:' + g.color + '"></span>' + g.label.toLowerCase() + '</label>').join('');
  $('#layers').addEventListener('change', (e) => { visible[e.target.dataset.g] = e.target.checked; if (view) view.layers(); });
}
$('#modeBtn').addEventListener('click', () => setMode(view && view.kind === '3d' ? '2d' : '3d'));
$('#q').addEventListener('change', (e) => { const q = e.target.value.trim().toLowerCase(); if (!q) return; const nd = NODES.find((n) => n.id.toLowerCase().includes(q)); if (nd) select(nd); });

const poller = createSnapshotPoller({
  async onData(d) {
    const previous = { data: DATA, nodes: NODES, selected };
    const nextNodes = buildNodes(d);
    DATA = d;
    NODES = nextNodes;
    try {
      if (!view) {
        const params = new URLSearchParams(location.search);
        const want = params.get('mode') || (matchMedia('(max-width: 900px)').matches ? '2d' : '3d');
        await setMode(want === '3d' && webglOK() ? '3d' : '2d');
      } else {
        view.rebuild();
      }
      if (selected) select(NODES.find((n) => n.g.key === selected.g.key && n.id === selected.id) || null);
    } catch (error) {
      // A renderer failure must not expose an uncommitted candidate through
      // search, node selection, geometry or a later mode change.
      DATA = previous.data;
      NODES = previous.nodes;
      selected = previous.selected;
      try { if (view) view.dispose(); } catch { /* hide the failed surface below */ }
      view = null;
      $('#gl').setAttribute('hidden', '');
      $('#gl').style.display = 'none';
      $('#flat').replaceChildren();
      $('#flat').setAttribute('hidden', '');
      $('#labels').replaceChildren();
      $('#tip').hidden = true;
      $('#drawer').hidden = true;
      if (DATA) {
        await setMode('2d');
        if (selected) select(selected);
      }
      throw error;
    }
  },
  onState({ snapshot, error }) {
    refreshError = error;
    if (snapshot) renderHUD(snapshot);
    else $('#status').innerHTML = '<span class="pill err">data.json UNAVAILABLE · retrying</span>';
  },
});
buildLayers();
poller.refresh();
setInterval(() => poller.refresh(), REFRESH_MS);
// Observation age advances even while transport is unavailable.
setInterval(() => poller.tick(), 15000);
