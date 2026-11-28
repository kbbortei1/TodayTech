/**
 * TodayTech dashboard.
 *
 * Plain JavaScript, no build step. All server text is rendered through `esc()`;
 * links go through `safeUrl()`; draft Markdown goes through a small renderer
 * that escapes first. Events are handled by delegation on `data-action` attributes.
 */

'use strict';

// ─── Constants ────────────────────────────────────────────────────────────

const PAGE_SIZE = 60;

const TYPE_LABELS = {
  hackathon: 'Hackathon', internship: 'Internship', scholarship: 'Scholarship',
  fellowship: 'Fellowship', grant: 'Grant', program: 'Program',
  competition: 'Competition', ambassador: 'Ambassador', other: 'Other',
};
const MODE_LABELS = { online: 'Online', 'in-person': 'In person', hybrid: 'Hybrid', unspecified: 'Not stated' };
const VERDICT_ORDER = ['Eligible', 'Likely', 'Check', 'Not eligible'];
const COLUMNS = [
  { status: 'saved', label: 'Saved', color: 'var(--sky)' },
  { status: 'in_progress', label: 'Drafting', color: 'var(--amber)' },
  { status: 'applied', label: 'Submitted', color: 'var(--plum)' },
  { status: 'accepted', label: 'Accepted', color: 'var(--sage)' },
  { status: 'rejected', label: 'Not selected', color: 'var(--subtle)' },
];
const STATUS_LABELS = {
  radar: 'Not tracking', saved: 'Saved', in_progress: 'Drafting', drafting: 'Drafting',
  applied: 'Submitted', accepted: 'Accepted', rejected: 'Not selected', ignored: 'Hidden',
};
const PIPELINE = new Set(['saved', 'in_progress', 'drafting', 'applied', 'accepted', 'rejected']);

const ICON = {
  calendar: '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3.5" y="5" width="17" height="15" rx="2.5"/><path d="M8 3v4M16 3v4M3.5 10h17"/></svg>',
  award: '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="9" r="5.5"/><path d="m8.5 13.5-1.5 7 5-2.5 5 2.5-1.5-7"/></svg>',
  pin: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 21s-7-6.1-7-11.5a7 7 0 0 1 14 0C19 14.9 12 21 12 21Z"/><circle cx="12" cy="9.5" r="2.5"/></svg>',
  bookmark: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 4h12v17l-6-4-6 4z"/></svg>',
  warn: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3 2 20h20L12 3Z"/><path d="M12 10v4M12 17h.01"/></svg>',
  info: '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8h.01"/></svg>',
  upload: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 16V4M7 9l5-5 5 5"/><path d="M4 16v3a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-3"/></svg>',
  check: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m5 12.5 4.5 4.5L19 7.5"/></svg>',
  shield: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3 4.5 6v5.5c0 4.6 3.2 8.4 7.5 9.5 4.3-1.1 7.5-4.9 7.5-9.5V6L12 3Z"/></svg>',
  file: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M14 3H6a1 1 0 0 0-1 1v16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V8z"/><path d="M14 3v5h5"/></svg>',
};

// ─── State ────────────────────────────────────────────────────────────────

const state = {
  view: 'radar',
  filters: { type: new Set(), verdict: new Set(), mode: new Set(), source: new Set(), timeframe: 'all', hideUnverified: false, showHidden: false },
  query: '',
  sort: localStorage.getItem('tt-sort') || 'match',
  layout: localStorage.getItem('tt-layout') || 'grid',
  items: [],
  total: 0,
  facets: null,
  stats: null,
  pipeline: [],
  cv: null,
  drawer: { id: null, tab: 'overview', data: null, pack: null, packFile: 0, generating: false },
  scanTimer: null,
  requestId: 0,
  sourceQuery: '',
  lastFocus: null,
};

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

// ─── Utilities ────────────────────────────────────────────────────────────

function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
  ));
}

function safeUrl(url) {
  try {
    const parsed = new URL(url, window.location.origin);
    return parsed.protocol === 'http:' || parsed.protocol === 'https:' ? parsed.href : '#';
  } catch {
    return '#';
  }
}

async function api(path, options = {}) {
  const res = await fetch(path, options);
  let body = null;
  const text = await res.text();
  try { body = text ? JSON.parse(text) : null; } catch { body = text; }
  if (!res.ok) {
    const detail = body && typeof body === 'object' ? body.detail : body;
    const err = new Error(typeof detail === 'string' ? detail : `Request failed (${res.status})`);
    err.status = res.status;
    throw err;
  }
  return { body, headers: res.headers };
}

const postJSON = (path, data) => api(path, {
  method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data ?? {}),
});

function debounce(fn, ms) {
  let t;
  return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), ms); };
}

function timeAgo(iso) {
  if (!iso) return '';
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 90) return 'just now';
  const m = s / 60;
  if (m < 60) return `${Math.round(m)} min ago`;
  const h = m / 60;
  if (h < 36) return `${Math.round(h)}h ago`;
  return `${Math.round(h / 24)}d ago`;
}

function fmtDate(iso) {
  if (!iso) return '';
  const d = new Date(`${iso}T00:00:00`);
  const sameYear = d.getFullYear() === new Date().getFullYear();
  return d.toLocaleDateString(undefined, { day: 'numeric', month: 'short', ...(sameYear ? {} : { year: 'numeric' }) });
}

function splitList(value) {
  return value.split(',').map((s) => s.trim()).filter(Boolean);
}

// ─── Small renderers ──────────────────────────────────────────────────────

function typeTag(type) {
  const t = (type || 'other').toLowerCase();
  return `<span class="type type-${esc(t)}">${esc(TYPE_LABELS[t] || t)}</span>`;
}

function verdictTag(verdict) {
  if (!verdict) return '';
  const cls = verdict.toLowerCase().replace(/\s+/g, '-');
  return `<span class="verdict v-${esc(cls)}" title="Eligibility">${esc(verdict)}</span>`;
}

function matchTag(score, large = false) {
  const n = Math.max(0, Math.min(100, Number(score) || 0));
  const level = n >= 65 ? 'high' : n >= 45 ? 'mid' : 'low';
  if (large) return `<span class="match-lg match-${level}" title="Fit score ${n}/100">${n}<small>%</small></span>`;
  return `<span class="match match-${level}" title="Fit score ${n}/100">${level === 'high' ? ICON.check : ''}${n}% match</span>`;
}

function verdictLine(verdict) {
  if (!verdict) return '';
  const cls = verdict.toLowerCase().replace(/\s+/g, '-');
  return `<li class="v-line v-${esc(cls)}">${ICON.shield}<span>${esc(verdict)}</span></li>`;
}

function deadlineInfo(o) {
  const d = o.days_left;
  if (o.listing_status === 'expired' || (d !== null && d !== undefined && d < 0)) {
    return { cls: 'd-closed', text: `Closed ${fmtDate(o.deadline)}` };
  }
  if (d === null || d === undefined) return { cls: 'd-unknown', text: 'Deadline not stated' };
  if (d === 0) return { cls: 'd-urgent', text: 'Closes today' };
  if (d === 1) return { cls: 'd-urgent', text: 'Closes tomorrow' };
  if (d <= 3) return { cls: 'd-urgent', text: `${d} days left · ${fmtDate(o.deadline)}` };
  if (d <= 7) return { cls: 'd-soon', text: `${d} days left · ${fmtDate(o.deadline)}` };
  return { cls: 'd-calm', text: `Closes ${fmtDate(o.deadline)}` };
}

function deadlineTag(o) {
  const info = deadlineInfo(o);
  return `<span class="deadline ${info.cls}">${esc(info.text)}</span>`;
}

