'use strict';
const BOOT = window.__PLAN__ || {plan: null};
const $ = id => document.getElementById(id);
const W = {'X-Screenshot-Inbox': '1', 'Content-Type': 'application/json'};
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const norm = s => String(s || '').replace(/\s+/g, ' ').trim().toLowerCase();
const hm = iso => { const d = new Date(iso); return isNaN(d) ? '' : d.toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'}); };
const store = {
  get(k, d) { try { const v = localStorage.getItem('si.plan.' + k); return v === null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { if (v === null) localStorage.removeItem('si.plan.' + k); else localStorage.setItem('si.plan.' + k, JSON.stringify(v)); } catch {} },
};
function hue(key) {
  let h = 2166136261;
  for (let i = 0; i < key.length; i++) h = Math.imul(h ^ key.charCodeAt(i), 16777619);
  return (110 + (h >>> 0) % 280) % 360;
}
let toastTimer = 0;
function toast(html, ms = 2600) {
  $('toast').innerHTML = html; $('toast').classList.add('show');
  clearTimeout(toastTimer); toastTimer = setTimeout(() => $('toast').classList.remove('show'), ms);
}
async function copyText(text) {
  try { await navigator.clipboard.writeText(text); return true; } catch {}
  const ta = document.createElement('textarea'); ta.value = text; ta.style.cssText = 'position:fixed;opacity:0';
  document.body.append(ta); ta.select(); let ok = false; try { ok = document.execCommand('copy'); } catch {} ta.remove(); return ok;
}

/* ------------------------------------------------------------ markdown */

// Enough markdown for plans: headings, paragraphs, lists (nested by
// indent), task boxes, fenced code, quotes, rules, pipe tables, and inline
// code, bold, italic, strike and http(s) links. Everything is escaped first.
function inline(t) {
  return String(t ?? '').split(/(`[^`]+`)/).map((part, i) => {
    if (i % 2) return '<code>' + esc(part.slice(1, -1)) + '</code>';
    return esc(part)
      .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, (m, txt, url) => `<a href="${url}" target="_blank" rel="noopener noreferrer">${txt}</a>`)
      .replace(/\*\*(?=\S)(.+?\S)\*\*/g, '<strong>$1</strong>')
      .replace(/~~(?=\S)(.+?\S)~~/g, '<del>$1</del>')
      .replace(/(^|[^\w*])\*(?=\S)([^*]+?\S)\*(?!\w)/g, '$1<em>$2</em>')
      .replace(/(^|[^\w])_(?=\S)([^_]+?\S)_(?!\w)/g, '$1<em>$2</em>');
  }).join('');
}
const LIST = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/;
const BLOCK = /^\s{0,3}(#{1,6}\s|```|>|(\s*[-*_]){3,}\s*$|\|)/;
function md(src) {
  const lines = src.replace(/\r\n?/g, '\n').split('\n'), out = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i++; continue; }
    let m;
    if ((m = line.match(/^\s{0,3}```(.*)$/))) {
      const body = []; i++;
      while (i < lines.length && !/^\s{0,3}```\s*$/.test(lines[i])) body.push(lines[i++]);
      i++; out.push('<pre><code>' + esc(body.join('\n')) + '</code></pre>'); continue;
    }
    if ((m = line.match(/^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/))) { out.push(`<h${m[1].length}>${inline(m[2])}</h${m[1].length}>`); i++; continue; }
    if (/^\s{0,3}([-*_])(\s*\1){2,}\s*$/.test(line)) { out.push('<hr>'); i++; continue; }
    if (/^\s{0,3}>/.test(line)) {
      const body = [];
      while (i < lines.length && /^\s{0,3}>/.test(lines[i])) body.push(lines[i++].replace(/^\s{0,3}>\s?/, ''));
      out.push('<blockquote>' + md(body.join('\n')) + '</blockquote>'); continue;
    }
    if (/^\s*\|/.test(line) && i + 1 < lines.length && /^\s*\|?\s*:?-{2,}/.test(lines[i + 1])) {
      const cells = l => l.trim().replace(/^\||\|$/g, '').split('|').map(c => inline(c.trim()));
      const head = cells(line); i += 2; const rows = [];
      while (i < lines.length && /^\s*\|/.test(lines[i])) rows.push(cells(lines[i++]));
      out.push('<table><thead><tr>' + head.map(c => `<th>${c}</th>`).join('') + '</tr></thead><tbody>'
        + rows.map(r => '<tr>' + r.map(c => `<td>${c}</td>`).join('') + '</tr>').join('') + '</tbody></table>');
      continue;
    }
    if (LIST.test(line)) { const r = list(lines, i); out.push(r.html); i = r.end; continue; }
    const para = [];
    while (i < lines.length && lines[i].trim() && !BLOCK.test(lines[i]) && !LIST.test(lines[i])) para.push(lines[i++].trim());
    out.push('<p>' + inline(para.join(' ')) + '</p>');
  }
  return out.join('\n');
}
function list(lines, start) {
  const first = lines[start].match(LIST), indent = first[1].length, ordered = /\d/.test(first[2]);
  const items = []; let i = start;
  while (i < lines.length) {
    const m = lines[i].match(LIST);
    if (m && m[1].length === indent) { items.push({text: [m[3]], sub: []}); i++; continue; }
    if (m && m[1].length > indent && items.length) { const r = list(lines, i); items[items.length - 1].sub.push(r.html); i = r.end; continue; }
    if (lines[i].trim() && !m && /^\s+/.test(lines[i]) && items.length && !BLOCK.test(lines[i].trim())) { items[items.length - 1].text.push(lines[i].trim()); i++; continue; }
    if (!lines[i].trim() && i + 1 < lines.length && (lines[i + 1].match(LIST) || [, ''])[1].length >= indent && LIST.test(lines[i + 1])) { i++; continue; }
    break;
  }
  const li = it => {
    let t = it.text.join(' '), box = '';
    const cb = t.match(/^\[([ xX])\]\s+(.*)$/);
    if (cb) { box = `<span class="cb">${cb[1] === ' ' ? '☐' : '☑'}</span>`; t = cb[2]; }
    return `<li>${box}${inline(t)}${it.sub.join('')}</li>`;
  };
  const tag = ordered ? 'ol' : 'ul';
  return {html: `<${tag}>` + items.map(li).join('') + `</${tag}>`, end: i};
}

/* ---------------------------------------------------------------- diff */

function lcsOps(a, b) {
  const n = a.length, m = b.length;
  if (n * m > 4e6) return [...a.map(x => ['-', x]), ...b.map(y => ['+', y])];
  const w = m + 1, t = new Uint32Array((n + 1) * w);
  for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--)
    t[i * w + j] = a[i] === b[j] ? t[(i + 1) * w + j + 1] + 1 : Math.max(t[(i + 1) * w + j], t[i * w + j + 1]);
  const ops = []; let i = 0, j = 0;
  while (i < n && j < m) {
    if (a[i] === b[j]) { ops.push(['=', a[i]]); i++; j++; }
    else if (t[(i + 1) * w + j] >= t[i * w + j + 1]) ops.push(['-', a[i++]]);
    else ops.push(['+', b[j++]]);
  }
  while (i < n) ops.push(['-', a[i++]]);
  while (j < m) ops.push(['+', b[j++]]);
  return ops;
}
const words = s => s.match(/\s+|[^\s]+/g) || [];
function similar(a, b) {
  const x = a.split(/\s+/).filter(Boolean), y = b.split(/\s+/).filter(Boolean);
  if (!x.length || !y.length) return 0;
  return 2 * lcsOps(x, y).filter(o => o[0] === '=').length / (x.length + y.length);
}
function wordDiff(a, b) {
  return lcsOps(words(a), words(b)).map(([op, w]) => op === '=' ? esc(w) : op === '-' ? `<del>${esc(w)}</del>` : `<ins>${esc(w)}</ins>`).join('');
}
// Lines of the older and newer text: unchanged runs fold down to two lines
// of context, and a removed line followed by an added one shows word changes.
function diffHtml(oldText, newText) {
  const ops = lcsOps(oldText.split('\n'), newText.split('\n')), rows = [];
  let add = 0, del = 0;
  for (let k = 0; k < ops.length;) {
    if (ops[k][0] === '=') { rows.push(['same', esc(ops[k][1])]); k++; continue; }
    const dels = [], adds = [];
    while (k < ops.length && ops[k][0] !== '=') (ops[k][0] === '-' ? dels : adds).push(ops[k++][1]);
    del += dels.length; add += adds.length;
    // A removed line pairs with a later added line only when they share most
    // words (a renumbered step, an edited sentence); the rest stand alone.
    let j = 0;
    for (const d of dels) {
      let k = j;
      while (k < adds.length && similar(d, adds[k]) < 0.5) k++;
      if (k === adds.length) { rows.push(['del', esc(d)]); continue; }
      for (const a of adds.slice(j, k)) rows.push(['add', esc(a)]);
      rows.push(['mod', wordDiff(d, adds[k])]); j = k + 1;
    }
    for (const a of adds.slice(j)) rows.push(['add', esc(a)]);
  }
  const keep = rows.map(() => false);
  rows.forEach((r, k) => { if (r[0] !== 'same') for (let d = -2; d <= 2; d++) if (rows[k + d]) keep[k + d] = true; });
  const out = []; let skipped = 0;
  rows.forEach((r, k) => {
    if (keep[k]) { if (skipped) out.push(`<div class="dgap">⋯ ${skipped} unchanged line${skipped === 1 ? '' : 's'}</div>`); skipped = 0; out.push(`<div class="dl ${r[0]}"><span>${r[1] || ' '}</span></div>`); }
    else skipped++;
  });
  if (skipped) out.push(`<div class="dgap">⋯ ${skipped} unchanged line${skipped === 1 ? '' : 's'}</div>`);
  return {html: out.join(''), add, del};
}

/* --------------------------------------------------------------- state */

let P = BOOT.plan;
const S = {v: P ? P.v : 1, view: 'doc', draft: [], kind: 'comment', range: null, anchor: null, sending: false,
  tab: ['glance', 'deep', 'text'].includes(store.get('tab', 'glance')) ? store.get('tab', 'glance') : 'glance', side: store.get('side', true) !== false};
const latest = () => P.versions.length;
const reviewOf = v => [...P.reviews].reverse().find(r => r.v === v) || null;
const editable = () => S.v === latest() && !reviewOf(S.v) && S.view === 'doc';
const draftKey = () => `${P.label}.${P.id}.v${latest()}`;
function loadDraft() { const d = store.get(draftKey(), null); S.draft = Array.isArray(d && d.notes) ? d.notes : []; return d || {}; }
function saveDraft() {
  const overall = $('overall') ? $('overall').value : '';
  store.set(draftKey(), S.draft.length || overall.trim() ? {notes: S.draft, overall} : null);
}
const KIND = {comment: 'Comment', remove: 'Remove', answer: 'Answer', general: 'Whole plan'};
const SOURCE = {file: 'file', message: 'message', 'plan-mode': 'plan mode'};

/* ------------------------------------------------------------- render */

function renderTop() {
  document.title = `${P.label} · ${P.title}`;
  $('lbl').textContent = P.label;
  $('ptitle').textContent = P.title;
  $('vers').innerHTML = P.versions.map(v => `<button data-v="${v.v}" aria-pressed="${v.v === S.v}">v${v.v}</button>`).join('');
  const src = $('srcb');
  src.className = 'srcb' + (P.source === 'plan-mode' ? ' pm' : '');
  src.innerHTML = `<b>${esc(SOURCE[P.source] || P.source)}</b>${esc(P.source === 'plan-mode' ? 'ExitPlanMode' : P.source_name)}`;
  src.title = P.source === 'file' ? P.source_name : '';
  const wt = P.project + (P.worktree ? ' / ' + P.worktree : '');
  $('wpill').textContent = wt; $('wpill').style.setProperty('--h', hue(P.project + '/' + (P.worktree || ''))); $('wpill').title = P.toplevel;
  const who = P.agent === 'claude' ? 'Claude' : P.agent || 'The agent';
  const st = P.status, state = $('state');
  state.className = 'state' + (st === 'approved' ? ' ok' : st === 'changes' ? ' no' : '');
  $('state-t').textContent = st === 'approved' ? `Approved v${latest()}`
    : st === 'changes' ? `Changes requested on v${latest()} · ${who} is revising`
    : P.hook ? `${who} is waiting in plan mode · your decision is its answer`
    : `Waiting for your review · your notes go back to ${who} as a new turn`;
}
function renderDoc() {
  const ver = P.versions[S.v - 1], doc = $('doc'), bar = $('dbar');
  const prev = S.v > 1 ? P.versions[S.v - 2] : null, pic = showsPic();
  document.body.dataset.view = pic ? S.tab : 'text';
  $('vis').hidden = !pic; doc.hidden = pic;
  $('twarn').innerHTML = !pic && ver.has_block && ver.warnings && ver.warnings.length ? warnBanner(ver).replace('class="pwarn"', 'class="pwarn txt"') : '';
  let badge = '';
  if (prev) {
    const d = diffHtml(prev.text, ver.text);
    badge = `<button class="dbadge" id="dtoggle" aria-pressed="${!pic && S.view === 'diff'}">since v${S.v - 1} <b>+${d.add}</b> <s>−${d.del}</s></button>`;
    if (S.view === 'diff' && !pic) { doc.className = 'diff'; doc.innerHTML = d.html; }
  }
  bar.style.maxWidth = pic ? '1080px' : '';
  bar.innerHTML = `<span>v${S.v} · ${esc(hm(ver.at))}${S.v !== latest() ? ' · an older version' : ''}</span><span class="sp"></span>`
    + (editable() ? `<span>${pic ? 'Click a node, a pin or a question to leave a note' : 'Select text to comment on it or remove it'}</span>` : '') + badge;
  if (pic) { if (CSS.highlights) CSS.highlights.clear(); renderPic(); return; }
  if (!(prev && S.view === 'diff')) {
    doc.className = 'md' + (editable() ? ' editable' : '');
    doc.innerHTML = md(ver.text);
    addAnswers(doc);
  }
  paint();
}
// Items listed under a heading that names questions get an answer box.
function questionItems(root) {
  const out = [];
  let inQ = false;
  for (const el of root.children) {
    if (/^H[1-6]$/.test(el.tagName)) inQ = /question/i.test(el.textContent);
    else if (inQ && (el.tagName === 'UL' || el.tagName === 'OL')) for (const li of el.children) out.push(li);
  }
  return out;
}
function addAnswers(root) {
  const review = reviewOf(S.v), notes = editable() ? S.draft : review ? review.notes : [];
  for (const li of questionItems(root)) {
    const q = norm(li.textContent), mine = notes.find(n => n.kind === 'answer' && norm(n.quote) === q);
    const box = document.createElement('div');
    if (editable()) {
      box.className = 'qans';
      box.innerHTML = `<span class="qn">Answer</span><input type="text" placeholder="Your answer…" aria-label="Your answer">`;
      const input = box.querySelector('input');
      input.value = mine ? mine.text : '';
      input.dataset.q = li.textContent.trim();
      input.addEventListener('input', () => setAnswer(input.dataset.q, input.value));
    } else if (mine) {
      box.className = 'qans ro'; box.innerHTML = `<span class="qn">Answer</span><span>${esc(mine.text)}</span>`;
    } else continue;
    li.append(box);
  }
}
function setAnswer(question, text, anchor) {
  const q = norm(question), i = S.draft.findIndex(n => n.kind === 'answer' && norm(n.quote) === q);
  if (!text.trim()) { if (i >= 0) S.draft.splice(i, 1); }
  else if (i >= 0) { S.draft[i].text = text; if (anchor) S.draft[i].anchor = anchor; }
  else S.draft.push({kind: 'answer', quote: question, text, ...(anchor ? {anchor} : {})});
  saveDraft(); renderSide();
}

// Highlights: the text a note marks, found again by its characters with the
// whitespace taken out, so a quote across elements still lands.
function rangeOf(root, quote) {
  const key = String(quote || '').replace(/\s+/g, '');
  if (!key) return null;
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {acceptNode: n => n.parentElement.closest('.qans') ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT});
  let flat = '', map = [];
  for (let n; (n = walker.nextNode());) for (let o = 0; o < n.data.length; o++) if (!/\s/.test(n.data[o])) { flat += n.data[o]; map.push([n, o]); }
  const at = flat.indexOf(key);
  if (at < 0) return null;
  const r = document.createRange(), [sn, so] = map[at], [en, eo] = map[at + key.length - 1];
  r.setStart(sn, so); r.setEnd(en, eo + 1);
  return r;
}
function paint() {
  if (!window.CSS || !CSS.highlights) return;
  CSS.highlights.clear();
  if (S.view === 'diff' && S.v > 1) return;
  const review = reviewOf(S.v), notes = editable() ? S.draft : review ? review.notes : [];
  const sets = {comment: [], remove: []};
  for (const n of notes) if (sets[n.kind]) { const r = rangeOf($('doc'), n.quote); if (r) sets[n.kind].push(r); }
  for (const k in sets) if (sets[k].length) CSS.highlights.set('pn-' + k, new Highlight(...sets[k]));
  if (S.range) CSS.highlights.set('pn-sel', new Highlight(S.range));
}

