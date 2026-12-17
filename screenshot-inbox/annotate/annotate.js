/* annotate.js: annotate a running web app and send the notes to Screenshot
 * Inbox, for a coding agent to act on.
 *
 * Served by `screenshot-inbox` at /annotate.js. The inbox-annotate Vite
 * plugin adds it to the app's page; a bookmarklet can add it to any page.
 *
 *   Alt+A        open or close the toolbar
 *   I B A P      inspect (pin an element), box, arrow, pen; again to stop
 *   Ctrl/⌘+Z     undo        Esc   close the note, then stop the tool
 *
 * Each pin records the element's source location: its data-src attribute
 * (stamped by the plugin), or else React's debug info on the element's fiber
 * (_debugSource in React 18, _debugStack in React 19, mapped back through
 * the module's source map). Send captures the viewport with the pins and
 * drawings on it (the tab itself through getDisplayMedia, or a DOM render
 * when that is blocked) and posts everything to the inbox as F1, F2...
 *
 * No dependencies. The DOM render loads modern-screenshot or html2canvas from
 * a CDN only when it is needed.
 */
(() => {
  'use strict';

  // A bookmarklet run a second time toggles the toolbar instead.
  if (window.__inboxAnnotate) { window.__inboxAnnotate.toggle(); return; }

  const SCRIPT = document.currentScript;
  const INBOX = SCRIPT && SCRIPT.src ? new URL(SCRIPT.src).origin : 'http://localhost:8877';
  const CTX = window.__INBOX_ANNOTATE__ || null;   // set by the Vite plugin
  const ATTR = (CTX && CTX.attr) || 'data-src';
  const WRITE = {'X-Screenshot-Inbox': '1'};
  const MAC = /Mac|iPhone|iPad/.test(navigator.platform);
  const LIBS = {
    'modern-screenshot': 'https://cdn.jsdelivr.net/npm/modern-screenshot@4/dist/index.mjs',
    html2canvas: 'https://cdn.jsdelivr.net/npm/html2canvas@1.4.1/dist/html2canvas.min.js',
  };
  const CAPTURES = [['auto', 'Auto: tab capture, else page render'], ['tab', 'Tab capture only'], ['dom', 'Page render only'], ['none', 'No screenshot']];
  // The unsent draft: one per tab and app (several apps can take turns on one
  // port), holding pins and drawings from every page. Before routes, it was
  // kept under the path the tab started on (LEGACY_DRAFT_KEY).
  const DRAFT_KEY = 'inbox-annotate:draft:v2:' + ((CTX && CTX.root) || '');
  const LEGACY_DRAFT_KEY = 'inbox-annotate:draft:' + location.pathname;
  const SENT_KEY = 'inbox-annotate:sent';

  const prefs = {
    get(k, d) { try { const v = localStorage.getItem('inbox-annotate:' + k); return v === null ? d : JSON.parse(v); } catch { return d; } },
    set(k, v) { try { localStorage.setItem('inbox-annotate:' + k, JSON.stringify(v)); } catch {} },
  };

  const S = {
    open: false,
    tool: null,          // 'inspect' | 'box' | 'arrow' | 'pen' | null (use the app)
    pins: [],            // see addPin
    shapes: [],          // {type, route, ...geometry in page px, target}
    note: '',            // the batch's overall note
    undo: [],            // ['pin' | 'shape', item]
    draft: null,         // the shape being drawn
    editing: null,       // the pin whose note is open
    hover: null,
    busy: false,
    menu: false,
    batches: [],         // what this origin sent before, with the agent's replies
    sent: {},            // batch id -> {pin n: status last seen}, for batches sent from this tab
    stream: null,        // the tab capture, kept while the toolbar is open
    showReplies: prefs.get('replies', true),
    capture: CAPTURES.some(c => c[0] === prefs.get('capture')) ? prefs.get('capture') : 'auto',
    fab: prefs.get('fab', true),
    deliver: prefs.get('deliver', true),   // hand each batch to the agent (workmux)
  };

  /* ------------------------------------------------------------ the DOM */

  const host = document.createElement('inbox-annotate');
  const root = host.attachShadow({mode: 'open'});
  root.innerHTML = `<style>${css()}</style>
<canvas class="ink"></canvas>
<div class="glass"></div>
<div class="hl" hidden><span class="hl-tag"></span></div>
<div class="layer pins"></div>
<div class="layer ghosts"></div>
<div class="pop" hidden></div>
<div class="bar" hidden role="toolbar" aria-label="Annotate">
  <button data-tool="inspect" title="Inspect: pin an element (I)">${icon('pin')}<span>Inspect</span></button>
  <button data-tool="box" title="Box (B)">${icon('box')}<span>Box</span></button>
  <button data-tool="arrow" title="Arrow (A)">${icon('arrow')}<span>Arrow</span></button>
  <button data-tool="pen" title="Pen (P)">${icon('pen')}<span>Pen</span></button>
  <i class="sep"></i>
  <button data-act="undo" title="Undo (${MAC ? '⌘' : 'Ctrl+'}Z)">${icon('undo')}</button>
  <button data-act="clear" title="Remove all pins and drawings">${icon('trash')}</button>
  <button data-act="note" title="A note for the whole batch">${icon('note')}</button>
  <button data-act="replies" class="replies" title="Show the agent's replies on this page" hidden></button>
  <i class="sep"></i>
  <span class="count"></span>
  <button data-act="send" class="send" title="Capture the page and send everything to the inbox">Send</button>
  <button data-act="menu" title="Options">${icon('more')}</button>
  <button data-act="close" title="Close (Alt+A)">${icon('close')}</button>
</div>
<div class="menu" hidden></div>
<button class="fab" hidden title="Annotate (Alt+A)">${icon('pen')}</button>
<div class="toast" hidden role="status"></div>`;
  const $ = sel => root.querySelector(sel);
  const E = {
    ink: $('.ink'), glass: $('.glass'), hl: $('.hl'), hlTag: $('.hl-tag'), pins: $('.pins'), ghosts: $('.ghosts'),
    pop: $('.pop'), bar: $('.bar'), menu: $('.menu'), fab: $('.fab'), toast: $('.toast'),
    count: $('.count'), send: $('.send'), replies: $('.replies'),
  };
  const ctx2d = E.ink.getContext('2d');

  function icon(name) {
    const p = {
      pin: '<circle cx="12" cy="10" r="3.2"/><path d="M12 21s-6.5-6-6.5-11a6.5 6.5 0 0 1 13 0c0 5-6.5 11-6.5 11z"/>',
      box: '<rect x="4" y="5" width="16" height="14" rx="1.5"/>',
      arrow: '<path d="M5 19L19 5M10 5h9v9"/>',
      pen: '<path d="M4 20l4-1L19 8a2.1 2.1 0 0 0-3-3L5 16l-1 4z"/>',
      undo: '<path d="M9 14L4 9l5-5"/><path d="M4 9h10a6 6 0 0 1 0 12h-3"/>',
      trash: '<path d="M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3"/>',
      note: '<path d="M5 4h14v12l-4 4H5z"/><path d="M9 9h6M9 13h4"/>',
      more: '<circle cx="5" cy="12" r="1.3"/><circle cx="12" cy="12" r="1.3"/><circle cx="19" cy="12" r="1.3"/>',
      close: '<path d="M6 6l12 12M18 6L6 18"/>',
    }[name];
    return `<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${p}</svg>`;
  }

  function css() {
    return `
:host{all:initial;position:fixed;inset:0;z-index:2147483647;pointer-events:none;
  --bg:#21252b;--bg2:#2c313a;--line:#3b4048;--text:#dcdfe4;--dim:#abb2bf;--faint:#7f848e;--accent:#61afef;
  --ink:#e5484d;--done:#3fa35a;--question:#d69a00;--declined:#3b4048;--shadow:0 10px 30px rgba(0,0,0,.35);
  font:13px/1.4 ui-sans-serif,-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;color:var(--text)}
/* Inside a modal the host is a popover (see followModal): undo the browser's
   popover box so it still covers the viewport edge to edge. */
:host([popover]){margin:0;padding:0;border:0;width:auto;height:auto;max-width:none;max-height:none;overflow:visible;background:transparent;inset:0}
@media (prefers-color-scheme:light){:host{--bg:#fff;--bg2:#f1f3f6;--line:#d0d4db;--text:#24292f;--dim:#454b57;--faint:#6b717c;--accent:#2563c9;--shadow:0 10px 30px rgba(20,30,50,.2)}}
*{box-sizing:border-box}
[hidden]{display:none!important}
button{font:inherit;color:inherit;background:none;border:0;margin:0;padding:0;cursor:pointer}
.ink{position:fixed;left:0;top:0;pointer-events:none}
.glass{position:fixed;inset:0;pointer-events:none}
:host([data-tool]) .glass{pointer-events:auto;cursor:crosshair}
:host([data-tool=inspect]) .glass{cursor:default}
.hl{position:fixed;left:0;top:0;pointer-events:none;border:1.5px solid var(--accent);background:rgba(97,175,239,.12);border-radius:2px}
.hl-tag{position:absolute;left:-1.5px;bottom:100%;margin-bottom:4px;max-width:520px;padding:3px 7px;border-radius:5px;background:var(--bg);color:var(--text);box-shadow:var(--shadow);font:12px/1.3 ui-monospace,"SF Mono",Menlo,monospace;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.hl.below .hl-tag{bottom:auto;top:100%;margin:4px 0 0}
.layer{position:fixed;left:0;top:0;width:0;height:0}
.pin{position:absolute;left:0;top:0;width:24px;height:24px;margin:-12px 0 0 -12px;border-radius:50%;pointer-events:auto;display:grid;place-items:center;
  background:var(--ink);color:#fff;font:700 12px/1 ui-sans-serif,-apple-system,sans-serif;border:2px solid #fff;box-shadow:0 1px 4px rgba(0,0,0,.4)}
.pin.editing{outline:3px solid rgba(229,72,77,.35)}
.pin.ghost{width:auto;min-width:24px;padding:0 6px;border-radius:12px;background:#6b717c;font-size:11px;opacity:.92}
.pin.ghost.done{background:var(--done)}
.pin.ghost.question{background:var(--question)}
.pin.ghost.declined{background:var(--declined);color:#dcdfe4;border-style:dashed;text-decoration:line-through}
.pop{position:fixed;left:0;top:0;width:320px;max-width:calc(100vw - 16px);pointer-events:auto;padding:10px;border-radius:10px;background:var(--bg);border:1px solid var(--line);box-shadow:var(--shadow)}
.pop h4{margin:0 0 6px;font-size:12px;font-weight:600;color:var(--dim);display:flex;gap:6px;align-items:baseline;min-width:0}
.pop h4 b{color:var(--ink)}
.pop .src{font:11.5px ui-monospace,"SF Mono",Menlo,monospace;color:var(--faint);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-width:0}
.pop textarea{display:block;width:100%;min-height:64px;max-height:200px;resize:vertical;padding:7px 8px;border-radius:7px;border:1px solid var(--line);background:var(--bg2);color:var(--text);font:inherit;outline:none}
.pop textarea:focus{border-color:var(--accent)}
.pop .row{display:flex;align-items:center;gap:8px;margin-top:8px;color:var(--faint);font-size:12px}
.pop .row .grow{flex:1}
.pop p{margin:4px 0;white-space:pre-wrap;color:var(--text)}
.pop .reply{margin-top:6px;padding:6px 8px;border-radius:7px;background:var(--bg2);color:var(--dim);white-space:pre-wrap}
.pop .reply.user{margin-left:24px;background:color-mix(in srgb,var(--accent) 14%,var(--bg2));color:var(--text)}
.pop .reply small{display:block;font-size:11px;color:var(--faint)}
.pop .answer{margin-top:8px;min-height:44px}
.btn{height:26px;padding:0 10px;border-radius:7px;color:var(--dim)}
.btn:hover{background:var(--bg2);color:var(--text)}
.btn.primary{background:var(--accent);color:#fff}
.btn.danger{color:var(--ink)}
.bar{position:fixed;left:50%;bottom:16px;transform:translateX(-50%);display:flex;align-items:center;gap:2px;max-width:calc(100vw - 16px);overflow-x:auto;scrollbar-width:none;
  padding:5px;border-radius:12px;background:var(--bg);border:1px solid var(--line);box-shadow:var(--shadow);pointer-events:auto;user-select:none}
.bar button{height:30px;min-width:30px;padding:0 8px;border-radius:8px;display:flex;align-items:center;gap:6px;color:var(--dim);white-space:nowrap}
.bar button:hover{background:var(--bg2);color:var(--text)}
.bar button[aria-pressed=true]{background:var(--accent);color:#fff}
.bar .send{background:var(--ink);color:#fff;font-weight:600;padding:0 14px}
.bar .send:hover{background:var(--ink);filter:brightness(1.08);color:#fff}
.bar .send:disabled{opacity:.6;cursor:progress}
.bar .replies{font-size:12px}
.sep{width:1px;height:20px;margin:0 4px;background:var(--line)}
.count{padding:0 6px;color:var(--faint);font-size:12px;white-space:nowrap;font-variant-numeric:tabular-nums}
@media (max-width:640px){.bar button span{display:none}}
.menu{position:fixed;right:16px;bottom:64px;width:280px;padding:6px;border-radius:10px;background:var(--bg);border:1px solid var(--line);box-shadow:var(--shadow);pointer-events:auto}
.menu h5{margin:6px 8px 4px;font-size:11px;font-weight:700;letter-spacing:.06em;text-transform:uppercase;color:var(--faint)}
.menu button{display:flex;align-items:center;gap:8px;width:100%;height:28px;padding:0 8px;border-radius:6px;color:var(--dim);text-align:left}
.menu button:hover{background:var(--bg2);color:var(--text)}
.menu button i{width:14px;font-style:normal;color:var(--accent)}
.fab{position:fixed;right:14px;bottom:14px;width:34px;height:34px;border-radius:50%;display:grid;place-items:center;pointer-events:auto;
  background:var(--bg);color:var(--dim);border:1px solid var(--line);box-shadow:var(--shadow);opacity:.55;transition:opacity .12s}
.fab:hover{opacity:1;color:var(--text)}
.toast{position:fixed;left:50%;bottom:66px;transform:translateX(-50%);display:flex;align-items:center;gap:10px;max-width:min(640px,calc(100vw - 24px));
  padding:8px 8px 8px 12px;border-radius:10px;background:var(--bg);border:1px solid var(--line);box-shadow:var(--shadow);pointer-events:auto}
.toast .msg{min-width:0}
.toast .msg small{display:block;color:var(--faint)}
:host(.capturing) .bar,:host(.capturing) .pop,:host(.capturing) .hl,:host(.capturing) .fab,:host(.capturing) .toast,:host(.capturing) .menu,:host(.capturing) .ghosts{display:none!important}
:host(.closed) .ink,:host(.closed) .pins,:host(.closed) .ghosts,:host(.closed) .glass{display:none}
`;
  }

  /* ---------------------------------------------------------- utilities */

  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const r1 = v => Math.round(v * 10) / 10;
  const page = (x, y) => ({x: r1(x + scrollX), y: r1(y + scrollY)});
  const sleep = ms => new Promise(r => setTimeout(r, ms));

  // The page a pin or drawing belongs to: the URL's path, plus its hash when
  // a hash router owns it (#/inbox, #!/inbox). Ordinary anchors (#section)
  // and the query do not make another page. screenshot_inbox.route_of agrees.
  function routeOf(url) {
    let u;
    try { u = new URL(url, location.href); } catch { return ''; }
    const hash = /^#!?\//.test(u.hash) ? u.hash.split('?')[0] : '';
    return (u.pathname || '/') + hash;
  }
  const here = () => routeOf(location.href);
  const frames = n => new Promise(r => { const f = () => (n-- > 0 ? requestAnimationFrame(f) : r()); f(); });

  function isTyping(t) {
    return t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName));
  }

  let toastTimer = 0;
  function toast(html, ms = 2600) {
    E.toast.innerHTML = html;
    E.toast.hidden = false;
    clearTimeout(toastTimer);
    if (ms) toastTimer = setTimeout(() => { E.toast.hidden = true; }, ms);
  }

  async function copyText(text) {
    try { await navigator.clipboard.writeText(text); return true; } catch {}
    const ta = document.createElement('textarea');
    ta.value = text; ta.style.cssText = 'position:fixed;opacity:0;left:0;top:0';
    root.append(ta); ta.select();
    let ok = false; try { ok = document.execCommand('copy'); } catch {}
    ta.remove(); return ok;
  }

  // The app element under a viewport point, looking through our own layer.
  function elementAt(x, y) {
    for (const el of document.elementsFromPoint(x, y)) {
      if (el !== host && el !== document.documentElement) return el;
    }
    return null;
  }

  /* --------------------------------------------- describing an element */

  // A selector that finds this element again: an id or test id when there is
  // one, else a short path of tags, stable-looking classes and :nth-of-type.
  const goodId = id => /^[A-Za-z][\w-]*$/.test(id) && !/\d{4,}|^(:|radix-|headlessui-|react-)/.test(id);
  const goodClass = c => c.length < 40 && !/^(css|sc|jsx|emotion|styled|chakra|mui)-|^_|[0-9a-f]{6,}|_[A-Za-z0-9]{5}$/.test(c);
  const unique = sel => { try { return document.querySelectorAll(sel).length === 1; } catch { return false; } };
  function selectorFor(el) {
    const parts = [];
    for (let e = el; e && e.nodeType === 1 && e !== document.documentElement; e = e.parentElement) {
      if (e.id && goodId(e.id) && unique('#' + CSS.escape(e.id))) { parts.unshift('#' + CSS.escape(e.id)); break; }
      let part = CSS.escape(e.localName);
      const testId = e.getAttribute('data-testid') || e.getAttribute('data-test-id') || e.getAttribute('data-cy');
      if (testId) part += `[${e.hasAttribute('data-testid') ? 'data-testid' : e.hasAttribute('data-test-id') ? 'data-test-id' : 'data-cy'}="${CSS.escape(testId)}"]`;
      else {
        const classes = [...e.classList].filter(goodClass).slice(0, 2);
        if (classes.length) part += '.' + classes.map(c => CSS.escape(c)).join('.');
      }
      const parent = e.parentElement;
      if (parent && !testId) {
        let n = 0;
        for (const c of parent.children) if (c.matches(part)) n++;
        if (n > 1) part += `:nth-of-type(${[...parent.children].filter(c => c.localName === e.localName).indexOf(e) + 1})`;
      }
      parts.unshift(part);
      if (unique(parts.join(' > '))) break;
    }
    return parts.join(' > ');
  }

  function htmlOf(el) {
    const clone = el.cloneNode(true);
    for (const n of [clone, ...clone.querySelectorAll('*')]) n.removeAttribute(ATTR);
    let html = clone.outerHTML.replace(/\s+/g, ' ');
    if (html.length > 800) {
      const open = html.slice(0, html.indexOf('>') + 1);
      html = open.length > 400 ? open.slice(0, 400) + '…>' : `${open}${clone.innerHTML.replace(/\s+/g, ' ').slice(0, 400)} …</${el.localName}>`;
    }
    return html;
  }

  // Computed styles worth knowing for a UI change, without the defaults.
  function stylesOf(el) {
    const cs = getComputedStyle(el), out = {};
    const put = (k, v) => { if (v && !/^(none|normal|auto|0px|rgba\(0, 0, 0, 0\)|static|visible|0s)$/.test(v)) out[k] = v; };
    put('display', cs.display);
    put('position', cs.position);
    put('padding', cs.padding);
    put('margin', cs.margin);
    if (cs.borderTopStyle !== 'none' && parseFloat(cs.borderTopWidth)) put('border', `${cs.borderTopWidth} ${cs.borderTopStyle} ${cs.borderTopColor}`);
    put('border-radius', cs.borderRadius);
    put('font', `${cs.fontWeight} ${cs.fontSize}/${cs.lineHeight} ${cs.fontFamily.split(',')[0].trim()}`);
    put('letter-spacing', cs.letterSpacing);
    put('color', cs.color);
    put('background', cs.backgroundColor);
    if (cs.backgroundImage !== 'none') put('background-image', cs.backgroundImage.slice(0, 120));
    if (/flex/.test(cs.display)) {
      put('flex-direction', cs.flexDirection === 'row' ? '' : cs.flexDirection);
      put('justify-content', cs.justifyContent);
      put('align-items', cs.alignItems);
      put('gap', cs.gap);
    }
    if (/grid/.test(cs.display)) {
      put('grid-template-columns', cs.gridTemplateColumns);
      put('gap', cs.gap);
    }
    if (el.parentElement && /flex|grid/.test(getComputedStyle(el.parentElement).display)) put('flex', cs.flex);
    put('text-align', cs.textAlign === 'start' ? '' : cs.textAlign);
    put('opacity', cs.opacity === '1' ? '' : cs.opacity);
    put('box-shadow', cs.boxShadow);
    return out;
  }

  /* ------------------------------------------------- React fiber data */

  function fiberOf(el) {
    for (const k of Object.keys(el)) {
      if (k.startsWith('__reactFiber$') || k.startsWith('__reactInternalInstance$')) return el[k];
    }
    return null;
  }
  function nameOf(type) {
    if (!type || typeof type === 'string') return '';
    if (typeof type === 'function') return type.displayName || type.name || '';
    if (type.displayName) return type.displayName;
    return nameOf(type.render) || nameOf(type.type);
  }
  // Function, class, forwardRef and memo components, nearest first.
  const COMPONENT_TAGS = new Set([0, 1, 11, 14, 15]);
  function componentsOf(fiber) {
    const names = [];
    for (let f = fiber, i = 0; f && i < 200 && names.length < 8; f = f.return, i++) {
      if (!COMPONENT_TAGS.has(f.tag)) continue;
      const name = nameOf(f.elementType || f.type);
      if (name && names[names.length - 1] !== name) names.push(name);
    }
    return names;
  }

  function parseLoc(text) {
    const m = /^(.*):(\d+):(\d+)$/.exec(text || '');
    return m ? {file: m[1], line: +m[2], column: +m[3]} : null;
  }
  const rootPrefix = CTX && CTX.root ? CTX.root.replace(/\/+$/, '') + '/' : '';
  const relFile = f => (rootPrefix && f.startsWith(rootPrefix) ? f.slice(rootPrefix.length) : f);
  const isAppFile = f => f && !/\/node_modules\/|^\/?@(id|vite|fs\/.*node_modules)|^\/?@react-refresh|annotate\.js/.test(f);

  // React 18 keeps where each element was written in fiber._debugSource.
  // @vitejs/plugin-react 4 and 5 prepend Fast Refresh lines before the JSX is
  // compiled, so those lines are off by a fixed amount per file. Measure it:
  // from an element of the file that also has data-src, or else from the
  // served module, whose source map knows where its first leaf jsxDEV() call
  // really is. Columns can differ too, so a shifted location drops them.
  const shifts = new Map();
  function debugSourceShift(fileName, file) {
    if (!shifts.has(fileName)) shifts.set(fileName, (async () => {
      for (const el of document.querySelectorAll(`[${ATTR}^="${CSS.escape(file)}:"]`)) {
        const f = fiberOf(el), src = f && f._debugSource, loc = parseLoc(el.getAttribute(ATTR));
        if (src && loc) return src.lineNumber - loc.line;
      }
      const mod = moduleFor(fileName);
      if (!mod) return null;
      const map = await sourceMapOf(mod.url);
      const m = map && /jsxDEV\((?:(?!jsxDEV\()[^])*?lineNumber:\s*(\d+)/.exec(map.code);
      if (!m) return null;
      const before = map.code.slice(0, m.index);
      const line = before.split('\n').length, column = m.index - before.lastIndexOf('\n');
      const pos = originalPosition(map, line, column);
      return pos ? +m[1] - pos.line : null;
    })().catch(() => null));
    return shifts.get(fileName);
  }
  // The module this page loaded for an absolute source path: the longest
  // same-origin resource URL whose path ends that file name.
  function moduleFor(fileName) {
    let best = null;
    for (const e of performance.getEntriesByType('resource')) {
      let u;
      try { u = new URL(e.name); } catch { continue; }
      const path = decodeURIComponent(u.pathname);
      if (u.origin === location.origin && path.length > 1 && fileName.endsWith(path) && (!best || path.length > best.path.length)) {
        best = {url: u.origin + u.pathname, path};
      }
    }
    return best;
  }

  // React 19 keeps the stack of the JSX call instead: map its first frame in
  // app code back to the original file through the module's source map.
  const maps = new Map();
  async function sourceMapOf(url) {
    if (!maps.has(url)) {
      maps.set(url, (async () => {
        const code = await (await fetch(url)).text();
        const m = /\/\/[#@] sourceMappingURL=(\S+)\s*$/.exec(code);
        if (!m) return null;
        let json;
        if (m[1].startsWith('data:')) {
          const b64 = m[1].slice(m[1].indexOf(',') + 1);
          json = new TextDecoder().decode(Uint8Array.from(atob(b64), c => c.charCodeAt(0)));
        } else json = await (await fetch(new URL(m[1], url))).text();
        const map = JSON.parse(json);
        map.lines = decodeMappings(map.mappings || '');
        map.code = code;
        return map;
      })().catch(() => null));
    }
    return maps.get(url);
  }
  const B64 = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
  function decodeMappings(str) {
    const lines = [];
    let seg = [], line = [], v = 0, shift = 0, src = 0, sLine = 0, sCol = 0, gCol = 0;
    const flush = () => {
      if (!seg.length) return;
      gCol += seg[0];
      if (seg.length >= 4) { src += seg[1]; sLine += seg[2]; sCol += seg[3]; line.push([gCol, src, sLine, sCol]); }
      seg = [];
    };
    for (let i = 0; i <= str.length; i++) {
      const c = str[i];
      if (c === ',' || c === ';' || c === undefined) {
        flush();
        if (c !== ',') { lines.push(line); line = []; gCol = 0; }
        continue;
      }
      const d = B64.indexOf(c);
      v += (d & 31) << shift;
      if (d & 32) { shift += 5; continue; }
      seg.push(v & 1 ? -(v >>> 1) : v >>> 1);
      v = 0; shift = 0;
    }
    return lines;
  }
  function originalPosition(map, line, column) {
    const segs = map.lines[line - 1];
    if (!segs || !segs.length) return null;
    let best = segs[0];
    for (const s of segs) { if (s[0] <= column - 1) best = s; else break; }
    return {line: best[2] + 1, column: best[3] + 1};
  }
  async function stackSource(stack) {
    for (const raw of String(stack || '').split('\n').slice(1)) {
      const m = /(https?:\/\/[^\s()]+):(\d+):(\d+)\)?\s*$/.exec(raw);
      if (!m) continue;
      let url;
      try { url = new URL(m[1]); } catch { continue; }
      if (url.origin !== location.origin || !isAppFile(url.pathname)) continue;
      let file = decodeURIComponent(url.pathname).replace(/^\/@fs\//, '/').replace(/^\//, '');
      if (file.startsWith('/') === false && url.pathname.startsWith('/@fs/')) file = '/' + file;
      const map = await sourceMapOf(url.href);
      const pos = map && originalPosition(map, +m[2], +m[3]);
      return pos ? {file: relFile(file), ...pos} : {file: relFile(file), line: +m[2], column: +m[3], approx: true};
    }
    return null;
  }
  async function fiberSource(f) {
    const src = f._debugSource;
    if (src && src.fileName) {
      let file = relFile(src.fileName);
      if (!isAppFile(file)) return null;
      // Without the plugin there is no root: name the file as the dev server does.
      const mod = !rootPrefix && file.startsWith('/') && moduleFor(file);
      if (mod && !mod.path.startsWith('/@fs/')) file = mod.path.slice(1);
      const shift = await debugSourceShift(src.fileName, file);
      if (shift === null) return {file, line: src.lineNumber, column: src.columnNumber, via: 'react-debugSource', approx: true};
      return {file, line: src.lineNumber - shift, ...(shift ? {} : {column: src.columnNumber}), via: 'react-debugSource'};
    }
    if (f._debugStack) {
      const loc = await stackSource(f._debugStack.stack);
      return loc ? {...loc, via: 'react-debugStack'} : null;
    }
    return null;
  }

  // Where the element comes from in the source: its own data-src, else the
  // nearest JSX call in app code found through React, else the nearest
  // ancestor with data-src. The runner-up goes in `also`.
  async function locate(el) {
    const tag = `<${el.localName}>`;
    const own = parseLoc(el.getAttribute(ATTR));
    const fiber = fiberOf(el);
    const out = {source: null, also: [], components: fiber ? componentsOf(fiber) : []};
    if (own) { out.source = {...own, via: 'data-src', target: 'element', of: tag}; return out; }
    let react = null, ancestor = null;
    for (let f = fiber, i = 0; f && i < 200; f = f.return, i++) {
      const stamped = f.tag === 5 && f.memoizedProps && parseLoc(f.memoizedProps[ATTR]);
      if (stamped) { ancestor = {...stamped, via: 'data-src', target: 'ancestor', of: `<${f.type}>`}; break; }
      if (f.tag !== 5 && !COMPONENT_TAGS.has(f.tag)) continue;
      const loc = await fiberSource(f).catch(() => null);
      if (loc) {
        react = {...loc, target: f.tag === 5 ? 'element' : 'component', of: f.tag === 5 ? `<${f.type}>` : `<${nameOf(f.elementType || f.type) || 'Anonymous'}>`};
        break;
      }
    }
    if (!ancestor) {
      const a = el.parentElement && el.parentElement.closest(`[${ATTR}]`);
      const loc = a && parseLoc(a.getAttribute(ATTR));
      if (loc) ancestor = {...loc, via: 'data-src', target: 'ancestor', of: `<${a.localName}>`};
    }
    out.source = react || ancestor;
    if (react && ancestor) out.also.push(ancestor);
    return out;
  }

  // What the hover label says, without waiting for source maps.
  function quickLabel(el) {
    const fiber = fiberOf(el), comp = fiber ? componentsOf(fiber)[0] : '';
    const a = el.closest(`[${ATTR}]`), loc = a && a.getAttribute(ATTR);
    const cls = [...el.classList].filter(goodClass).slice(0, 2).map(c => '.' + c).join('');
    return [el.localName + cls, comp, loc ? loc.replace(/:\d+$/, '') + (a === el ? '' : ' ↑') : ''].filter(Boolean).join(' · ');
  }

  /* --------------------------------------------------------------- pins */

  async function addPin(el, x, y) {
    const r = el.getBoundingClientRect();
    const text = (el.innerText || el.textContent || '').trim().replace(/\s+/g, ' ');
    const pin = {
      n: S.pins.length + 1,
      note: '',
      url: location.href,
      route: here(),
      el,
      tag: el.localName,
      text: text.slice(0, 160),
      selector: selectorFor(el),
      html: htmlOf(el),
      rect: {x: r1(r.left + scrollX), y: r1(r.top + scrollY), width: r1(r.width), height: r1(r.height)},
      point: page(x, y),
      fx: r.width ? (x - r.left) / r.width : 0,
      fy: r.height ? (y - r.top) / r.height : 0,
      styles: stylesOf(el),
      source: null, also: [], components: [],
    };
    S.pins.push(pin);
    S.undo.push(['pin', pin]);
    renderPins(); save();
    openEditor(pin, true);
    Object.assign(pin, await locate(el));
    if (S.editing === pin) renderEditorHead(pin);
    save();
  }

  function removePin(pin) {
    S.pins = S.pins.filter(p => p !== pin);
    S.pins.forEach((p, i) => { p.n = i + 1; });
    S.undo = S.undo.filter(u => u[1] !== pin);
    if (S.editing === pin) closeEditor(false);
    renderPins(); save();
  }

  // The element a pin is on: the same node while it lives, else whatever its
  // selector finds now (after HMR or a re-render), else nothing.
  function pinElement(pin) {
    if (pin.el && pin.el.isConnected) return pin.el;
    let el = null;
    try { el = pin.selector ? document.querySelector(pin.selector) : null; } catch {}
    pin.el = el;
    return el;
  }
  // Where a pin sits in the viewport: on its element, or where it was put.
  function pinViewport(pin) {
    const el = pinElement(pin);
    if (el) {
      const r = el.getBoundingClientRect();
      if (r.width || r.height) return {x: r.left + pin.fx * r.width, y: r.top + pin.fy * r.height};
    }
    return {x: pin.point.x - scrollX, y: pin.point.y - scrollY};
  }
  const herePins = () => S.pins.filter(p => p.route === here());

  const pinNodes = new Map();
  function renderPins() {
    const live = new Set();
    for (const pin of herePins()) {
      let n = pinNodes.get(pin);
      if (!n) {
        n = document.createElement('button');
        n.className = 'pin';
        n.addEventListener('click', e => { e.stopPropagation(); openEditor(pin, false); });
        pinNodes.set(pin, n);
        E.pins.append(n);
      }
      live.add(pin);
      n.textContent = pin.n;
      n.title = pin.note || `Pin ${pin.n}`;
      n.classList.toggle('editing', S.editing === pin);
      const p = pinViewport(pin);
      n.style.transform = `translate(${p.x}px, ${p.y}px)`;
    }
    for (const [pin, n] of pinNodes) if (!live.has(pin)) { n.remove(); pinNodes.delete(pin); }
    renderCount();
  }

  function renderCount() {
    const p = S.pins.length, s = S.shapes.length;
    const other = S.pins.length - herePins().length;
    E.count.textContent = [p ? `${p} pin${p > 1 ? 's' : ''}` : '', s ? `${s} drawing${s > 1 ? 's' : ''}` : '', other ? `(${other} on other pages)` : '']
      .filter(Boolean).join(' · ') || 'Nothing yet';
  }

  /* ------------------------------------------------------- note editor */

  function placePop(x, y) {
    const w = E.pop.offsetWidth || 320, h = E.pop.offsetHeight || 150;
    let left = x + 18, top = y - 12;
    if (left + w > innerWidth - 8) left = x - w - 18;
    if (left < 8) left = Math.max(8, Math.min(innerWidth - w - 8, x - w / 2));
    if (top + h > innerHeight - 70) top = innerHeight - 70 - h;
    E.pop.style.transform = `translate(${Math.round(left)}px, ${Math.round(Math.max(8, top))}px)`;
  }

  function renderEditorHead(pin) {
    const h = E.pop.querySelector('h4');
    if (!h) return;
    const src = pin.source ? `${pin.source.file}:${pin.source.line}` : 'finding the source…';
    h.innerHTML = `<b>Pin ${pin.n}</b><span>&lt;${esc(pin.tag)}&gt;</span><span class="src" title="${esc(src)}">${esc(src)}</span>`;
  }

  function openEditor(pin, fresh) {
    if (S.editing && S.editing !== pin) closeEditor(true);
    S.editing = pin;
    pin.fresh = fresh;
    E.pop.innerHTML = `<h4></h4><textarea placeholder="What should change here?" spellcheck="true"></textarea>
<div class="row"><button class="btn danger" data-act="delete">Delete</button><span class="grow"></span><span>⇧↵ new line</span><button class="btn primary" data-act="done">Done ↵</button></div>`;
    renderEditorHead(pin);
    const ta = E.pop.querySelector('textarea');
    ta.value = pin.note;
    E.pop.hidden = false;
    const p = pinViewport(pin);
    placePop(p.x, p.y);
    renderPins();
    setTimeout(() => ta.focus(), 0);
    ta.addEventListener('keydown', e => {
      if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); closeEditor(true); }
      else if (e.key === 'Escape') { e.preventDefault(); closeEditor(!(pin.fresh && !ta.value.trim())); }
    });
    ta.addEventListener('input', () => { pin.note = ta.value; save(); });
  }

  // save=false on a new pin with no note drops the pin.
  function closeEditor(save_) {
    const pin = S.editing;
    if (!pin) return;
    const ta = E.pop.querySelector('textarea');
    if (ta) pin.note = ta.value.trim();
    S.editing = null;
    E.pop.hidden = true;
    E.pop.innerHTML = '';
    if (!save_ && pin.fresh && !pin.note) removePin(pin);
    else { renderPins(); save(); }
  }

  function openNote() {
    closeEditor(true);
    S.editing = null;
    E.pop.innerHTML = `<h4><b>Batch note</b><span>for everything you send</span></h4><textarea placeholder="Anything that is not about one element"></textarea>
<div class="row"><span class="grow"></span><button class="btn primary" data-act="note-done">Done ↵</button></div>`;
    const ta = E.pop.querySelector('textarea');
    ta.value = S.note;
    E.pop.hidden = false;
    const r = E.bar.getBoundingClientRect();
    placePop(r.left + r.width / 2 - 160 - 18, r.top - 170);
    setTimeout(() => ta.focus(), 0);
    const done = () => { S.note = ta.value.trim(); E.pop.hidden = true; E.pop.innerHTML = ''; save(); };
    ta.addEventListener('input', () => { S.note = ta.value; save(); });
    ta.addEventListener('keydown', e => {
      if ((e.key === 'Enter' && !e.shiftKey && !e.isComposing) || e.key === 'Escape') { e.preventDefault(); done(); }
    });
    E.pop.querySelector('[data-act=note-done]').onclick = done;
  }

  E.pop.addEventListener('click', e => {
    const b = e.target.closest('[data-act]');
    if (!b) return;
    if (b.dataset.act === 'done') closeEditor(true);
    else if (b.dataset.act === 'delete' && S.editing) removePin(S.editing);
    else if (b.dataset.act === 'close-ghost') { E.pop.hidden = true; E.pop.innerHTML = ''; }
  });

  /* ------------------------------------------------------------ drawing */

  const INK = '#e5484d';

  function sizeInk() {
    const dpr = devicePixelRatio || 1;
    E.ink.width = Math.round(innerWidth * dpr);
    E.ink.height = Math.round(innerHeight * dpr);
    E.ink.style.width = innerWidth + 'px';
    E.ink.style.height = innerHeight + 'px';
  }

  // Draw the shapes (and, for a DOM render, the pins) of this page onto a
  // canvas whose top-left is page point (ox, oy), `scale` pixels per CSS px.
  function paint(ctx, scale, ox, oy, withPins) {
    ctx.save();
    ctx.scale(scale, scale);
    ctx.translate(-ox, -oy);
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';
    const shapes = S.shapes.filter(s => s.route === here());
    if (S.draft) shapes.push(S.draft);
    for (const s of shapes) {
      ctx.strokeStyle = INK;
      ctx.fillStyle = INK;
      ctx.lineWidth = 3;
      if (s.type === 'box') {
        ctx.globalAlpha = 0.08; ctx.fillRect(s.x, s.y, s.width, s.height); ctx.globalAlpha = 1;
        ctx.strokeRect(s.x, s.y, s.width, s.height);
      } else if (s.type === 'arrow') {
        const a = Math.atan2(s.y2 - s.y1, s.x2 - s.x1), L = 14;
        ctx.beginPath(); ctx.moveTo(s.x1, s.y1); ctx.lineTo(s.x2 - Math.cos(a) * 4, s.y2 - Math.sin(a) * 4); ctx.stroke();
        ctx.beginPath();
        ctx.moveTo(s.x2, s.y2);
        ctx.lineTo(s.x2 - L * Math.cos(a - 0.45), s.y2 - L * Math.sin(a - 0.45));
        ctx.lineTo(s.x2 - L * Math.cos(a + 0.45), s.y2 - L * Math.sin(a + 0.45));
        ctx.closePath(); ctx.fill();
      } else if (s.type === 'pen' && s.points.length) {
        ctx.beginPath();
        ctx.moveTo(s.points[0][0], s.points[0][1]);
        for (let i = 1; i < s.points.length - 1; i++) {
          const [x1, y1] = s.points[i], [x2, y2] = s.points[i + 1];
          ctx.quadraticCurveTo(x1, y1, (x1 + x2) / 2, (y1 + y2) / 2);
        }
        const last = s.points[s.points.length - 1];
        ctx.lineTo(last[0], last[1]);
        ctx.stroke();
      }
    }
    if (withPins) {
      for (const pin of herePins()) {
        const v = pinViewport(pin), x = v.x + scrollX, y = v.y + scrollY;
        ctx.beginPath(); ctx.arc(x, y, 12, 0, Math.PI * 2);
        ctx.fillStyle = INK; ctx.fill();
        ctx.lineWidth = 2; ctx.strokeStyle = '#fff'; ctx.stroke();
        ctx.fillStyle = '#fff'; ctx.font = '700 12px -apple-system, "Segoe UI", Roboto, sans-serif';
        ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
        ctx.fillText(String(pin.n), x, y + 0.5);
      }
    }
    ctx.restore();
  }

  function renderInk() {
    const dpr = devicePixelRatio || 1;
    if (E.ink.width !== Math.round(innerWidth * dpr) || E.ink.height !== Math.round(innerHeight * dpr)) sizeInk();
    ctx2d.clearRect(0, 0, E.ink.width, E.ink.height);
    paint(ctx2d, dpr, scrollX, scrollY, false);
  }

  function bounds(points) {
    const xs = points.map(p => p[0]), ys = points.map(p => p[1]);
    const x = Math.min(...xs), y = Math.min(...ys);
    return {x: r1(x), y: r1(y), width: r1(Math.max(...xs) - x), height: r1(Math.max(...ys) - y)};
  }

  // What a drawing points at, for drawings that end up with no pin.
  function targetAt(px, py) {
    const el = elementAt(px - scrollX, py - scrollY);
    if (!el || el === document.body) return null;
    const loc = parseLoc((el.closest(`[${ATTR}]`) || el).getAttribute(ATTR));
    return {tag: el.localName, selector: selectorFor(el), ...(loc ? {source: loc} : {})};
  }

  function startShape(e) {
    const p = page(e.clientX, e.clientY);
    if (S.tool === 'box') S.draft = {type: 'box', x0: p.x, y0: p.y, x: p.x, y: p.y, width: 0, height: 0};
    else if (S.tool === 'arrow') S.draft = {type: 'arrow', x1: p.x, y1: p.y, x2: p.x, y2: p.y};
    else S.draft = {type: 'pen', points: [[p.x, p.y]]};
    S.draft.route = here();
    E.glass.setPointerCapture(e.pointerId);
  }
  function moveShape(e) {
    const d = S.draft, p = page(e.clientX, e.clientY);
    if (d.type === 'box') Object.assign(d, {x: Math.min(d.x0, p.x), y: Math.min(d.y0, p.y), width: r1(Math.abs(p.x - d.x0)), height: r1(Math.abs(p.y - d.y0))});
    else if (d.type === 'arrow') Object.assign(d, {x2: p.x, y2: p.y});
    else {
      const last = d.points[d.points.length - 1];
      if (Math.hypot(p.x - last[0], p.y - last[1]) >= 2) d.points.push([p.x, p.y]);
    }
    renderInk();
  }
  function endShape() {
    const d = S.draft;
    S.draft = null;
    if (!d) return;
    let keep = true;
    if (d.type === 'box') { keep = d.width > 4 && d.height > 4; delete d.x0; delete d.y0; d.target = targetAt(d.x + d.width / 2, d.y + d.height / 2); }
    else if (d.type === 'arrow') { keep = Math.hypot(d.x2 - d.x1, d.y2 - d.y1) > 8; d.target = targetAt(d.x2, d.y2); }
    else {
      keep = d.points.length > 1;
      d.bounds = bounds(d.points);
      d.target = targetAt(d.bounds.x + d.bounds.width / 2, d.bounds.y + d.bounds.height / 2);
    }
    if (keep) { S.shapes.push(d); S.undo.push(['shape', d]); save(); }
    renderInk(); renderCount();
  }

  // Tie each drawing to a pin: the pin it encloses, or the one it points at,
  // or one close by. Measured where the pins are now, in page px.
  function attach(shape) {
    const pins = S.pins.filter(p => p.route === shape.route).map(p => {
      const v = p.route === here() ? pinViewport(p) : {x: p.point.x - scrollX, y: p.point.y - scrollY};
      return {pin: p, x: v.x + scrollX, y: v.y + scrollY};
    });
    if (!pins.length) return {pin: null};
    const box = shape.type === 'box' ? shape : shape.type === 'pen' ? shape.bounds : null;
    const inside = (b, q) => q.x >= b.x && q.x <= b.x + b.width && q.y >= b.y && q.y <= b.y + b.height;
    const dist = (b, q) => Math.hypot(Math.max(b.x - q.x, 0, q.x - b.x - b.width), Math.max(b.y - q.y, 0, q.y - b.y - b.height));
    const nearest = (f, max) => {
      let best = null, bd = max;
      for (const q of pins) { const d = f(q); if (d <= bd) { bd = d; best = q; } }
      return best;
    };
    if (box) {
      const cx = box.x + box.width / 2, cy = box.y + box.height / 2;
      const enclosed = pins.filter(q => inside(box, q));
      if (enclosed.length) {
        enclosed.sort((a, b) => Math.hypot(a.x - cx, a.y - cy) - Math.hypot(b.x - cx, b.y - cy));
        return {pin: enclosed[0].pin.n, relation: 'encloses'};
      }
      const q = nearest(q => dist(box, q), 40);
      return q ? {pin: q.pin.n, relation: 'near'} : {pin: null};
    }
    // An arrow: the pinned element its head is on (the smallest, if nested),
    // else a pin right at its head. Otherwise it is about what it points at.
    const tip = {x: shape.x2, y: shape.y2};
    const on = pins.filter(q => q.pin.rect && inside(q.pin.rect, tip))
      .sort((a, b) => a.pin.rect.width * a.pin.rect.height - b.pin.rect.width * b.pin.rect.height)[0];
    if (on) return {pin: on.pin.n, relation: 'points-at'};
    const head = nearest(q => Math.hypot(q.x - tip.x, q.y - tip.y), 40);
    return head ? {pin: head.pin.n, relation: 'points-at'} : {pin: null};
  }

  /* --------------------------------------------------------- the glass */

  let hoverRaf = 0, lastMove = null;
  E.glass.addEventListener('pointermove', e => {
    if (S.draft) { moveShape(e); return; }
    if (S.tool !== 'inspect') return;
    lastMove = e;
    if (!hoverRaf) hoverRaf = requestAnimationFrame(() => { hoverRaf = 0; hoverAt(lastMove.clientX, lastMove.clientY); });
  });
  E.glass.addEventListener('pointerleave', () => { if (!S.draft) setHover(null); });
  E.glass.addEventListener('pointerdown', e => {
    if (e.button !== 0) return;
    e.preventDefault();
    if (S.editing) { closeEditor(true); if (S.tool !== 'inspect') return; }
    if (!E.pop.hidden) { E.pop.hidden = true; E.pop.innerHTML = ''; }
    if (S.tool === 'inspect') {
      const el = elementAt(e.clientX, e.clientY);
      if (el) { setHover(null); addPin(el, e.clientX, e.clientY); }
    } else if (S.tool) startShape(e);
  });
  E.glass.addEventListener('pointerup', () => { if (S.draft) endShape(); });
  E.glass.addEventListener('pointercancel', () => { if (S.draft) endShape(); });

  function hoverAt(x, y) {
    setHover(elementAt(x, y));
  }
  function setHover(el) {
    S.hover = el;
    if (!el) { E.hl.hidden = true; return; }
    const r = el.getBoundingClientRect();
    E.hl.hidden = false;
    E.hl.style.transform = `translate(${r.left}px, ${r.top}px)`;
    E.hl.style.width = r.width + 'px';
    E.hl.style.height = r.height + 'px';
    E.hl.classList.toggle('below', r.top < 28);
    E.hlTag.textContent = quickLabel(el);
  }

  /* ------------------------------------------------------- the toolbar */

  function setTool(tool) {
    S.tool = S.tool === tool ? null : tool;
    if (S.tool) host.dataset.tool = S.tool; else delete host.dataset.tool;
    for (const b of E.bar.querySelectorAll('[data-tool]')) b.setAttribute('aria-pressed', String(b.dataset.tool === S.tool));
    if (S.tool !== 'inspect') setHover(null);
  }

  function setOpen(open) {
    S.open = open;
    E.bar.hidden = !open;
    host.classList.toggle('closed', !open);
    E.fab.hidden = open || !S.fab;
    if (!open) {
      closeEditor(true);
      setTool(null);
      E.pop.hidden = true;
      E.menu.hidden = true;
      E.toast.hidden = true;
      clearInterval(setOpen.timer);
      stopStream();
      removals.disconnect();
      trap = null;
      followModal();
      return;
    }
    if (!S.tool) setTool('inspect');
    followModal();
    removals.observe(document.documentElement, {subtree: true, childList: true});
    render();
    loadReplies();
    // Elements move without scroll events too: layout changes, HMR.
    clearInterval(setOpen.timer);
    setOpen.timer = setInterval(() => { if (routeSeen !== here()) onNavigate(); followModal(); render(); }, 400);
  }

  /* ------------------------------------------------------------ modals */

  // A native modal <dialog> makes the rest of the page inert, the overlay
  // included, and a focus trap treats a click or focus outside its container
  // as leaving it (and often closes). So while the toolbar is open, the host
  // lives inside the active modal, shown as a manual popover: that puts it in
  // the top layer, above the dialog and free of its transform and overflow.
  // With the toolbar closed it goes back to <html> and the app's modals are
  // left alone. Browsers without :modal or popovers get less (see README).

  const modals = [];      // native modal dialogs, in the order they opened
  let trap = null;        // the aria-modal container that held the app's focus
  const CAN_POPOVER = typeof host.showPopover === 'function';

  function isModal(d) {
    try { return d.isConnected && d.matches(':modal'); } catch { return false; }
  }
  function popoverOpen() {
    try { return host.matches(':popover-open'); } catch { return false; }
  }
  // Drop dialogs that are no longer modal (closed, hidden or removed); add
  // any we missed in DOM order, which is all a page that opened them before
  // this script ran can tell us.
  function trackModals(opened = []) {
    for (let i = modals.length - 1; i >= 0; i--) if (!isModal(modals[i])) modals.splice(i, 1);
    for (const d of opened) if (isModal(d) && !modals.includes(d)) modals.push(d);
    for (const d of document.querySelectorAll('dialog')) if (isModal(d) && !modals.includes(d)) modals.push(d);
  }
  // The modal the user can work in: the dialog opened last, or inside it a
  // focus trap (an open aria-modal element) that holds the app's focus.
  function activeModal() {
    trackModals();
    const top = modals[modals.length - 1] || null;
    if (trap && !(trap.isConnected && trap.getAttribute('aria-modal') === 'true' && trap.getClientRects().length && (!top || top.contains(trap)))) trap = null;
    if (!trap) {
      const a = document.activeElement;
      const t = a && a !== host && a !== document.body && a.closest && a.closest('[aria-modal="true"]');
      if (t && t !== top && (!top || top.contains(t))) trap = t;
    }
    return trap || top;
  }

  function followModal() {
    const modal = S.open ? activeModal() : null;
    const parent = modal || document.documentElement;
    if (host.parentNode === parent && (!modal || !CAN_POPOVER || popoverOpen())) return;
    // Moving the host blurs whatever has focus in it: put focus back after.
    const focused = root.activeElement;
    const range = focused && typeof focused.selectionStart === 'number' ? [focused.selectionStart, focused.selectionEnd, focused.selectionDirection] : null;
    if (popoverOpen()) host.hidePopover();
    parent.append(host);
    if (modal && CAN_POPOVER) {
      host.popover = 'manual';
      try { host.showPopover(); } catch {}
    } else host.removeAttribute('popover');
    if (focused && focused.isConnected) {
      focused.focus({preventScroll: true});
      if (range) try { focused.setSelectionRange(...range); } catch {}
    }
    if (S.open) render();
  }

  // Which dialogs open, and in what order, whether the toolbar is open or not.
  new MutationObserver(records => {
    trackModals(records.map(r => r.target).filter(t => t.localName === 'dialog'));
    if (S.open || !host.isConnected) followModal();
  }).observe(document.documentElement, {subtree: true, attributes: true, attributeFilter: ['open', 'aria-modal', 'hidden']});
  // Removed modals (with the host inside), only while the toolbar is open.
  const removals = new MutationObserver(() => { if (S.open || !host.isConnected) followModal(); });

  function render() {
    if (!S.open) return;
    renderPins();
    renderGhosts();
    renderInk();
    if (S.hover && S.hover.isConnected) setHover(S.hover);
  }

  let routeSeen = here();
  function onNavigate() {
    routeSeen = here();
    closeEditor(true);
    loadReplies();
  }

  function undo() {
    const last = S.undo.pop();
    if (!last) return;
    if (last[0] === 'pin') removePin(last[1]);
    else { S.shapes = S.shapes.filter(s => s !== last[1]); save(); renderInk(); renderCount(); }
  }

  let clearArmed = 0;
  function clearAll() {
    if (!S.pins.length && !S.shapes.length) return;
    if (Date.now() - clearArmed > 3000) {
      clearArmed = Date.now();
      toast('Press the bin again to remove every pin and drawing', 3000);
      return;
    }
    clearArmed = 0;
    closeEditor(true);
    S.pins = []; S.shapes = []; S.undo = []; S.note = '';
    save(); render();
    toast('Cleared');
  }

  function renderMenu() {
    E.menu.innerHTML = `<h5>Screenshot</h5>`
      + CAPTURES.map(([k, label]) => `<button data-capture="${k}"><i>${S.capture === k ? '✓' : ''}</i>${esc(label)}</button>`).join('')
      + `<h5>Send</h5><button data-pref="deliver"><i>${S.deliver ? '✓' : ''}</i>Straight to the agent (workmux), else copy the prompt</button>`
      + `<h5>Show</h5><button data-pref="replies"><i>${S.showReplies ? '✓' : ''}</i>The agent's replies on this page</button>`
      + `<button data-pref="fab"><i>${S.fab ? '✓' : ''}</i>The corner button (Alt+A always works)</button>`
      + `<h5>Inbox</h5><button data-pref="inbox"><i></i>Open ${esc(INBOX.replace(/^https?:\/\//, ''))}</button>`;
  }
  E.menu.addEventListener('click', e => {
    const b = e.target.closest('button');
    if (!b) return;
    if (b.dataset.capture) { S.capture = b.dataset.capture; prefs.set('capture', S.capture); }
    else if (b.dataset.pref === 'replies') { S.showReplies = !S.showReplies; prefs.set('replies', S.showReplies); renderGhosts(); }
    else if (b.dataset.pref === 'fab') { S.fab = !S.fab; prefs.set('fab', S.fab); }
    else if (b.dataset.pref === 'deliver') { S.deliver = !S.deliver; prefs.set('deliver', S.deliver); }
    else if (b.dataset.pref === 'inbox') window.open(INBOX + '/#f', '_blank', 'noopener');
    renderMenu();
  });

  E.bar.addEventListener('click', e => {
    const b = e.target.closest('button');
    if (!b) return;
    if (b.dataset.tool) { setTool(b.dataset.tool); return; }
    const act = b.dataset.act;
    if (act !== 'menu') E.menu.hidden = true;
    if (act === 'undo') undo();
    else if (act === 'clear') clearAll();
    else if (act === 'note') openNote();
    else if (act === 'send') send();
    else if (act === 'close') setOpen(false);
    else if (act === 'replies') { S.showReplies = !S.showReplies; prefs.set('replies', S.showReplies); renderGhosts(); }
    else if (act === 'menu') { E.menu.hidden = !E.menu.hidden; if (!E.menu.hidden) renderMenu(); }
  });
  E.fab.addEventListener('click', () => setOpen(true));
  E.toast.addEventListener('click', async e => {
    if (e.target.closest('[data-act="show-replies"]')) {
      E.toast.hidden = true;
      if (!S.showReplies) { S.showReplies = true; prefs.set('replies', true); }
      if (S.open) renderGhosts(); else setOpen(true);
      return;
    }
    const b = e.target.closest('[data-copy]');
    if (b) b.textContent = (await copyText(b.dataset.copy)) ? 'Copied' : 'Could not copy';
  });

  // Keep the app from seeing clicks and keys meant for the overlay.
  for (const type of ['pointerdown', 'mousedown', 'mouseup', 'click', 'dblclick', 'keydown', 'keyup', 'keypress', 'input', 'focusin', 'focusout', 'wheel', 'contextmenu']) {
    root.addEventListener(type, e => e.stopPropagation());
  }

  addEventListener('keydown', e => {
    const target = e.composedPath()[0];
    const ours = e.composedPath().includes(host);
    if (e.altKey && !e.ctrlKey && !e.metaKey && e.code === 'KeyA' && !(isTyping(target) && !ours)) {
      e.preventDefault(); e.stopPropagation();
      setOpen(!S.open);
      return;
    }
    if (!S.open || isTyping(target)) return;
    // With no tool the app is in use: leave its keys alone.
    if (!S.tool && !ours) return;
    const mod = e.metaKey || e.ctrlKey;
    let handled = true;
    if (mod && !e.shiftKey && e.key.toLowerCase() === 'z') undo();
    else if (mod || e.altKey) handled = false;
    else if (e.key === 'Escape') {
      if (!E.menu.hidden) E.menu.hidden = true;
      else if (!E.pop.hidden) { E.pop.hidden = true; E.pop.innerHTML = ''; }
      else setTool(null);
    } else if (e.key === 'i') setTool('inspect');
    else if (e.key === 'b') setTool('box');
    else if (e.key === 'a') setTool('arrow');
    else if (e.key === 'p') setTool('pen');
    else handled = false;
    if (handled) { e.preventDefault(); e.stopPropagation(); }
  }, true);

  let scrollRaf = 0;
  const onScroll = () => {
    if (!S.open || scrollRaf) return;
    scrollRaf = requestAnimationFrame(() => { scrollRaf = 0; render(); if (!E.pop.hidden && S.editing) { const p = pinViewport(S.editing); placePop(p.x, p.y); } });
  };
  addEventListener('scroll', onScroll, {capture: true, passive: true});
  addEventListener('resize', onScroll, {passive: true});
  // Hash routers and history navigation change the page without a load; the
  // tick in setOpen also catches pushState, which fires no event.
  for (const type of ['hashchange', 'popstate']) {
    addEventListener(type, () => { if (S.open && routeSeen !== here()) { onNavigate(); render(); } });
  }

  /* --------------------------------------------------------- the draft */

  // A reload (not HMR, which keeps this script running) must not lose work.
  function save() {
    try {
      const pins = S.pins.map(({el, fresh, ...p}) => p);
      if (!pins.length && !S.shapes.length && !S.note) sessionStorage.removeItem(DRAFT_KEY);
      else sessionStorage.setItem(DRAFT_KEY, JSON.stringify({pins, shapes: S.shapes, note: S.note}));
    } catch {}
  }
  function restore() {
    try {
      let d = JSON.parse(sessionStorage.getItem(DRAFT_KEY) || 'null');
      let legacy = false;
      if (!d) {
        // A draft from before routes is found only when the tab reloads on
        // the path it started on. Its items carry a pathname (`path`); pins
        // also their full URL, which gives a hash route back.
        d = JSON.parse(sessionStorage.getItem(LEGACY_DRAFT_KEY) || 'null');
        legacy = !!d;
      }
      if (!d) return false;
      S.pins = Array.isArray(d.pins) ? d.pins.filter(p => p && typeof p === 'object') : [];
      S.shapes = Array.isArray(d.shapes) ? d.shapes.filter(s => s && typeof s === 'object') : [];
      S.note = typeof d.note === 'string' ? d.note : '';
      for (const p of S.pins) {
        if (typeof p.route !== 'string') p.route = p.url ? routeOf(p.url) : (p.path || here());
        delete p.path;
      }
      for (const s of S.shapes) {
        if (typeof s.route !== 'string') s.route = s.path || here();
        delete s.path;
      }
      S.undo = [...S.pins.map(p => ['pin', p]), ...S.shapes.map(s => ['shape', s])];
      if (legacy) { save(); sessionStorage.removeItem(LEGACY_DRAFT_KEY); }
      return S.pins.length + S.shapes.length > 0;
    } catch { return false; }
  }

  /* ----------------------------------------------------------- capture */

  // The browser asks before every getDisplayMedia, so the first Send asks and
  // later ones reuse the stream until the toolbar closes or the user stops
  // sharing. The browser shows that the tab is shared meanwhile.
  async function tabStream() {
    const kept = S.stream;
    if (kept && kept.track.readyState === 'live') return {...kept, fresh: false};
    if (!navigator.mediaDevices || !navigator.mediaDevices.getDisplayMedia) throw new Error('getDisplayMedia is not available');
    const stream = await navigator.mediaDevices.getDisplayMedia({
      video: {displaySurface: 'browser', frameRate: 30},
      audio: false,
      preferCurrentTab: true,
      selfBrowserSurface: 'include',
      surfaceSwitching: 'exclude',
      monitorTypeSurfaces: 'exclude',
    });
    const track = stream.getVideoTracks()[0];
    const video = document.createElement('video');
    video.muted = true; video.playsInline = true; video.srcObject = stream;
    try {
      await video.play();
    } catch (e) {
      stream.getTracks().forEach(t => t.stop());
      throw e;
    }
    S.stream = {stream, track, video};
    track.addEventListener('ended', () => { if (S.stream && S.stream.track === track) stopStream(); });
    return {...S.stream, fresh: true};
  }

  function stopStream() {
    if (!S.stream) return;
    S.stream.video.srcObject = null;
    S.stream.stream.getTracks().forEach(t => t.stop());
    S.stream = null;
  }

  async function captureTab() {
    const {track, video, fresh} = await tabStream();
    const surface = (track.getSettings && track.getSettings().displaySurface) || '';
    // Let the permission prompt go (first time) and the frame without our
    // toolbar reach the video.
    await sleep(fresh ? 350 : 250);
    await frames(2);
    const c = document.createElement('canvas');
    c.width = video.videoWidth; c.height = video.videoHeight;
    c.getContext('2d').drawImage(video, 0, 0);
    return {method: 'display-media', dataUrl: c.toDataURL('image/png'), ...(surface && surface !== 'browser' ? {surface} : {})};
  }

  const loaded = {};
  function loadLib(name) {
    if (!loaded[name]) {
      loaded[name] = name === 'html2canvas'
        ? new Promise((resolve, reject) => {
          if (window.html2canvas) { resolve(window.html2canvas); return; }
          const s = document.createElement('script');
          s.src = LIBS.html2canvas; s.async = true;
          s.onload = () => (window.html2canvas ? resolve(window.html2canvas) : reject(new Error('html2canvas did not load')));
          s.onerror = () => reject(new Error(`could not load ${LIBS.html2canvas}`));
          document.head.append(s);
        })
        : import(LIBS[name]);
      loaded[name].catch(() => { delete loaded[name]; });
    }
    return loaded[name];
  }

  // Render the page from the DOM (no permission needed), crop it to the
  // viewport and draw the pins and shapes on top.
  async function captureDom() {
    const dpr = devicePixelRatio || 1, w = innerWidth, h = innerHeight, sx = scrollX, sy = scrollY;
    const out = document.createElement('canvas');
    out.width = Math.round(w * dpr); out.height = Math.round(h * dpr);
    const ctx = out.getContext('2d');
    const bg = getComputedStyle(document.body).backgroundColor;
    const pageBg = bg && bg !== 'rgba(0, 0, 0, 0)' ? bg : getComputedStyle(document.documentElement).backgroundColor;
    const errors = [];
    let method = '';
    try {
      const ms = await loadLib('modern-screenshot');
      const canvas = await ms.domToCanvas(document.body, {
        scale: dpr,
        filter: n => n !== host,
        // The clone would get the default 8px body margin; the body's own
        // margin lies outside the box we draw it into anyway.
        style: {margin: '0'},
        backgroundColor: pageBg && pageBg !== 'rgba(0, 0, 0, 0)' ? pageBg : '#fff',
        timeout: 8000,
      });
      // The render starts at the body's top-left, which scrolling has moved.
      const b = document.body.getBoundingClientRect();
      ctx.fillStyle = pageBg && pageBg !== 'rgba(0, 0, 0, 0)' ? pageBg : '#fff';
      ctx.fillRect(0, 0, out.width, out.height);
      ctx.drawImage(canvas, Math.round(b.left * dpr), Math.round(b.top * dpr));
      method = 'modern-screenshot';
    } catch (e) {
      errors.push('modern-screenshot: ' + (e && e.message || e));
    }
    if (!method) {
      try {
        const h2c = await loadLib('html2canvas');
        const canvas = await h2c(document.body, {
          x: sx, y: sy, width: w, height: h, windowWidth: document.documentElement.clientWidth, windowHeight: h,
          scale: dpr, useCORS: true, logging: false, ignoreElements: el => el === host,
        });
        ctx.drawImage(canvas, 0, 0);
        method = 'html2canvas';
      } catch (e) {
        errors.push('html2canvas: ' + (e && e.message || e));
      }
    }
    if (!method) throw new Error(errors.join('; '));
    paint(ctx, dpr, sx, sy, true);
    return {method, dataUrl: out.toDataURL('image/png')};
  }

  async function capture(mode) {
    if (mode === 'none') return {method: 'none', error: 'turned off in the options'};
    const errors = [];
    if (mode === 'auto' || mode === 'tab') {
      try { return await captureTab(); }
      catch (e) { errors.push('tab capture: ' + ((e && (e.name === 'NotAllowedError' ? 'not allowed (denied, or blocked by policy)' : e.message)) || e)); }
      if (mode === 'tab') return {method: 'none', error: errors.join('; ')};
    }
    try { return {...await captureDom(), ...(errors.length ? {fallback: errors.join('; ')} : {})}; }
    catch (e) { errors.push(String(e && e.message || e)); }
    return {method: 'none', error: errors.join('; ')};
  }

  /* -------------------------------------------------------------- send */

  const METHOD_WORDS = {
    'display-media': 'a tab capture',
    'modern-screenshot': 'a page render (modern-screenshot)',
    html2canvas: 'a page render (html2canvas)',
    none: 'no screenshot',
  };

  function batchOf(shot) {
    const {attr, ...context} = CTX || {};
    return {
      version: 1,
      url: location.href,
      title: document.title,
      viewport: {width: innerWidth, height: innerHeight},
      scroll: {x: r1(scrollX), y: r1(scrollY)},
      dpr: devicePixelRatio || 1,
      user_agent: navigator.userAgent,
      time: new Date().toISOString(),
      context: CTX ? context : null,
      capture: {method: shot.method, ...(shot.error ? {error: shot.error} : {}), ...(shot.fallback ? {fallback: shot.fallback} : {}), ...(shot.surface ? {surface: shot.surface} : {})},
      note: S.note,
      pins: S.pins.map(({el, fresh, fx, fy, ...p}) => ({...p, ...(p.url === location.href ? {url: undefined} : {})})),
      shapes: S.shapes.map(s => ({...s, ...attach(s)})),
      screenshot: shot.dataUrl || '',
    };
  }

  async function send() {
    if (S.busy) return;
    if (S.editing) closeEditor(true);
    if (!S.pins.length && !S.shapes.length && !S.note) {
      toast('Nothing to send yet: pin an element (I) or draw something');
      return;
    }
    S.busy = true;
    E.send.disabled = true;
    E.send.textContent = 'Sending…';
    E.menu.hidden = true;
    E.pop.hidden = true;
    setHover(null);
    // Hide the toolbar but keep the pins and drawings in the picture. This
    // runs inside the click, so getDisplayMedia still counts as user-initiated.
    host.classList.add('capturing');
    let shot;
    try {
      shot = await capture(S.capture);
    } finally {
      host.classList.remove('capturing');
    }
    try {
      const r = await fetch(INBOX + '/api/feedback' + (S.deliver ? '' : '?deliver=0'), {
        method: 'POST',
        headers: {...WRITE, 'Content-Type': 'application/json'},
        body: JSON.stringify(batchOf(shot)),
      });
      const res = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(res.error || r.statusText);
      S.pins = []; S.shapes = []; S.undo = []; S.note = '';
      save(); render();
      if (res.id) { S.sent[res.id] = {}; saveSent(); }
      const how = METHOD_WORDS[shot.method] || shot.method;
      const shotLine = `<small>Screenshot: ${esc(how)}${shot.error || shot.fallback ? ' — ' + esc(shot.error || shot.fallback) : ''}</small>`;
      const d = res.delivery;
      if (d && d.sent) {
        // The agent has it: leave the clipboard alone.
        toast(`<span class="msg"><b>Sent ${esc(res.label)} to the agent in ${esc(d.worktree)}</b>${shotLine}</span>`, 6000);
      } else {
        const copied = await copyText(res.prompt);
        const why = d && d.reason ? `<small>Not handed to an agent: ${esc(d.reason)}</small>` : '';
        toast(`<span class="msg"><b>Sent as ${esc(res.label)}</b> · ${copied ? 'prompt copied, paste it to your agent' : 'copy the prompt for your agent'}`
          + why + shotLine + '</span>'
          + (copied ? '' : `<button class="btn primary" data-copy="${esc(res.prompt)}">Copy prompt</button>`), copied ? (why ? 9000 : 6000) : 0);
      }
      loadReplies(true);
    } catch (e) {
      toast(`<span class="msg"><b>Could not send</b>: ${esc(e.message || e)}<small>Is screenshot-inbox running and reachable at ${esc(INBOX)}? Your pins are kept.</small></span>`, 8000);
    } finally {
      S.busy = false;
      E.send.disabled = false;
      E.send.textContent = 'Send';
    }
  }

  /* ----------------------------------------------- the agent's replies */

  let repliesAt = 0;
  async function loadReplies(force) {
    if (!force && Date.now() - repliesAt < 1500) return;
    repliesAt = Date.now();
    try {
      // Only this app's batches: another app may have used this port before.
      const q = CTX && CTX.root ? '?root=' + encodeURIComponent(CTX.root) : '';
      const r = await fetch(INBOX + '/api/feedback/status' + q, {cache: 'no-store'});
      if (!r.ok) return;
      S.batches = (await r.json()).batches || [];
    } catch { return; }
    announce();
    renderGhosts();
  }

  function saveSent() {
    try { sessionStorage.setItem(SENT_KEY, JSON.stringify(S.sent)); } catch {}
  }

  // How each pin state reads on a marker and in words. An unknown state (a
  // newer inbox) shows as its own name, with no mark.
  const MARK = {done: '✓', question: '?', declined: '✕'};
  const mark = g => MARK[g.status] || '';
  const STATE_WORDS = {done: 'done', question: 'the agent has a question', declined: 'declined by the agent'};

  // Tell the user when the agent answers a pin they sent from this tab,
  // whether the toolbar is open or not.
  function announce() {
    const fresh = [];
    const present = new Set(S.batches.map(b => b.id));
    for (const b of S.batches) {
      const seen = S.sent[b.id];
      if (!seen) continue;
      for (const p of b.pins) {
        const before = seen[p.n] || 'open';
        if (p.status === before) continue;
        seen[p.n] = p.status;
        if (p.status !== 'open') fresh.push({...p, label: b.label});
      }
    }
    // Batches deleted from the inbox, or too old to be listed, are done.
    for (const id of Object.keys(S.sent)) if (!present.has(id)) delete S.sent[id];
    saveSent();
    if (!fresh.length) return;
    const head = fresh.length === 1
      ? `${esc(fresh[0].label)}.${fresh[0].n} ${mark(fresh[0])} ${esc(STATE_WORDS[fresh[0].status] || fresh[0].status)}`
      : `The agent answered ${fresh.length} pins`;
    const cut = s => (s.length > 140 ? s.slice(0, 139) + '…' : s);
    const lines = fresh.slice(0, 3).map(g => `<small>${fresh.length > 1 ? `<b>${esc(g.label)}.${g.n} ${mark(g)}</b> ` : ''}${esc(cut(g.reply || g.note || ''))}</small>`).join('');
    const show = S.open && S.showReplies ? '' : '<button class="btn primary" data-act="show-replies">Show</button>';
    toast(`<span class="msg"><b>${head}</b>${lines}</span>${show}`, fresh.some(g => g.status !== 'done') ? 12000 : 6000);
  }

  // While the agent works, look for its answers: every few seconds while a
  // batch sent from this tab has open pins, or while the toolbar shows pins
  // of this page that are still open.
  function waiting() {
    for (const id of Object.keys(S.sent)) {
      const b = S.batches.find(x => x.id === id);
      if (!b || b.pins.some(p => p.status === 'open')) return true;
    }
    return S.open && ghostPins().some(g => g.status === 'open');
  }
  setInterval(() => { if (!document.hidden && waiting()) loadReplies(true); }, 2500);
  document.addEventListener('visibilitychange', () => { if (!document.hidden && waiting()) loadReplies(true); });

  // Sent pins on this page, coloured by the status the agent gave them.
  function ghostPins() {
    const out = [];
    for (const b of S.batches) {
      // Each pin shows on the page it was made on. An older inbox does not
      // send routes: then the batch's page stands for all its pins.
      const fallback = routeOf(b.url);
      for (const p of b.pins) if ((p.route || fallback) === here()) out.push({...p, label: b.label, id: b.id});
    }
    return out;
  }
  function renderGhosts() {
    const ghosts = ghostPins();
    const answered = ghosts.filter(g => g.status !== 'open');
    E.replies.hidden = !ghosts.length;
    E.replies.setAttribute('aria-pressed', String(S.showReplies));
    if (ghosts.length) {
      const n = k => ghosts.filter(g => g.status === k).length;
      const done = n('done'), q = n('question'), no = n('declined');
      E.replies.textContent = `Replies ${done}✓${q ? ` ${q}?` : ''}${no ? ` ${no}✕` : ''}${ghosts.length - answered.length ? ` ${ghosts.length - answered.length}…` : ''}`;
    }
    E.ghosts.replaceChildren();
    if (!S.showReplies || !S.open) return;
    // Pins of several batches on one element would cover each other: put
    // them side by side, newest first.
    const placed = [];
    for (const g of ghosts) {
      let v = g.point ? {x: g.point.x - scrollX, y: g.point.y - scrollY} : null;
      try {
        const el = g.selector && document.querySelector(g.selector);
        if (el && g.point && g.rect) {
          const r = el.getBoundingClientRect();
          v = {x: r.left + (g.point.x - g.rect.x), y: r.top + (g.point.y - g.rect.y)};
        }
      } catch {}
      if (!v) continue;
      const n = document.createElement('button');
      n.className = `pin ghost ${/^[a-z]+$/.test(g.status) ? g.status : ''}`;
      n.textContent = `${g.label}.${g.n}${mark(g) ? ' ' + mark(g) : ''}`;
      const w = n.textContent.length * 7 + 14;
      v = {x: v.x, y: v.y + 22};
      for (let hit = true; hit;) {
        hit = false;
        for (const q of placed) {
          if (Math.abs(q.y - v.y) < 24 && v.x < q.x + q.w / 2 + w / 2 + 4 && v.x > q.x - q.w / 2 - w / 2 - 4) { v.x = q.x + q.w / 2 + w / 2 + 4; hit = true; }
        }
      }
      placed.push({...v, w});
      n.style.transform = `translate(${v.x}px, ${v.y}px)`;
      n.title = g.reply ? `${g.note}\n→ ${g.reply}` : g.note;
      const at = v;
      n.addEventListener('click', e => { e.stopPropagation(); showGhost(g, at); });
      E.ghosts.append(n);
    }
  }
  // A sent pin: the note, the conversation with the agent, and a box to
  // answer its question, say a done pin is not fixed, or reopen a declined
  // one (which needs a reason; the agent's stays in the thread).
  function showGhost(g, v) {
    closeEditor(true);
    const word = {done: 'Done', question: 'Question', open: 'Open', declined: 'Declined'}[g.status] || String(g.status || 'Open');
    const thread = g.thread && g.thread.length ? g.thread : (g.reply ? [{from: 'agent', text: g.reply}] : []);
    const verb = {question: 'Answer', done: 'Not fixed', declined: 'Reopen'}[g.status] || 'Add';
    const hint = {question: 'Your answer', done: 'What is still wrong? (optional)', declined: 'Why it should be done after all'}[g.status] || 'Add to this pin';
    E.pop.innerHTML = `<h4><b>${esc(g.label)} · pin ${g.n}</b><span>${esc(word)}</span><span class="src">${esc(g.source || '')}</span></h4>`
      + `<p>${esc(g.note || '(no note)')}</p>`
      + (thread.length
        ? thread.map(m => `<div class="reply ${m.from}"><small>${m.from === 'user' ? 'You' : 'Agent'}</small>${esc(m.text)}</div>`).join('')
        : '<div class="reply">No reply yet.</div>')
      + `<textarea class="answer" placeholder="${hint}" spellcheck="true"></textarea>`
      + `<div class="row"><button class="btn" data-act="close-ghost">Close</button><span class="grow"></span><span>⇧↵ new line</span><button class="btn primary" data-act="answer">${verb} ↵</button></div>`;
    E.pop.hidden = false;
    placePop(v.x, v.y);
    const ta = E.pop.querySelector('textarea');
    ta.addEventListener('keydown', e => {
      if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); answer(g, ta.value); }
      else if (e.key === 'Escape') { e.preventDefault(); E.pop.hidden = true; E.pop.innerHTML = ''; }
    });
    E.pop.querySelector('[data-act="answer"]').addEventListener('click', () => answer(g, ta.value));
    setTimeout(() => ta.focus(), 0);
  }

  async function answer(g, text) {
    text = text.trim() || (g.status === 'done' ? 'Not fixed.' : '');
    if (!text) { toast(g.status === 'declined' ? 'Say why it should be done, to reopen it' : 'Write your answer first'); return; }
    const btn = E.pop.querySelector('[data-act="answer"]');
    if (btn) btn.disabled = true;
    try {
      const r = await fetch(INBOX + '/api/feedback/answer' + (S.deliver ? '' : '?deliver=0'), {
        method: 'POST',
        headers: {...WRITE, 'Content-Type': 'application/json'},
        body: JSON.stringify({id: g.id, pin: g.n, text}),
      });
      const res = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(res.error || r.statusText);
      E.pop.hidden = true; E.pop.innerHTML = '';
      // Watch for the agent's next answer on this pin.
      (S.sent[g.id] = S.sent[g.id] || {})[g.n] = 'open';
      saveSent();
      const d = res.delivery, name = `${esc(g.label)}.${g.n}`;
      if (d && d.sent) toast(`<span class="msg"><b>Sent your answer on ${name} to the agent in ${esc(d.worktree)}</b></span>`, 6000);
      else {
        const copied = await copyText(res.prompt);
        toast(`<span class="msg"><b>Answer saved on ${name}</b> · ${copied ? 'prompt copied, paste it to your agent' : 'copy the prompt for your agent'}`
          + (d && d.reason ? `<small>Not handed to an agent: ${esc(d.reason)}</small>` : '') + '</span>'
          + (copied ? '' : `<button class="btn primary" data-copy="${esc(res.prompt)}">Copy prompt</button>`), copied ? 9000 : 0);
      }
      loadReplies(true);
    } catch (e) {
      if (btn) btn.disabled = false;
      toast(`<span class="msg"><b>Could not send your answer</b>: ${esc(e.message || e)}</span>`, 8000);
    }
  }

  /* -------------------------------------------------------------- boot */

  window.__inboxAnnotate = {toggle: () => setOpen(!S.open), open: () => setOpen(true), close: () => setOpen(false), state: S};
  document.documentElement.append(host);
  sizeInk();
  const restored = restore();
  try { S.sent = JSON.parse(sessionStorage.getItem(SENT_KEY) || '{}') || {}; } catch {}
  setOpen(false);
  // A reload while the agent works (an edit Vite cannot hot-swap) keeps watching.
  if (Object.keys(S.sent).length) loadReplies(true);
  // Opened from a bookmarklet, or work came back after a reload: show it.
  if (!CTX || restored) {
    setOpen(true);
    const n = (k, word) => (k ? `${k} ${word}${k === 1 ? '' : 's'}` : '');
    if (restored) toast(`Restored ${[n(S.pins.length, 'pin'), n(S.shapes.length, 'drawing')].filter(Boolean).join(' and ')} from before the reload`);
  }
})();
