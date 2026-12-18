'use strict';
const BOOT = window.__SI__ || {items: {inbox: [], agent: [], feedback: [], whiteboard: []}, etag: null, root: ''};
const $ = id => document.getElementById(id);
const W = {'X-Screenshot-Inbox': '1'};
const MAC = /Mac|iPhone|iPad/.test(navigator.platform);
const MOD = MAC ? '⌘' : 'Ctrl';
const reduceMotion = matchMedia('(prefers-reduced-motion: reduce)');
const TIMES = [['5m', '5m', 3e5], ['15m', '15m', 9e5], ['1h', '1h', 36e5], ['4h', '4h', 144e5], ['today', 'Today', -1], ['any', 'Any', 0]];
const TABS = ['inbox', 'agent', 'plans', 'feedback', 'whiteboard'];
const TIME_WORDS = {'5m': 'in the last 5 minutes', '15m': 'in the last 15 minutes', '1h': 'in the last hour', '4h': 'in the last 4 hours', today: 'today', any: ''};

const saved = {
  get(k, d) { try { const v = localStorage.getItem('si.' + k); return v === null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem('si.' + k, JSON.stringify(v)); } catch {} },
};

const S = {
  tab: ['inbox', 'feedback', 'whiteboard', 'plans'].includes(saved.get('tab')) ? saved.get('tab') : 'agent',
  data: {inbox: [], agent: [], feedback: [], whiteboard: []},
  etag: BOOT.etag,
  list: [],        // agent screenshots after filters, newest first
  groups: [],      // the same, per worktree: [{key, items}], latest activity first
  groupOf: new Map(),
  open: new Set(), // worktree sections showing everything, not just two rows
  sel: null,       // selected agent screenshot in the grid
  inSel: null,     // selected inbox screenshot
  fSel: null,      // selected feedback batch
  fList: [],       // feedback in the order shown: grouped by worktree, newest first
  wbSel: null,     // selected whiteboard report
  plSel: null,     // selected plan
  plList: [],      // plans after filters
  viewer: null,    // the zoom view: {tab: 'agent' | 'inbox' | 'feedback', id}
  fit: true,
  expanded: false,
  fresh: new Set(),
  uploading: 0,
  clearing: false,
  fClearing: false,
  plClearing: false,
};

const E = {
  tabs: [...document.querySelectorAll('.tabs button')],
  live: $('live'), liveT: $('live-t'), tInbox: $('t-inbox'),
  tWhiteboard: $('t-whiteboard'), vWhiteboard: $('v-whiteboard'), wbgrid: $('wbgrid'), wbwait: $('wbwait'), wbEmpty: $('wb-empty'), wbNomatch: $('wb-nomatch'),
  tPlans: $('t-plans'), vPlans: $('v-plans'), plgrid: $('plgrid'), plwait: $('plwait'), plClearWrap: $('plclear-wrap'), plEmpty: $('pl-empty'), plNomatch: $('pl-nomatch'),
  tFeedback: $('t-feedback'), vFeedback: $('v-feedback'), fgrid: $('fgrid'), fClearWrap: $('fclear-wrap'), fEmpty: $('f-empty'), fNomatch: $('f-nomatch'), vnone: $('vnone'),
  vAgent: $('v-agent'), vInbox: $('v-inbox'), sections: $('sections'), aNone: $('a-none'), aEmpty: $('a-empty'),
  grid: $('grid'), paste: $('paste'), pasteTitle: $('paste-title'), pasteSub: $('paste-sub'),
  file: $('file'), clearWrap: $('clear-wrap'),
  viewer: $('viewer'), vstage: $('vstage'), vframe: $('vframe'), vimg: $('vimg'), vph: $('vph'), descx: $('descx'),
  vcap: $('vcap'), vprev: $('vprev'), vnext: $('vnext'), vclose: $('vclose'),
  toast: $('toast'), drop: $('drop'), help: $('help'), helpCard: $('help-card'), helpBtn: $('help-btn'),
};

/* ------------------------------------------------------------ helpers */

const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const hm = d => d.toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});
function ago(t) {
  const s = (Date.now() - t) / 1000;
  if (s < 45) return 'just now';
  if (s < 3600) return Math.max(1, Math.floor(s / 60)) + 'm ago';
  const d = new Date(t), today = new Date(); today.setHours(0, 0, 0, 0);
  if (t >= +today) return Math.floor(s / 3600) + 'h ago';
  if (t >= +today - 864e5) return 'Yesterday ' + hm(d);
  return d.toLocaleDateString([], {month: 'short', day: 'numeric'}) + ' ' + hm(d);
}
const full = t => new Date(t).toLocaleString([], {weekday: 'short', year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit'});
const kbd = k => `<kbd>${esc(k)}</kbd>`;
const kindLabel = it => it.kind === 'live' ? 'LIVE' : 'MOCK';
// "repo / worktree", or just the worktree once a project is picked.
const pillText = it => FA.project ? (it.worktree || it.project) : it.project + (it.worktree ? ' / ' + it.worktree : '');
// A stable, muted colour per worktree, outside the greens and ambers of LIVE and MOCK.
function hue(key) {
  let h = 2166136261;
  for (let i = 0; i < key.length; i++) h = Math.imul(h ^ key.charCodeAt(i), 16777619);
  return (110 + (h >>> 0) % 280) % 360;
}
const pillHtml = (it, extra = '') => `<button class="wpill${extra}" data-key="${esc(it.key)}" style="--h:${hue(it.key)}">${esc(pillText(it))}</button>`;
function clock(t) {
  const d = new Date(t), today = new Date(); today.setHours(0, 0, 0, 0);
  if (t >= +today) return hm(d);
  return d.toLocaleDateString([], {month: 'short', day: 'numeric'}) + ' ' + hm(d);
}

let toastTimer = 0, asking = null;
function toast(msg) {
  if (asking) return;
  E.toast.innerHTML = `<span class="msg">${esc(msg)}</span>`;
  E.toast.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => E.toast.classList.remove('show'), 1500);
}
function ask(msg, action) {
  return new Promise(resolve => {
    clearTimeout(toastTimer);
    asking = resolve;
    E.toast.innerHTML = `<span class="msg">${esc(msg)}</span><button class="btn danger" data-v="1">${esc(action)} ${kbd('↵')}</button><button class="btn" data-v="0">Cancel ${kbd('esc')}</button>`;
    E.toast.classList.add('show');
  });
}
function answer(v) {
  const r = asking; if (!r) return;
  asking = null; E.toast.classList.remove('show'); r(v);
}
E.toast.addEventListener('click', e => { const b = e.target.closest('[data-v]'); if (b) answer(b.dataset.v === '1'); });

async function copyText(text) {
  try { await navigator.clipboard.writeText(text); return true; } catch {}
  const ta = document.createElement('textarea');
  ta.value = text; ta.style.cssText = 'position:fixed;opacity:0;top:0;left:0';
  document.body.append(ta); ta.select();
  let ok = false; try { ok = document.execCommand('copy'); } catch {}
  ta.remove(); return ok;
}

async function api(method, url, body, headers) {
  const r = await fetch(url, {method, body, headers: {...W, ...(headers || {})}});
  if (!r.ok) { let m = r.statusText; try { m = (await r.json()).error || m; } catch {} throw new Error(m); }
  return r.json();
}

/* ------------------------------------------------------------- images */

// Image URLs carry the item id and never change, so a src that decoded once
// can be shown again at once.
const loaded = new Set();
const localSrc = new Map();   // pasted images still in memory: id -> blob URL
const srcOf = it => it.src || localSrc.get(it.id) || '';
const thumbOf = it => localSrc.get(it.id) || it.thumb || '';

function showImage(img, ph, it, defer, onReady) {
  const src = srcOf(it), thumb = thumbOf(it);
  clearTimeout(img._t);
  img._want = src;
  if (loaded.has(src)) {
    if (img.getAttribute('src') !== src) img.src = src;
    img.style.visibility = ''; ph.hidden = true;
    return;
  }
  if (thumb) { if (ph.getAttribute('src') !== thumb) ph.src = thumb; ph.hidden = false; }
  else { ph.hidden = true; ph.removeAttribute('src'); }
  img.style.visibility = 'hidden';
  const load = () => {
    if (img._want !== src) return;
    img.src = src;
    img.decode().then(() => {
      loaded.add(src);
      if (img._want !== src) return;
      img.style.visibility = ''; ph.hidden = true;
      onReady && onReady(img);
    }, () => {});
  };
  // While a key is held, show thumbnails and fetch the full image only once
  // the user settles.
  if (defer) img._t = setTimeout(load, 90); else load();
}

function fitFrame(stage, frame, w, h, fit) {
  const cs = getComputedStyle(stage);
  const aw = Math.max(40, stage.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight));
  const ah = Math.max(40, stage.clientHeight - parseFloat(cs.paddingTop) - parseFloat(cs.paddingBottom));
  if (!w || !h) { w = aw; h = ah; }
  // Actual size is one image pixel per screen pixel, so an @2x capture is not doubled on a Retina screen.
  const s = fit ? Math.min(aw / w, ah / h, 1) : 1 / (devicePixelRatio || 1);
  frame.style.width = Math.max(1, Math.round(w * s)) + 'px';
  frame.style.height = Math.max(1, Math.round(h * s)) + 'px';
  stage.classList.toggle('actual', !fit);
}

function natural(it, img) {
  if (img.naturalWidth && (img.naturalWidth !== it.w || img.naturalHeight !== it.h)) {
    it.w = img.naturalWidth; it.h = img.naturalHeight;
    relayout();
  }
  if (!it.thumb && !it.pending) wantThumb(it);
}

const pre = new Map();
let preTimer = 0;
function preloadAround(list, i) {
  clearTimeout(preTimer);
  preTimer = setTimeout(() => {
    const near = [i + 1, i - 1, i + 2, i - 2].map(k => list[k]).filter(Boolean);
    const keep = new Set(near.map(srcOf));
    for (const src of pre.keys()) if (!keep.has(src)) pre.delete(src);
    for (const it of near) {
      const src = srcOf(it);
      if (!src || loaded.has(src) || pre.has(src)) continue;
      const im = new Image();
      im.decoding = 'async'; im.src = src; pre.set(src, im);
      im.decode().then(() => { loaded.add(src); natural(it, im); }, () => {});
    }
  }, 120);
}

/* thumbnails: made here, from the full image, and kept by the server */
const thumbQ = [], thumbWanted = new Set();
let thumbBusy = 0;
function wantThumb(it) {
  if (!it || it.thumb || it.pending || !it.src || thumbWanted.has(it.id)) return;
  thumbWanted.add(it.id); thumbQ.push(it); pumpThumbs();
}
function pumpThumbs() {
  while (thumbBusy < 3 && thumbQ.length) {
    // Most recently wanted first, so what is on screen now wins.
    const it = thumbQ.pop(); thumbBusy++;
    makeThumb(it).catch(() => {}).finally(() => { thumbBusy--; pumpThumbs(); });
  }
}
async function makeThumb(it, blob) {
  blob = blob || await (await fetch(it.src)).blob();
  let w = it.w, h = it.h;
  if (!w || !h) { const b = await createImageBitmap(blob); w = b.width; h = b.height; b.close(); }
  const s = Math.min(1, 560 / w), rw = Math.max(1, Math.round(w * s)), rh = Math.max(1, Math.round(h * s));
  let bmp;
  try { bmp = await createImageBitmap(blob, {resizeWidth: rw, resizeHeight: rh, resizeQuality: 'high'}); }
  catch { bmp = await createImageBitmap(blob); }
  const c = document.createElement('canvas');
  c.width = rw; c.height = Math.min(rh, 1400);
  const ctx = c.getContext('2d');
  ctx.imageSmoothingQuality = 'high';
  ctx.drawImage(bmp, 0, 0, rw, rh);
  bmp.close && bmp.close();
  const out = await new Promise(r => c.toBlob(r, 'image/webp', 0.86));
  if (!out) return;
  await api('POST', '/api/thumb/' + it.id, out, {'Content-Type': out.type});
  it.thumb = '/t/' + it.id;
  const a = acards.get(it.id); if (a) setCardImage(a, it);
  const c2 = cardNodes.get(it.id); if (c2) fillCard(c2, it);
  const c3 = fNodes.get(it.id); if (c3) fillFCard(c3, it);
}
let warmTimer = 0;
function warmThumbs(list, i) {
  clearTimeout(warmTimer);
  warmTimer = setTimeout(() => {
    for (let d = 30; d >= 0; d--) { wantThumb(list[i + d]); if (d && d <= 15) wantThumb(list[i - d]); }
  }, 200);
}
const io = new IntersectionObserver(entries => {
  for (const e of entries) if (e.isIntersecting) wantThumb(byId.get(e.target.dataset.id));
}, {rootMargin: '700px 0px'});

/* --------------------------------------------------------------- data */