function whereText(o) {
  let mode = MODE_LABELS[o.mode] && o.mode !== 'unspecified' ? MODE_LABELS[o.mode] : '';
  // Don't repeat it when the location already says so ("Online · Online").
  if (mode && (o.location || '').toLowerCase().includes(mode.toLowerCase())) mode = '';
  return [o.location, mode].filter(Boolean).join(' · ') || 'Location not stated';
}

/** Markdown → HTML for the assistant's drafts. Escapes first; supports the subset it writes. */
function renderMarkdown(md) {
  const inline = (text) => esc(text)
    .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
    .replace(/(^|[\s(])_(.+?)_(?=[\s).,;:!?]|$)/g, '$1<em>$2</em>')
    .replace(/(^|[\s(])\*(.+?)\*(?=[\s).,;:!?]|$)/g, '$1<em>$2</em>')
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (m, label, url) => (
      `<a href="${esc(safeUrl(url.replace(/&amp;/g, '&')))}" target="_blank" rel="noopener noreferrer">${label}</a>`
    ))
    .replace(/\[([^\]\n]{2,80})\]/g, '<span class="placeholder">[$1]</span>');

  const out = [];
  let list = null;
  let para = [];
  const flushPara = () => { if (para.length) { out.push(`<p>${inline(para.join(' '))}</p>`); para = []; } };
  const flushList = () => { if (list) { out.push(`<ul>${list.join('')}</ul>`); list = null; } };

  for (const raw of String(md || '').split('\n')) {
    const line = raw.trimEnd();
    const heading = line.match(/^(#{1,3})\s+(.*)$/);
    const item = line.match(/^\s*[-*•]\s+(.*)$/);
    if (!line.trim()) { flushPara(); flushList(); continue; }
    if (heading) { flushPara(); flushList(); out.push(`<h${heading[1].length}>${inline(heading[2])}</h${heading[1].length}>`); continue; }
    if (item) { flushPara(); list = list || []; list.push(`<li>${inline(item[1])}</li>`); continue; }
    if (line.startsWith('>')) { flushPara(); flushList(); out.push(`<blockquote>${inline(line.replace(/^>\s?/, ''))}</blockquote>`); continue; }
    flushList();
    para.push(line.trim());
  }
  flushPara();
  flushList();
  return out.join('\n');
}

// ─── Toasts ───────────────────────────────────────────────────────────────

function toast(message, kind = 'info', ms = 4200) {
  const el = document.createElement('div');
  el.className = `toast ${kind}`;
  el.setAttribute('role', kind === 'error' ? 'alert' : 'status');
  el.innerHTML = `<span>${esc(message)}</span>`;
  $('#toasts').appendChild(el);
  setTimeout(() => { el.classList.add('leaving'); setTimeout(() => el.remove(), 220); }, ms);
}

// ─── Stats & freshness ────────────────────────────────────────────────────

async function loadStats() {
  try {
    const { body } = await api('/api/stats');
    state.stats = body;
    $('#statTotal').textContent = body.total_opportunities ?? 0;
    $('#statClosing').textContent = body.closing_soon_count ?? 0;
    $('#statSaved').textContent = body.saved_count ?? 0;
    $('#statDrafting').textContent = body.drafting_count ?? 0;
    $('#countRadar').textContent = body.total_opportunities || '';
    renderFreshness();
    if (body.scan_running && !state.scanTimer) pollScan();
  } catch (err) {
    console.error(err);
  }
}

function renderFreshness() {
  const el = $('#freshnessLine');
  const s = state.stats;
  if (!s) return;
  el.classList.remove('warn');
  if (s.scan_running) { el.textContent = 'Scanning sources…'; return; }
  if (!s.last_scan) {
    el.classList.add('warn');
    el.textContent = 'No scan yet. Press Scan to collect current opportunities.';
    return;
  }
  const hours = (Date.now() - new Date(s.last_scan).getTime()) / 3.6e6;
  if (s.last_scan_degraded) {
    el.classList.add('warn');
    el.textContent = `Last scan ${timeAgo(s.last_scan)} had problems: ${s.last_scan_degraded}`;
  } else if (hours > 48) {
    el.classList.add('warn');
    el.textContent = `Last scan ${timeAgo(s.last_scan)}. Consider scanning again.`;
  } else {
    el.textContent = `Updated ${timeAgo(s.last_scan)}`;
  }
}

// ─── Filters ──────────────────────────────────────────────────────────────

function filterParams() {
  const p = new URLSearchParams({ status: 'radar', sort: state.sort });
  const f = state.filters;
  if (f.type.size) p.set('type', [...f.type].join(','));
  if (f.verdict.size) p.set('verdict', [...f.verdict].join(','));
  if (f.mode.size) p.set('mode', [...f.mode].join(','));
  if (f.source.size) p.set('source', [...f.source].join(','));
  if (f.timeframe !== 'all') p.set('timeframe', f.timeframe);
  if (f.hideUnverified) p.set('hide_unverified', 'true');
  if (f.showHidden) p.set('show_hidden', 'true');
  if (state.query) p.set('query', state.query);
  return p;
}

function activeFilterCount() {
  const f = state.filters;
  return f.type.size + f.verdict.size + f.mode.size + f.source.size
    + (f.timeframe !== 'all' ? 1 : 0) + (f.hideUnverified ? 1 : 0);
}

async function loadFacets() {
  try {
    const { body } = await api(`/api/facets${state.filters.showHidden ? '?show_hidden=true' : ''}`);
    state.facets = body;
    renderFacets();
  } catch (err) {
    console.error(err);
  }
}

function renderFacets() {
  const f = state.facets;
  if (!f) return;
  const box = (facet, entries, labels = {}) => entries.map(([value, count]) => {
    const key = value.toLowerCase();
    const checked = state.filters[facet].has(key) ? 'checked' : '';
    return `<label class="check"><input type="checkbox" data-facet="${facet}" value="${esc(key)}" ${checked}>
      <span class="label">${esc(labels[value] || value)}</span><span class="n">${count}</span></label>`;
  }).join('');

  const types = Object.entries(f.type).sort((a, b) => b[1] - a[1]);
  $('#filterType').innerHTML = box('type', types, TYPE_LABELS) || '<span class="muted">None yet</span>';

  const verdicts = VERDICT_ORDER.filter((v) => f.verdict[v]).map((v) => [v, f.verdict[v]]);
  $('#filterVerdict').innerHTML = box('verdict', verdicts) || '<span class="muted">None yet</span>';

  const modes = ['online', 'in-person', 'hybrid', 'unspecified'].filter((m) => f.mode[m]).map((m) => [m, f.mode[m]]);
  $('#filterMode').innerHTML = box('mode', modes, MODE_LABELS) || '<span class="muted">None yet</span>';

  const needle = state.sourceQuery.trim().toLowerCase();
  const sources = Object.entries(f.source).sort((a, b) => b[1] - a[1])
    .filter(([name]) => !needle || name.toLowerCase().includes(needle));
  $('#filterSource').innerHTML = box('source', sources)
    || `<span class="muted">${needle ? 'No source matches' : 'None yet'}</span>`;

  $('#fitProfileBtn').setAttribute('aria-pressed', String(!state.filters.showHidden));
  $('#fitProfileBtn').title = hiddenSummary(f).replace(/<[^>]+>/g, '');
  $('#hiddenNote').innerHTML = hiddenSummary(f);
  renderFilterChips();
  renderApplied();
}

// ─── Filter bar ───────────────────────────────────────────────────────────

const TIMEFRAME_LABELS = { day: 'Next 3 days', week: 'Next 7 days', month: 'Next 30 days' };
const FACET_LABELS = { type: TYPE_LABELS, mode: MODE_LABELS, verdict: {}, source: {} };

function labelFor(facet, key) {
  const labels = FACET_LABELS[facet] || {};
  const known = Object.keys(labels).find((k) => k.toLowerCase() === key);
  if (known) return labels[known];
  if (facet === 'verdict') return VERDICT_ORDER.find((v) => v.toLowerCase() === key) || key;
  if (facet === 'source') {
    return Object.keys(state.facets?.source || {}).find((k) => k.toLowerCase() === key) || key;
  }
  return key;
}

/** "Type · Hackathon", "Type · 3", or just "Type"; active menus are drawn filled. */
function renderFilterChips() {
  const f = state.filters;
  const summary = (facet) => {
    const values = [...f[facet]];
    if (!values.length) return '';
    return values.length === 1 ? labelFor(facet, values[0]) : String(values.length);
  };
  const values = {
    timeframe: f.timeframe !== 'all' ? TIMEFRAME_LABELS[f.timeframe] : '',
    type: summary('type'),
    verdict: summary('verdict'),
    mode: summary('mode'),
    source: summary('source'),
    more: f.hideUnverified ? '1' : '',
  };
  for (const [key, value] of Object.entries(values)) {
    $(`#val-${key}`).textContent = value ? ` · ${value}` : '';
    $(`[data-menu-btn="${key}"]`).classList.toggle('active', Boolean(value));
  }
}

/** The applied-filters row under the bar: one removable tag per choice, plus "Clear all". */
function renderApplied() {
  const f = state.filters;
  const tags = [];
  const tag = (label, remove) => tags.push(
    `<button type="button" class="applied-tag" data-remove="${esc(remove)}" aria-label="Remove ${esc(label)}">${esc(label)}<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 7l10 10M17 7 7 17"/></svg></button>`,
  );
  if (f.showHidden) tag("Including listings that don't fit", 'show-hidden:');
  if (f.timeframe !== 'all') tag(`Closes in ${TIMEFRAME_LABELS[f.timeframe].replace('Next ', '')}`, 'timeframe:');
  for (const facet of ['type', 'verdict', 'mode', 'source']) {
    for (const key of f[facet]) tag(labelFor(facet, key), `${facet}:${key}`);
  }
  if (f.hideUnverified) tag('Verified details only', 'unverified:');
  const box = $('#appliedFilters');
  box.hidden = !tags.length;
  box.innerHTML = tags.length
    ? `${tags.join('')}<button type="button" class="link-btn" data-action="reset-filters">Clear all</button>`
    : '';
}

function removeApplied(spec) {
  const [kind, key] = spec.split(/:(.*)/s);
  const f = state.filters;
  if (kind === 'show-hidden') { setShowHidden(false); return; }
  if (kind === 'timeframe') { f.timeframe = 'all'; syncTimeframeChips(); }
  else if (kind === 'unverified') { f.hideUnverified = false; $('#hideUnverified').checked = false; }
  else f[kind]?.delete(key);
  renderFacets();
  loadListings();
}

function clearMenu(key) {
  const f = state.filters;
  if (key === 'timeframe') { f.timeframe = 'all'; syncTimeframeChips(); }
  else if (key === 'more') { f.hideUnverified = false; $('#hideUnverified').checked = false; }
  else f[key].clear();
  renderFacets();
  loadListings();
}

let openMenuKey = null;

/** Panels are position:fixed so the horizontally scrolling bar can't clip them. */
function placePanel(key) {
  const panel = $(`#panel-${key}`);
  if (window.matchMedia('(max-width: 640px)').matches) { panel.style.cssText = ''; return; }
  const r = $(`[data-menu-btn="${key}"]`).getBoundingClientRect();
  const width = panel.offsetWidth;
  const left = Math.max(12, Math.min(r.left, window.innerWidth - width - 12));
  panel.style.top = `${r.bottom + 8}px`;
  panel.style.left = `${left}px`;
}

function openMenu(key) {
  if (openMenuKey === key) { closeMenu(); return; }
  closeMenu();
  openMenuKey = key;
  const btn = $(`[data-menu-btn="${key}"]`);
  btn.setAttribute('aria-expanded', 'true');
  $(`#panel-${key}`).hidden = false;
  $('#fpanelScrim').hidden = false;
  $('#filters').classList.add('menu-open');
  placePanel(key);
  ($(`#panel-${key} input[type="search"]`) || $(`#panel-${key} input, #panel-${key} button.chip`))?.focus({ preventScroll: true });
}

function closeMenu({ restoreFocus = false } = {}) {
  if (!openMenuKey) return;
  const key = openMenuKey;
  openMenuKey = null;
  $(`#panel-${key}`).hidden = true;
  $('#fpanelScrim').hidden = true;
  $('#filters').classList.remove('menu-open');
  const btn = $(`[data-menu-btn="${key}"]`);
  btn.setAttribute('aria-expanded', 'false');
  if (restoreFocus) btn.focus();
}

/** "128 hidden: 30 not eligible, 98 types you don't follow" (or how many are shown). */
function hiddenSummary(f) {
  const reasons = Object.entries(f.hidden_reasons || {});
  if (!f.hidden) return 'Everything on file fits your profile.';
  const parts = reasons.map(([why, n]) => `${n} ${esc(why)}`).join(', ');
  return state.filters.showHidden
    ? `Showing ${f.hidden} that don't fit (${parts}).`
    : `${f.hidden} hidden: ${parts}. Edit profile.yaml to change what fits.`;
}

function setShowHidden(on) {
  state.filters.showHidden = on;
  loadFacets();
  loadListings();
}

function resetFilters() {
  const f = state.filters;
  f.type.clear(); f.verdict.clear(); f.mode.clear(); f.source.clear();
  f.timeframe = 'all';
  f.hideUnverified = false;
  $('#hideUnverified').checked = false;
  syncTimeframeChips();
  if (f.showHidden) { setShowHidden(false); return; }
  renderFacets();
  loadListings();
}

function syncTimeframeChips() {
  $$('#filterTimeframe .chip').forEach((c) => c.setAttribute('aria-pressed', String(c.dataset.timeframe === state.filters.timeframe)));
  $$('.stat').forEach((s) => s.setAttribute('aria-pressed', String(s.dataset.quick === 'week' && state.filters.timeframe === 'week')));
}

// ─── Listings ─────────────────────────────────────────────────────────────

function skeletons(n = 6) {
  return Array.from({ length: n }, () => `
    <div class="card skeleton" aria-hidden="true">
      <div class="bar sm"></div><div class="bar lg"></div><div class="bar"></div><div class="bar sm"></div>
    </div>`).join('');
}

async function loadListings({ append = false } = {}) {
  const container = $('#cards');
  const requestId = ++state.requestId;
  const offset = append ? state.items.length : 0;
  if (!append) container.innerHTML = skeletons();

  const params = filterParams();
  params.set('limit', PAGE_SIZE);
  params.set('offset', offset);
  try {
    const { body, headers } = await api(`/api/opportunities?${params}`);
    if (requestId !== state.requestId) return; // superseded by a newer filter change
    state.items = append ? state.items.concat(body) : body;
    state.total = Number(headers.get('X-Total-Count') || state.items.length);
    renderListings();
  } catch (err) {
    if (requestId !== state.requestId) return;
    container.innerHTML = `<div class="empty"><h3>Couldn't load listings</h3><p>${esc(err.message)}</p></div>`;
  }
}

function renderListings() {
  const container = $('#cards');
  container.dataset.layout = state.layout;
  const hidden = state.facets?.hidden || 0;
  const hiddenLink = hidden && !state.filters.showHidden
    ? ` · ${hidden} hidden by your profile <button type="button" class="link-btn" data-action="show-hidden">Show</button>`
    : '';
  $('#resultCount').innerHTML = state.total
    ? `Showing <strong>${state.items.length}</strong> of <strong>${state.total}</strong>${hiddenLink}`
    : '';
  $('#loadMore').hidden = state.items.length >= state.total;

  if (!state.items.length) {
    const filtered = activeFilterCount() > 0 || state.query;
    let heading = 'Nothing current on file';
    let hint = 'Listings on file have closed or gone stale. Scan to refresh.';
    let action = '<button class="btn btn-primary" data-action="scan">Scan now</button>';
    if (!filtered && hidden && !state.filters.showHidden) {
      heading = 'Nothing that fits your profile right now';
      hint = `${hidden} listings on file don't fit your profile (not eligible, or a type you don't follow).`;
      action = '<button class="btn btn-ghost" data-action="show-hidden">Show them anyway</button>';
    } else if (filtered) {
      heading = 'No listings match';
      hint = 'Try removing a filter or a search word.';
      action = '<button class="btn btn-ghost" data-action="reset-filters">Reset filters</button>';
    } else if (state.stats && !state.stats.last_scan) {
      heading = 'No listings yet';
      hint = 'Run your first scan to collect hackathons, scholarships and more.';
    }
    container.innerHTML = `<div class="empty"><h3>${heading}</h3><p>${hint}</p>${action}</div>`;
    return;
  }
  container.innerHTML = state.items.map(renderCard).join('');
}

function renderCard(o) {
  const saved = PIPELINE.has(o.status);
  const closed = o.listing_status === 'expired' || (o.days_left !== null && o.days_left < 0);
  const reward = o.reward ? `<li>${ICON.award}<span>${esc(o.reward)}</span></li>` : '';
  const prov = [o.source_name && `via ${esc(o.source_name)}`, o.last_seen && `seen ${timeAgo(o.last_seen)}`]
    .filter(Boolean).join(' · ');
  return `
    <article class="card ${closed ? 'is-closed' : ''}" data-id="${esc(o.id)}" tabindex="0"
             aria-label="${esc(o.title)}">
      <div class="card-top">${typeTag(o.type)}${matchTag(o.fit_score)}</div>
      <h3 class="card-title">${esc(o.title)}</h3>
      ${o.organizer ? `<p class="card-org">${esc(o.organizer)}</p>` : ''}
      <ul class="card-facts">
        <li>${ICON.calendar}${deadlineTag(o)}</li>
        ${reward}
        <li>${ICON.pin}<span>${esc(whereText(o))}</span></li>
        ${verdictLine(o.eligibility_verdict)}
      </ul>
      ${o.fit_reason ? `<p class="card-reason">${esc(o.fit_reason)}</p>` : '<p class="card-reason"></p>'}
      <div class="card-foot">
        <span>${prov}</span>
        ${o.hidden_reason ? `<span class="tag-hidden" title="Hidden from your radar by default">${esc(o.hidden_reason)}</span>` : ''}
        ${o.details_extracted === false ? '<span class="tag-unverified" title="Details couldn\'t be read automatically">unverified</span>' : ''}
        <button class="save" data-action="toggle-save" aria-pressed="${saved}"
                aria-label="${saved ? 'Remove from pipeline' : 'Save to pipeline'}">${ICON.bookmark}<span>${saved ? 'Saved' : 'Save'}</span></button>
      </div>
    </article>`;
}

// ─── Saving / statuses ────────────────────────────────────────────────────

async function setStatus(id, status, { quiet = false } = {}) {
  try {
    await postJSON(`/api/opportunity/${encodeURIComponent(id)}/state`, { status });
    for (const item of state.items) if (item.id === id) item.status = status;
    if (!quiet) toast(status === 'radar' ? 'Removed from pipeline' : `Moved to ${STATUS_LABELS[status]}`, 'success');
    renderListings();
    loadStats();
    if (state.view === 'pipeline') loadBoard();
    if (state.drawer.id === id && state.drawer.data) {
      state.drawer.data.status = status;
      $('#drawerStatus').value = status === 'drafting' ? 'in_progress' : status;
    }
  } catch (err) {
    toast(`Couldn't update: ${err.message}`, 'error');
  }
}

function toggleSave(id) {
  const item = state.items.find((o) => o.id === id);
  const saved = item && PIPELINE.has(item.status);
  setStatus(id, saved ? 'radar' : 'saved');
}

// ─── Pipeline board ───────────────────────────────────────────────────────

async function loadBoard() {
  const board = $('#board');
  board.innerHTML = COLUMNS.map((c) => `<div class="column"><div class="column-head">${esc(c.label)}</div>${skeletons(1)}</div>`).join('');
  try {
    const { body } = await api('/api/opportunities?status=pipeline&sort=deadline&limit=500');
    state.pipeline = body;
    $('#countPipeline').textContent = body.length || '';
    renderBoard();
  } catch (err) {
    board.innerHTML = `<div class="empty"><h3>Couldn't load your pipeline</h3><p>${esc(err.message)}</p></div>`;
  }
}

function renderBoard() {
  const byStatus = Object.fromEntries(COLUMNS.map((c) => [c.status, []]));
  for (const o of state.pipeline) (byStatus[o.status === 'drafting' ? 'in_progress' : o.status] || []).push(o);
  $('#board').innerHTML = COLUMNS.map((c) => {
    const items = byStatus[c.status];
    return `
      <section class="column" data-status="${c.status}" aria-label="${esc(c.label)}">
        <div class="column-head"><span class="dot" style="background:${c.color}"></span>${esc(c.label)}
          <span class="count">${items.length}</span></div>
        <div class="column-list">
          ${items.length ? items.map(renderMiniCard).join('') : '<div class="column-empty">Drop cards here</div>'}
        </div>
      </section>`;
  }).join('');
}

function renderMiniCard(o) {
  const options = COLUMNS.map((c) => `<option value="${c.status}" ${c.status === (o.status === 'drafting' ? 'in_progress' : o.status) ? 'selected' : ''}>${esc(c.label)}</option>`).join('');
  return `
    <article class="mini-card" draggable="true" data-id="${esc(o.id)}" tabindex="0" aria-label="${esc(o.title)}">
      <div class="mini-card-title">${esc(o.title)}</div>
      <div class="mini-card-meta">${deadlineTag(o)}${typeTag(o.type)}</div>
      <label class="select"><span class="sr-only">Status</span>
        <select data-action="board-status">${options}<option value="radar">Remove</option></select></label>
    </article>`;
}

function setupBoardDnD() {
  const board = $('#board');
  board.addEventListener('dragstart', (e) => {
    const card = e.target.closest('.mini-card');
    if (!card) return;
    e.dataTransfer.setData('text/plain', card.dataset.id);
    e.dataTransfer.effectAllowed = 'move';
    card.classList.add('dragging');
  });
  board.addEventListener('dragend', (e) => e.target.closest('.mini-card')?.classList.remove('dragging'));
  board.addEventListener('dragover', (e) => {
    const col = e.target.closest('.column');
    if (!col) return;
    e.preventDefault();
    $$('.column', board).forEach((c) => c.classList.toggle('drop-target', c === col));
  });
  board.addEventListener('dragleave', (e) => {
    if (!board.contains(e.relatedTarget)) $$('.column', board).forEach((c) => c.classList.remove('drop-target'));
  });
  board.addEventListener('drop', (e) => {
    const col = e.target.closest('.column');
    $$('.column', board).forEach((c) => c.classList.remove('drop-target'));
    if (!col) return;
    e.preventDefault();
    const id = e.dataTransfer.getData('text/plain');
    const item = state.pipeline.find((o) => o.id === id);
    if (id && item && item.status !== col.dataset.status) {
      item.status = col.dataset.status;
      renderBoard();
      setStatus(id, col.dataset.status, { quiet: true });
    }
  });
}

// ─── Views ────────────────────────────────────────────────────────────────

function setView(view) {
  state.view = view;
  history.replaceState(null, '', view === 'pipeline' ? '#pipeline' : location.pathname + location.search);
  $$('.view-tab').forEach((t) => t.setAttribute('aria-selected', String(t.dataset.view === view)));
  $('#viewRadar').hidden = view !== 'radar';
  $('#viewPipeline').hidden = view !== 'pipeline';
  if (view === 'pipeline') loadBoard();
}

// ─── Detail drawer ────────────────────────────────────────────────────────

async function openDrawer(id, tab = 'overview') {
  state.lastFocus = document.activeElement;
  state.drawer = { id, tab, data: null, pack: null, packFile: 0, generating: false };
  $('#drawerScrim').hidden = false;
  $('#drawer').hidden = false;
  document.body.style.overflow = 'hidden';
  $('#drawerTitle').textContent = 'Loading…';
  $('#drawerOrg').textContent = '';
  $('#drawerKicker').innerHTML = '';
  $('#drawerBody').innerHTML = `<div class="card skeleton">${'<div class="bar"></div>'.repeat(4)}</div>`;
  selectDrawerTab(tab, { render: false });
  $('#drawer [data-action="close-drawer"]').focus();
  history.replaceState(null, '', `#listing=${encodeURIComponent(id)}`);

  try {
    const [detail, drafts] = await Promise.all([
      api(`/api/opportunity/${encodeURIComponent(id)}`),
      api(`/api/opportunity/${encodeURIComponent(id)}/drafts`),
    ]);
    if (state.drawer.id !== id) return;
    state.drawer.data = detail.body;
    state.drawer.pack = drafts.body.pack;
    renderDrawerHead();
    renderDrawerBody();
  } catch (err) {
    $('#drawerTitle').textContent = 'Couldn’t load this listing';
    $('#drawerBody').innerHTML = `<p class="muted">${esc(err.message)}</p>`;
  }
}

function closeDrawer() {
  $('#drawer').hidden = true;
  $('#drawerScrim').hidden = true;
  document.body.style.overflow = '';
  state.drawer.id = null;
  history.replaceState(null, '', state.view === 'pipeline' ? '#pipeline' : location.pathname + location.search);
  state.lastFocus?.focus?.();
}

function selectDrawerTab(tab, { render = true } = {}) {
  state.drawer.tab = tab;
  $$('.drawer-tabs [role="tab"]').forEach((t) => t.setAttribute('aria-selected', String(t.dataset.tab === tab)));
  if (render && state.drawer.data) renderDrawerBody();
}

function renderDrawerHead() {
  const d = state.drawer.data;
  $('#drawerKicker').innerHTML = `${typeTag(d.type)}${verdictTag(d.eligibility_verdict)}`;
  $('#drawerTitle').textContent = d.title;
  $('#drawerOrg').textContent = d.organizer || '';
  $('#drawerStatus').value = d.status === 'drafting' ? 'in_progress' : (d.status || 'radar');
  const link = $('#drawerApplyLink');
  link.href = safeUrl(d.application_url || '#');
  link.hidden = !d.application_url;
}

function renderDrawerBody() {
  const body = $('#drawerBody');
  const tab = state.drawer.tab;
  if (tab === 'overview') body.innerHTML = renderOverview();
  if (tab === 'eligibility') body.innerHTML = renderEligibility();
  if (tab === 'application') body.innerHTML = renderApplication();
  if (tab === 'notes') {
    body.innerHTML = renderNotes();
    $('#notesInput').addEventListener('input', onNotesInput);
  }
}

function renderOverview() {
  const d = state.drawer.data;
  const cost = d.cost > 0 ? `$${Number(d.cost).toFixed(0)} application fee` : 'Free to apply';
  const unverified = d.details_extracted === false
    ? `<div class="callout">${ICON.warn}<span>Details for this listing couldn’t be read automatically. Check the listing page before relying on the deadline or eligibility.</span></div>`
    : '';
  const hidden = d.hidden_reason
    ? `<div class="callout info">${ICON.info}<span>Hidden from your radar: ${esc(d.hidden_reason)}${d.eligibility_reason && d.hidden_reason === 'not eligible' ? ` (${esc(d.eligibility_reason)})` : ''}. If that's wrong, save it anyway or adjust profile.yaml.</span></div>`
    : '';
  return `
    ${hidden}
    ${unverified}
    <div class="fit">${matchTag(d.fit_score, true)}
      <div><h4>Fit with your profile</h4><p>${esc(d.fit_reason || 'No specific reason recorded.')}</p></div></div>
    <dl class="facts">
      <div class="fact"><dt>Deadline</dt><dd>${deadlineTag(d)}</dd></div>
      <div class="fact"><dt>Reward</dt><dd>${esc(d.reward || 'Not stated')}</dd></div>
      <div class="fact"><dt>Where</dt><dd>${esc(whereText(d))}</dd></div>
      <div class="fact"><dt>Cost</dt><dd>${esc(cost)}</dd></div>
      <div class="fact"><dt>Source</dt><dd>${esc(d.source_name || 'Unknown')}</dd></div>
      <div class="fact"><dt>Last seen</dt><dd>${esc(d.last_seen ? timeAgo(d.last_seen) : '—')}${d.first_seen ? ` <span class="muted">· found ${esc(timeAgo(d.first_seen))}</span>` : ''}</dd></div>
    </dl>`;
}

function renderEligibility() {
  const d = state.drawer.data;
  const countries = (d.countries_allowed || []).length
    ? `<div class="pill-list">${d.countries_allowed.map((c) => `<span class="pill">${esc(c)}</span>`).join('')}</div>`
    : '<span class="muted">No country restriction stated</span>';
  return `
    <div class="section">
      <div class="section-title">Verdict</div>
      <p>${verdictTag(d.eligibility_verdict)} <span style="margin-left:6px">${esc(d.eligibility_reason || '')}</span></p>
    </div>
    <div class="section"><div class="section-title">Countries</div>${countries}</div>
    <dl class="facts section">
      <div class="fact"><dt>Level</dt><dd>${esc(d.level_required || 'Not stated')}</dd></div>
      <div class="fact"><dt>Field</dt><dd>${esc(d.field_required || 'Not stated')}</dd></div>
    </dl>
    <div class="section">
      <div class="section-title">What the listing says</div>
      ${d.eligibility_text ? `<div class="quote">${esc(d.eligibility_text)}</div>` : '<p class="muted">No eligibility text was captured. Check the listing page.</p>'}
    </div>`;
}

function renderApplication() {
  const { pack, generating } = state.drawer;
  const cvNote = state.cv && state.cv.configured
    ? `<div class="callout info">${ICON.info}<span>Drafts use the facts from your CV (<strong>${esc(state.cv.filename)}</strong>).</span></div>`
    : `<div class="callout">${ICON.info}<span>No CV yet. Drafts will use your profile only. <button class="link-btn" data-action="open-settings">Add your CV</button> for drafts built on your real experience.</span></div>`;

  if (generating) {
    return `<div class="generate"><h3>Preparing your application…</h3>
      <p>Reading the listing page, comparing it with your CV and drafting. This usually takes under a minute.</p>
      <span class="spinner" style="display:inline-block;color:var(--accent)"></span></div>`;
  }
  if (!pack || !pack.files || !pack.files.length) {
    return `${cvNote}
      <div class="generate"><h3>Prepare an application pack</h3>
        <p>Get the requirements, how you fit (with evidence from your CV), CV tweaks for this listing, and first drafts with [placeholders] for anything unknown.</p>
        <button class="btn btn-primary" data-action="generate">Prepare application</button></div>`;
  }
  const i = Math.min(state.drawer.packFile, pack.files.length - 1);
  const file = pack.files[i];
  const tabs = pack.files.map((f, idx) => `<button type="button" class="chip" data-action="pack-file" data-index="${idx}" aria-pressed="${idx === i}">${esc(f.title)}</button>`).join('');
  const docx = file.has_docx
    ? `<a class="btn btn-ghost btn-sm" href="/api/opportunity/${encodeURIComponent(pack.opportunity_id)}/drafts/${encodeURIComponent(file.name)}.docx">Download .docx</a>`
    : '';
  return `
    <div class="pack-head">
      <div class="pack-meta">
        <span>Prepared ${esc(timeAgo(pack.generated_at))}</span>
        <span class="${pack.used_cv ? 'ok' : 'no'}">${pack.used_cv ? '✓ used your CV' : 'no CV'}</span>
        <span class="${pack.used_page ? 'ok' : 'no'}">${pack.used_page ? '✓ read the listing page' : 'listing page unavailable'}</span>
      </div>
      <button class="btn btn-ghost btn-sm" data-action="generate">Regenerate</button>
    </div>
    <div class="pack-tabs" role="group" aria-label="Documents">${tabs}</div>
    <div class="doc">
      <div class="doc-actions">
        <button class="btn btn-ghost btn-sm" data-action="copy-doc">Copy text</button>${docx}
      </div>
      <div class="prose">${renderMarkdown(file.content)}</div>
    </div>`;
}

async function generatePack() {
  const id = state.drawer.id;
  state.drawer.generating = true;
  renderDrawerBody();
  try {
    const { body } = await api(`/api/opportunity/${encodeURIComponent(id)}/apply`, { method: 'POST' });
    if (state.drawer.id !== id) return;
    state.drawer.pack = body.pack;
    state.drawer.packFile = 0;
    toast('Application pack ready', 'success');
    loadStats();
  } catch (err) {
    toast(`Couldn't prepare the application: ${err.message}`, 'error', 7000);
  } finally {
    if (state.drawer.id === id) {
      state.drawer.generating = false;
      renderDrawerBody();
    }
  }
}

function renderNotes() {
  const notes = state.drawer.data.notes || '';
  return `<div class="notes">
    <label class="section-title" for="notesInput">Your notes</label>
    <textarea id="notesInput" placeholder="Referees to ask, documents to gather, questions for the organisers…">${esc(notes)}</textarea>
    <p class="notes-status" id="notesStatus" aria-live="polite">Notes save automatically.</p></div>`;
}

const saveNotes = debounce(async (id, notes) => {
  try {
    await postJSON(`/api/opportunity/${encodeURIComponent(id)}/notes`, { notes });
    if (state.drawer.id === id && state.drawer.data) state.drawer.data.notes = notes;
    const status = $('#notesStatus');
    if (status) status.textContent = 'Saved';
  } catch (err) {
    const status = $('#notesStatus');
    if (status) status.textContent = `Not saved: ${err.message}`;
  }
}, 700);

function onNotesInput(e) {
  $('#notesStatus').textContent = 'Saving…';
  saveNotes(state.drawer.id, e.target.value);
}

// ─── Profile & CV ─────────────────────────────────────────────────────────

let modalOpener = null;

function openModal(id) {
  modalOpener = document.activeElement;
  const modal = $(id);
  modal.hidden = false;
  document.body.style.overflow = 'hidden';
  setTimeout(() => modal.querySelector('input, button:not([data-action="close-modal"]), select')?.focus(), 30);
}

function closeModal(modal) {
  modal.hidden = true;
  if ($('#drawer').hidden) document.body.style.overflow = '';
  modalOpener?.focus?.();
}

async function openSettings() {
  openModal('#settingsModal');
  renderTypeChoices([]);
  renderCv();
  try {
    const [{ body: p }] = await Promise.all([api('/api/profile'), loadCv()]);
    $('#profName').value = p.name || '';
    $('#profCountry').value = p.country || '';
    $('#profCitizenship').value = (p.citizenship || []).join(', ');
    $('#profUniversity').value = p.university || '';
    $('#profField').value = p.field_of_study || '';
    $('#profLevel').value = p.level || 'undergraduate';
    $('#profYear').value = p.year || '';
    $('#profSkills').value = (p.skills || []).join(', ');
    $('#profInterests').value = (p.interests || []).join(', ');
    $('#profCauses').value = (p.causes || []).join(', ');
    $('#profFee').value = p.max_application_fee ?? 0;
    renderTypeChoices(p.opportunity_types || []);
  } catch (err) {
    toast(`Couldn't load your profile: ${err.message}`, 'error');
  }
}

function renderTypeChoices(selected) {
  const chosen = new Set(selected);
  $('#profTypes').innerHTML = Object.entries(TYPE_LABELS).filter(([k]) => k !== 'other').map(([k, label]) => (
    `<button type="button" class="chip" data-type-choice="${k}" aria-pressed="${chosen.has(k)}">${label}</button>`
  )).join('');
}

async function saveProfile() {
  const btn = $('#saveProfileBtn');
  btn.disabled = true;
  const data = {
    name: $('#profName').value.trim(),
    country: $('#profCountry').value.trim(),
    citizenship: splitList($('#profCitizenship').value),
    university: $('#profUniversity').value.trim(),
    field_of_study: $('#profField').value.trim(),
    level: $('#profLevel').value,
    skills: splitList($('#profSkills').value),
    interests: splitList($('#profInterests').value),
    causes: splitList($('#profCauses').value),
    opportunity_types: $$('#profTypes .chip[aria-pressed="true"]').map((c) => c.dataset.typeChoice),
    max_application_fee: Number($('#profFee').value) || 0,
  };
  const year = parseInt($('#profYear').value, 10);
  if (year) data.year = year;
  try {
    await postJSON('/api/profile', data);
    closeModal($('#settingsModal'));
    toast('Profile saved. Re-scoring your listings…', 'success');
    startRescore();
  } catch (err) {
    toast(`Couldn't save: ${err.message}`, 'error');
  } finally {
    btn.disabled = false;
  }
}

async function loadCv() {
  try {
    const { body } = await api('/api/cv');
    state.cv = body;
  } catch {
    state.cv = { configured: false };
  }
  renderCv();
  return state.cv;
}

function renderCv(busy = '') {
  const box = $('#cvBody');
  if (!box) return;
  if (busy) {
    box.innerHTML = `<div class="dropzone"><span class="spinner" style="color:var(--accent)"></span><strong>${esc(busy)}</strong><span>This can take a few seconds.</span></div>`;
    return;
  }
  const cv = state.cv;
  const input = '<input type="file" id="cvInput" accept=".pdf,.docx,.md,.txt" hidden>';
  if (!cv || !cv.configured) {
    box.innerHTML = `${input}
      <label class="dropzone" for="cvInput" id="cvDrop">${ICON.upload}
        <strong>Upload your CV</strong><span>PDF, DOCX, Markdown or text · up to 10 MB</span></label>`;
    return;
  }
  const p = cv.profile;
  const stats = p
    ? `<div class="cv-stats">
        <div><b>${p.experience.length}</b><span>roles</span></div>
        <div><b>${p.projects.length}</b><span>projects</span></div>
        <div><b>${p.skills.length}</b><span>skills</span></div></div>
       ${p.headline ? `<p class="muted">${esc(p.headline)}</p>` : ''}`
    : '<div class="callout">' + ICON.warn + '<span>The CV is saved but hasn’t been read yet (the AI provider may be unavailable). Try “Read again”.</span></div>';
  box.innerHTML = `${input}
    <div class="cv-file">${ICON.file}<div><div class="name">${esc(cv.filename)}</div>
      <div class="muted" style="font-size:12px">${cv.parsed_at ? `Read ${esc(timeAgo(cv.parsed_at))}` : 'Not read yet'}</div></div></div>
    ${stats}
    <div class="cv-actions">
      <label class="btn btn-ghost btn-sm" for="cvInput">Replace</label>
      ${p ? '' : '<button class="btn btn-ghost btn-sm" data-action="cv-retry">Read again</button>'}
      <button class="btn btn-danger btn-sm" data-action="cv-remove">Remove</button>
    </div>`;
}

async function uploadCv(file) {
  if (!file) return;
  if (file.size > 10 * 1024 * 1024) { toast('That file is larger than 10 MB.', 'error'); return; }
  renderCv('Reading your CV…');
  try {
    const { body } = await api(`/api/cv?filename=${encodeURIComponent(file.name)}`, {
      method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: file,
    });
    toast(body.message, body.parsed ? 'success' : 'info', 6000);
  } catch (err) {
    toast(`Upload failed: ${err.message}`, 'error', 7000);
  }
  await loadCv();
}

async function removeCv() {
  if (!window.confirm('Remove your CV from TodayTech? The file and its parsed facts will be deleted.')) return;
  try {
    await api('/api/cv', { method: 'DELETE' });
    toast('CV removed', 'success');
  } catch (err) {
    toast(`Couldn't remove: ${err.message}`, 'error');
  }
  await loadCv();
}

// ─── Digest ───────────────────────────────────────────────────────────────

let digestMarkdown = '';

async function openDigest(range = 'day') {
  openModal('#digestModal');
  $$('#digestRange button').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.range === range)));
  $('#digestClosing').innerHTML = $('#digestHot').innerHTML = '<div class="card skeleton"><div class="bar"></div><div class="bar sm"></div></div>';
  try {
    const { body } = await api(`/api/digest?timeframe=${range}`);
    digestMarkdown = body.digest_markdown || '';
    $('#digestDate').textContent = body.date || '';
    const item = (o) => `
      <button class="digest-item" data-action="open-from-digest" data-id="${esc(o.id)}">
        <div class="t">${esc(o.title)}</div>
        <div class="m"><span>${deadlineTag(o)}</span><span>${esc(o.fit_score)}/100</span></div>
      </button>`;
    const fill = (id, countId, list, empty) => {
      $(countId).textContent = list.length;
      $(id).innerHTML = list.length ? list.map(item).join('') : `<p class="muted">${empty}</p>`;
    };
    fill('#digestClosing', '#digestClosingCount', body.closing_soon, 'Nothing closes in this window.');
    fill('#digestHot', '#digestHotCount', body.hot_picks, 'No picks yet. Run a scan.');
  } catch (err) {
    $('#digestClosing').innerHTML = `<p class="muted">${esc(err.message)}</p>`;
    $('#digestHot').innerHTML = '';
  }
}