// Where a note on the picture sits, in words.
function anchorHtml(a) {
  if (!a) return '';
  if (a.type === 'node') return `<div class="where">on node <b>${esc(a.label || a.id)}</b> · ${esc(a.diagram === 'before' ? 'Today' : a.diagram === 'after' ? 'After this plan' : 'step ' + String(a.diagram).slice(5))}</div>`;
  if (a.type === 'pin') return `<div class="where">on pin <b>${esc(a.label || a.pin)}</b></div>`;
  return '<div class="where">on its question card</div>';
}
function noteHtml(n, i, opts = {}) {
  const at = n.anchor && n.anchor.type !== 'question';
  return `<div class="note" data-i="${i}" data-quote="${esc(n.quote)}"${n.anchor ? ` data-anchor="${esc(JSON.stringify(n.anchor))}"` : ''}><div class="h"><span class="n ${n.kind}">${opts.num ?? i + 1}</span><span class="k ${n.kind}">${KIND[n.kind]}</span>`
    + (opts.remove ? `<button class="x" data-del="${i}" title="Delete this note" aria-label="Delete note ${i + 1}">×</button>` : '') + '</div>'
    + anchorHtml(n.anchor) + (n.quote && !at ? `<div class="q">“${esc(n.quote)}”</div>` : '') + (n.text ? `<div class="t">${esc(n.text)}</div>` : '') + (opts.res || '') + '</div>';
}
// An earlier note against the text now shown: deterministic, from the text alone.
function checkNote(n, text) {
  if (n.kind === 'general') return '';
  const there = text.includes(norm(n.quote));
  if (n.kind === 'remove') return there ? '<div class="res chk">● Still there. Check it.</div>' : '<div class="res ok">✓ Removed</div>';
  if (n.kind === 'answer') return there ? '<div class="res chk">● The question is still in the plan</div>' : '<div class="res ok">✓ The question changed</div>';
  return there ? '<div class="res chk">● The text you marked is unchanged. Check it.</div>' : `<div class="res ok">✓ The text you marked changed</div>`;
}
function renderSide() {
  const v = S.v, review = reviewOf(v), box = $('notes');
  let h = '';
  if (v === latest() && !review) {
    h += `<h3>Your notes <span>${S.draft.length ? S.draft.length + ' on v' + v : ''}</span></h3>`;
    h += S.draft.length ? S.draft.map((n, i) => noteHtml(n, i, {remove: true})).join('')
      : showsPic() ? '<p class="hint">Click a node or a pin to comment on it or mark it for removal, and answer the questions on their cards. The Text tab takes notes on the text. A note on the whole plan goes below.</p>'
      : '<p class="hint">Select text in the plan to comment on it or mark it for removal. Answer open questions in their boxes. A note on the whole plan goes below.</p>';
  } else if (review) {
    h += `<h3>${review.decision === 'approved' ? 'Approved' : 'Changes requested'} on v${v} <span>${esc(hm(review.at))}</span></h3>`;
    h += review.notes.length ? review.notes.map((n, i) => noteHtml(n, i)).join('') : '<p class="hint">No notes.</p>';
  }
  const before = v > 1 ? reviewOf(v - 1) : null, ck = earlierChecks();
  if (before && ck) {
    const checks = ck.res, ok = ck.ok, chk = ck.chk;
    h += `<h3 style="margin-top:10px">Your notes on v${v - 1} <span>${before.notes.length}</span></h3>`
      + `<div class="sum">${ok ? `<span class="ok">${ok} changed in v${v}</span>` : ''}${chk ? `<span class="chk">${chk} to check</span>` : ''}</div>`
      + before.notes.map((n, i) => noteHtml(n, 'p' + i, {res: checks[i], num: i + 1})).join('');
  }
  box.innerHTML = h;
  renderDecide();
  renderSideToggle();
  if (showsPic()) markNotes();
}
// The notes panel can be hidden to give the picture the whole width; the
// button keeps the note count in view while it is, and says when the newest
// version waits for a decision, since Approve lives in the panel.
function renderSideToggle() {
  const review = reviewOf(S.v), n = S.v === latest() && !review ? S.draft.length : review ? review.notes.length : 0;
  const waits = !S.side && !reviewOf(latest());
  document.body.classList.toggle('noside', !S.side);
  $('sidet').setAttribute('aria-pressed', String(S.side));
  $('sidet').innerHTML = `Notes${n ? `<b>${n}</b>` : ''}${waits ? ' · decide' : ''}`;
}
function setSide(on) {
  S.side = on; store.set('side', on); closePop(); renderSideToggle();
  if (showsPic()) renderDoc();  // redraw the diagrams at the new width
}
function renderDecide() {
  const v = latest(), review = reviewOf(v), d = $('decide');
  const who = P.agent === 'claude' ? 'Claude' : P.agent || 'the agent';
  const gate = `<button class="gate${P.gate ? ' on' : ''}" id="gate" aria-pressed="${P.gate}"><span class="sw"><i></i></span><span><b>Hold edits until I approve</b><br>${P.gate ? `Edit and Write in ${esc(P.worktree || 'this checkout')} are refused while ${P.label} waits` : 'Off. Turn it on to refuse edits until you approve (needs the plan-guard hook)'}</span></button>`;
  if (review) {
    d.innerHTML = review.decision === 'approved'
      ? `<div class="done ok"><b>Approved v${v} · ${esc(hm(review.at))}</b>${P.hook ? `${esc(who)} leaves plan mode and goes ahead.` : `${esc(who)} goes ahead once the approval reaches it as a new turn.`}</div>`
      : `<div class="done no"><b>Changes requested on v${v}</b>Waiting for ${esc(who)} to publish v${v + 1}. It shows up here.</div>${P.gate ? gate : ''}`;
    return;
  }
  if (S.v !== v) { d.innerHTML = `<button class="btn line" data-v="${v}">Review v${v}, the newest</button>`; return; }
  const draft = store.get(draftKey(), {}) || {};
  const n = S.draft.length + (draft.overall && draft.overall.trim() ? 1 : 0);
  const way = P.hook ? `as the answer to ExitPlanMode` : `to ${esc(who)} as a new turn`;
  d.innerHTML = gate + `<textarea id="overall" placeholder="Note on the whole plan…" aria-label="Note on the whole plan"></textarea>`
    + `<div class="row"><button class="btn line" id="approve">Approve</button><button class="btn warn" id="changes"${n ? '' : ' disabled'}>Request changes</button></div>`
    + `<div class="dhint" id="dhint">${n ? `Sends ${n} note${n === 1 ? '' : 's'} ${way}` : 'Request changes needs a note'}</div>`;
  $('overall').value = draft.overall || '';
}