let byId = new Map();
function prep(data) {
  for (const it of data.agent) {
    it.w = it.width || 0; it.h = it.height || 0;
    // Repo and worktree names are directory names, so neither contains a slash.
    it.key = it.project + '/' + (it.worktree || '');
    it.hay = [it.title, it.description, it.file, it.source_name, it.project, it.worktree, it.branch, (it.tags || []).join(' '), it.kind, it.agent, it.url, it.ref].join(' ').toLowerCase();
  }
  for (const it of data.inbox) { it.w = it.width || 0; it.h = it.height || 0; }
  data.feedback = data.feedback || [];
  for (const it of data.feedback) {
    it.w = it.width || 0; it.h = it.height || 0; it.key = it.project + '/' + (it.worktree || '');
    it.hay = [it.label, it.title, it.url, it.note, ...it.pins.map(p => p.note + ' ' + p.source), it.project, it.worktree, it.branch].join(' ').toLowerCase();
  }
  data.whiteboard = data.whiteboard || [];
  // A report's branch is what a worktree is to the other tabs.
  for (const it of data.whiteboard) {
    it.key = it.project + '/' + it.head;
    it.hay = [it.title, it.tagline, it.project, it.head, it.head_sha, it.base, it.call, it.risk].join(' ').toLowerCase();
  }
  data.plans = data.plans || [];
  for (const it of data.plans) {
    it.key = it.project + '/' + (it.worktree || '');
    it.hay = [it.label, it.title, it.excerpt, it.source_name, it.project, it.worktree, it.branch, it.agent].join(' ').toLowerCase();
  }
  return data;
}

function apply(data, fromPoll) {
  prep(data);
  const known = new Set(S.data.agent.map(i => i.id));
  for (const it of [...data.agent, ...data.inbox, ...data.feedback]) {
    const old = byId.get(it.id);
    if (old && old.w && (!it.w || !it.h)) { it.w = old.w; it.h = old.h; }
  }
  data.inbox = [...S.data.inbox.filter(i => i.pending), ...data.inbox];
  // A zoom view showing a worktree's newest screenshot follows its new arrivals.
  const v = S.viewer;
  const follow = v && v.tab === 'agent' && viewList()[0] && viewList()[0].id === v.id;
  S.data = data;
  byId = new Map([...data.agent, ...data.inbox, ...data.feedback].map(i => [i.id, i]));
  if (fromPoll) for (const it of data.agent) if (!known.has(it.id)) S.fresh.add(it.id);
  for (const f of BARS) buildFilters(f);
  refreshAgent();
  renderInbox();
  renderFeedback();
  renderWhiteboard();
  renderPlans();
  if (v) {
    const list = viewList();
    if (follow && list[0]) v.id = list[0].id;
    if (list.some(i => i.id === v.id)) renderViewer(); else closeViewer();
  }
}

let polling = false, online = true, lastOk = Date.now();
async function poll() {
  if (polling || document.hidden || S.uploading) return;
  polling = true;
  try {
    const r = await fetch('/api/items', {cache: 'no-store', headers: S.etag ? {'If-None-Match': S.etag} : {}});
    online = r.ok || r.status === 304; if (online) lastOk = Date.now();
    if (r.status === 200) { S.etag = r.headers.get('ETag'); apply(await r.json(), true); }
  } catch { online = false; }
  finally { polling = false; renderLive(); }
}
function renderLive() {
  const s = Math.max(0, Math.round((Date.now() - lastOk) / 1000));
  E.live.classList.toggle('off', !online);
  E.liveT.innerHTML = (online ? 'live' : 'offline') + `<span class="ago">${online ? s + 's ago' : ago(lastOk)}</span>`;
  E.live.title = online ? `Updated ${s}s ago · checking for new screenshots every few seconds` : `Can't reach the server · last update ${ago(lastOk)}`;
}

/* ------------------------------------------------------------ filters */

// The two filter rows under the tab bar, a pair per tab that has them: search,
// time and, outside Agent Screenshots, status; then the project as the title
// and its worktrees (a whiteboard report's branches) as chips. Each tab keeps
// its own choices, Agent Screenshots under the keys it always used.
const BARS = [];
const NO_GIT = 'No git checkout';
const projOf = it => it.project || NO_GIT;
const SINCE = {'5m': ' · last 5 min', '15m': ' · last 15 min', '1h': ' · last hour', '4h': ' · last 4 hours', today: ' · today', any: ''};
const SEARCH_SVG = '<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><circle cx="7" cy="7" r="4.75"/><path d="M10.5 10.5L14 14"/></svg>';

// o: items(), render({top}), view, none and nomatch (the empty panels), the
// default time, placeholder, noun, group (what a section is), sub (what the chips
// below a project are) and subOf(it), and statuses: [key, label, "no …" words, test].
function filterBar(tab, o) {
  const pre = tab === 'agent' ? '' : tab + '.', statuses = o.statuses || [];
  const time = saved.get(pre + 'time'), status = saved.get(pre + 'status');
  const row1 = document.createElement('div'), row2 = document.createElement('div');
  row1.className = 'bar2' + (statuses.length ? ' wrap' : ''); row2.className = 'bar3';
  row1.hidden = row2.hidden = true;
  row1.innerHTML = `<label class="search">${SEARCH_SVG}<input type="search" placeholder="${esc(o.placeholder)}" spellcheck="false" autocomplete="off"><kbd>/</kbd></label><div class="seg times"></div>`
    + (statuses.length ? '<div class="seg status" aria-label="Status"></div>' : '');
  row2.innerHTML = '<div class="pick"><button class="ptitle" aria-haspopup="listbox" aria-expanded="false" aria-label="Project"><span></span></button>'
    + '<div class="pmenu" role="listbox" aria-label="Project" hidden></div></div><span class="vsep"></span><div class="chips"></div><span class="summary"></span>';
  document.querySelector('.top').append(row1, row2);
  const f = {
    tab, o, row1, row2, statuses,
    search: row1.querySelector('.search'), input: row1.querySelector('input'), times: row1.querySelector('.times'), seg: row1.querySelector('.status'),
    proj: row2.querySelector('.ptitle'), pmenu: row2.querySelector('.pmenu'), projects: [], chips: row2.querySelector('.chips'), summary: row2.querySelector('.summary'),
    time: TIMES.some(t => t[0] === time) ? time : o.time,
    status: statuses.some(st => st[0] === status) ? status : '',
    project: saved.get(pre + 'project', '') || '',
    worktree: saved.get(pre + 'worktree', '') || '',
    q: '', cutoff: 0, chipsHtml: '', sig: '',
    keep: (k, v) => saved.set(pre + k, v),
  };
  f.times.innerHTML = TIMES.map(([k, label]) => `<button data-time="${k}" aria-selected="${k === f.time}">${label}</button>`).join('');
  if (f.seg) f.seg.innerHTML = [['', 'All'], ...statuses].map(([k, label]) => `<button data-status="${k}" aria-selected="${k === f.status}">${label}</button>`).join('');
  f.cutoff = computeCutoff(f);

  f.input.addEventListener('input', () => onSearch(f));
  for (const n of [f.times, f.seg, f.chips, o.nomatch]) if (n) n.addEventListener('mousedown', e => e.preventDefault());
  f.times.addEventListener('click', e => { const b = e.target.closest('[data-time]'); if (b) setTime(f, b.dataset.time); });
  if (f.seg) f.seg.addEventListener('click', e => { const b = e.target.closest('[data-status]'); if (b) setStatus(f, b.dataset.status); });
  f.proj.addEventListener('click', () => f.pmenu.hidden ? openProjects(f) : closeProjects(f));
  f.proj.addEventListener('keydown', e => {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); e.stopPropagation(); openProjects(f); }
  });
  f.pmenu.addEventListener('click', e => {
    const b = e.target.closest('[data-p]'); if (!b) return;
    closeProjects(f, true); setProject(f, b.dataset.p);
  });
  // The pointer and the keys share one highlight: the focused row.
  f.pmenu.addEventListener('mousemove', e => { const b = e.target.closest('button'); if (b && b !== document.activeElement) b.focus(); });
  f.pmenu.addEventListener('keydown', e => projectKey(f, e));
  f.chips.addEventListener('click', e => {
    const c = e.target.closest('.chip'); if (!c) return;
    if (c.dataset.project !== undefined) { setProject(f, c.dataset.project); return; }
    f.worktree = c.dataset.wt && c.dataset.wt !== f.worktree ? c.dataset.wt : '';
    f.keep('worktree', f.worktree);
    o.render({top: true});
  });
  f.chips.addEventListener('scroll', () => fadeChips(f), {passive: true});
  f.chips.addEventListener('wheel', e => {
    if (Math.abs(e.deltaY) > Math.abs(e.deltaX)) { f.chips.scrollLeft += e.deltaY; e.preventDefault(); }
  }, {passive: false});
  o.nomatch.addEventListener('click', e => {
    const a = e.target.closest('[data-act]'); if (!a) return;
    if (a.dataset.act === 'any') setTime(f, 'any');
    else if (a.dataset.act === 'search') { f.input.value = ''; onSearch(f); }
    else if (a.dataset.act === 'status') setStatus(f, '');
    else clearProject(f);
  });
  BARS.push(f);
  return f;
}
const barOf = tab => BARS.find(f => f.tab === tab);

function computeCutoff(f) {
  if (f.time === 'any') return 0;
  if (f.time === 'today') { const d = new Date(); d.setHours(0, 0, 0, 0); return +d; }
  return Date.now() - TIMES.find(t => t[0] === f.time)[2];
}

// Time, search and status: what the chips count.
function matchBase(f) {
  const terms = f.q.toLowerCase().split(/\s+/).filter(Boolean), st = f.statuses.find(x => x[0] === f.status);
  return it => it.t >= f.cutoff && terms.every(w => it.hay.includes(w)) && (!st || st[3](it));
}
function applyFilters(f) {
  const base = matchBase(f);
  return f.o.items().filter(it => base(it)
    && (!f.project || projOf(it) === f.project)
    && (!f.worktree || it.key === f.worktree));
}

// The third level: projects as chips, or a project's worktrees as chips. `n`
// items are shown, in `w` sections.
function renderChips(f, n, w) {
  const all = f.o.items(), base = all.filter(matchBase(f));
  let html;
  if (!f.project) {
    const counts = new Map();
    for (const it of base) counts.set(projOf(it), (counts.get(projOf(it)) || 0) + 1);
    html = [...counts].map(([p, n]) => `<button class="chip neutral" data-project="${esc(p)}">${esc(p)} <b>${n}</b></button>`).join('');
  } else {
    const inProject = base.filter(i => projOf(i) === f.project), counts = new Map();
    for (const it of inProject) { const c = counts.get(it.key); if (c) c.n++; else counts.set(it.key, {it, n: 1}); }
    if (f.worktree && !counts.has(f.worktree)) { const it = all.find(i => i.key === f.worktree); if (it) counts.set(f.worktree, {it, n: 0}); }
    html = `<button class="chip neutral${f.worktree ? '' : ' on'}" data-wt="">All ${f.o.sub} <b>${inProject.length}</b></button>`
      + [...counts].map(([k, {it, n}]) => `<button class="chip${k === f.worktree ? ' on' : ''}" data-wt="${esc(k)}" style="--h:${hue(k)}">${esc(f.o.subOf(it))} <b>${n}</b></button>`).join('');
  }
  if (!base.length) html = `<span class="chips-none">${all.length ? 'No matches' : 'Nothing yet'}</span>`;
  if (html !== f.chipsHtml) { f.chips.innerHTML = html; f.chipsHtml = html; }
  fadeChips(f);
  // One section already says how many it holds.
  f.summary.hidden = w < 2;
  f.summary.textContent = `${n} ${f.o.noun[n === 1 ? 0 : 1]} · ${w} ${f.o.group}${w === 1 ? '' : 's'}` + SINCE[f.time];
}

// Fade the chips' right edge only while more of them are scrolled out of sight.
function fadeChips(f) {
  const c = f.chips;
  c.classList.toggle('over', c.scrollLeft + c.clientWidth < c.scrollWidth - 1);
}

function buildFilters(f) {
  const projects = [], seenP = new Set(), seenW = new Set();
  for (const it of f.o.items()) {
    const p = projOf(it);
    if (!seenP.has(p)) { seenP.add(p); projects.push(p); }
    if (!f.project || p === f.project) seenW.add(it.key);
  }
  if (f.project && !seenP.has(f.project)) f.project = '';
  if (f.worktree && !seenW.has(f.worktree)) f.worktree = '';
  const sig = projects.join('\n') + '|' + f.project;
  if (sig === f.sig) return;
  f.sig = sig;
  f.projects = projects;
  f.proj.firstChild.textContent = f.project || 'All projects';
  f.proj.classList.toggle('on', !!f.project);
}