async function sendDigest() {
  const btn = $('#telegramDigestBtn');
  btn.disabled = true;
  try {
    const { body } = await api('/api/digest/send-telegram', { method: 'POST' });
    toast(body.message || 'Sent', body.success ? 'success' : 'info');
  } catch (err) {
    toast(err.message, 'error', 7000);
  } finally {
    btn.disabled = false;
  }
}

// ─── Scanning ─────────────────────────────────────────────────────────────

const PHASES = { starting: 'Starting', collecting: 'Collecting', evaluating: 'Reading', saving: 'Saving', rescoring: 'Re-scoring' };

async function startScan() {
  try {
    await api('/api/scan', { method: 'POST' });
    toast('Scan started. It can take a few minutes.', 'info');
  } catch (err) {
    if (err.status !== 409) { toast(`Couldn't start the scan: ${err.message}`, 'error'); return; }
    toast('A scan is already running. Showing its progress.', 'info');
  }
  pollScan();
}

async function startRescore() {
  try {
    await api('/api/rescore', { method: 'POST' });
  } catch (err) {
    if (err.status !== 409) { toast(`Couldn't re-score: ${err.message}`, 'error'); return; }
  }
  pollScan();
}

function pollScan() {
  clearTimeout(state.scanTimer);
  const btn = $('#scanBtn');
  const label = $('#scanBtnText');
  const bar = $('#scanProgress');
  const fill = $('#scanProgressBar');

  const tick = async () => {
    let s;
    try {
      ({ body: s } = await api('/api/scan/status'));
    } catch {
      state.scanTimer = setTimeout(tick, 4000);
      return;
    }
    if (s.running) {
      btn.disabled = true;
      bar.hidden = false;
      const phase = PHASES[s.phase] || 'Working';
      if (s.total) {
        bar.classList.remove('indeterminate');
        fill.style.width = `${Math.round((s.done / s.total) * 100)}%`;
        label.textContent = `${phase} ${s.done}/${s.total}`;
      } else {
        bar.classList.add('indeterminate');
        fill.style.width = '';
        label.textContent = `${phase}…`;
      }
      state.scanTimer = setTimeout(tick, 1500);
      return;
    }
    state.scanTimer = null;
    btn.disabled = false;
    bar.hidden = true;
    label.textContent = 'Scan';
    const r = s.result || {};
    if (r.error) toast(`Finished with an error: ${r.error}`, 'error', 8000);
    else if (r.degraded) toast(`Scan finished with problems: ${r.degraded_reason}`, 'error', 9000);
    else if ('rescored' in r) toast(`Re-scored ${r.rescored} listings against your profile`, 'success');
    else if (s.phase === 'done') toast(`Scan complete: ${r.items_new ?? 0} new of ${r.items_found ?? 0} listings`, 'success');
    refreshAll();
  };
  tick();
}