/* -------------------------------------------------------- notes, popover */

function selectionInDoc() {
  const sel = getSelection();
  if (!editable() || !sel.rangeCount || sel.isCollapsed) return null;
  const r = sel.getRangeAt(0);
  if (!$('doc').contains(r.commonAncestorContainer) || r.commonAncestorContainer.parentElement?.closest('.qans')) return null;
  const text = sel.toString().replace(/\s+/g, ' ').trim();
  return text ? {range: r.cloneRange(), text} : null;
}
function openPop(sel) {
  S.range = sel.range; S.quote = sel.text; S.anchor = null; setKind('comment');
  $('pinfo').innerHTML = ''; $('pop').classList.remove('ro');
  const rect = sel.range.getBoundingClientRect(), wrap = $('docw').getBoundingClientRect(), pop = $('pop');
  pop.hidden = false;
  const left = Math.min(Math.max(8, rect.left - wrap.left), wrap.width - pop.offsetWidth - 16);
  pop.style.left = left + 'px';
  pop.style.top = (rect.bottom - wrap.top + $('docw').scrollTop + 8) + 'px';
  $('pquote').textContent = '“' + sel.text + '”';
  $('ptext').value = ''; $('ptext').focus({preventScroll: true});
  getSelection().removeAllRanges(); paint();
}
function closePop() { $('pop').hidden = true; S.range = null; S.anchor = null; $$('#vis .pl-node.sel').forEach(x => x.classList.remove('sel')); paint(); }
function setKind(k) {
  S.kind = k;
  $('pk-comment').setAttribute('aria-pressed', String(k === 'comment'));
  $('pk-remove').setAttribute('aria-pressed', String(k === 'remove'));
  $('ptext').placeholder = k === 'remove' ? 'Why remove it? (optional)' : 'What should change?';
}
function savePop() {
  const text = $('ptext').value.trim();
  if (S.kind === 'comment' && !text) { $('ptext').focus(); return; }
  const onPin = S.anchor && S.anchor.type === 'pin';
  S.draft.push({kind: S.kind, quote: S.quote, text, ...(S.anchor ? {anchor: S.anchor} : {})});
  saveDraft(); closePop(); renderSide(); paint();
  if (onPin && showsPic()) renderPic();
}

/* ------------------------------------------------------------ decide */

async function decide(decision) {
  if (S.sending) return;
  const overall = $('overall') ? $('overall').value.trim() : '';
  const notes = [...S.draft.map(n => ({kind: n.kind, quote: n.quote, text: n.text, ...(n.anchor ? {anchor: n.anchor} : {})}))];
  if (overall) notes.push({kind: 'general', quote: '', text: overall});
  if (decision === 'changes' && !notes.length) return;
  S.sending = true;
  try {
    const r = await fetch(`/api/plans/${P.label}/decide`, {method: 'POST', headers: W, body: JSON.stringify({v: latest(), decision, notes})});
    const out = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(out.error || r.statusText);
    store.set(draftKey(), null); S.draft = [];
    const who = P.agent === 'claude' ? 'Claude' : P.agent || 'the agent';
    const d = out.delivery;
    if (out.via === 'hook' && !d) toast(decision === 'approved' ? `Approved · ${esc(who)} leaves plan mode` : `Sent your notes as the answer to ExitPlanMode`);
    else if (d && d.sent) toast(`${decision === 'approved' ? 'Approved' : 'Sent your notes'} · handed to the agent in <b>${esc(d.worktree)}</b>`);
    else { await copyText(out.prompt); toast(`Saved · the prompt is copied: paste it to the agent${d ? ' (' + esc(d.reason) + ')' : ''}`, 5000); }
    await refresh(true);
  } catch (e) { toast('Could not send: ' + esc(e.message), 4000); }
  finally { S.sending = false; }
}
async function setGate(on) {
  try {
    const r = await fetch(`/api/plans/${P.label}/gate`, {method: 'POST', headers: W, body: JSON.stringify({gate: on})});
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || r.statusText);
    P.gate = on; renderDecide();
    toast(on ? `Edits held until you approve ${P.label}` : `Edits are no longer held for ${P.label}`);
  } catch (e) { toast('Could not change it: ' + esc(e.message)); }
}

/* ------------------------------------------------------------- picture */

// A plan whose markdown ends in a ```whiteboard block gets a picture, drawn
// here: 30 s (the goal, the before/after diagrams with the top pins, up to
// three open questions as cards) and Deep (every pin, one chapter per step).
// The server parses and checks the block. Mermaid loads only for such a plan,
// from the pinned file the whiteboard report uses.
const MERMAID = ['https://cdn.jsdelivr.net/npm/mermaid@11.17.2/dist/mermaid.min.js', 'sha384-EOXBFmc3gx5mb+vn0vPvvGqACToJD24hhacX5Yx+8NUUQrHIle/Qi5Bg9o3zKwW2'];
const MAX_Q30 = 3, SVGNS = 'http://www.w3.org/2000/svg';
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
let mermaidP = null, PIC = null, picGen = 0;
function loadMermaid() {
  if (window.mermaid) return Promise.resolve(window.mermaid);
  if (!mermaidP) mermaidP = new Promise((ok, no) => {
    const s = document.createElement('script');
    s.src = MERMAID[0]; s.integrity = MERMAID[1]; s.crossOrigin = 'anonymous';
    s.onload = () => ok(window.mermaid); s.onerror = () => { mermaidP = null; no(new Error('Mermaid did not load from cdn.jsdelivr.net')); };
    document.head.append(s);
  });
  return mermaidP;
}
const verOf = v => P.versions[v - 1];
const hasPic = () => !!verOf(S.v).spec;
const showsPic = () => hasPic() && S.tab !== 'text';
const pinKey = p => String(p.id || p.label || '');
const RANKS = {low: 1, medium: 2, high: 3};