// The project menu. Its counts follow time, search and status, like the chips.
function openProjects(f) {
  const base = f.o.items().filter(matchBase(f)), counts = new Map();
  for (const it of base) counts.set(projOf(it), (counts.get(projOf(it)) || 0) + 1);
  const row = (p, label, n) => `<button role="option" data-p="${esc(p)}" aria-selected="${p === f.project}"><b>${p === f.project ? '✓' : ''}</b><span>${esc(label)}</span><em>${n}</em></button>`;
  f.pmenu.innerHTML = row('', 'All projects', base.length) + '<hr>' + f.projects.map(p => row(p, p, counts.get(p) || 0)).join('');
  f.pmenu.hidden = false; f.proj.setAttribute('aria-expanded', 'true');
  f.pmenu.querySelector('[aria-selected=true]').focus();
}
function closeProjects(f, refocus) {
  if (f.pmenu.hidden) return;
  f.pmenu.hidden = true; f.proj.setAttribute('aria-expanded', 'false');
  if (refocus) f.proj.focus();
}
function projectKey(f, e) {
  const rows = [...f.pmenu.querySelectorAll('button')], i = rows.indexOf(document.activeElement);
  const go = n => { e.preventDefault(); rows[(n + rows.length) % rows.length].focus(); };
  if (e.key === 'ArrowDown') go(i + 1);
  else if (e.key === 'ArrowUp') go(i - 1);
  else if (e.key === 'Home') go(0);
  else if (e.key === 'End') go(rows.length - 1);
  else if (e.key === 'Escape') { e.preventDefault(); closeProjects(f, true); }
  else if (e.key === 'Tab') closeProjects(f);
  else if (e.key !== 'Enter' && e.key !== ' ') return;  // Enter and Space click the row
  e.stopPropagation();
}

function setTime(f, k) {
  f.time = k; f.keep('time', k);
  f.cutoff = computeCutoff(f);
  for (const b of f.times.children) b.setAttribute('aria-selected', String(b.dataset.time === k));
  f.o.render({top: true});
}
function setStatus(f, k) {
  f.status = k; f.keep('status', k);
  for (const b of f.seg.children) b.setAttribute('aria-selected', String(b.dataset.status === k));
  f.o.render({top: true});
}
function onSearch(f) {
  f.q = f.input.value.trim();
  f.search.classList.toggle('has', !!f.input.value);
  f.o.render({top: true});
}
function setProject(f, p) {
  f.project = p; f.worktree = '';
  f.keep('project', p); f.keep('worktree', '');
  buildFilters(f); f.o.render({top: true});
}
function filterToWorktree(f, key) {
  const it = f.o.items().find(x => x.key === key); if (!it) return;
  f.project = projOf(it); f.worktree = key;
  f.keep('project', f.project); f.keep('worktree', key);
  buildFilters(f); f.o.render({top: true});
}
function clearWorktree(f) {
  f.worktree = ''; f.keep('worktree', '');
  buildFilters(f); f.o.render({top: true});
}
function clearProject(f) {
  f.project = f.worktree = ''; f.keep('project', ''); f.keep('worktree', '');
  buildFilters(f); f.o.render({top: true});
}

// Nothing to show: the tab's "none yet" panel, or what the filters hide and
// how to show it again.
function renderEmpty(f, shown) {
  const any = f.o.items().length > 0;
  f.o.view.classList.toggle('is-empty', !shown);
  f.o.none.hidden = any; f.o.nomatch.hidden = !any;
  if (!shown && any) f.o.nomatch.innerHTML = emptyHtml(f);
}
function emptyHtml(f) {
  const st = f.statuses.find(x => x[0] === f.status), bits = [];
  if (f.q) bits.push(`matching “${esc(f.q)}”`);
  if (f.project) bits.push('in ' + esc(f.project));
  if (TIME_WORDS[f.time]) bits.push(TIME_WORDS[f.time]);
  const hints = [];
  if (f.time !== 'any') hints.push(`<button class="link" data-act="any">${kbd('6')} any time</button>`);
  if (f.q) hints.push(`<button class="link" data-act="search">${kbd('esc')} clear search</button>`);
  if (f.project || f.worktree) hints.push('<button class="link" data-act="all">All projects</button>');
  if (st) hints.push('<button class="link" data-act="status">Any status</button>');
  return `<div><h2>${[st ? 'No ' + st[2] : 'Nothing', ...bits].join(' ')}</h2><p>${hints.join('&nbsp;&nbsp;·&nbsp;&nbsp;')}</p></div>`;
}

// The filter rows' keys, on every tab that has them.
function filterKeys(f, key) {
  if (key === '/') { f.input.focus(); f.input.select(); }
  else if (/^[1-6]$/.test(key)) setTime(f, TIMES[+key - 1][0]);
  else if (key === 'Escape') {
    if (f.q) { f.input.value = ''; onSearch(f); }
    else if (f.worktree) clearWorktree(f);
    else if (f.project) clearProject(f);
    else return false;
  } else return false;
  return true;
}

const FA = filterBar('agent', {
  items: () => S.data.agent, render: o => refreshAgent(o),
  view: E.vAgent, none: E.aNone, nomatch: E.aEmpty,
  time: 'today', placeholder: 'Search titles, descriptions, worktrees…',
  noun: ['screenshot', 'screenshots'], group: 'worktree', sub: 'worktrees', subOf: it => it.worktree || '(no worktree)',
});

/* ---------------------------------------------------------- agent grid */

const acards = new Map(), secNodes = new Map();
const CARD_MIN = 214, GAP = 14;
let cols = 0;
const computeCols = () => Math.max(1, Math.floor((E.sections.clientWidth + GAP) / (CARD_MIN + GAP)));

function setCardImage(n, it) {
  const img = n._img, s = thumbOf(it);
  img.classList.toggle('wide', it.w / it.h > 2.2);
  if (s) { if (img.getAttribute('src') !== s) img.src = s; img.hidden = false; n._box.classList.remove('wait'); }
  else { img.hidden = true; n._box.classList.add('wait'); }
}
function acardNode(it) {
  let n = acards.get(it.id);
  if (!n) {
    n = document.createElement('div');
    n.className = 'acard' + (S.fresh.has(it.id) ? ' enter' : '');
    n.dataset.id = it.id;
    n.innerHTML = `<div class="aimg"><img alt="" decoding="async" draggable="false">`
      + (it.group_size > 1 ? `<span class="agrp">${it.group_index + 1}/${it.group_size}</span>` : '')
      + `</div><div class="afoot"><div class="arow"><span class="atitle">${esc(it.title)}</span><span class="atime"></span></div>`
      + `<div class="arow2"><span class="kind ${it.kind}">${kindLabel(it)}</span><span class="adesc">${esc(it.description || '')}</span></div></div>`;
    n._box = n.firstChild; n._img = n._box.firstChild;
    n._time = n.querySelector('.atime');
    acards.set(it.id, n);
    io.observe(n);
  }
  setCardImage(n, it);
  n._time.textContent = clock(it.t); n._time.title = ago(it.t) + ' · ' + full(it.t);
  n.classList.toggle('fresh', S.fresh.has(it.id));
  return n;
}

function secNode(g) {
  let n = secNodes.get(g.key);
  if (!n) {
    n = document.createElement('section');
    n.className = 'wsec'; n.dataset.key = g.key;
    n.innerHTML = `<header class="whead"><button class="wpill" data-key="${esc(g.key)}" style="--h:${hue(g.key)}"></button><span class="wcount"></span><span class="wwhen">latest <span></span></span></header><div class="agrid"></div><button class="wmore"></button>`;
    n._pill = n.querySelector('.wpill'); n._count = n.querySelector('.wcount');
    n._when = n.querySelector('.wwhen span'); n._grid = n.querySelector('.agrid'); n._more = n.querySelector('.wmore');
    secNodes.set(g.key, n);
  }
  const first = g.items[0];
  n._pill.textContent = pillText(first);
  n._count.textContent = g.items.length + (g.items.length === 1 ? ' screenshot' : ' screenshots');
  n._when.textContent = ago(first.t); n._when.dataset.t = first.t;
  return n;
}

function refreshAgent({top = false} = {}) {
  const prev = byId.get(S.sel);
  S.list = applyFilters(FA);
  S.groups = []; S.groupOf = new Map();
  for (const it of S.list) {
    let g = S.groupOf.get(it.key);
    if (!g) { g = {key: it.key, items: []}; S.groupOf.set(it.key, g); S.groups.push(g); }
    g.items.push(it);
  }
  if (top || !S.list.some(it => it.id === S.sel)) {
    // Keep the selection at the same point in time when its item goes away.
    const t = !top && prev ? prev.t : Infinity;
    const next = S.list.find(it => it.t <= t) || S.list[S.list.length - 1];
    S.sel = next ? next.id : null;
  }
  E.vAgent.classList.toggle('one-wt', !!FA.worktree);
  renderSections();
  renderChips(FA, S.list.length, S.groups.length);
  renderEmpty(FA, S.list.length);
  if (top) E.vAgent.scrollTop = 0;
}

// Each worktree shows two rows until its "Show all" is clicked.
function renderSections() {
  cols = computeCols();
  const cap = FA.worktree ? Infinity : cols * 2;
  E.sections.replaceChildren(...S.groups.map(g => {
    const n = secNode(g), open = S.open.has(g.key);
    n._grid.replaceChildren(...(open ? g.items : g.items.slice(0, cap)).map(acardNode));
    n._more.hidden = g.items.length <= cap;
    n._more.textContent = open ? 'Show less' : `Show all ${g.items.length}`;
    return n;
  }));
  for (const [id, n] of acards) if (!byId.has(id)) { io.unobserve(n); acards.delete(id); }
  for (const key of secNodes.keys()) if (!S.groupOf.has(key)) secNodes.delete(key);
  selACard = null;
  markACard();
}

// Scroll `view` to show `node` with room around it, so the next row peeks in
// and the first row of a worktree brings its header (`top`) along. Smooth for
// a single press, instant while presses come faster than a smooth scroll ends.
let revealAt = 0;
function reveal(view, node, top = node) {
  const v = view.getBoundingClientRect(), b = node.getBoundingClientRect().bottom, t = top.getBoundingClientRect().top;
  const room = Math.min(72, v.height / 6);
  let d = 0;
  if (t < v.top + room) d = t - v.top - room;
  else if (b > v.bottom - room) d = Math.min(b - v.bottom + room, t - v.top - room);
  if (Math.abs(d) < 1) return;
  const now = performance.now(), quick = reduceMotion.matches || now - revealAt < 400;
  revealAt = now;
  view.scrollTo({top: view.scrollTop + d, behavior: quick ? 'instant' : 'smooth'});
}
const inFirstRow = n => Math.abs(n.parentNode.firstElementChild.getBoundingClientRect().top - n.getBoundingClientRect().top) < 4;

let selACard = null;
function markACard(scroll) {
  const n = S.sel ? acards.get(S.sel) : null;
  if (n && !n.isConnected) {
    // The selection is past its section's two rows: open the section.
    const it = byId.get(S.sel);
    if (it && S.groupOf.has(it.key) && !S.open.has(it.key)) { S.open.add(it.key); renderSections(); markACard(scroll); }
    return;
  }
  if (selACard !== n) { selACard && selACard.classList.remove('sel'); n && n.classList.add('sel'); selACard = n; }
  if (n && scroll) reveal(E.vAgent, n, inFirstRow(n) ? n.closest('.wsec') : n);
}

// The card next to `current` on screen, across sections.
function spatial(container, current, dir, cards = '.acard') {
  const nodes = [...container.querySelectorAll(cards)];
  if (!nodes.length) return null;
  if (!current || !current.isConnected) return nodes[0];
  if (dir === 'left' || dir === 'right') return nodes[nodes.indexOf(current) + (dir === 'right' ? 1 : -1)] || null;
  const r = current.getBoundingClientRect(), cx = r.left + r.width / 2, cands = [];
  for (const n of nodes) {
    const b = n.getBoundingClientRect();
    if (dir === 'down' ? b.top > r.top + 4 : b.top < r.top - 4) cands.push([n, b]);
  }
  if (!cands.length) return null;
  const tops = cands.map(c => c[1].top), row = dir === 'down' ? Math.min(...tops) : Math.max(...tops);
  let best = null, bd = Infinity;
  for (const [n, b] of cands) {
    if (Math.abs(b.top - row) > 4) continue;
    const d = Math.abs(b.left + b.width / 2 - cx);
    if (d < bd) { bd = d; best = n; }
  }
  return best;
}
function moveAgent(dir) {
  const n = spatial(E.sections, acards.get(S.sel), dir);
  if (n) { S.sel = n.dataset.id; markACard(true); }
}

// { / }: the first card of this worktree, or of the previous / next one.
function sectionStep(dir) {
  const it = byId.get(S.sel); if (!it) return;
  const i = S.groups.findIndex(g => g.key === it.key);
  const g = dir < 0 && S.groups[i].items[0] !== it ? S.groups[i] : S.groups[i + dir];
  if (g) { S.sel = g.items[0].id; markACard(true); }
}

const gridCols = grid => getComputedStyle(grid).gridTemplateColumns.split(' ').length;
// 0 / $: the first / last card in `card`'s row.
function rowEdge(card, last) {
  if (!card || !card.isConnected) return null;
  const all = [...card.parentNode.children], i = all.indexOf(card), c = gridCols(card.parentNode);
  return all[Math.min(i - i % c + (last ? c - 1 : 0), all.length - 1)];
}