// ─── Theme ────────────────────────────────────────────────────────────────

function applyThemeLabel() {
  const dark = document.documentElement.dataset.theme === 'dark';
  $('#themeToggle').setAttribute('aria-label', dark ? 'Switch to light mode' : 'Switch to dark mode');
}

function toggleTheme() {
  const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
  document.documentElement.dataset.theme = next;
  localStorage.setItem('tt-theme', next);
  applyThemeLabel();
}

// ─── Keyboard ─────────────────────────────────────────────────────────────

function isTyping(el) {
  return el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.tagName === 'SELECT' || el.isContentEditable);
}

function onKeydown(e) {
  if (e.key === 'Escape') {
    const modal = $$('.modal').find((m) => !m.hidden);
    if (modal) { closeModal(modal); return; }
    if (!$('#drawer').hidden) { closeDrawer(); return; }
    if (openMenuKey) { closeMenu({ restoreFocus: true }); return; }
  }
  if (isTyping(document.activeElement) || e.metaKey || e.ctrlKey || e.altKey) return;
  if (!$('#drawer').hidden || $$('.modal').some((m) => !m.hidden)) return;

  if (e.key === '/') { e.preventDefault(); $('#searchInput').focus(); return; }
  if (state.view !== 'radar') return;
  const cards = $$('#cards .card[data-id]');
  const i = cards.indexOf(document.activeElement);
  if (e.key === 'j' || e.key === 'k') {
    e.preventDefault();
    const next = cards[Math.max(0, Math.min(cards.length - 1, i + (e.key === 'j' ? 1 : -1)))];
    next?.focus();
    next?.scrollIntoView({ block: 'nearest' });
  } else if (i >= 0 && (e.key === 'Enter' || e.key === 'o')) {
    e.preventDefault();
    openDrawer(cards[i].dataset.id);
  } else if (i >= 0 && e.key === 's') {
    e.preventDefault();
    toggleSave(cards[i].dataset.id);
  }
}