function pinsOf(spec) {
  const out = [];
  if (!spec) return out;
  const arch = spec.architecture || {};
  for (const k of ['before', 'after']) for (const p of (arch[k] && arch[k].pins) || []) if (p && typeof p === 'object') out.push({...p, at: k});
  (spec.steps || []).forEach((s, i) => {
    if (!s || typeof s !== 'object') return;
    const at = 'step:' + (s.id || i + 1);
    for (const p of (s.diagram && s.diagram.pins) || []) if (p && typeof p === 'object') out.push({...p, at});
    for (const p of s.pins || []) if (p && typeof p === 'object') out.push({...p, at, loose: true});
  });
  return out;
}
// Pin numbers stay put from one version to the next: Q1, Q2… for questions, 1, 2… for the rest.
function pinBadges() {
  const b = {}; let n = 0, q = 0;
  for (let v = 1; v <= S.v; v++) for (const p of pinsOf(verOf(v).spec)) { const k = pinKey(p); if (!(k in b)) b[k] = p.kind === 'question' ? 'Q' + (++q) : String(++n); }
  return b;
}
const pinRev = p => (PIC && PIC.diff && PIC.diff.pins && PIC.diff.pins[pinKey(p)]) || '';
const pinClass = p => p.kind === 'question' ? 'pc-question' : pinRev(p) === 'answered' || p.kind === 'decision' ? 'pc-decision' : 'pc-' + (RANKS[p.level] ? p.level : 'medium');
const pinKind = p => p.kind === 'risk' ? `${RANKS[p.level] ? p.level : 'medium'} risk` : p.kind === 'question' ? 'open question'
  : `decision${p.basis === 'documented' || pinRev(p) === 'answered' ? ' · your answer' : p.basis ? ' · ' + p.basis : ''}`;
const pinBadge = p => `<span class="pn ${pinClass(p)}${p.kind === 'decision' ? ' sq' : ''}" data-pin="${esc(pinKey(p))}" title="${esc(p.label || '')}">${esc(PIC.B[pinKey(p)] || '?')}</span>`;
const revTag = p => { const r = pinRev(p); return r ? `<span class="rtag">v${S.v}: ${esc(r)}</span>` : ''; };