async function deleteAgent(it) {
  if (!it) return;
  if (!await ask(`Delete “${it.title}”?`, 'Delete')) return;
  try {
    await api('DELETE', '/api/item/' + it.id);
    const vi = S.viewer ? viewList().indexOf(it) : -1;
    S.data.agent = S.data.agent.filter(x => x.id !== it.id);
    byId.delete(it.id); buildFilters(FA); refreshAgent();
    if (S.viewer && S.viewer.tab === 'agent') {
      const g = S.groupOf.get(it.key), next = g && g.items[Math.min(vi, g.items.length - 1)];
      if (next) { S.viewer.id = next.id; renderViewer(); } else closeViewer();
    }
    toast('Deleted');
  } catch (e) { toast('Could not delete: ' + e.message); }
}

/* ---------------------------------------------------------- inbox grid */

const cardNodes = new Map();
function fillCard(n, it) {
  n.classList.toggle('pending', !!it.pending);
  n.querySelector('.lbl').textContent = it.label || '·';
  const note = n.querySelector('.cnote');
  if (note) { note.textContent = it.note || 'Add a note'; note.classList.toggle('unset', !it.note); }
  const tm = n.querySelector('.ctime');
  tm.textContent = ago(it.t); tm.dataset.t = it.t; tm.title = full(it.t);
  const img = n.querySelector('img'), s = thumbOf(it) || srcOf(it);
  if (s && img.getAttribute('src') !== s) img.src = s;
}
function cardNode(it) {
  let n = cardNodes.get(it.id);
  if (!n) {
    n = document.createElement('div');
    n.className = 'card' + (it.pending ? ' enter' : '');
    n.dataset.id = it.id;
    n.innerHTML = '<div class="cimg"><img alt="" decoding="async" draggable="false"></div><div class="cfoot"><span class="lbl"></span><span class="cnote"></span><span class="ctime"></span></div><button class="chint" tabindex="-1">Copy prompt</button>';
    cardNodes.set(it.id, n);
    io.observe(n);
  }
  fillCard(n, it);
  return n;
}
function renderInbox() {
  const items = S.data.inbox;
  E.grid.replaceChildren(...items.map(cardNode));
  for (const [id, n] of cardNodes) if (!items.some(i => i.id === id)) { io.unobserve(n); cardNodes.delete(id); }
  E.vInbox.classList.toggle('is-empty', !items.length);
  if (!items.some(i => i.id === S.inSel)) S.inSel = items[0] ? items[0].id : null;
  selCard = null;
  markCard();
  E.clearWrap.style.visibility = items.some(i => !i.pending) ? '' : 'hidden';
}
let selCard = null;
function markCard(scroll) {
  const n = S.inSel ? cardNodes.get(S.inSel) : null;
  if (selCard !== n) { selCard && selCard.classList.remove('sel'); n && n.classList.add('sel'); selCard = n; }
  if (n && scroll) reveal(E.vInbox, n, inFirstRow(n) ? E.paste : n);
}
const inboxItem = id => S.data.inbox.find(i => i.id === id);
function moveInbox(delta) {
  const items = S.data.inbox; if (!items.length) return;
  const i = Math.max(0, items.findIndex(x => x.id === S.inSel)), j = i + delta;
  if (j < 0 || j >= items.length) return;
  S.inSel = items[j].id; markCard(true);
}

// What goes on the clipboard: a line ready to paste into an agent's prompt.
function promptFor(items) {
  const labels = items.map(i => i.label), paths = items.map(i => i.path).join(', ');
  const which = labels.length === 1 ? 'screenshot ' + labels[0]
    : 'screenshots ' + labels.slice(0, -1).join(', ') + ' and ' + labels[labels.length - 1];
  return `Use the screenshot-inbox skill and look at ${which} (${paths})`;
}
async function copyRef(it) {
  if (!it || it.pending) return;
  const ok = await copyText(promptFor([it]));
  toast(ok ? `Copied the prompt for screenshot ${it.label}` : 'Could not copy');
  const n = cardNodes.get(it.id);
  if (n && ok) { n.classList.remove('copied'); void n.offsetWidth; n.classList.add('copied'); }
}
async function copyPath(it) {
  if (!it) return;
  toast(await copyText(it.path) ? 'Copied path' : 'Could not copy');
}

function editNote(it) {
  const n = cardNodes.get(it.id); if (!n || it.pending) return;
  const span = n.querySelector('.cnote'); if (!span) return;
  const inp = document.createElement('input');
  inp.className = 'note-in'; inp.value = it.note || ''; inp.maxLength = 500;
  inp.placeholder = 'Note for the agent'; inp.spellcheck = false;
  span.replaceWith(inp); inp.focus();
  let done = false;
  const finish = async save => {
    if (done) return; done = true;
    inp.replaceWith(span);
    const v = inp.value.trim();
    if (save && v !== (it.note || '')) {
      it.note = v; fillCard(n, it);
      try { await api('POST', `/api/item/${it.id}/note`, JSON.stringify({note: v}), {'Content-Type': 'application/json'}); }
      catch (e) { toast('Could not save the note: ' + e.message); }
    }
  };
  inp.addEventListener('keydown', e => {
    e.stopPropagation();
    if (e.key === 'Enter') { e.preventDefault(); finish(true); }
    else if (e.key === 'Escape') { e.preventDefault(); finish(false); }
  });
  inp.addEventListener('blur', () => finish(true));
  inp.addEventListener('click', e => e.stopPropagation());
}

async function deleteInbox(it) {
  if (!it || it.pending) return;
  if (!await ask(`Delete screenshot ${it.label}?`, 'Delete')) return;
  try {
    await api('DELETE', '/api/item/' + it.id);
    const i = S.data.inbox.indexOf(it);
    S.data.inbox = S.data.inbox.filter(x => x !== it);
    const next = S.data.inbox[Math.min(i, S.data.inbox.length - 1)];
    S.inSel = next ? next.id : null;
    renderInbox();
    if (S.viewer && S.viewer.tab === 'inbox') { if (next) { S.viewer.id = next.id; renderViewer(); } else closeViewer(); }
    toast(`Deleted ${it.label}`);
  } catch (e) { toast('Could not delete: ' + e.message); }
}

/* uploads */
let seq = 0, chain = Promise.resolve();
const OK_TYPES = /^image\/(png|jpeg|gif|webp)$/;
function addFiles(files) {
  const imgs = [...files].filter(f => OK_TYPES.test(f.type));
  if (!imgs.length) { if (files.length) toast('Only PNG, JPEG, GIF and WebP images'); return; }
  if (S.viewer) closeViewer();
  setTab('inbox');
  // Everything pasted at once shares one prompt, copied when the last is in.
  const batch = {items: [], left: imgs.length};
  for (const f of imgs) {
    const tmp = {id: 'tmp' + (++seq), pending: true, label: '', note: '', t: Date.now(), w: 0, h: 0, src: '', thumb: null};
    localSrc.set(tmp.id, URL.createObjectURL(f));
    S.data.inbox.unshift(tmp);
    S.inSel = tmp.id;
    S.uploading++;
    chain = chain.then(() => upload(f, tmp, batch));
  }
  renderInbox(); markCard(true);
}
async function batchDone(batch) {
  if (--batch.left > 0 || !batch.items.length) return;
  const labels = batch.items.map(i => i.label).join(', ');
  const ok = await copyText(promptFor(batch.items));
  pasted(labels, ok);
}
async function upload(file, tmp, batch) {
  try {
    const r = await fetch('/api/inbox', {method: 'POST', headers: {...W, 'Content-Type': file.type}, body: file});
    if (!r.ok) { let m = r.statusText; try { m = (await r.json()).error || m; } catch {} throw new Error(m); }
    const it = await r.json();
    it.w = it.width || 0; it.h = it.height || 0;
    localSrc.set(it.id, localSrc.get(tmp.id)); localSrc.delete(tmp.id);
    const n = cardNodes.get(tmp.id); if (n) { cardNodes.delete(tmp.id); cardNodes.set(it.id, n); n.dataset.id = it.id; }
    const i = S.data.inbox.indexOf(tmp);
    if (i >= 0) S.data.inbox[i] = it; else S.data.inbox.unshift(it);
    byId.set(it.id, it);
    if (S.inSel === tmp.id) S.inSel = it.id;
    renderInbox();
    batch.items.push(it);
    makeThumb(it, file).catch(() => {});
  } catch (e) {
    const url = localSrc.get(tmp.id); if (url) URL.revokeObjectURL(url);
    localSrc.delete(tmp.id);
    S.data.inbox = S.data.inbox.filter(x => x !== tmp);
    renderInbox();
    toast('Upload failed: ' + e.message);
  } finally {
    S.uploading--;
    batchDone(batch);
  }
}

/* the paste box */
let pastedTimer = 0;
function renderPasteBox() {
  E.paste.classList.toggle('ready', document.hasFocus());
  if (E.paste.classList.contains('got')) return;
  E.pasteTitle.textContent = 'Paste a screenshot';
  E.pasteSub.innerHTML = `${kbd(MOD)}${kbd('V')}<span>or click here</span><span class="sep">·</span><span>drop an image</span><span class="sep">·</span><button id="pick" tabindex="-1">choose a file</button>`;
}
function pasted(labels, copied) {
  E.paste.classList.add('got');
  const many = labels.includes(',');
  E.pasteTitle.innerHTML = `Added screenshot${many ? 's' : ''} <b>${esc(labels)}</b>`
    + (copied ? ' <span class="pasted-note">— prompt copied, paste it to your agent</span>' : ' <span class="pasted-note">— click it to copy the prompt</span>');
  clearTimeout(pastedTimer);
  pastedTimer = setTimeout(() => { E.paste.classList.remove('got'); renderPasteBox(); }, 3200);
}
async function pasteFromClipboard() {
  if (!navigator.clipboard || !navigator.clipboard.read) { toast(`Press ${MOD}V to paste`); return; }
  let items;
  try { items = await navigator.clipboard.read(); }
  catch { toast(`Clipboard access was blocked — press ${MOD}V instead`); return; }
  const files = [];
  for (const item of items) {
    const type = item.types.find(t => OK_TYPES.test(t));
    if (type) files.push(new File([await item.getType(type)], 'clipboard.' + type.split('/')[1], {type}));
  }
  if (files.length) addFiles(files); else toast('No image on the clipboard — copy a screenshot first');
}

function startClear() {
  const n = S.data.inbox.filter(i => !i.pending).length;
  if (!n) return;
  S.clearing = true;
  E.clearWrap.innerHTML = `<span class="q">Clear ${n} screenshot${n > 1 ? 's' : ''}? Labels restart at A.</span><button class="btn danger" id="clear-yes">Clear</button><button class="btn" id="clear-no">Cancel</button>`;
  $('clear-yes').onclick = doClear;
  $('clear-no').onclick = endClear;
  clearTimeout(startClear.t); startClear.t = setTimeout(endClear, 8000);
}
function endClear() {
  S.clearing = false; clearTimeout(startClear.t);
  E.clearWrap.innerHTML = '<button class="btn" id="clear">Clear<span class="lg"> inbox</span></button>';
  $('clear').onclick = startClear;
}
async function doClear() {
  endClear();
  try {
    const r = await api('POST', '/api/inbox/clear');
    S.data.inbox = S.data.inbox.filter(i => i.pending);
    renderInbox();
    toast(`Cleared ${r.cleared} — next paste is A`);
  } catch (e) { toast('Could not clear: ' + e.message); }
}

/* ------------------------------------------------------- feedback grid */