// ─── Wiring ───────────────────────────────────────────────────────────────

function refreshAll() {
  loadStats();
  loadFacets();
  loadListings();
  if (state.view === 'pipeline') loadBoard();
}

function setupEvents() {
  document.addEventListener('keydown', onKeydown);

  $('#searchInput').addEventListener('input', debounce((e) => {
    state.query = e.target.value.trim();
    loadListings();
  }, 250));

  $$('.view-tab').forEach((t) => t.addEventListener('click', () => setView(t.dataset.view)));
  $('#themeToggle').addEventListener('click', toggleTheme);
  $('#scanBtn').addEventListener('click', startScan);
  $('#digestBtn').addEventListener('click', () => openDigest('day'));
  $('#settingsBtn').addEventListener('click', openSettings);
  $('#saveProfileBtn').addEventListener('click', saveProfile);
  $('#copyDigestBtn').addEventListener('click', async () => {
    try { await navigator.clipboard.writeText(digestMarkdown); toast('Digest copied', 'success'); } catch { toast('Copy failed', 'error'); }
  });
  $('#telegramDigestBtn').addEventListener('click', sendDigest);
  $$('#digestRange button').forEach((b) => b.addEventListener('click', () => openDigest(b.dataset.range)));

  // Quick stats
  $$('.stat').forEach((s) => s.addEventListener('click', () => {
    if (s.dataset.quick === 'pipeline') { setView('pipeline'); return; }
    state.filters.timeframe = s.dataset.quick === 'week' && state.filters.timeframe !== 'week' ? 'week' : 'all';
    syncTimeframeChips();
    loadListings();
  }));

  // Filters
  $('#filterTimeframe').addEventListener('click', (e) => {
    const chip = e.target.closest('.chip');
    if (!chip) return;
    state.filters.timeframe = chip.dataset.timeframe;
    closeMenu({ restoreFocus: true });
    syncTimeframeChips();
    renderFacets();
    loadListings();
  });
  $('#filters').addEventListener('change', (e) => {
    const box = e.target.closest('input[data-facet]');
    if (box) {
      const set = state.filters[box.dataset.facet];
      if (box.checked) set.add(box.value); else set.delete(box.value);
      renderFacets();
      loadListings();
    }
    if (e.target.id === 'hideUnverified') {
      state.filters.hideUnverified = e.target.checked;
      renderFacets();
      loadListings();
    }
  });
  $('#resultCount').addEventListener('click', (e) => {
    if (e.target.closest('[data-action="show-hidden"]')) setShowHidden(true);
  });
  $('#fitProfileBtn').addEventListener('click', () => setShowHidden(!state.filters.showHidden));
  $$('[data-menu-btn]').forEach((b) => b.addEventListener('click', () => openMenu(b.dataset.menuBtn)));
  $$('[data-clear]').forEach((b) => b.addEventListener('click', () => clearMenu(b.dataset.clear)));
  $('#fpanelScrim').addEventListener('click', () => closeMenu());
  document.addEventListener('mousedown', (e) => {
    if (openMenuKey && !e.target.closest('.fmenu') && !e.target.closest('#fpanelScrim')) closeMenu();
  });
  $('.filterbar-scroll').addEventListener('scroll', () => closeMenu(), { passive: true });
  window.addEventListener('resize', () => { if (openMenuKey) placePanel(openMenuKey); });
  window.addEventListener('scroll', () => { if (openMenuKey) placePanel(openMenuKey); }, { passive: true });
  $('#appliedFilters').addEventListener('click', (e) => {
    const t = e.target.closest('[data-remove]');
    if (t) removeApplied(t.dataset.remove);
    if (e.target.closest('[data-action="reset-filters"]')) resetFilters();
  });
  $('#sourceSearch').addEventListener('input', (e) => { state.sourceQuery = e.target.value; renderFacets(); });

  $('#sortSelect').value = state.sort;
  $('#sortSelect').addEventListener('change', (e) => {
    state.sort = e.target.value;
    localStorage.setItem('tt-sort', state.sort);
    loadListings();
  });
  $$('.segmented [data-layout]').forEach((b) => {
    b.setAttribute('aria-pressed', String(b.dataset.layout === state.layout));
    b.addEventListener('click', () => {
      state.layout = b.dataset.layout;
      localStorage.setItem('tt-layout', state.layout);
      $$('.segmented [data-layout]').forEach((x) => x.setAttribute('aria-pressed', String(x === b)));
      $('#cards').dataset.layout = state.layout;
    });
  });
  $('#loadMore').addEventListener('click', () => loadListings({ append: true }));

  // Cards (delegated)
  $('#cards').addEventListener('click', (e) => {
    const action = e.target.closest('[data-action]');
    const card = e.target.closest('.card[data-id]');
    if (action?.dataset.action === 'toggle-save' && card) { e.stopPropagation(); toggleSave(card.dataset.id); return; }
    if (action?.dataset.action === 'reset-filters') { resetFilters(); return; }
    if (action?.dataset.action === 'show-hidden') { setShowHidden(true); return; }
    if (action?.dataset.action === 'scan') { startScan(); return; }
    if (card) openDrawer(card.dataset.id);
  });

  // Board
  setupBoardDnD();
  $('#board').addEventListener('change', (e) => {
    if (e.target.dataset.action !== 'board-status') return;
    const id = e.target.closest('.mini-card').dataset.id;
    setStatus(id, e.target.value);
  });
  $('#board').addEventListener('click', (e) => {
    if (e.target.closest('select, label')) return;
    const card = e.target.closest('.mini-card');
    if (card) openDrawer(card.dataset.id);
  });
  $('#board').addEventListener('keydown', (e) => {
    const card = e.target.closest('.mini-card');
    if (card && e.target === card && e.key === 'Enter') openDrawer(card.dataset.id);
  });

  // Drawer
  $('#drawerScrim').addEventListener('click', closeDrawer);
  $('#drawer').addEventListener('click', (e) => {
    const tab = e.target.closest('.drawer-tabs [role="tab"]');
    if (tab) { selectDrawerTab(tab.dataset.tab); return; }
    const action = e.target.closest('[data-action]')?.dataset.action;
    if (action === 'close-drawer') closeDrawer();
    if (action === 'generate') generatePack();
    if (action === 'open-settings') openSettings();
    if (action === 'pack-file') {
      state.drawer.packFile = Number(e.target.closest('[data-index]').dataset.index);
      renderDrawerBody();
    }
    if (action === 'copy-doc') {
      const file = state.drawer.pack.files[state.drawer.packFile];
      navigator.clipboard.writeText(file.content).then(() => toast('Copied', 'success'), () => toast('Copy failed', 'error'));
    }
  });
  $('#drawerStatus').addEventListener('change', (e) => setStatus(state.drawer.id, e.target.value));

  // Modals
  $$('.modal').forEach((modal) => {
    modal.addEventListener('click', (e) => {
      if (e.target === modal || e.target.closest('[data-action="close-modal"]')) closeModal(modal);
      const action = e.target.closest('[data-action]')?.dataset.action;
      if (action === 'cv-remove') removeCv();
      if (action === 'cv-retry') loadCv();
      if (action === 'open-from-digest') {
        closeModal(modal);
        openDrawer(e.target.closest('[data-id]').dataset.id);
      }
    });
  });
  $('#profTypes').addEventListener('click', (e) => {
    const chip = e.target.closest('.chip');
    if (chip) chip.setAttribute('aria-pressed', String(chip.getAttribute('aria-pressed') !== 'true'));
  });
  $('#cvBody').addEventListener('change', (e) => {
    if (e.target.id === 'cvInput') uploadCv(e.target.files[0]);
  });
  $('#cvBody').addEventListener('dragover', (e) => { e.preventDefault(); $('#cvDrop')?.classList.add('over'); });
  $('#cvBody').addEventListener('dragleave', () => $('#cvDrop')?.classList.remove('over'));
  $('#cvBody').addEventListener('drop', (e) => {
    e.preventDefault();
    $('#cvDrop')?.classList.remove('over');
    uploadCv(e.dataTransfer.files[0]);
  });

  // Keep relative times fresh.
  setInterval(renderFreshness, 60_000);
}

document.addEventListener('DOMContentLoaded', () => {
  applyThemeLabel();
  setupEvents();
  refreshAll();
  loadCv();
  // Deep links: #pipeline, #listing=<id>
  if (location.hash === '#pipeline') setView('pipeline');
  const match = location.hash.match(/^#listing=(.+)$/);
  if (match) openDrawer(decodeURIComponent(match[1]));
  api('/api/opportunities?status=pipeline&limit=1').then(({ headers }) => {
    const n = Number(headers.get('X-Total-Count') || 0);
    $('#countPipeline').textContent = n || '';
  }).catch(() => {});
});