// Node ids and labels in a Mermaid source; the server's mermaid_nodes, ported.
const MWORDS = new Set('flowchart graph td tb bt lr rl subgraph end classdef class style click linkstyle direction statediagram statediagram-v2 state note as of left right over sequencediagram participant actor alt else opt loop par and rect critical break autonumber activate deactivate'.split(' '));
const FLOW_NODE = /(?<![\w-])([A-Za-z_][\w-]*)\s*(?:\(\[|\[\[|\[\(|\(\(|\{\{|\[|\(|\{|>)\s*"?([^"\])}\n|]*?)"?\s*(?:\]\)|\]\]|\)\]|\)\)|\}\}|\]|\)|\})/g;
function mermaidNodes(src) {
  src = String(src || '');
  const head = (src.trim().split('\n')[0].trim().split(/\s+/)[0] || '').toLowerCase(), out = new Map();
  if (head === 'sequencediagram') {
    for (const m of src.matchAll(/^\s*(?:participant|actor)\s+([\w-]+)(?:\s+as\s+(.+?))?\s*$/gm)) out.set(m[1], (m[2] || m[1]).trim());
    return out;
  }
  if (head.startsWith('statediagram')) {
    for (const m of src.matchAll(/^\s*state\s+"([^"]+)"\s+as\s+([\w-]+)/gm)) out.set(m[2], m[1]);
    for (const m of src.matchAll(/^\s*(\[\*\]|[\w-]+)\s*-->\s*(\[\*\]|[\w-]+)/gm)) for (const s of [m[1], m[2]]) if (s !== '[*]' && !out.has(s)) out.set(s, s);
    return out;
  }
  const body = (src.includes('\n') ? src.slice(src.indexOf('\n') + 1) : '').replace(/\|[^|\n]*\|/g, ' ').replace(/-[-.]\s+[^-\n>]+?\s+-?[-.]+>/g, ' --> ');
  for (const m of body.matchAll(FLOW_NODE)) if (!MWORDS.has(m[1].toLowerCase()) && !out.has(m[1])) out.set(m[1], m[2].trim() || m[1]);
  for (let line of body.split('\n')) {
    line = line.split('%%')[0].replace(/:::[\w-]+/g, '').trim();
    if (!line || /^(classdef|class|style|click|linkstyle|subgraph|direction)\b/i.test(line)) continue;
    for (const m of line.replace(FLOW_NODE, '$1').matchAll(/(?<![\w"[({>-])([A-Za-z_][\w-]*)(?![\w[({>"-])/g))
      if (!MWORDS.has(m[1].toLowerCase()) && !out.has(m[1])) out.set(m[1], m[1]);
  }
  return out;
}
const findNode = (nodes, ref) => { const k = norm(ref); for (const [id, label] of nodes) if (k === id.toLowerCase() || k === norm(label)) return id; return null; };
const byNode = (map, nodes, id) => { if (!map || typeof map !== 'object') return undefined; for (const k of Object.keys(map)) if (findNode(nodes, k) === id) return map[k]; return undefined; };
const nodeClass = (src, id) => ((String(src).match(new RegExp(`(?<![\\w-])${id.replace(/[-]/g, '\\-')}(?:\\s*[\\[({>]+[^\\])}\\n]*[\\])}]+)?:::([\\w-]+)`)) || [])[1] || '');

function diagramsOf(spec) {
  const out = [], arch = spec.architecture || {};
  for (const k of ['before', 'after']) if (arch[k] && typeof arch[k] === 'object') out.push([k, arch[k]]);
  (spec.steps || []).forEach((s, i) => { if (s && s.diagram && typeof s.diagram === 'object') out.push(['step:' + (s.id || i + 1), s.diagram]); });
  return out;
}
const diagramTitle = (key, d) => (d && d.title) || (key === 'before' ? 'Today' : key === 'after' ? 'After this plan' : 'How it works');
const refLink = ref => {
  const r = String(ref || '').trim(), isNew = r.startsWith('+'), [file, sym = ''] = r.replace(/^\+/, '').split('::');
  const path = file.replace(/:L?\d+(?:-\d+)?$/, ''), name = sym.replace(/:L?\d+(?:-\d+)?$/, '');
  const at = (r.match(/:L?(\d+)(?:-\d+)?$/) || [])[1] || (name && (verOf(S.v).lines || {})[`${path}::${name}`]) || '';
  return {path, name, isNew, line: at ? +at : 0, text: path + (at ? ':' + at : '')};
};
// The plan's Open questions, as the Text tab lists them: what a question pin's `ask` counts.
function openQuestions(text) { const tmp = document.createElement('div'); tmp.innerHTML = md(text); return questionItems(tmp).map(li => li.textContent.trim()); }
function sectionText(text, heading) {
  const lines = text.split('\n'), k = norm(heading);
  const at = lines.findIndex(l => { const m = l.match(/^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/); return m && norm(m[2]) === k; });
  if (at < 0) return '';
  const level = lines[at].trim().match(/^#+/)[0].length, out = [];
  for (const l of lines.slice(at + 1)) { const m = l.match(/^\s{0,3}(#{1,6})\s/); if (m && m[1].length <= level) break; out.push(l); }
  return out.join('\n').trim();
}
const visibleNotes = () => editable() ? S.draft : (reviewOf(S.v) || {notes: []}).notes;

function renderPic() {
  const ver = verOf(S.v), spec = ver.spec, gen = ++picGen;
  PIC = {spec, diff: ver.diff, prev: S.v > 1 ? verOf(S.v - 1).spec : null, dg: [], gen};
  PIC.B = pinBadges();
  const pins = pinsOf(spec), questions = pins.filter(p => p.kind === 'question' || pinRev(p) === 'answered');
  const archPins = pins.filter(p => p.at === 'before' || p.at === 'after');
  const top = archPins.filter(p => p.top && p.kind !== 'question' && pinRev(p) !== 'answered').slice(0, 2);
  PIC.shown30 = new Set([...top, ...questions.slice(0, MAX_Q30)].map(pinKey));
  PIC.oq = openQuestions(ver.text);
  const steps = (spec.steps || []).filter(s => s && typeof s === 'object'), fp = ver.footprint || [];
  const more = pins.filter(p => !PIC.shown30.has(pinKey(p))).length;
  let h = warnBanner(ver);
  h += `<div class="pcard strip"><span class="call">${S.v > 1 ? 'Review v' + S.v : 'Your review'}</span><p class="goal">${inline(spec.goal || P.title)}</p>
    <div class="tally">${questions.length ? `${questions.map(pinBadge).join(' ')}<span class="qn">${questions.every(p => pinRev(p) === 'answered') ? 'answered' : `${questions.filter(p => p.kind === 'question').length} question${questions.length === 1 ? '' : 's'} for you`}</span><span class="sep"></span>` : ''}
      ${top.length ? `${top.map(pinBadge).join(' ')}<span>top risk${top.length > 1 ? 's' : ''}</span>` : ''}${more ? `<button class="rchip" data-tab="deep">+${more} pin${more === 1 ? '' : 's'} in Deep</button>` : ''}<span class="sep"></span>
      <span>${steps.length ? `${steps.length} step${steps.length === 1 ? '' : 's'} · ` : ''}${fp.length} file${fp.length === 1 ? '' : 's'}${fp.filter(f => f.change === 'added').length ? `, ${fp.filter(f => f.change === 'added').length} new` : ''}</span></div></div>`;
  if (PIC.diff && PIC.prev) h += revStrip(pins);
  const arch = spec.architecture || {};
  const archList = key => archPins.filter(p => p.at === key && p.kind !== 'question' && pinRev(p) !== 'answered');
  h += `<div class="arch${arch.before ? '' : ' one'}">${arch.before ? dgCard('before', arch.before, {list: archList('before')}) : ''}${dgCard('after', arch.after, {tag: 'v' + S.v, list: archList('after')})}</div>`;
  h += `<div class="pcards">${top.map(riskCard).join('')}${questions.slice(0, MAX_Q30).map(qCard).join('')}</div>`;
  if (questions.length > MAX_Q30) h += `<div class="pcards" data-tier="deep">${questions.slice(MAX_Q30).map(qCard).join('')}</div>`;
  if (fp.length) h += footprint(fp);
  if (S.tab === 'glance' && steps.length) h += `<div class="next"><span><b>Deep</b> adds ${steps.length} step${steps.length === 1 ? '' : 's'}${more ? ` and ${more} more pin${more === 1 ? '' : 's'}` : ''}</span><button data-tab="deep">Open Deep →</button></div>`;
  if (S.tab === 'deep' && steps.length) h += `<div class="steps"><h4>Steps</h4>${steps.map((s, i) => stepHtml(s, i, steps.length, pins)).join('')}</div>`;
  $('vis').innerHTML = h;
  drawPic(gen);
}
function warnBanner(ver) {
  const w = ver.warnings || [];
  if (!w.length) return '';
  return `<details class="pwarn"><summary>${ver.spec ? `The picture has ${w.length} problem${w.length === 1 ? '' : 's'}; it is drawn as far as it goes` : 'The whiteboard block could not be drawn; this is the text'}</summary><ul>${w.map(x => `<li>${esc(x)}</li>`).join('')}</ul></details>`;
}
function revStrip(pins) {
  const t = {a: 0, d: 0, c: 0}, redrawn = [];
  for (const [key, r] of Object.entries(PIC.diff.diagrams || {})) {
    t.a += (r.added || []).length; t.d += (r.removed || []).length; t.c += (r.changed || []).length;
    if (key.startsWith('step:') && (r.redrawn || r.new)) redrawn.push(key.slice(5));
  }
  const answered = pins.filter(p => pinRev(p) === 'answered'), other = pins.filter(p => pinRev(p) && pinRev(p) !== 'answered');
  const td = diffHtml(verOf(S.v - 1).text, verOf(S.v).text), ck = earlierChecks();
  return `<div class="revs"><b>Since v${S.v - 1}</b><span class="rchip">nodes <span class="a">+${t.a}</span> <span class="d">−${t.d}</span> <span class="c">~${t.c}</span></span>
    ${answered.length ? `<span class="rchip">${answered.map(p => esc(PIC.B[pinKey(p)])).join(' ')} answered</span>` : ''}
    ${other.map(p => `<span class="rchip">pin ${esc(PIC.B[pinKey(p)])} ${esc(pinRev(p))}</span>`).join('')}
    ${redrawn.length ? `<span class="rchip">step${redrawn.length > 1 ? 's' : ''} ${redrawn.map(esc).join(', ')} redrawn</span>` : ''}
    <button class="rchip" id="totext">text <span class="a">+${td.add}</span> <span class="d">−${td.del}</span></button>
    ${ck ? `<span class="rchip ${ck.chk ? 'chk' : 'ok'}" style="margin-left:auto">${ck.chk ? '● ' : '✓ '}${ck.ok} of ${ck.n} notes addressed</span>` : ''}</div>`;
}
function pinList(pins) {
  if (!pins.length) return '';
  return `<ul class="plist" data-tier="deep">${pins.map(p => `<li class="${pinClass(p)}" data-pin="${esc(pinKey(p))}">${pinBadge(p)}
    <div><b>${inline(p.label || '')}</b><span class="k">${esc(pinKind(p))}</span> <span class="t">${inline(p.text || '')}</span>${revTag(p)}${noteMark('pin', pinKey(p))}</div></li>`).join('')}</ul>`;
}
const noteMark = (type, key) => visibleNotes().map((n, i) => n.anchor && n.anchor.type === type && n.anchor.pin === key ? `<span class="mine">✎${i + 1}</span>` : '').join('');
function riskCard(p) {
  return `<div class="pcard qc ${pinClass(p)}" data-pin="${esc(pinKey(p))}"><div class="qh">${pinBadge(p)}<b>${inline(p.label || '')}</b></div>
    <div class="on"><span class="k" style="margin:0">${esc(pinKind(p))}</span>${p.node ? ` on <code>${esc(p.node)}</code>` : ''}</div><div class="body">${inline(p.text || '')}${revTag(p)}${noteMark('pin', pinKey(p))}</div></div>`;
}
const questionQuote = p => (Number.isInteger(p.ask) && PIC.oq[p.ask - 1]) || p.label || '';
// A question's options as {label, description, rec}, the recommended one first.
function questionOptions(p) {
  const opts = (Array.isArray(p.options) ? p.options : []).map(o => typeof o === 'string' ? {label: o} : o && typeof o === 'object' ? {label: String(o.label || ''), description: String(o.description || '')} : {label: ''})
    .filter(o => o.label.trim()).map(o => ({...o, rec: !!p.recommended && norm(o.label) === norm(p.recommended)}));
  return [...opts.filter(o => o.rec), ...opts.filter(o => !o.rec)];
}
function qCard(p) {
  const key = pinKey(p), tier = PIC.shown30.has(key) ? '' : ' data-tier="deep"';
  if (pinRev(p) === 'answered') {
    const was = pinsOf(PIC.prev).find(x => pinKey(x) === key) || {};
    return `<div class="pcard qc done"${tier} data-pin="${esc(key)}"><div class="qh">${pinBadge(p)}<b>${inline(p.label || '')}</b></div>
      <div class="on">was: ${esc(was.label || '')}</div><div class="body">${inline(p.text || '')}${revTag(p)}</div></div>`;
  }
  const quote = questionQuote(p), mine = visibleNotes().find(n => n.kind === 'answer' && norm(n.quote) === norm(quote));
  const opts = questionOptions(p).map(o => `<button class="opt${o.rec ? ' rec' : ''}" data-opt="${esc(o.label)}" aria-pressed="${!!mine && norm(mine.text).startsWith(norm(o.label))}"${editable() ? '' : ' disabled'}><span class="r"></span>
    <span><span class="l">${inline(o.label)}${o.rec ? '<span class="rec-tag">Recommended</span>' : ''}</span>${o.description ? `<span class="d">${inline(o.description)}</span>` : ''}</span></button>`).join('');
  const box = editable() ? `<input type="text" data-q="${esc(key)}" placeholder="${opts ? 'Or answer in your own words…' : 'Your answer…'}" aria-label="Your answer to ${esc(PIC.B[key])}" value="${esc(mine ? mine.text : '')}">`
    : mine ? `<div class="ans"><span>Your answer:</span> ${esc(mine.text)}</div>` : '';
  return `<div class="pcard qc pc-question"${tier} data-pin="${esc(key)}"><div class="qh">${pinBadge(p)}<b>${inline(p.label || '')}</b></div>
    <div class="on">${p.node ? `on <code>${esc(p.node)}</code> in the picture` : 'open question'}</div>${opts ? `<div class="opts">${opts}</div>` : ''}${box}</div>`;
}
// Legend entries filter the footprint: fpOff holds the roles (and 'new') turned
// off. Hidden files leave the row, and the rest widen to fill it.
const fpOff = new Set();
const fpShown = f => !fpOff.has(f.role) && !(f.change === 'added' && fpOff.has('new'));
function toggleFpFilter(k, solo) {
  const roles = ['logic', 'tests', 'docs'];
  if (!k) fpOff.clear();
  else if (solo && roles.includes(k)) {
    const already = !fpOff.has(k) && roles.every(r => r === k || fpOff.has(r));
    for (const r of roles) if (already || r === k) fpOff.delete(r); else fpOff.add(r);
  } else if (fpOff.has(k)) fpOff.delete(k); else fpOff.add(k);
  const card = document.querySelector('#vis .fp');
  if (card) card.outerHTML = footprint(verOf(S.v).footprint || []);
}
function footprint(fp) {
  const chip = (k, sw, label) => { const off = fpOff.has(k);
    return `<button class="chip${off ? ' off' : ''}" data-fpf="${k}" aria-pressed="${!off}" title="${off ? 'Show' : 'Hide'} these files${k === 'new' ? '' : ' · ⌥-click to show only these'}"><i class="lsw ${sw}"></i>${label}</button>`; };
  return `<div class="pcard fp" style="margin-top:12px"><div class="fh"><b>Footprint</b><span class="hint">files the plan touches, sized by how many steps touch each</span>
    <span class="legend">${chip('logic', 'r-logic', 'logic')}${chip('tests', 'r-tests', 'tests')}${chip('docs', 'r-docs', 'docs')}${chip('new', 'new', 'new file')}${fpOff.size ? '<button class="reset" data-fpf="">Show all</button>' : ''}</span></div>
    <div class="fmap">${fp.some(fpShown) ? '' : '<div class="empty">No files match these filters</div>'}${fp.filter(fpShown).map(f => `<div class="tf r-${esc(f.role)}${f.change === 'added' ? ' new' : ''}" style="--w:${Math.max(1, f.steps)}" title="${esc(f.path)} · ${f.steps} step${f.steps === 1 ? '' : 's'}" data-copy="${esc(f.path)}"><span>${esc(f.path.split('/').pop())}</span>
      <small>${f.change === 'added' ? '<em>new</em> · ' : f.change === 'removed' ? 'removed · ' : ''}${f.steps} step${f.steps === 1 ? '' : 's'}</small></div>`).join('')}</div></div>`;
}
function stepHtml(s, i, n, pins) {
  const key = 'step:' + (s.id || i + 1), listed = (s.pins || []).filter(x => typeof x === 'string');
  const own = pins.filter(p => (p.at === key || (listed.includes(pinKey(p)) && p.at !== key)) && p.kind !== 'question' && pinRev(p) !== 'answered');
  const risk = RANKS[s.risk] ? s.risk : '';
  const touch = (s.touches || []).map(r => { const l = refLink(r), ch = l.isNew ? 'added' : 'changed';
    return `<li><button class="${ch}" data-copy="${esc(l.text)}" title="Copy ${esc(l.text)}"><small>${l.isNew ? 'new' : 'changes'}</small>${esc(l.path.split('/').pop())}${l.name ? ' · ' + esc(l.name) : ''}${l.line ? ':' + l.line : ''}</button></li>`; }).join('');
  let body;
  if (s.diagram && typeof s.diagram === 'object') body = dgCard(key, s.diagram, {caption: s.caption, list: own});
  else {
    const text = s.section ? sectionText(verOf(S.v).text, s.section) : '';
    body = `<div class="pcard">${text || s.caption ? `<div class="stext md">${text ? md(text) : `<p>${inline(s.caption)}</p>`}</div>` : ''}${own.length ? pinList(own) : ''}</div>`;
  }
  return `<section class="step" id="st-${esc(s.id || i + 1)}"><div class="eye">Step ${i + 1} of ${n}${risk ? ` <span class="rb pc-${risk}">${risk} risk</span>` : ''}${s.section ? `<a data-section="${esc(s.section)}">§ ${esc(s.section)}</a>` : ''}</div>
    <h3>${inline(s.title || s.section || 'Step ' + (i + 1))}</h3>${body}${touch ? `<ul class="touch"><li class="lead">Touches</li>${touch}</ul>` : ''}</section>`;
}
function dgCard(key, d, o = {}) {
  const n = PIC.dg.length; PIC.dg.push({key, d});
  const status = /:::(added|changed|removed)\b/.test(String(d.mermaid || ''));
  const r = PIC.diff && PIC.diff.diagrams && PIC.diff.diagrams[key], rev = r && ((r.added || []).length + (r.removed || []).length + (r.changed || []).length);
  const legend = status || rev ? `<div class="legend">${status ? '<span><i class="lsw st-added"></i>new</span><span><i class="lsw st-changed"></i>changed</span><span><i class="lsw st-removed"></i>removed</span>' : ''}${rev ? `<span class="rv"><i>v${S.v}</i>changed since v${S.v - 1}</span><span class="rv"><i class="gone">v${S.v - 1}</i>dropped in v${S.v}</span>` : ''}</div>` : '';
  return `<div class="pcard dg" data-n="${n}"><header>${esc(diagramTitle(key, d))}${o.tag ? `<span class="tag">${esc(o.tag)}</span>` : ''}${editable() ? '<span class="hint">click a node to comment</span>' : ''}<button class="enl" data-enlarge="${n}" title="The whole diagram at full size">Enlarge</button></header>
    <div class="canvas" id="pdg-${n}"><span class="wait">Drawing…</span></div>${legend}${o.caption ? `<div class="caption">${inline(o.caption)}</div>` : ''}${o.list ? pinList(o.list) : ''}</div>`;
}
// Nodes the new version dropped come back as ghosts, with their old edges dotted.
function withGhosts(key, d) {
  const r = PIC.diff && PIC.diff.diagrams && PIC.diff.diagrams[key], prev = PIC.prev && diagramsOf(PIC.prev).find(([k]) => k === key);
  const src = String(d.mermaid || '');
  if (!r || !prev || !(r.removed || []).length || !/^\s*(flowchart|graph)\b/.test(src)) return src;
  const extra = [];
  for (const {id} of r.removed) {
    const ghost = 'ghost_' + id, re = new RegExp(`(?<![\\w-])${id}(?![\\w-])`);
    for (const line of String(prev[1].mermaid).split('\n').slice(1)) {
      if (!re.test(line) || !/-->|-\.->/.test(line)) continue;
      extra.push(line.replace(/-\.->|-->/g, '-.-').replace(/\|[^|]*\|/g, '').replace(/:::[\w-]+/g, '')
        .replace(new RegExp(`(?<![\\w-])${id}(?![\\w-])(\\s*\\["[^"]*"\\]|\\s*\\[[^\\]]*\\])?`), (m, shape) => `${ghost}${shape || ''}:::gone`));
    }
  }
  return src + '\n' + extra.join('\n');
}
function nodeGroups(svg, label) {
  const k = norm(label), gs = [];
  for (const e of svg.querySelectorAll('text, tspan, span, p, div')) {
    if ((e.children.length && e.tagName !== 'text') || norm(e.textContent) !== k) continue;
    const g = e.closest('g.node') || e.closest('g');
    if (g && !gs.includes(g)) gs.push(g);
  }
  return gs;
}
function mark(g, cls, html) { const m = document.createElementNS(SVGNS, 'g'); m.setAttribute('class', cls); m.innerHTML = html; g.appendChild(m); return m; }
const svgScale = svg => { const vb = svg.viewBox.baseVal, w = svg.getBoundingClientRect().width; return vb && vb.width && w ? Math.max(1, vb.width / w) : 1; };
function fitViewBox(svg) {  // from the whiteboard template: keep corner marks inside the picture
  const vb = svg.viewBox.baseVal; if (!vb || !vb.width) return;
  const bb = svg.getBBox(), pad = 6;
  const x0 = Math.min(vb.x, bb.x - pad), y0 = Math.min(vb.y, bb.y - pad);
  const x1 = Math.max(vb.x + vb.width, bb.x + bb.width + pad), y1 = Math.max(vb.y + vb.height, bb.y + bb.height + pad);
  svg.setAttribute('viewBox', `${x0} ${y0} ${x1 - x0} ${y1 - y0}`);
  if (svg.style.maxWidth) svg.style.maxWidth = `${x1 - x0}px`;
}
function attach(svg, key, d) {
  const nodes = mermaidNodes(d.mermaid), k = svgScale(svg);
  for (const [id, label] of nodes) nodeGroups(svg, label).forEach((g, i) => { g.classList.add('pl-node'); g.dataset.node = key + '|' + id; if (i) g.dataset.dup = '1'; });
  const pins = pinsOf(PIC.spec).filter(p => p.at === key && !p.loose && p.node);
  const on = {};
  for (const p of pins) { const id = findNode(nodes, p.node); if (id) (on[id] ||= []).push(p); }
  for (const [id, list] of Object.entries(on)) {
    const g = svg.querySelector(`.pl-node[data-node="${CSS.escape(key + '|' + id)}"]:not([data-dup])`); if (!g) continue;
    const bb = g.getBBox(); let x = bb.x + bb.width - 2;
    for (const p of list) {
      const label = PIC.B[pinKey(p)] || '?', w = (label.length > 1 ? 28 : 23) * Math.min(k, 1.6), cy = bb.y + 1, r = w / 2;
      const shape = p.kind === 'decision' || pinRev(p) === 'answered' ? `<rect x="${x - r}" y="${cy - r * .92}" width="${w}" height="${r * 1.84}" rx="5"/>`
        : label.length > 1 ? `<rect x="${x - r}" y="${cy - r * .8}" width="${w}" height="${r * 1.6}" rx="${r * .8}"/>` : `<circle cx="${x}" cy="${cy}" r="${r}"/>`;
      const m = mark(g, `pinmark ${pinClass(p)}`, shape + `<text x="${x}" y="${cy}" text-anchor="middle" dominant-baseline="central" style="font-size:${12 * Math.min(k, 1.6)}px">${esc(label)}</text>`);
      m.dataset.pin = pinKey(p); if (!PIC.shown30.has(pinKey(p))) m.dataset.tier = 'deep';
      x -= w + 3;
    }
  }
  const r = PIC.diff && PIC.diff.diagrams && PIC.diff.diagrams[key];
  if (r) {
    const tag = (label, kind) => {
      const g = nodeGroups(svg, label)[0]; if (!g) return;
      const bb = g.getBBox(), t = `${kind === 'removed' ? 'dropped' : kind === 'added' ? 'new' : 'changed'} in v${S.v}`;
      const fs = 10.5 * k, h = fs * 1.6, w = t.length * fs * .58 + fs, x = bb.x + 2, y = bb.y - h * .6;
      mark(g, 'revmark' + (kind === 'removed' ? ' gone' : ''), `<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="4"/><text x="${x + w / 2}" y="${y + h / 2}" text-anchor="middle" dominant-baseline="central" style="font-size:${fs}px">${t}</text>`);
      if (kind === 'added') g.classList.add('revnew');
    };
    (r.added || []).forEach(l => tag(l, 'added')); (r.changed || []).forEach(l => tag(l, 'changed')); (r.removed || []).forEach(x => tag(x.label, 'removed'));
  }
  fitViewBox(svg);
}
// Mermaid fits a diagram to its panel by shrinking it, labels and all. Below
// MIN_SCALE the labels get hard to read (Mermaid draws them at 16px), so at 30 s a
// top-down flowchart that is too tall is tried left to right, and whatever
// is still too big is drawn at MIN_SCALE in a panel that scrolls. Enlarge
// shows any diagram at full size.
const MIN_SCALE = 0.8;
const drawnScale = svg => { const vb = svg.viewBox.baseVal, r = svg.getBoundingClientRect(); return vb && vb.width && r.width ? Math.min(r.width / vb.width, r.height / vb.height) : 1; };
async function drawReadable(mm, el, id, src, flip) {
  el.classList.remove('wide');
  el.innerHTML = (await mm.render(id, src)).svg;
  const svg = el.querySelector('svg'), k = drawnScale(svg);
  const cap = parseFloat(getComputedStyle(svg).maxHeight), TD = /^(\s*(?:flowchart|graph))\s+(TD|TB)\b/i;
  if (flip && k < MIN_SCALE && cap && svg.getBoundingClientRect().height >= cap - 1 && TD.test(src)) {
    const first = el.innerHTML;
    el.innerHTML = (await mm.render(id + '-lr', src.replace(TD, '$1 LR'))).svg;
    if (drawnScale(el.querySelector('svg')) <= k) el.innerHTML = first;
  }
  return el.querySelector('svg');
}
// Draw at scale k exactly; the panel scrolls if that is bigger than it.
function drawAt(el, svg, k) {
  const vb = svg.viewBox.baseVal;
  svg.removeAttribute('width');
  Object.assign(svg.style, {width: vb.width * k + 'px', height: vb.height * k + 'px', maxWidth: 'none', maxHeight: 'none'});
  el.classList.add('wide');
}
// Below MIN_SCALE, draw at MIN_SCALE and let the panel scroll.
function keepReadable(el, svg) { if (drawnScale(svg) < MIN_SCALE) drawAt(el, svg, MIN_SCALE); }
// Today and After are read side by side, so they share one scale: the
// largest at which both fit, but not below ARCH_MIN.
const ARCH_MIN = 0.7;
function sameScale(pair) {
  const k = Math.min(1, ...pair.map(([, svg]) => drawnScale(svg)));
  for (const [el, svg] of pair) drawAt(el, svg, Math.max(ARCH_MIN, k));
}
// Today and After share the row by the width each needs, within 35-65%.
function shareArch() {
  const ws = ['before', 'after'].map(k => { const i = PIC.dg.findIndex(x => x.key === k), svg = i >= 0 && $('pdg-' + i) && $('pdg-' + i).querySelector('svg'); return svg ? svg.viewBox.baseVal.width : 0; });
  const arch = $('vis').querySelector('.arch');
  if (!arch || !ws[0] || !ws[1]) return;
  const f = Math.min(.65, Math.max(.35, ws[0] / (ws[0] + ws[1])));
  arch.style.gridTemplateColumns = `minmax(0, ${f}fr) minmax(0, ${1 - f}fr)`;
}
// The Plans tab shows each plan's After diagram on its card. The tab
// doesn't load Mermaid, so this page draws it once per version and saves a
// PNG. Its labels are plain SVG text: a canvas drawn from HTML labels
// (foreignObject) can't be exported. The grey and the status colours read
// on the tab's light and dark backgrounds alike.
const THUMB_H = 300, THUMB_W = 1000;  // pixels; the card shows it 150px tall
const thumbsTried = new Set();
async function saveThumb(mm) {
  const ver = verOf(S.v), after = ver.spec && ver.spec.architecture && ver.spec.architecture.after;
  if (!after || ver.thumb || thumbsTried.has(S.v)) return;
  thumbsTried.add(S.v);
  const box = document.createElement('div');
  box.style.cssText = 'position:fixed;left:-10000px;top:0;width:2000px';
  document.body.append(box);
  try {
    const grey = '#8a8a84';
    mm.initialize({startOnLoad: false, securityLevel: 'strict', theme: 'base', htmlLabels: false, fontFamily: 'system-ui, sans-serif',
      flowchart: {htmlLabels: false, useMaxWidth: false}, sequence: {useMaxWidth: false},
      themeVariables: {background: 'transparent', primaryColor: grey + '22', primaryBorderColor: grey, primaryTextColor: grey, secondaryColor: grey + '22',
        tertiaryColor: grey + '11', lineColor: grey, textColor: grey, edgeLabelBackground: 'transparent', fontSize: '16px'}});
    let src = String(after.mermaid || '');
    if (/^\s*(flowchart|graph)\b/.test(src)) src += '\n  classDef added fill:#2f9e5a33,stroke:#2f9e5a,stroke-width:2px\n  classDef changed fill:#d4880f33,stroke:#d4880f,stroke-width:2px\n  classDef removed fill:#d6453a22,stroke:#d6453a,stroke-dasharray:4 3';
    box.innerHTML = (await mm.render(`pthumb-${S.v}-${Date.now()}`, src)).svg;
    const svg = box.querySelector('svg'), vb = svg.viewBox.baseVal;
    const k = Math.min(THUMB_H / vb.height, THUMB_W / vb.width), w = Math.max(1, Math.round(vb.width * k)), h = Math.max(1, Math.round(vb.height * k));
    svg.removeAttribute('style'); svg.setAttribute('width', w); svg.setAttribute('height', h);
    const img = new Image();
    img.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(new XMLSerializer().serializeToString(svg));
    await img.decode();
    const canvas = document.createElement('canvas'); canvas.width = w; canvas.height = h;
    canvas.getContext('2d').drawImage(img, 0, 0, w, h);
    const png = await new Promise(ok => canvas.toBlob(ok, 'image/png'));
    const r = await fetch(`/api/plans/${P.label}/thumb?v=${S.v}`, {method: 'POST', headers: {...W, 'Content-Type': 'image/png'}, body: png});
    if (r.ok) ver.thumb = true;
  } catch {
    // No thumbnail: the card keeps its text.
  } finally { box.remove(); }
}
function enlarge(n) {
  const svg = $('pdg-' + n) && $('pdg-' + n).querySelector('svg'); if (!svg) return;
  let box = $('enlarge');
  if (!box) { box = document.createElement('div'); box.id = 'enlarge'; box.hidden = true; document.body.append(box);
    box.addEventListener('click', e => { if (e.target.closest('[data-close]')) box.hidden = true; }); }
  const copy = svg.cloneNode(true), vb = svg.viewBox.baseVal;
  copy.removeAttribute('style'); copy.setAttribute('width', vb.width); copy.setAttribute('height', vb.height);
  const legend = svg.closest('.dg').querySelector('.legend');
  box.innerHTML = `<header><span>${esc(diagramTitle(PIC.dg[n].key, PIC.dg[n].d))}</span>${legend ? legend.outerHTML : ''}<button data-close>Close <kbd>esc</kbd></button></header>`;
  box.append(copy); box.hidden = false;
}
function markNotes() {
  if (!PIC) return;
  $$('#vis .notemark').forEach(m => m.remove());
  visibleNotes().forEach((n, i) => {
    const a = n.anchor; if (!a || a.type !== 'node') return;
    const g = $('vis').querySelector(`.pl-node[data-node="${CSS.escape(a.diagram + '|' + a.id)}"]:not([data-dup])`); if (!g) return;
    const bb = g.getBBox(), cx = bb.x + bb.width - 4, cy = bb.y + bb.height, s = svgScale(g.ownerSVGElement);
    mark(g, 'notemark', `<circle cx="${cx}" cy="${cy}" r="${9 * Math.min(s, 1.6)}"/><text x="${cx}" y="${cy}" text-anchor="middle" dominant-baseline="central" style="font-size:${10 * Math.min(s, 1.6)}px">✎${i + 1}</text>`);
  });
}
async function drawPic(gen) {
  let mm;
  try { mm = await loadMermaid(); }
  catch (e) { for (const c of $$('#vis .canvas')) c.innerHTML = `<div class="err">${esc(e.message)}. The cards, pins and notes still work; the diagrams need it.</div>`; return; }
  if (gen !== picGen) return;
  mm.initialize({startOnLoad: false, securityLevel: 'strict', theme: matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'neutral',
    fontFamily: getComputedStyle(document.body).fontFamily, sequence: {useMaxWidth: true}, flowchart: {useMaxWidth: true, htmlLabels: true}});
  const drawn = [];
  for (let i = 0; i < PIC.dg.length; i++) {
    const {key, d} = PIC.dg[i], el = $('pdg-' + i);
    if (!el) continue;
    try {
      // Only 30 s is short of height; Deep lets a tall diagram stay tall.
      const svg = await drawReadable(mm, el, `pmmd-${gen}-${i}`, withGhosts(key, d), S.tab === 'glance' && (key === 'before' || key === 'after'));
      if (gen !== picGen) return;
      drawn.push([el, svg, key, d]);
    } catch (e) {
      if (gen !== picGen) return;
      el.innerHTML = `<div class="err">This diagram did not draw: ${esc(String(e.message || e).split('\n')[0])}</div>`;
      document.getElementById('dpmmd-' + gen + '-' + i)?.remove();
    }
  }
  shareArch();
  const pair = drawn.filter(x => x[2] === 'before' || x[2] === 'after');
  if (pair.length === 2) sameScale(pair);
  for (const [el, svg, key, d] of drawn) { if (!pair.includes(drawn.find(x => x[0] === el)) || pair.length !== 2) keepReadable(el, svg); attach(svg, key, d); }
  markNotes();
  saveThumb(mm);
}

// Notes on the picture: on a node, a pin or a question. The quote is what the
// note is about in words (a node's label, a pin's label, the question), so
// the agent reads it as it reads a note on the text; the anchor says where.
function placePop(rect) {
  const pop = $('pop'), wrap = $('docw').getBoundingClientRect();
  pop.hidden = false;
  pop.style.left = Math.min(Math.max(8, rect.left - wrap.left), wrap.width - pop.offsetWidth - 16) + 'px';
  pop.style.top = (rect.bottom - wrap.top + $('docw').scrollTop + 8) + 'px';
}
function openPicPop(info, quote, anchor, rect) {
  S.range = null; S.quote = quote; S.anchor = anchor; setKind('comment');
  $('pinfo').innerHTML = info;
  $('pop').classList.toggle('ro', !editable());
  $('pquote').textContent = editable() ? 'Your note goes to the agent with the others' : '';
  $('ptext').value = '';
  placePop(rect);
  if (editable()) $('ptext').focus({preventScroll: true});
}
function openNodePop(g) {
  const [key, id] = g.dataset.node.split('|'), entry = PIC.dg.find(x => x.key === key); if (!entry) return;
  const d = entry.d, nodes = mermaidNodes(d.mermaid), label = nodes.get(id) || id, cls = nodeClass(d.mermaid, id);
  const pins = pinsOf(PIC.spec).filter(p => p.at === key && p.node && findNode(nodes, p.node) === id);
  const refs = [].concat(byNode(d.code, nodes, id) || []).map(refLink);
  const note = byNode(d.notes, nodes, id);
  $$('#vis .pl-node.sel').forEach(x => x.classList.remove('sel')); g.classList.add('sel');
  openPicPop(`<h5>${esc(label)}${['added', 'changed', 'removed'].includes(cls) ? `<span class="st ${cls}">${cls === 'added' ? 'new' : cls}</span>` : ''}</h5>
    <p>${esc(diagramTitle(key, d))}${note ? ' · ' + inline(String(note)) : ''}</p>
    ${pins.length ? `<ul class="plist">${pins.map(p => `<li class="${pinClass(p)}">${pinBadge(p)}<div><b>${inline(p.label || '')}</b><span class="k">${esc(pinKind(p))}</span></div></li>`).join('')}</ul>` : ''}
    ${refs.length ? `<div class="refs touch">${refs.map(l => `<button class="${l.isNew ? 'added' : 'changed'}" data-copy="${esc(l.text)}"><small>${l.isNew ? 'new' : 'code'}</small>${esc(l.text)}${l.name ? ' · ' + esc(l.name) : ''}</button>`).join('')}</div>` : ''}`,
    label, {type: 'node', diagram: key, id, label}, g.getBoundingClientRect());
}
function openPinPop(key, rect) {
  const p = pinsOf(PIC.spec).find(x => pinKey(x) === key); if (!p) return;
  if (p.kind === 'question') { const input = $('vis').querySelector(`input[data-q="${CSS.escape(key)}"]`); if (input) { input.scrollIntoView({block: 'center', behavior: 'smooth'}); input.focus({preventScroll: true}); return; } }
  openPicPop(`<h5>${pinBadge(p)} ${inline(p.label || '')}</h5><p><span class="k" style="color:var(--pc)">${esc(pinKind(p))}</span>${p.node ? ` · on ${esc(p.node)}` : ''}</p><p>${inline(p.text || '')}</p>`,
    p.label || key, {type: 'pin', pin: key, label: p.label || ''}, rect);
}
function answerQuestion(key, text) {
  const p = pinsOf(PIC.spec).find(x => pinKey(x) === key); if (!p) return;
  setAnswer(questionQuote(p), text, {type: 'question', pin: key, ...(Number.isInteger(p.ask) ? {ask: p.ask} : {}), label: p.label || ''});
  for (const b of $('vis').querySelectorAll(`.qc[data-pin="${CSS.escape(key)}"] [data-opt]`)) b.setAttribute('aria-pressed', String(!!text && norm(text).startsWith(norm(b.dataset.opt))));
}
function showAnchor(a) {
  const deep = a.type === 'node' ? a.diagram.startsWith('step:') : !PIC || !PIC.shown30.has(a.pin);
  const go = () => {
    const el = a.type === 'node' ? $('vis').querySelector(`.pl-node[data-node="${CSS.escape(a.diagram + '|' + a.id)}"]`) : $('vis').querySelector(`[data-pin="${CSS.escape(a.pin)}"]`);
    if (!el) return;
    el.scrollIntoView({block: 'center', behavior: 'smooth'});
    if (a.type === 'node') { el.classList.add('sel'); setTimeout(() => el.classList.remove('sel'), 1600); }
  };
  if (S.tab === 'text' || (deep && S.tab === 'glance')) { setTab(deep ? 'deep' : 'glance'); setTimeout(go, 700); } else go();
}
function setTab(t) {
  S.tab = t; store.set('tab', t); closePop(); renderTabs(); renderDoc();
}
function renderTabs() {
  const tabs = $('tabs'); tabs.hidden = !hasPic();
  tabs.innerHTML = [['glance', '30 s'], ['deep', 'Deep'], ['text', 'Text']].map(([k, l]) => `<button data-tab="${k}" aria-pressed="${S.tab === k}" title="${k === 'text' ? 'The plan as written' : k === 'deep' ? 'Every step and pin' : 'The goal, the picture, your questions'}">${l}</button>`).join('');
}

// An earlier note, checked against the picture now shown: by its anchor when
// it has one and both versions have a picture.
function checkAnchored(n) {
  const a = n.anchor, diff = verOf(S.v).diff;
  if (!a || !diff || !verOf(S.v).spec) return '';
  if (a.type === 'node') {
    const r = (diff.diagrams || {})[a.diagram] || {}, lab = norm(a.label);
    const gone = (r.removed || []).some(x => x.id === a.id || norm(x.label) === lab) || r.dropped;
    const changed = (r.changed || []).some(l => norm(l) === lab) || Object.values(r.renamed || {}).some(l => norm(l) === lab);
    if (n.kind === 'remove') return gone ? '<div class="res ok">✓ Removed from the picture</div>' : '<div class="res chk">● Still in the picture. Check it.</div>';
    return gone ? '<div class="res ok">✓ The node is gone from the picture</div>' : changed ? '<div class="res ok">✓ The node changed</div>' : '<div class="res chk">● The node is unchanged. Check it.</div>';
  }
  const r = (diff.pins || {})[a.pin];
  if (a.type === 'question' || n.kind === 'answer') return r === 'answered' ? '<div class="res ok">✓ Became a decision</div>' : r === 'dropped' ? '<div class="res ok">✓ The question is gone</div>' : '';
  if (n.kind === 'remove') return r === 'dropped' ? '<div class="res ok">✓ Pin removed</div>' : '<div class="res chk">● The pin is still there. Check it.</div>';
  return r ? `<div class="res ok">✓ The pin changed (${esc(r)})</div>` : '<div class="res chk">● The pin is unchanged. Check it.</div>';
}
function earlierChecks() {
  const before = S.v > 1 ? reviewOf(S.v - 1) : null;
  if (!before || !before.notes.length) return null;
  const tmp = document.createElement('div'); tmp.innerHTML = md(verOf(S.v).text);
  const text = norm(tmp.textContent), res = before.notes.map(n => checkAnchored(n) || checkNote(n, text));
  return {res, n: before.notes.length, ok: res.filter(c => c.includes('res ok')).length, chk: res.filter(c => c.includes('res chk')).length};
}

/* ------------------------------------------------------------- wiring */

function render() { renderTop(); renderTabs(); renderDoc(); renderSide(); }
async function refresh(force) {
  let next;
  try { const r = await fetch(`/api/plans/${P.label}`, {cache: 'no-store'}); if (!r.ok) return; next = await r.json(); } catch { return; }
  const newer = next.versions.length > P.versions.length, changed = force || newer || next.reviews.length !== P.reviews.length || next.gate !== P.gate || next.hook !== P.hook;
  if (!changed) return;
  const follow = S.v === P.versions.length;
  P = next;
  if (newer) { if (follow) { S.v = latest(); S.view = 'doc'; } loadDraft(); toast(`v${latest()} arrived`); }
  if ($('pop').hidden) render(); else { renderTop(); renderSide(); }
}

$('sidet').addEventListener('click', () => setSide(!S.side));
$('vers').addEventListener('click', e => { const b = e.target.closest('[data-v]'); if (!b) return; S.v = +b.dataset.v; S.view = 'doc'; closePop(); render(); });
$('dbar').addEventListener('click', e => {
  if (!e.target.closest('#dtoggle')) return;
  if (showsPic()) { S.view = 'diff'; setTab('text'); renderSide(); return; }
  S.view = S.view === 'diff' ? 'doc' : 'diff'; closePop(); renderDoc(); renderSide();
});
$('tabs').addEventListener('click', e => { const b = e.target.closest('button[data-tab]'); if (b) { S.view = 'doc'; setTab(b.dataset.tab); renderSide(); } });
$('vis').addEventListener('click', async e => {
  const t = e.target;
  const tab = t.closest('button[data-tab]'); if (tab) { setTab(tab.dataset.tab); return; }
  const enl = t.closest('[data-enlarge]'); if (enl) { enlarge(+enl.dataset.enlarge); return; }
  if (t.closest('#totext')) { S.view = 'diff'; setTab('text'); renderSide(); return; }
  const sec = t.closest('[data-section]');
  if (sec) { S.view = 'doc'; setTab('text'); const h = [...$('doc').querySelectorAll('h1,h2,h3,h4,h5,h6')].find(x => norm(x.textContent) === norm(sec.dataset.section)); if (h) h.scrollIntoView({block: 'start'}); return; }
  const fpf = t.closest('[data-fpf]'); if (fpf) { toggleFpFilter(fpf.dataset.fpf, e.altKey); return; }
  const copy = t.closest('[data-copy]');
  if (copy) { toast((await copyText(copy.dataset.copy)) ? `Copied <code>${esc(copy.dataset.copy)}</code>` : esc(copy.dataset.copy)); return; }
  const opt = t.closest('[data-opt]');
  if (opt) { if (!editable()) return; const card = opt.closest('[data-pin]'), input = card.querySelector('input'); input.value = opt.dataset.opt; answerQuestion(card.dataset.pin, input.value); input.focus(); return; }
  if (t.closest('input')) return;
  const node = t.closest('.pl-node');
  const pin = t.closest('[data-pin]');
  if (pin && (t.closest('.pinmark') || t.closest('.plist li') || t.closest('.qh') || t.closest('.pn'))) { openPinPop(pin.dataset.pin, pin.getBoundingClientRect()); return; }
  if (node && !node.dataset.node.includes('|ghost_')) { openNodePop(node); return; }
});
$('vis').addEventListener('input', e => { const q = e.target.dataset && e.target.dataset.q; if (q) answerQuestion(q, e.target.value); });
$('doc').addEventListener('mouseup', () => setTimeout(() => { const sel = selectionInDoc(); if (sel) openPop(sel); }, 0));
$('pk-comment').addEventListener('click', () => { setKind('comment'); $('ptext').focus(); });
$('pk-remove').addEventListener('click', () => { setKind('remove'); $('ptext').focus(); });
$('psave').addEventListener('click', savePop);
$('pcancel').addEventListener('click', closePop);
$('ptext').addEventListener('keydown', e => {
  if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); savePop(); }
  else if (e.key === 'Escape') { e.preventDefault(); closePop(); }
});
$('notes').addEventListener('click', e => {
  const del = e.target.closest('[data-del]');
  if (del) { S.draft.splice(+del.dataset.del, 1); saveDraft(); renderSide(); renderDoc(); return; }
  const n = e.target.closest('.note');
  if (n && n.dataset.anchor) { try { showAnchor(JSON.parse(n.dataset.anchor)); } catch {} return; }
  if (n && S.view === 'doc') { const r = rangeOf($('doc'), n.dataset.quote); if (r) { const top = r.getBoundingClientRect().top - $('docw').getBoundingClientRect().top; $('docw').scrollBy({top: top - 120, behavior: 'smooth'}); } }
});
$('decide').addEventListener('click', e => {
  if (e.target.closest('#approve')) decide('approved');
  else if (e.target.closest('#changes')) decide('changes');
  else if (e.target.closest('#gate')) setGate(!P.gate);
  else { const b = e.target.closest('[data-v]'); if (b) { S.v = +b.dataset.v; S.view = 'doc'; render(); } }
});
$('decide').addEventListener('input', e => {
  if (e.target.id !== 'overall') return;
  saveDraft();
  const n = S.draft.length + (e.target.value.trim() ? 1 : 0), b = $('changes');
  if (b) b.disabled = !n;
  const way = P.hook ? 'as the answer to ExitPlanMode' : `to ${P.agent === 'claude' ? 'Claude' : P.agent || 'the agent'} as a new turn`;
  $('dhint').textContent = n ? `Sends ${n} note${n === 1 ? '' : 's'} ${way}` : 'Request changes needs a note';
});
addEventListener('keydown', e => {
  if (e.key === 'Escape' && $('enlarge') && !$('enlarge').hidden) $('enlarge').hidden = true;
  else if (e.key === 'Escape' && !$('pop').hidden) closePop();
  else if (e.key === 'n' && !e.target.closest('input, textarea') && !e.metaKey && !e.ctrlKey) setSide(!S.side);
  else if (e.key === 'z' && hasPic() && !e.target.closest('input, textarea') && !e.metaKey && !e.ctrlKey) setTab(S.tab === 'glance' ? 'deep' : 'glance');
});

if (P) { loadDraft(); render(); setInterval(() => { if (!document.hidden) refresh(); }, 3000); }
else document.body.innerHTML = '<p style="padding:40px;color:var(--faint)">No such plan.</p>';