const fNodes = new Map();
// A pin is open (the agent's to do), a question (waiting for you), or
// closed: done, or declined with the agent's reason. Any other state, from a
// newer inbox, counts as open.
const PIN_MARK = {done: '✓', question: '?', declined: '✕'};
const PIN_CLOSED = new Set(['done', 'declined']);
const pinOpen = p => p.status !== 'question' && !PIN_CLOSED.has(p.status);
function pinCounts(it) {
  const n = k => it.pins.filter(p => p.status === k).length;
  return {done: n('done'), declined: n('declined'), question: n('question'), open: it.pins.filter(pinOpen).length};
}
function statusHtml(it) {
  if (!it.pins.length) return `${it.shapes} drawing${it.shapes === 1 ? '' : 's'}`;
  const c = pinCounts(it), bits = [];
  if (c.done) bits.push(`<span class="done">${c.done} ✓</span>`);
  if (c.declined) bits.push(`<span class="declined" title="declined by the agent">${c.declined} ✕</span>`);
  if (c.question) bits.push(`<span class="question">${c.question} ?</span>`);
  if (c.open) bits.push(`${c.open} open`);
  return bits.join(' · ');
}
const pageOf = it => (it.url || it.origin || '').replace(/^https?:\/\//, '');
function fSummary(it) {
  const n = it.pins.length, first = it.note || (it.pins.find(p => p.note) || {}).note || '';
  return (n ? `${n} pin${n === 1 ? '' : 's'}` : 'no pins') + (first ? ' — ' + first : '');
}
function fillFCard(n, it) {
  n.querySelector('.lbl').textContent = it.label;
  n.querySelector('.fnote').textContent = fSummary(it);
  n.querySelector('.fst').innerHTML = statusHtml(it);
  const url = n.querySelector('.furl');
  url.textContent = pageOf(it);
  url.title = it.url;
  const tm = n.querySelector('.ctime');
  tm.textContent = ago(it.t); tm.dataset.t = it.t; tm.title = full(it.t);
  const img = n.querySelector('img'), s = it.thumb || it.src || '';
  img.hidden = !s; n.querySelector('.noshot').hidden = !!s;
  if (s && img.getAttribute('src') !== s) img.src = s;
}
function fCardNode(it) {
  let n = fNodes.get(it.id);
  if (!n) {
    n = document.createElement('div');
    n.className = 'card fcard';
    n.dataset.id = it.id;
    n.innerHTML = '<div class="cimg"><img alt="" decoding="async" draggable="false"><span class="noshot">No screenshot</span></div><div class="cfoot"><span class="lbl"></span><span class="fnote"></span><span class="ctime"></span></div><div class="fpage"><span class="furl"></span><span class="fst"></span></div><button class="chint" tabindex="-1">Copy prompt</button>';
    fNodes.set(it.id, n);
    io.observe(n);
  }
  fillFCard(n, it);
  return n;
}
// "repo / worktree" for a batch, whatever the agent tab is filtered to.
const fWhere = it => it.project ? it.project + (it.worktree ? ' / ' + it.worktree : '') : 'No git checkout';
const fHome = it => it.toplevel || it.root || '';
const fPillHtml = it => `<span class="wpill" style="--h:${hue(it.key)}" title="${esc(fHome(it))}">${esc(fWhere(it))}</span>`;
// One section per worktree, the one with the newest batch first; its pill
// filters the tab to that worktree.
function fSection(items) {
  const first = items[0], n = document.createElement('section');
  // Not settled yet: open pins and questions.
  const open = items.reduce((k, it) => k + it.pins.filter(p => !PIN_CLOSED.has(p.status)).length, 0);
  n.className = 'wsec'; n.dataset.key = first.key;
  n.innerHTML = `<header class="whead"><button class="wpill" data-key="${esc(first.key)}" style="--h:${hue(first.key)}" title="${esc(fHome(first))}">${esc(fWhere(first))}</button>`
    + (first.branch && first.branch !== first.worktree ? `<span class="wbranch">${esc(first.branch)}</span>` : '')
    + `<span class="wcount">${items.length} batch${items.length === 1 ? '' : 'es'}${open ? ` · ${open} open pin${open === 1 ? '' : 's'}` : ''}</span>`
    + `<span class="wwhen">latest <span data-t="${first.t}">${ago(first.t)}</span></span></header><div class="grid"></div>`;
  n.querySelector('.grid').replaceChildren(...items.map(fCardNode));
  return n;
}
function renderFeedback({top = false} = {}) {
  const groups = new Map();
  for (const it of applyFilters(FF)) {
    if (!groups.has(it.key)) groups.set(it.key, []);
    groups.get(it.key).push(it);
  }
  S.fList = [...groups.values()].flat();
  const items = S.fList;
  E.fgrid.replaceChildren(...[...groups.values()].map(fSection));
  for (const [id, n] of fNodes) if (!items.some(i => i.id === id)) { io.unobserve(n); fNodes.delete(id); }
  renderChips(FF, items.length, groups.size);
  renderEmpty(FF, items.length);
  if (top || !items.some(i => i.id === S.fSel)) S.fSel = items[0] ? items[0].id : null;
  selFCard = null;
  markFCard();
  if (top) E.vFeedback.scrollTop = 0;
  E.fClearWrap.style.visibility = S.data.feedback.length ? '' : 'hidden';
}
let selFCard = null;
function markFCard(scroll) {
  const n = S.fSel ? fNodes.get(S.fSel) : null;
  if (selFCard !== n) { selFCard && selFCard.classList.remove('sel'); n && n.classList.add('sel'); selFCard = n; }
  if (n && scroll) reveal(E.vFeedback, n, inFirstRow(n) ? n.closest('.wsec') : n);
}
const fItem = id => S.data.feedback.find(i => i.id === id);
function moveFeedback(dir) {
  const n = spatial(E.fgrid, fNodes.get(S.fSel), dir, '.fcard');
  if (n) { S.fSel = n.dataset.id; markFCard(true); }
}
// The same line the overlay copies after Send.
const fPrompt = it => `Use the screenshot-inbox skill and address feedback ${it.label} (${it.path})`;
async function copyFPrompt(it) {
  if (!it) return;
  const ok = await copyText(fPrompt(it));
  toast(ok ? `Copied the prompt for feedback ${it.label}` : 'Could not copy');
  const n = fNodes.get(it.id);
  if (n && ok) { n.classList.remove('copied'); void n.offsetWidth; n.classList.add('copied'); }
}
async function deleteFeedback(it) {
  if (!it) return;
  if (!await ask(`Delete feedback ${it.label}?`, 'Delete')) return;
  try {
    await api('DELETE', '/api/item/' + it.id);
    const i = S.fList.indexOf(it), rest = S.fList.filter(x => x !== it);
    S.data.feedback = S.data.feedback.filter(x => x !== it);
    byId.delete(it.id);
    const next = rest[Math.min(i, rest.length - 1)];
    S.fSel = next ? next.id : null;
    buildFilters(FF); renderFeedback();
    if (S.viewer && S.viewer.tab === 'feedback') { if (next) { S.viewer.id = next.id; renderViewer(); } else closeViewer(); }
    toast(`Deleted ${it.label}`);
  } catch (e) { toast('Could not delete: ' + e.message); }
}
function startFClear() {
  const n = S.data.feedback.length;
  if (!n) return;
  S.fClearing = true;
  E.fClearWrap.innerHTML = `<span class="q">Clear ${n > S.fList.length ? 'all ' : ''}${n} batch${n > 1 ? 'es' : ''}? Labels restart at F1.</span><button class="btn danger" id="fclear-yes">Clear</button><button class="btn" id="fclear-no">Cancel</button>`;
  $('fclear-yes').onclick = doFClear;
  $('fclear-no').onclick = endFClear;
  clearTimeout(startFClear.t); startFClear.t = setTimeout(endFClear, 8000);
}
function endFClear() {
  S.fClearing = false; clearTimeout(startFClear.t);
  E.fClearWrap.innerHTML = '<button class="btn" id="fclear">Clear<span class="lg"> feedback</span></button>';
  $('fclear').onclick = startFClear;
}
async function doFClear() {
  endFClear();
  try {
    const r = await api('POST', '/api/feedback/clear');
    S.data.feedback = [];
    buildFilters(FF); renderFeedback();
    toast(`Cleared ${r.cleared} — next batch is F1`);
  } catch (e) { toast('Could not clear: ' + e.message); }
}

const FF = filterBar('feedback', {
  items: () => S.data.feedback, render: renderFeedback,
  view: E.vFeedback, none: E.fEmpty, nomatch: E.fNomatch,
  time: 'any', placeholder: 'Search notes, pages, worktrees…',
  noun: ['batch', 'batches'], group: 'worktree', sub: 'worktrees', subOf: it => it.worktree || '(no worktree)',
  // Open: a pin for the agent to do, or only drawings. Questions wait for
  // you. Done: every pin done. Declined: some pin declined by the agent.
  // Closed: every pin done or declined. A batch can be in several.
  statuses: [
    ['open', 'Open', 'open batches', it => !it.pins.length || it.pins.some(pinOpen)],
    ['question', 'Questions', 'batches with questions', it => it.pins.some(p => p.status === 'question')],
    ['done', 'Done', 'batches with every pin done', it => it.pins.length > 0 && it.pins.every(p => p.status === 'done')],
    ['declined', 'Declined', 'batches with a declined pin', it => it.pins.some(p => p.status === 'declined')],
    ['closed', 'Closed', 'batches with every pin done or declined', it => it.pins.length > 0 && it.pins.every(p => PIN_CLOSED.has(p.status))],
  ],
});

/* ----------------------------------------------------- whiteboard grid */

// Reports the whiteboard skill wrote, one section per repo. A card opens the
// report, served by this server so its Ask buttons reach the agent.
const WB_CALL = {'ready to merge': 'ready', 'changes needed': 'changes', 'insufficient evidence': 'insufficient'};
function wbQuestions(it) {
  if (!it.questions) return 'no questions';
  const answered = it.questions - it.waiting;
  return `${it.questions} question${it.questions === 1 ? '' : 's'}` + (it.waiting ? ` · <span class="waiting">${it.waiting} waiting</span>` : answered ? ' · answered' : '');
}
function wbCard(it) {
  const head = it.head + (it.head_sha && it.head_sha.slice(0, 7) !== it.head ? ' · ' + it.head_sha.slice(0, 7) : '');
  return `<a class="card wbcard" data-id="${esc(it.id)}" href="${esc(it.url)}" target="_blank" rel="noopener" title="${esc(it.tagline)}">`
    + `<div class="cimg">${it.shot ? `<img alt="" decoding="async" loading="lazy" draggable="false" src="${esc(it.shot)}">` : '<span class="noshot">No screenshot</span>'}</div>`
    + `<div class="cfoot"><span class="wbcall ${WB_CALL[it.call] || ''}">${esc(it.call || 'no verdict')}${it.risk ? ` · ${esc(it.risk)} risk` : ''}</span><span class="wbtitle">${esc(it.title)}</span></div>`
    + `<div class="fpage"><span class="furl" title="${esc(it.path)}">${esc(head)} · <span data-t="${it.t}">${ago(it.t)}</span></span><span class="fst">${wbQuestions(it)}</span></div></a>`;
}
function renderWhiteboard({top = false} = {}) {
  const items = applyFilters(FW), groups = new Map();
  for (const it of items) { if (!groups.has(it.project)) groups.set(it.project, []); groups.get(it.project).push(it); }
  E.wbgrid.innerHTML = [...groups].map(([project, list]) => `<section class="wsec"><header class="whead"><button class="wpill" data-project="${esc(project)}" style="--h:${hue(project)}" title="${esc(list[0].checkout)}">${esc(project)}</button>`
    + `<span class="wcount">${list.length} report${list.length === 1 ? '' : 's'}</span><span class="wwhen">latest <span data-t="${list[0].t}">${ago(list[0].t)}</span></span></header>`
    + `<div class="grid">${list.map(wbCard).join('')}</div></section>`).join('');
  renderChips(FW, items.length, groups.size);
  renderEmpty(FW, items.length);
  // Waiting questions count whatever the filters hide.
  const waiting = S.data.whiteboard.reduce((k, it) => k + it.waiting, 0);
  E.wbwait.innerHTML = waiting ? `<b>${waiting}</b> question${waiting === 1 ? '' : 's'} waiting for the agent` : '';
  if (top || !items.some(i => i.id === S.wbSel)) S.wbSel = items[0] ? items[0].id : null;
  markWbCard();
  if (top) E.vWhiteboard.scrollTop = 0;
}
function markWbCard(scroll) {
  for (const n of E.wbgrid.querySelectorAll('.wbcard')) n.classList.toggle('sel', n.dataset.id === S.wbSel);
  const n = [...E.wbgrid.querySelectorAll('.wbcard')].find(n => n.dataset.id === S.wbSel);
  if (n && scroll) n.scrollIntoView({block: 'nearest'});
}
function whiteboardKeys(e, key) {
  const cur = [...E.wbgrid.querySelectorAll('.wbcard')].find(n => n.dataset.id === S.wbSel);
  const dir = {ArrowRight: 'right', ArrowLeft: 'left', ArrowDown: 'down', ArrowUp: 'up'}[key];
  if (dir) { const n = spatial(E.wbgrid, cur, dir, '.wbcard'); if (n) { S.wbSel = n.dataset.id; markWbCard(true); } }
  else if ((key === 'Enter' || key === ' ') && cur) cur.click();
  else if (!filterKeys(FW, key)) return;
  e.preventDefault();
}
const FW = filterBar('whiteboard', {
  items: () => S.data.whiteboard, render: renderWhiteboard,
  view: E.vWhiteboard, none: E.wbEmpty, nomatch: E.wbNomatch,
  time: 'any', placeholder: 'Search titles, branches, verdicts…',
  noun: ['report', 'reports'], group: 'repo', sub: 'branches', subOf: it => it.head || '(no branch)',
  // The verdict on each card.
  statuses: [
    ['ready', 'Ready', 'reports ready to merge', it => WB_CALL[it.call] === 'ready'],
    ['changes', 'Changes', 'reports needing changes', it => WB_CALL[it.call] === 'changes'],
    ['insufficient', 'Insufficient', 'reports with insufficient evidence', it => WB_CALL[it.call] === 'insufficient'],
  ],
});

/* --------------------------------------------------------------- plans */

// Plans and docs agents put up for review, one section per worktree. A card
// opens the plan's review page, /plan/P<n>.
const PL_STATE = {waiting: 'waiting for you', changes: 'changes requested', approved: 'approved'};
const PL_SOURCE = {file: 'file', message: 'message', 'plan-mode': 'plan mode'};
function plCard(it) {
  const who = it.agent === 'claude' ? 'Claude' : it.agent || 'the agent';
  const ret = it.source === 'plan-mode' ? (it.hook ? `<b>${esc(who)}</b> is waiting in plan mode` : 'answered through the plan-mode hook')
    : it.status === 'changes' ? `<b>${esc(who)}</b> is revising` : it.status === 'approved' ? 'approved as a new turn' : `<b>${esc(who)}</b> · notes go back as a new turn`;
  const src = it.source === 'plan-mode' ? '<span>ExitPlanMode</span>' : it.source === 'file' ? `<code title="${esc(it.source_name)}">${esc(it.source_name)}</code>` : '<span>the agent\'s message</span>';
  return `<a class="plcard${it.status === 'waiting' ? ' waiting' : ''}" data-id="${esc(it.id)}" href="${esc(it.url)}">`
    + `<div class="plrow"><span class="pllabel">${esc(it.label)}</span><span class="plst ${it.status}">${PL_STATE[it.status]}</span>`
    + `<span class="plver">v${it.v}${it.notes_before ? ` · ${it.notes_before} note${it.notes_before === 1 ? '' : 's'} on v${it.v - 1}` : ''}</span>`
    + (it.gate && it.status !== 'approved' ? '<span class="plst held">edits held</span>' : '')
    + `<span class="pltime" data-t="${it.t}">${ago(it.t)}</span></div>`
    + `<div class="pltitle">${esc(it.title)}</div>`
    + `<div class="plsrc"><span class="s${it.source === 'plan-mode' ? ' pm' : ''}">${PL_SOURCE[it.source] || esc(it.source)}</span>${src}</div>`
    + (it.thumb ? `<div class="plthumb"><img src="${esc(it.thumb)}" alt="" loading="lazy"></div>` : '')
    + (it.picture ? plPicture(it.picture) : `<div class="plex">${esc(it.excerpt)}</div>`)
    + `<div class="plfoot"><span class="plvers">${it.decisions.map(d => `<i class="${d}"></i>`).join('')}</span><span class="ret">${ret}</span>${it.status === 'waiting' ? '<span class="go">Review ↵</span>' : ''}</div></a>`;
}
// A plan with a whiteboard block: its goal, and what waits in its picture.
function plPicture(p) {
  const n = (k, one, many) => `${k} ${k === 1 ? one : many}`;
  return `<div class="plex plgoal">${esc(p.goal)}</div><div class="plchips">`
    + (p.questions ? `<span class="q">${n(p.questions, 'question', 'questions')}</span>` : '')
    + (p.risks ? `<span class="r ${esc(p.top_risk)}">${n(p.risks, 'risk', 'risks')}${p.top_risk ? ` · top ${esc(p.top_risk)}` : ''}</span>` : '')
    + (p.steps ? `<span>${n(p.steps, 'step', 'steps')}</span>` : '') + (p.files ? `<span>${n(p.files, 'file', 'files')}</span>` : '')
    + '<span class="pic">picture</span></div>';
}
function renderPlans({top = false} = {}) {
  const items = S.plList = applyFilters(FP), groups = new Map();
  for (const it of items) { if (!groups.has(it.key)) groups.set(it.key, []); groups.get(it.key).push(it); }
  E.plgrid.innerHTML = [...groups].map(([key, list]) => `<section class="wsec"><header class="whead"><button class="wpill" data-key="${esc(key)}" style="--h:${hue(key)}" title="${esc(list[0].toplevel)}">${esc(list[0].project ? list[0].project + (list[0].worktree ? ' / ' + list[0].worktree : '') : NO_GIT)}</button>`
    + `<span class="wcount">${list.length} plan${list.length === 1 ? '' : 's'}</span><span class="wwhen">latest <span data-t="${list[0].t}">${ago(list[0].t)}</span></span></header>`
    + `<div class="plgrid">${list.map(plCard).join('')}</div></section>`).join('');
  renderChips(FP, items.length, groups.size);
  renderEmpty(FP, items.length);
  E.plClearWrap.style.visibility = S.data.plans.length ? '' : 'hidden';
  // The tab's dot and the count of waiting plans ignore the filters.
  const waiting = S.data.plans.filter(i => i.status === 'waiting').length;
  E.plwait.innerHTML = waiting ? `<b>${waiting}</b> plan${waiting === 1 ? '' : 's'} waiting for you` : '';
  const tab = E.tabs.find(b => b.dataset.tab === 'plans');
  if (tab) tab.classList.toggle('dot', waiting > 0);
  if (top || !items.some(i => i.id === S.plSel)) S.plSel = items[0] ? items[0].id : null;
  markPlCard();
  if (top) E.vPlans.scrollTop = 0;
}
// Clear plans asks in place, like Clear feedback; numbers keep counting.
function startPlClear() {
  const n = S.data.plans.length, w = S.data.plans.filter(i => i.status === 'waiting').length;
  if (!n) return;
  S.plClearing = true;
  E.plClearWrap.innerHTML = `<span class="q">Clear ${n > S.plList.length ? 'all ' : ''}${n} plan${n > 1 ? 's' : ''}?${w ? ` ${w} still wait${w > 1 ? '' : 's'} for you.` : ''}</span><button class="btn danger" id="plclear-yes">Clear</button><button class="btn" id="plclear-no">Cancel</button>`;
  $('plclear-yes').onclick = doPlClear;
  $('plclear-no').onclick = endPlClear;
  clearTimeout(startPlClear.t); startPlClear.t = setTimeout(endPlClear, 8000);
}
function endPlClear() {
  S.plClearing = false; clearTimeout(startPlClear.t);
  E.plClearWrap.innerHTML = '<button class="btn" id="plclear">Clear<span class="lg"> plans</span></button>';
  $('plclear').onclick = startPlClear;
}
async function doPlClear() {
  endPlClear();
  try {
    const r = await api('POST', '/api/plans/clear');
    S.data.plans = [];
    buildFilters(FP); renderPlans();
    toast(`Cleared ${r.cleared} — next plan is ${r.next}`);
  } catch (e) { toast('Could not clear: ' + e.message); }
}
function markPlCard(scroll) {
  const cards = [...E.plgrid.querySelectorAll('.plcard')];
  for (const n of cards) n.classList.toggle('sel', n.dataset.id === S.plSel);
  const n = cards.find(n => n.dataset.id === S.plSel);
  if (n && scroll) n.scrollIntoView({block: 'nearest'});
}
function plansKeys(e, key) {
  const cur = [...E.plgrid.querySelectorAll('.plcard')].find(n => n.dataset.id === S.plSel);
  const dir = {ArrowRight: 'right', ArrowLeft: 'left', ArrowDown: 'down', ArrowUp: 'up'}[key];
  if (dir) { const n = spatial(E.plgrid, cur, dir, '.plcard'); if (n) { S.plSel = n.dataset.id; markPlCard(true); } }
  else if ((key === 'Enter' || key === ' ') && cur) cur.click();
  else if (!filterKeys(FP, key)) return;
  e.preventDefault();
}
const FP = filterBar('plans', {
  items: () => S.data.plans, render: renderPlans,
  view: E.vPlans, none: E.plEmpty, nomatch: E.plNomatch,
  time: 'any', placeholder: 'Search titles, files, worktrees…',
  noun: ['plan', 'plans'], group: 'worktree', sub: 'worktrees', subOf: it => it.worktree || '(no worktree)',
  statuses: [
    ['waiting', 'Waiting', 'plans waiting for you', it => it.status === 'waiting'],
    ['changes', 'Changes', 'plans with changes requested', it => it.status === 'changes'],
    ['approved', 'Approved', 'approved plans', it => it.status === 'approved'],
  ],
});

/* ----------------------------------------------------------- zoom view */

// Previous / next stay inside the worktree the zoom view is showing.
function viewList() {
  const v = S.viewer; if (!v) return [];
  if (v.tab === 'inbox') return S.data.inbox.filter(i => !i.pending);
  if (v.tab === 'feedback') return S.fList;
  const it = byId.get(v.id), g = it && S.groupOf.get(it.key);
  return g ? g.items : [];
}

function openViewer(tab, id) {
  S.viewer = {tab, id};
  S.fit = true;
  setExpanded(false);
  E.viewer.classList.toggle('agent', tab !== 'inbox');
  E.viewer.classList.remove('off');
  renderViewer();
}
function closeViewer() {
  const v = S.viewer; if (!v) return;
  S.viewer = null; E.vimg._want = null;
  setExpanded(false);
  E.viewer.classList.add('off');
  if (v.tab === 'agent') { S.sel = v.id; markACard(true); if (S.tab === 'agent') history.replaceState(null, '', '#a'); }
  else if (v.tab === 'feedback') { S.fSel = v.id; markFCard(true); }
  else { S.inSel = v.id; markCard(true); }
}

let flashPill = false;
function agentCaption(it, i, n) {
  const fresh = viewList().filter(x => x.t > it.t && S.fresh.has(x.id)).length;
  return `<div class="cap-row"><span class="kind ${it.kind}">${kindLabel(it)}</span><span class="title">${esc(it.title)}</span>${pillHtml(it, flashPill ? ' flash' : '')}`
    + (it.group_size > 1 ? `<span class="grp">${it.group_index + 1}/${it.group_size} · ${esc(it.source_name)}</span>` : '')
    + `<span class="spacer"></span>`
    + (fresh && i > 0 ? `<button class="newpill" data-act="newest">${fresh} new ${kbd('Home')}</button>` : '')
    + `<span class="when" title="${esc(ago(it.t) + ' · ' + full(it.t))}">${clock(it.t)}</span><span class="pos">${i + 1} / ${n}</span></div>`
    + `<div class="desc${it.description ? ' more' : ''}" data-act="details">${esc(it.description || '')}</div>`
    + `<div class="meta">${metaHtml(it)}</div>`;
}
function inboxCaption(it, i, n) {
  return `<div class="cap-row"><span class="lbl">${esc(it.label)}</span><span class="vnote">${esc(it.note || '')}</span><span class="spacer"></span>`
    + `<span class="vpath">${esc(it.path || '')}</span><span class="when" data-t="${it.t}">${ago(it.t)}</span><span class="pos">${i + 1} / ${n}</span></div>`;
}
function feedbackCaption(it, i, n) {
  const pins = it.pins.map(p => `${p.n}${PIN_MARK[p.status] || ''} ${p.note || '(no note)'}`).join('  ·  ');
  return `<div class="cap-row"><span class="lbl">${esc(it.label)}</span><span class="title">${esc(it.title || pageOf(it))}</span>`
    + fPillHtml(it)
    + `<span class="fst">${statusHtml(it)}</span><span class="spacer"></span>`
    + `<span class="when" data-t="${it.t}">${ago(it.t)}</span><span class="pos">${i + 1} / ${n}</span></div>`
    + `<div class="desc more" data-act="details">${esc(it.note ? it.note + '  ·  ' + pins : pins || 'Drawings only')}</div>`
    + `<div class="meta"><a href="${esc(it.url)}" target="_blank" rel="noreferrer">${esc(it.url)}</a><span>${esc(captureWords(it))}</span></div>`;
}
const captureWords = it => ({'display-media': 'tab capture', 'modern-screenshot': 'page render (modern-screenshot)', html2canvas: 'page render (html2canvas)'})[it.capture] || 'no screenshot';
// The conversation about a pin, oldest first; older batches have only the
// agent's last reply.
function pinThreadHtml(p) {
  const thread = p.thread && p.thread.length ? p.thread : (p.reply ? [{from: 'agent', text: p.reply}] : []);
  if (!thread.length) return `<span class="preply">${p.status === 'open' ? '' : esc(p.status)}</span>`;
  const last = thread[thread.length - 1];
  return '<div class="pthread">'
    + thread.map(m => {
      const t = Date.parse(m.at || '');
      return `<div class="pmsg ${m.from === 'user' ? 'user' : 'agent'}"><b>${m.from === 'user' ? 'You' : 'Agent'}${isFinite(t) ? ` · <span data-t="${t}">${ago(t)}</span>` : ''}</b>${esc(m.text)}</div>`;
    }).join('')
    + (last.from === 'user' && p.status === 'open' ? '<span class="pwait">Waiting for the agent</span>' : '')
    + '</div>';
}
function feedbackDetails(it) {
  const pins = it.pins.map(p => `<li><span class="n ${p.status}">${p.n}</span><span class="pnote">${esc(p.note || '(no note)')}</span>`
    + `<span class="psrc">${esc(p.source || p.selector || '')}</span>`
    + pinThreadHtml(p) + '</li>').join('');
  return `<h3>Feedback ${esc(it.label)} · ${esc(it.title || pageOf(it))}</h3>${it.note ? `<p>${esc(it.note)}</p>` : ''}`
    + (pins ? `<ol class="fpins">${pins}</ol>` : `<p>No pins; ${it.shapes} drawing${it.shapes === 1 ? '' : 's'}.</p>`)
    + `<p></p><dl><dt>Page</dt><dd>${esc(it.url)}</dd>${it.project ? `<dt>Where</dt><dd>${esc(fWhere(it))}</dd>` : ''}`
    + (it.branch ? `<dt>Branch</dt><dd class="mono">${esc(it.branch)}</dd>` : '')
    + (fHome(it) ? `<dt>Checkout</dt><dd class="mono">${esc(fHome(it))}</dd>` : '')
    + `<dt>Screenshot</dt><dd>${esc(captureWords(it))}</dd><dt>Sent</dt><dd>${esc(full(it.t))}</dd><dt>Folder</dt><dd class="mono">${esc(it.path)}</dd></dl>`;
}
function metaHtml(it) {
  const out = [];
  if (it.branch && it.branch !== it.worktree) out.push(`<span class="mono">${esc(it.branch)}</span>`);
  if (it.agent) out.push(`<span>${esc(it.agent)}</span>`);
  if (it.ref) out.push(`<span>re: screenshot ${esc(it.ref)}</span>`);
  for (const t of it.tags || []) out.push(`<span class="tag">#${esc(t)}</span>`);
  if (it.url) out.push(`<a href="${esc(it.url)}" target="_blank" rel="noreferrer">${esc(it.url)}</a>`);
  return out.join('');
}
function descxHtml(it) {
  const rows = [
    ['Kind', it.kind === 'live' ? 'Live capture' : 'Mock'],
    ['Where', it.project + (it.worktree ? ' / ' + it.worktree : '')],
    ['Branch', it.branch], ['Agent', it.agent], ['Created', full(it.t)],
    ['Size', it.w ? `${it.w} × ${it.h}` : ''], ['URL', it.url], ['In reply to', it.ref ? 'screenshot ' + it.ref : ''],
    ['Tags', (it.tags || []).join(', ')], ['Original', it.source_name], ['File', it.path],
  ].filter(r => r[1]);
  return `<h3>${esc(it.title)}</h3>${it.description ? `<p>${esc(it.description)}</p>` : ''}<dl>${rows.map(([k, v]) => `<dt>${k}</dt><dd class="${k === 'File' || k === 'Branch' ? 'mono' : ''}">${esc(v)}</dd>`).join('')}</dl>`;
}

function renderViewer(instant) {
  const v = S.viewer; if (!v) return;
  const list = viewList(), i = list.findIndex(x => x.id === v.id), it = list[i];
  if (!it) { closeViewer(); return; }
  const agent = v.tab === 'agent';
  fitFrame(E.vstage, E.vframe, it.w, it.h, S.fit);
  E.vnone.hidden = !!srcOf(it);
  if (srcOf(it)) showImage(E.vimg, E.vph, it, instant, img => natural(it, img));
  else { E.vimg.style.visibility = 'hidden'; E.vph.hidden = true; }
  E.vprev.disabled = i <= 0;
  E.vnext.disabled = i >= list.length - 1;
  E.vcap.innerHTML = agent ? agentCaption(it, i, list.length) : v.tab === 'feedback' ? feedbackCaption(it, i, list.length) : inboxCaption(it, i, list.length);
  if (S.expanded) E.descx.innerHTML = detailsHtml(it);
  if (agent) {
    S.sel = it.id;
    const seen = i === 0 ? list.map(x => x.id) : [it.id];
    for (const id of seen) if (S.fresh.delete(id)) { const n = acards.get(id); if (n) n.classList.remove('fresh'); }
    history.replaceState(null, '', '#a/' + it.id);
  } else if (v.tab === 'feedback') S.fSel = it.id;
  else S.inSel = it.id;
  preloadAround(list, i);
  warmThumbs(list, i);
}

let rafPending = false, rafInstant = false;
function go(i, instant) {
  const list = viewList(); if (!list.length) return;
  if (i < 0 || i >= list.length) { bump(i < 0 ? -1 : 1); return; }
  if (list[i].id === S.viewer.id) return;
  S.viewer.id = list[i].id;
  setExpanded(false);
  rafInstant = instant;
  if (!rafPending) {
    rafPending = true;
    requestAnimationFrame(() => { rafPending = false; renderViewer(rafInstant); });
  }
}
const viewIndex = () => viewList().findIndex(x => x.id === S.viewer.id);

function bump(dir) {
  if (reduceMotion.matches) return;
  E.vframe.animate([{transform: 'none'}, {transform: `translateX(${dir * -7}px)`}, {transform: 'none'}], {duration: 200, easing: 'cubic-bezier(.3,.7,.4,1)'});
}

// ↑ / ↓ in the zoom view: the newest screenshot of the previous / next worktree.
function groupStep(dir) {
  const it = byId.get(S.viewer.id); if (!it) return;
  const g = S.groups[S.groups.findIndex(x => x.key === it.key) + dir];
  if (!g) { bump(dir); return; }
  S.viewer.id = g.items[0].id;
  flashPill = true;
  setExpanded(false);
  renderViewer(false);
  clearTimeout(groupStep.t);
  groupStep.t = setTimeout(() => { flashPill = false; const p = E.vcap.querySelector('.wpill'); if (p) p.classList.remove('flash'); }, 700);
}

const detailsHtml = it => (it.section === 'feedback' ? feedbackDetails(it) : descxHtml(it));
function setExpanded(v) {
  const it = S.viewer && S.viewer.tab !== 'inbox' ? byId.get(S.viewer.id) : null;
  S.expanded = v && !!it;
  if (S.expanded) E.descx.innerHTML = detailsHtml(it);
  E.descx.classList.toggle('show', S.expanded);
  E.viewer.classList.toggle('expanded', S.expanded);
}

function toggleFit() {
  S.fit = !S.fit;
  renderViewer();
  toast(S.fit ? 'Fit to window' : 'Actual size');
}

/* ------------------------------------------------------------- layout */

function relayout() {
  for (const f of BARS) fadeChips(f);
  if (computeCols() !== cols) renderSections();
  if (!S.viewer) return;
  const it = byId.get(S.viewer.id) || inboxItem(S.viewer.id);
  if (it) fitFrame(E.vstage, E.vframe, it.w, it.h, S.fit);
}
let relayoutRaf = 0;
new ResizeObserver(() => { cancelAnimationFrame(relayoutRaf); relayoutRaf = requestAnimationFrame(relayout); }).observe(document.body);

function setTab(t) {
  S.tab = t; saved.set('tab', t);
  for (const b of E.tabs) b.setAttribute('aria-selected', String(b.dataset.tab === t));
  E.vAgent.classList.toggle('off', t !== 'agent');
  E.vInbox.classList.toggle('off', t !== 'inbox');
  E.vFeedback.classList.toggle('off', t !== 'feedback');
  E.vWhiteboard.classList.toggle('off', t !== 'whiteboard');
  E.tWhiteboard.hidden = t !== 'whiteboard';
  E.vPlans.classList.toggle('off', t !== 'plans');
  E.tPlans.hidden = t !== 'plans';
  for (const f of BARS) { closeProjects(f); f.row1.hidden = f.row2.hidden = f.tab !== t; if (f.tab === t) fadeChips(f); }
  E.tInbox.hidden = t !== 'inbox';
  E.tFeedback.hidden = t !== 'feedback';
  history.replaceState(null, '', {agent: '#a', inbox: '#i', feedback: '#f', whiteboard: '#w', plans: '#p'}[t]);
  if (S.clearing && t !== 'inbox') endClear();
  if (S.fClearing && t !== 'feedback') endFClear();
  if (S.plClearing && t !== 'plans') endPlClear();
}

function fromHash(hash = location.hash) {
  const m = hash.match(/^#a\/([0-9a-f]{12})$/);
  if (m) {
    const it = S.data.agent.find(i => i.id === m[1]);
    if (!it) { setTab('agent'); return true; }
    if (!applyFilters(FA).includes(it)) {
      FA.q = FA.input.value = ''; FA.search.classList.remove('has');
      FA.project = FA.worktree = '';
      saved.set('project', ''); saved.set('worktree', '');
      buildFilters(FA);
      setTime(FA, 'any');
    }
    setTab('agent');
    S.sel = it.id; markACard(true);
    openViewer('agent', it.id);
    return true;
  }
  if (hash === '#i') { if (S.viewer) closeViewer(); setTab('inbox'); return true; }
  if (hash === '#f') { if (S.viewer) closeViewer(); setTab('feedback'); return true; }
  if (hash === '#w') { if (S.viewer) closeViewer(); setTab('whiteboard'); return true; }
  if (hash === '#p') { if (S.viewer) closeViewer(); setTab('plans'); return true; }
  if (hash.startsWith('#a')) { if (S.viewer) closeViewer(); setTab('agent'); return true; }
  return false;
}

function tickTimes() {
  for (const n of document.querySelectorAll('[data-t]')) n.textContent = ago(+n.dataset.t);
}

/* -------------------------------------------------------------- input */

function isTyping(t) { return t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable); }

// Vim keys: gg and G stand for Home and End, y for c. The first g waits for a second.
let gAt = -Infinity;
function vimKey(e) {
  if (e.key !== 'g') { gAt = -Infinity; return {G: 'End', y: 'c'}[e.key] || e.key; }
  if (e.timeStamp - gAt < 800) { gAt = -Infinity; return 'Home'; }
  gAt = e.timeStamp;
  return '';
}

// Mouse users never see a selection outline on the agent grid.
const MOTION_KEYS = new Set(['Home', 'End', 'g', 'G', '{', '}', '0', '$']);
addEventListener('mousedown', () => document.body.classList.remove('keys'), true);
addEventListener('mousedown', e => { for (const f of BARS) if (!f.pmenu.hidden && !f.pmenu.parentElement.contains(e.target)) closeProjects(f); }, true);
document.addEventListener('keydown', e => {
  if (e.key.startsWith('Arrow') || MOTION_KEYS.has(e.key)) document.body.classList.add('keys');
  if (asking) {
    if (e.key === 'Enter') { e.preventDefault(); answer(true); }
    else if (e.key === 'Escape') { e.preventDefault(); answer(false); }
    else if (e.key === 'Tab') e.preventDefault();
    return;
  }
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  if (isTyping(e.target)) {
    const f = BARS.find(b => b.input === e.target);
    if (f) {
      if (e.key === 'Escape') { e.preventDefault(); if (f.input.value) { f.input.value = ''; onSearch(f); } else f.input.blur(); }
      else if (e.key === 'Enter' || e.key === 'ArrowDown') { e.preventDefault(); f.input.blur(); }
    }
    return;
  }
  // A focused control keeps Enter and Space.
  const ctl = e.target.closest && e.target.closest('button,a,[role=button]');
  if (ctl && (e.key === 'Enter' || e.key === ' ')) return;
  if (!E.help.hidden) { if (e.key === 'Escape' || e.key === '?') { e.preventDefault(); toggleHelp(false); } return; }
  if (e.key === '?') { e.preventDefault(); toggleHelp(true); return; }
  const key = vimKey(e);
  if (S.viewer) { viewerKeys(e, key); return; }
  if (e.key === 'Tab') { e.preventDefault(); setTab(TABS[(TABS.indexOf(S.tab) + (e.shiftKey ? TABS.length - 1 : 1)) % TABS.length]); return; }
  if (S.clearing && e.key === 'Escape') { e.preventDefault(); endClear(); return; }
  if (S.fClearing && e.key === 'Escape') { e.preventDefault(); endFClear(); return; }
  if (S.plClearing && e.key === 'Escape') { e.preventDefault(); endPlClear(); return; }
  if (S.tab === 'agent') agentKeys(e, key); else if (S.tab === 'feedback') feedbackKeys(e, key);
  else if (S.tab === 'whiteboard') whiteboardKeys(e, key); else if (S.tab === 'plans') plansKeys(e, key); else inboxKeys(e, key);
});

function agentKeys(e, key) {
  const it = byId.get(S.sel);
  switch (key) {
    case 'ArrowRight': moveAgent('right'); break;
    case 'ArrowLeft': moveAgent('left'); break;
    case 'ArrowDown': moveAgent('down'); break;
    case 'ArrowUp': moveAgent('up'); break;
    case 'Home': if (S.list[0]) { S.sel = S.list[0].id; markACard(true); } break;
    case 'End': { const all = E.sections.querySelectorAll('.acard'), l = all[all.length - 1]; if (l) { S.sel = l.dataset.id; markACard(true); } break; }
    case '{': sectionStep(-1); break;
    case '}': sectionStep(1); break;
    case '0': case '$': { const n = rowEdge(acards.get(S.sel), key === '$'); if (n) { S.sel = n.dataset.id; markACard(true); } break; }
    case 'Enter': case ' ': if (it) openViewer('agent', it.id); break;
    case 'c': copyPath(it); break;
    case 'Delete': case 'Backspace': deleteAgent(it); break;
    default: if (!filterKeys(FA, key)) return;
  }
  e.preventDefault();
}

function inboxKeys(e, key) {
  const it = inboxItem(S.inSel);
  switch (key) {
    case 'ArrowRight': moveInbox(1); break;
    case 'ArrowLeft': moveInbox(-1); break;
    case 'ArrowDown': moveInbox(gridCols(E.grid)); break;
    case 'ArrowUp': moveInbox(-gridCols(E.grid)); break;
    case 'Home': if (S.data.inbox[0]) { S.inSel = S.data.inbox[0].id; markCard(true); } break;
    case 'End': { const l = S.data.inbox[S.data.inbox.length - 1]; if (l) { S.inSel = l.id; markCard(true); } break; }
    case '0': case '$': { const n = rowEdge(cardNodes.get(S.inSel), key === '$'); if (n) { S.inSel = n.dataset.id; markCard(true); } break; }
    case 'Enter': case ' ': if (it && !it.pending) openViewer('inbox', it.id); break;
    case 'c': copyRef(it); break;
    case 'n': if (it) editNote(it); break;
    case 'Delete': case 'Backspace': deleteInbox(it); break;
    default: return;
  }
  e.preventDefault();
}

function feedbackKeys(e, key) {
  const it = fItem(S.fSel), items = S.fList;
  switch (key) {
    case 'ArrowRight': moveFeedback('right'); break;
    case 'ArrowLeft': moveFeedback('left'); break;
    case 'ArrowDown': moveFeedback('down'); break;
    case 'ArrowUp': moveFeedback('up'); break;
    case 'Home': if (items[0]) { S.fSel = items[0].id; markFCard(true); } break;
    case 'End': { const l = items[items.length - 1]; if (l) { S.fSel = l.id; markFCard(true); } break; }
    case '0': case '$': { const n = rowEdge(fNodes.get(S.fSel), key === '$'); if (n) { S.fSel = n.dataset.id; markFCard(true); } break; }
    case 'Enter': case ' ': if (it) openViewer('feedback', it.id); break;
    case 'c': copyFPrompt(it); break;
    case 'Delete': case 'Backspace': deleteFeedback(it); break;
    default: if (!filterKeys(FF, key)) return;
  }
  e.preventDefault();
}

function viewerKeys(e, key) {
  const agent = S.viewer.tab === 'agent', fb = S.viewer.tab === 'feedback', it = byId.get(S.viewer.id) || inboxItem(S.viewer.id);
  switch (key) {
    case 'ArrowRight': go(viewIndex() + 1, e.repeat); break;
    case 'ArrowLeft': go(viewIndex() - 1, e.repeat); break;
    case 'ArrowDown': if (agent) groupStep(1); else go(viewIndex() + 1, e.repeat); break;
    case 'ArrowUp': if (agent) groupStep(-1); else go(viewIndex() - 1, e.repeat); break;
    case '{': case '}': if (agent) groupStep(key === '}' ? 1 : -1); break;
    case 'Home': go(0, false); break;
    case 'End': go(viewList().length - 1, false); break;
    case 'Escape': if (S.expanded) setExpanded(false); else closeViewer(); break;
    case 'f': toggleFit(); break;
    case 'i': if (agent || fb) setExpanded(!S.expanded); break;
    case 'c': if (agent) copyPath(it); else if (fb) copyFPrompt(it); else copyRef(it); break;
    case 'Delete': case 'Backspace': if (agent) deleteAgent(it); else if (fb) deleteFeedback(it); else deleteInbox(it); break;
    case 'Tab': break;
    default: return;
  }
  e.preventDefault();
}

for (const b of E.tabs) b.addEventListener('click', () => setTab(b.dataset.tab));
for (const b of [...E.tabs, E.helpBtn, E.paste, E.vprev, E.vnext, E.vclose]) b.addEventListener('mousedown', e => e.preventDefault());

E.sections.addEventListener('click', e => {
  const pill = e.target.closest('.wpill');
  if (pill) { filterToWorktree(FA, pill.dataset.key); return; }
  const more = e.target.closest('.wmore');
  if (more) {
    const sec = more.closest('.wsec'), key = sec.dataset.key, g = S.groupOf.get(key);
    if (S.open.has(key)) {
      S.open.delete(key);
      // Collapsing hides the selection: move it to the section's newest.
      if (g && g.items.findIndex(i => i.id === S.sel) >= cols * 2) S.sel = g.items[0].id;
    } else S.open.add(key);
    renderSections();
    sec.scrollIntoView({block: 'nearest', behavior: reduceMotion.matches ? 'instant' : 'smooth'});
    return;
  }
  const n = e.target.closest('.acard'); if (!n) return;
  S.sel = n.dataset.id; markACard();
  openViewer('agent', n.dataset.id);
});
E.grid.addEventListener('mousedown', e => { if (e.target.closest('.chint')) e.preventDefault(); });
E.grid.addEventListener('click', e => {
  const n = e.target.closest('.card'); if (!n) return;
  const it = inboxItem(n.dataset.id); if (!it || it.pending) return;
  S.inSel = it.id; markCard();
  if (e.target.closest('.note-in')) return;
  if (e.target.closest('.cnote')) { editNote(it); return; }
  if (e.target.closest('.chint')) { copyRef(it); return; }
  openViewer('inbox', it.id);
});

E.fgrid.addEventListener('mousedown', e => { if (e.target.closest('.chint')) e.preventDefault(); });
E.fgrid.addEventListener('click', e => {
  const pill = e.target.closest('.wpill');
  if (pill) { filterToWorktree(FF, pill.dataset.key); return; }
  const n = e.target.closest('.fcard'); if (!n) return;
  const it = fItem(n.dataset.id); if (!it) return;
  S.fSel = it.id; markFCard();
  if (e.target.closest('.chint')) { copyFPrompt(it); return; }
  openViewer('feedback', it.id);
});
$('fclear').onclick = startFClear;
$('plclear').onclick = startPlClear;
E.wbgrid.addEventListener('click', e => { const pill = e.target.closest('.wpill'); if (pill) setProject(FW, pill.dataset.project); });
E.plgrid.addEventListener('click', e => { const pill = e.target.closest('.wpill'); if (pill) filterToWorktree(FP, pill.dataset.key); });

E.vprev.addEventListener('click', () => go(viewIndex() - 1, false));
E.vnext.addEventListener('click', () => go(viewIndex() + 1, false));
E.vclose.addEventListener('click', closeViewer);
E.vframe.addEventListener('click', toggleFit);
E.vstage.addEventListener('click', e => {
  if (S.expanded) { if (!E.descx.contains(e.target)) setExpanded(false); return; }
  if (e.target === E.vstage) closeViewer();
});
E.vcap.addEventListener('click', e => {
  const pill = e.target.closest('.wpill');
  if (pill) { const key = pill.dataset.key; closeViewer(); filterToWorktree(FA, key); return; }
  const a = e.target.closest('[data-act]'); if (!a) return;
  if (a.dataset.act === 'newest') go(0, false);
  else if (a.dataset.act === 'details' && a.classList.contains('more')) setExpanded(!S.expanded);
});

E.paste.addEventListener('click', e => { if (e.target.closest('#pick')) E.file.click(); else pasteFromClipboard(); });
E.paste.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); e.stopPropagation(); pasteFromClipboard(); } });
addEventListener('focus', renderPasteBox);
addEventListener('blur', renderPasteBox);
E.file.addEventListener('change', () => { addFiles(E.file.files); E.file.value = ''; });
$('clear').onclick = startClear;
E.helpBtn.addEventListener('click', () => toggleHelp(E.help.hidden));
E.help.addEventListener('click', e => { if (e.target === E.help) toggleHelp(false); });

