// Shared set-up for the overlay's browser tests (test_browser_*.mjs).
//
// Starts a real Screenshot Inbox on a free loopback port, with a temporary
// data directory and delivery to agents turned off, and serves the static
// pages in fixtures/ from a second loopback port, so the overlay talks to
// the inbox cross-origin exactly as it does from an app's dev server. Pages
// load annotate.js from the inbox, as the Vite plugin makes them do.
//
// Needs Playwright (a dev dependency of this package) and its Chromium:
//
//   cd screenshot-inbox/annotate && npm ci && npx playwright install chromium
//
// Without them the tests skip, unless INBOX_BROWSER_TESTS=require (as CI
// sets), which makes a missing browser a failure.

import assert from 'node:assert/strict';
import { execFileSync, spawn } from 'node:child_process';
import { mkdirSync, mkdtempSync, readFileSync, rmSync, existsSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:http';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const INBOX_PY = path.join(HERE, '..', 'screenshot_inbox.py');
const FIXTURES = path.join(HERE, 'fixtures');
export const ROOT = '/tmp/inbox-annotate-fixture';

// Playwright, or null with the reason it is missing.
export async function loadPlaywright() {
  let pw;
  try {
    pw = await import('playwright');
  } catch (e) {
    return { pw: null, why: 'playwright is not installed (cd screenshot-inbox/annotate && npm ci)' };
  }
  try {
    const browser = await pw.chromium.launch();
    await browser.close();
  } catch (e) {
    return { pw: null, why: `Chromium does not start (npx playwright install chromium): ${String(e.message || e).split('\n')[0]}` };
  }
  return { pw, why: '' };
}

// The options for node:test's test(): skip, or fail when the run requires them.
export function skipUnless(why) {
  if (!why) return {};
  if (process.env.INBOX_BROWSER_TESTS === 'require') throw new Error(`browser tests required: ${why}`);
  return { skip: why };
}

function freePort() {
  return new Promise((resolve, reject) => {
    const s = createServer();
    s.listen(0, '127.0.0.1', () => { const { port } = s.address(); s.close(() => resolve(port)); });
    s.on('error', reject);
  });
}

async function waitFor(url, ms = 10000) {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    try { if ((await fetch(url)).ok) return; } catch {}
    await new Promise(r => setTimeout(r, 100));
  }
  throw new Error(`${url} did not answer`);
}

// The inbox, the fixture server and one browser, for one test file.
export async function startRig(pw) {
  const data = mkdtempSync(path.join(tmpdir(), 'inbox-browser-'));
  const inboxPort = await freePort();
  const inbox = spawn('python3', ['-B', INBOX_PY, 'serve', '--host', '127.0.0.1', '--port', String(inboxPort), '--no-deliver'], {
    env: { ...process.env, SCREENSHOT_INBOX_DIR: data, WHITEBOARD_DIR: path.join(data, 'wb') },
    stdio: ['ignore', 'ignore', 'pipe'],
  });
  let stderr = '';
  inbox.stderr.on('data', d => { stderr += d; });
  const inboxUrl = `http://127.0.0.1:${inboxPort}`;
  try {
    await waitFor(`${inboxUrl}/annotate.js`);
  } catch (e) {
    inbox.kill();
    throw new Error(`${e.message}: ${stderr}`);
  }

  // Fixtures: /<name>.html, and any other path under a fixture's name serves
  // that fixture too (/routes/a and /routes/b are both routes.html).
  const fixtures = createServer((req, res) => {
    const url = new URL(req.url, 'http://x');
    const name = url.pathname.split('/')[1].replace(/\.html$/, '') || 'index';
    const file = path.join(FIXTURES, `${name}.html`);
    if (!/^[a-z0-9-]+$/.test(name) || !existsSync(file)) { res.writeHead(404); res.end('no fixture'); return; }
    const html = readFileSync(file, 'utf8').replaceAll('__INBOX__', inboxUrl).replaceAll('__ROOT__', ROOT);
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8', 'cache-control': 'no-store' });
    res.end(html);
  });
  const appPort = await freePort();
  await new Promise(r => fixtures.listen(appPort, '127.0.0.1', r));
  const appUrl = `http://localhost:${appPort}`;

  const browser = await pw.chromium.launch();
  return {
    data, inboxUrl, appUrl, browser,
    // A fresh context per test: its own storage, nothing from other hosts.
    async page(fixture, { width = 1000, height = 700 } = {}) {
      const context = await browser.newContext({ viewport: { width, height } });
      context.setDefaultTimeout(5000);
      await context.addInitScript(() => {
        try { localStorage.setItem('inbox-annotate:capture', JSON.stringify('none')); } catch {}
      });
      await context.route(/^https?:\/\/(?!(localhost|127\.0\.0\.1)[:/])/, r => r.abort());
      const page = await context.newPage();
      page.errors = [];
      page.on('pageerror', e => page.errors.push(String(e)));
      if (fixture) await gotoFixture(page, `${appUrl}/${fixture}`);
      return page;
    },
    batch(label) {
      return JSON.parse(readFileSync(path.join(data, 'feedback', label, 'batch.json'), 'utf8'));
    },
    hasBatch(label) {
      return existsSync(path.join(data, 'feedback', label, 'batch.json'));
    },
    // Write a batch as an older overlay or inbox would have stored it.
    writeBatch(label, meta, status) {
      const dir = path.join(data, 'feedback', label);
      mkdirSync(dir, { recursive: true });
      writeFileSync(path.join(dir, 'batch.json'), JSON.stringify({ id: label.slice(1).padStart(12, '0'), label, created_at: new Date().toISOString(), file: '', ...meta }));
      if (status) writeFileSync(path.join(dir, 'status.json'), JSON.stringify(status));
    },
    // The screenshot-inbox command, on this rig's data; its stdout.
    cli(...args) {
      return execFileSync('python3', ['-B', INBOX_PY, ...args], {
        env: { ...process.env, SCREENSHOT_INBOX_DIR: data, WHITEBOARD_DIR: path.join(data, 'wb') }, encoding: 'utf8',
      });
    },
    async stop() {
      await browser.close().catch(() => {});
      await new Promise(r => fixtures.close(r));
      inbox.kill();
      await new Promise(r => (inbox.exitCode !== null ? r() : inbox.on('exit', r)));
      rmSync(data, { recursive: true, force: true });
    },
  };
}