document.addEventListener('paste', e => {
  const files = [];
  for (const item of e.clipboardData ? e.clipboardData.items : []) {
    if (item.kind === 'file' && OK_TYPES.test(item.type)) { const f = item.getAsFile(); if (f) files.push(f); }
  }
  if (!files.length) return;
  e.preventDefault();
  addFiles(files);
});
let dragDepth = 0;
const hasFiles = e => e.dataTransfer && [...e.dataTransfer.types].includes('Files');
// Dropping on the inbox tab lights up the paste box instead of covering the page.
const dropTarget = () => S.tab === 'inbox' && !S.viewer ? E.paste : E.drop;
addEventListener('dragenter', e => {
  if (!hasFiles(e)) return; e.preventDefault();
  if (dragDepth++ === 0) { const t = dropTarget(); t.classList.add(t === E.paste ? 'over' : 'show'); if (t === E.paste) E.pasteTitle.textContent = 'Drop to add'; }
});
addEventListener('dragover', e => { if (!hasFiles(e)) return; e.preventDefault(); e.dataTransfer.dropEffect = 'copy'; });
function endDrag() { dragDepth = 0; E.drop.classList.remove('show'); E.paste.classList.remove('over'); renderPasteBox(); }
addEventListener('dragleave', e => { if (!hasFiles(e)) return; if (--dragDepth <= 0) endDrag(); });
addEventListener('drop', e => { if (!hasFiles(e)) return; e.preventDefault(); endDrag(); addFiles(e.dataTransfer.files); });

function toggleHelp(show) {
  E.help.hidden = !show;
}
function helpRow(keys, what) { return `<div class="help-row"><span>${keys.map(kbd).join('')}</span><span>${esc(what)}</span></div>`; }
E.helpCard.innerHTML =
  `<div class="help-col"><h3>Agent Screenshots</h3>` +
  helpRow(['←', '↑', '↓', '→'], 'Move') +
  helpRow(['gg', 'G'], 'First / last') +
  helpRow(['0', '$'], 'Start / end of the row') +
  helpRow(['{', '}'], 'Previous / next worktree') +
  helpRow(['↵'], 'Zoom in (or click)') +
  helpRow(['esc'], 'Clear search, worktree, project') +
  helpRow(['/'], 'Search') +
  helpRow(['1', '–', '6'], '5m · 15m · 1h · 4h · Today · Any') +
  helpRow(['c', 'y'], 'Copy file path') +
  helpRow(['Del'], 'Delete') +
  `</div><div class="help-col"><h3>Zoom view</h3>` +
  helpRow(['←', '→'], 'Previous / next in the worktree') +
  helpRow(['↑', '↓', '{', '}'], 'Previous / next worktree') +
  helpRow(['Home', 'gg'], 'Newest in the worktree') +
  helpRow(['End', 'G'], 'Oldest in the worktree') +
  helpRow(['f'], 'Fit / actual size (or click)') +
  helpRow(['i'], 'Full description') +
  helpRow(['c', 'y'], 'Copy path or prompt') +
  helpRow(['esc'], 'Back to the grid') +
  `</div><div class="help-col"><h3>Screenshot Inbox</h3>` +
  helpRow([MOD, 'V'], 'Paste (or click the box)') +
  helpRow(['←', '↑', '↓', '→'], 'Move') +
  helpRow(['gg', 'G'], 'First / last') +
  helpRow(['0', '$'], 'Start / end of the row') +
  helpRow(['↵'], 'Open (or click)') +
  helpRow(['c', 'y'], 'Copy prompt') +
  helpRow(['n'], 'Edit note') +
  helpRow(['Del'], 'Delete') +
  `</div><div class="help-col"><h3>Plans</h3>` +
  helpRow(['←', '↑', '↓', '→'], 'Move') +
  helpRow(['↵'], 'Review the plan (or click)') +
  helpRow(['/'], 'Search') +
  helpRow(['1', '–', '6'], '5m · 15m · 1h · 4h · Today · Any') +
  helpRow(['esc'], 'Clear search, worktree, project') +
  `</div><div class="help-col"><h3>Feedback</h3>` +
  helpRow(['←', '↑', '↓', '→'], 'Move') +
  helpRow(['gg', 'G'], 'First / last') +
  helpRow(['0', '$'], 'Start / end of the row') +
  helpRow(['↵'], 'Open (or click)') +
  helpRow(['i'], 'Zoom view: every pin and reply') +
  helpRow(['c', 'y'], 'Copy prompt') +
  helpRow(['Del'], 'Delete') +
  helpRow(['/'], 'Search') +
  helpRow(['1', '–', '6'], '5m · 15m · 1h · 4h · Today · Any') +
  helpRow(['esc'], 'Clear search, worktree, project') +
  `</div><div class="help-col"><h3>Whiteboard</h3>` +
  helpRow(['←', '↑', '↓', '→'], 'Move') +
  helpRow(['↵'], 'Open the report in a new tab (or click)') +
  helpRow(['/'], 'Search') +
  helpRow(['1', '–', '6'], '5m · 15m · 1h · 4h · Today · Any') +
  helpRow(['esc'], 'Clear search, branch, project') +
  `</div><div class="help-foot"><span>${kbd('Tab')}&nbsp; Next tab</span><span>${kbd('?')}&nbsp; This help</span><span>${kbd('esc')}&nbsp; Close</span></div>`;

/* --------------------------------------------------------------- boot */

renderPasteBox();
if (BOOT.whiteboards) $('wb-dir').textContent = BOOT.whiteboards;
// The first render rewrites the hash, so read the link the page was opened with first.
const openedWith = location.hash;
apply(BOOT.items, false);
if (!fromHash(openedWith)) setTab(S.tab);
requestAnimationFrame(() => requestAnimationFrame(() => document.body.classList.remove('boot')));

setInterval(poll, 2500);
setInterval(tickTimes, 30000);
setInterval(renderLive, 1000);
renderLive();
document.addEventListener('visibilitychange', () => {
  if (document.hidden) return;
  for (const f of BARS) f.cutoff = computeCutoff(f);
  refreshAgent(); renderFeedback(); renderWhiteboard(); renderPlans(); tickTimes(); poll();
});
addEventListener('hashchange', () => fromHash());