export async function gotoFixture(page, url) {
  await page.goto(url);
  await page.waitForFunction(() => window.__inboxAnnotate);
}

/* ----------------------------------------- driving the overlay for real */

export const overlay = {
  // Alt+A, the real shortcut, wherever focus is.
  async toggle(page) { await page.keyboard.press('Alt+KeyA'); },
  async isOpen(page) { return page.evaluate(() => window.__inboxAnnotate.state.open); },
  async tool(page) { return page.evaluate(() => window.__inboxAnnotate.state.tool); },
  // Pins as plain data.
  async pins(page) {
    return page.evaluate(() => window.__inboxAnnotate.state.pins.map(p => ({ n: p.n, note: p.note, tag: p.tag, text: p.text, selector: p.selector, route: p.route })));
  },
  // Click the element the way a person does: the mouse at its centre.
  async clickAt(page, selector) {
    const box = await page.locator(selector).first().boundingBox();
    if (!box) throw new Error(`${selector} has no box`);
    await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
  },
  // The element in the overlay's shadow root that has focus, if any.
  async focused(page) {
    return page.evaluate(() => {
      const host = document.querySelector('inbox-annotate');
      const a = host && host.shadowRoot.activeElement;
      return a ? a.localName + (a.className ? '.' + a.className : '') : null;
    });
  },
  // How many overlay hosts the page has, and where the one lives.
  async host(page) {
    return page.evaluate(() => {
      const hosts = document.querySelectorAll('inbox-annotate');
      const h = hosts[0];
      let popover = false;
      try { popover = !!h && h.matches(':popover-open'); } catch {}
      return { count: hosts.length, parent: h && h.parentElement ? (h.parentElement.id || h.parentElement.localName) : null, popover };
    });
  },
  async toast(page) {
    return page.evaluate(() => {
      const t = document.querySelector('inbox-annotate').shadowRoot.querySelector('.toast');
      return t.hidden ? '' : t.textContent;
    });
  },
  // With Inspect on, pin the element under the selector's centre and write
  // the note in its editor, then press Enter; the new pin.
  async pinAndWrite(page, selector, note) {
    const before = (await overlay.pins(page)).length;
    await overlay.clickAt(page, selector);
    await page.waitForFunction(n => window.__inboxAnnotate.state.pins.length === n + 1, before, { timeout: 2000 });
    // The editor focuses its box right after it opens.
    await page.waitForFunction(() => document.querySelector('inbox-annotate').shadowRoot.activeElement?.localName === 'textarea', null, { timeout: 1000 }).catch(() => {});
    assert.equal(await overlay.focused(page), 'textarea', 'the note box has focus');
    await page.keyboard.type(note);
    assert.equal(await overlay.focused(page), 'textarea', 'focus stayed in the note box while typing');
    await page.keyboard.press('Enter');
    const pins = await overlay.pins(page);
    return pins[pins.length - 1];
  },
  // Press Send in the toolbar, then wait for its toast.
  async send(page) {
    await page.locator('inbox-annotate .bar .send').click();
    await page.waitForFunction(() => !window.__inboxAnnotate.state.busy && !document.querySelector('inbox-annotate').shadowRoot.querySelector('.toast').hidden);
    return overlay.toast(page);
  },
};
