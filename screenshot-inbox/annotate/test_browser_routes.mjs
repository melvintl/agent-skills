// Pins, drawings and replies stay on the page (route) they were made on, in
// a real browser. See browser.mjs for the set-up; run with:
//
//   node --test screenshot-inbox/annotate/test_browser_routes.mjs

import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import { ROOT, loadPlaywright, overlay, skipUnless, startRig } from './browser.mjs';

const { pw, why } = await loadPlaywright();
const opts = skipUnless(why);
let rig;
before(async () => { if (pw) rig = await startRig(pw); });
after(async () => { if (rig) await rig.stop(); });

const pin = (page, sel, note) => overlay.pinAndWrite(page, sel, note);

// Go to another hash route, the way a link would.
async function hash(page, h) {
  await page.evaluate(h => { location.hash = h; }, h);
  await page.waitForFunction(h => document.getElementById('title').textContent.endsWith(h), h);
}
// The numbers on the pin markers shown now.
const shown = page => page.evaluate(() => [...document.querySelector('inbox-annotate').shadowRoot.querySelectorAll('.pins .pin')].map(n => n.textContent));
const countText = page => page.evaluate(() => document.querySelector('inbox-annotate').shadowRoot.querySelector('.count').textContent);
// The reply markers (sent pins) shown now.
const ghosts = page => page.evaluate(() => [...document.querySelector('inbox-annotate').shadowRoot.querySelectorAll('.ghosts .pin')].map(n => n.textContent));
// Whether the drawing layer has ink at a viewport point.
const inkAt = (page, x, y) => page.evaluate(([x, y]) => {
  const c = document.querySelector('inbox-annotate').shadowRoot.querySelector('.ink');
  const d = devicePixelRatio || 1;
  return c.getContext('2d').getImageData(Math.round(x * d), Math.round(y * d), 1, 1).data[3] > 0;
}, [x, y]);

// Draw a box 12px around an element with the Box tool, then go back to Inspect.
async function boxAround(page, selector) {
  const r = await page.locator(selector).boundingBox();
  await page.keyboard.press('b');
  await page.mouse.move(r.x - 12, r.y - 12);
  await page.mouse.down();
  await page.mouse.move(r.x + r.width / 2, r.y + r.height / 2, { steps: 3 });
  await page.mouse.move(r.x + r.width + 12, r.y + r.height + 12, { steps: 3 });
  await page.mouse.up();
  await page.keyboard.press('i');
  return { x: r.x - 12, y: r.y + r.height / 2 };   // a point on its left edge
}

test('hash routes: each pin and drawing shows only on its own route', opts, async () => {
  const page = await rig.page('routes#/a');
  await overlay.toggle(page);
  await pin(page, '#item', 'on a');
  const edgeA = await boxAround(page, '#title');
  assert.deepEqual(await shown(page), ['1']);
  assert.equal(await inkAt(page, edgeA.x, edgeA.y), true);

  await hash(page, '#/b');
  assert.deepEqual(await shown(page), []);
  assert.equal(await inkAt(page, edgeA.x, edgeA.y), false);
  assert.match(await countText(page), /\(1 on other pages\)/);
  await pin(page, '#item', 'on b');
  const edgeB = await boxAround(page, '#note');

  await hash(page, '#!/c');
  assert.deepEqual(await shown(page), []);
  assert.match(await countText(page), /\(2 on other pages\)/);

  await hash(page, '#/a');
  assert.deepEqual(await shown(page), ['1']);
  assert.equal(await inkAt(page, edgeA.x, edgeA.y), true);
  assert.equal(await inkAt(page, edgeB.x, edgeB.y), false);
  await hash(page, '#/b');
  assert.deepEqual(await shown(page), ['2']);
  assert.equal(await inkAt(page, edgeB.x, edgeB.y), true);

  const items = await page.evaluate(() => ({
    pins: window.__inboxAnnotate.state.pins.map(p => p.route),
    shapes: window.__inboxAnnotate.state.shapes.map(s => s.route),
  }));
  assert.deepEqual(items, { pins: ['/routes#/a', '/routes#/b'], shapes: ['/routes#/a', '/routes#/b'] });
  assert.deepEqual(page.errors, []);
  await page.context().close();
});

test('pathnames split pages, plain anchors and queries do not', opts, async () => {
  const page = await rig.page('routes/one');
  await overlay.toggle(page);
  await pin(page, '#item', 'on one');
  // An ordinary anchor is the same page.
  await page.evaluate(() => { location.hash = '#section'; });
  await page.evaluate(() => { location.hash = ''; window.scrollTo(0, 0); });
  assert.deepEqual(await shown(page), ['1']);
  // pushState to another path: the overlay notices on its next tick.
  await page.evaluate(() => window.go('/routes/two?tab=2'));
  await page.waitForFunction(() => document.querySelector('inbox-annotate').shadowRoot.querySelectorAll('.pins .pin').length === 0, null, { timeout: 2000 });
  await pin(page, '#item', 'on two');
  // The same path with another query is the same page.
  await page.evaluate(() => window.go('/routes/two?tab=3'));
  await page.waitForTimeout(500);
  assert.deepEqual(await shown(page), ['2']);
  await page.goBack();
  await page.goBack();
  await page.waitForFunction(() => location.pathname === '/routes/one');
  await page.waitForFunction(() => document.querySelector('inbox-annotate').shadowRoot.querySelector('.pins .pin')?.textContent === '1', null, { timeout: 2000 });
  assert.deepEqual((await overlay.pins(page)).map(p => p.route), ['/routes/one', '/routes/two']);
  await page.context().close();
});

test('a batch from two routes keeps them, and each reply shows on its own route', opts, async () => {
  const page = await rig.page('routes#/a');
  await overlay.toggle(page);
  await pin(page, '#item', 'fix on a');
  await boxAround(page, '#item');
  await hash(page, '#/b');
  await pin(page, '#item', 'fix on b');
  await page.keyboard.press('a');                          // an arrow on B, at nothing pinned
  await page.mouse.move(600, 500);
  await page.mouse.down();
  await page.mouse.move(650, 450, { steps: 3 });
  await page.mouse.up();
  const toast = await overlay.send(page);
  const label = toast.match(/F\d+/)[0];

  const batch = rig.batch(label);
  assert.match(batch.url, /\/routes#\/b$/);
  assert.deepEqual(batch.pins.map(p => p.route), ['/routes#/a', '/routes#/b']);
  assert.deepEqual(batch.shapes.map(s => [s.route, s.pin]), [['/routes#/a', 1], ['/routes#/b', null]]);

  const status = await page.evaluate(async ([inbox, root]) => (await (await fetch(`${inbox}/api/feedback/status?root=${encodeURIComponent(root)}`)).json()).batches, [rig.inboxUrl, ROOT]);
  const sent = status.find(b => b.label === label);
  assert.deepEqual(sent.pins.map(p => p.route), ['/routes#/a', '/routes#/b']);

  const md = rig.cli('feedback', label);
  assert.match(md, /- Pages: pin 1 was made on another page than `\/routes#\/b`, where Send was pressed; the screenshot shows only `\/routes#\/b`/);
  assert.match(md, /## Pin 1 · open\n\n> fix on a\n\n- Page: `\/routes#\/a` \(not the page in the screenshot\)/);
  assert.doesNotMatch(md, /## Pin 2 · open\n\n> fix on b\n\n- Page:/);

  rig.cli('feedback', label, '--pin', '1', '--status', 'done', '--reply', 'fixed on a');
  rig.cli('feedback', label, '--pin', '2', '--status', 'question', '--reply', 'which b?');
  // Same element (#item) on both routes: the replies must not cross over.
  await page.waitForFunction(l => [...document.querySelector('inbox-annotate').shadowRoot.querySelectorAll('.ghosts .pin')].some(n => n.textContent === l + '.2 ?'), label, { timeout: 6000 });
  assert.deepEqual(await ghosts(page), [`${label}.2 ?`]);
  await hash(page, '#/a');
  await page.waitForFunction(l => [...document.querySelector('inbox-annotate').shadowRoot.querySelectorAll('.ghosts .pin')].some(n => n.textContent === l + '.1 ✓'), label, { timeout: 3000 });
  assert.deepEqual(await ghosts(page), [`${label}.1 ✓`]);

  // After a reload on B, still only B's.
  await hash(page, '#/b');
  await page.reload();
  await page.waitForFunction(() => window.__inboxAnnotate);
  await overlay.toggle(page);
  await page.waitForFunction(l => [...document.querySelector('inbox-annotate').shadowRoot.querySelectorAll('.ghosts .pin')].some(n => n.textContent === l + '.2 ?'), label, { timeout: 3000 });
  assert.deepEqual(await ghosts(page), [`${label}.2 ?`]);
  await page.context().close();
});

test('an older batch: a pin with its own URL shows there, the others on the batch page', opts, async () => {
  const page = await rig.page('routes#/b');
  const at = { point: { x: 100, y: 120 }, rect: { x: 24, y: 100, width: 80, height: 40 }, selector: '#item', tag: 'button' };
  rig.writeBatch('F40', {
    url: `${rig.appUrl}/routes#/b`, origin: rig.appUrl, context: { root: ROOT },
    pins: [
      { n: 1, note: 'legacy on a', url: `${rig.appUrl}/routes#/a`, ...at },
      { n: 2, note: 'legacy on b', ...at },
      // Malformed or foreign metadata falls back to the batch's page.
      { n: 3, note: 'bad route', route: 42, url: 'javascript:alert(1)', ...at },
      { n: 4, note: 'foreign url', url: 'http://evil.example/routes#/a', ...at },
    ],
    shapes: [{ type: 'box', x: 1, y: 1, width: 20, height: 20, pin: null }],
  }, { pins: { 1: { status: 'done', reply: 'ok' }, 2: { status: 'done', reply: 'ok' }, 3: { status: 'done', reply: 'ok' }, 4: { status: 'done', reply: 'ok' } } });
  // A batch from another origin never shows.
  rig.writeBatch('F41', { url: 'http://localhost:1/routes#/b', origin: 'http://localhost:1', context: { root: ROOT }, pins: [{ n: 1, note: 'elsewhere', ...at }] }, { pins: { 1: { status: 'done' } } });
  await overlay.toggle(page);
  // Only F40 and F41 matter here; other tests' batches share this inbox.
  const mine = async () => (await ghosts(page)).filter(t => /^F4[01]\./.test(t)).sort();
  await page.waitForFunction(() => [...document.querySelector('inbox-annotate').shadowRoot.querySelectorAll('.ghosts .pin')].some(n => n.textContent.startsWith('F40.')), null, { timeout: 3000 });
  assert.deepEqual(await mine(), ['F40.2 ✓', 'F40.3 ✓', 'F40.4 ✓']);
  await hash(page, '#/a');
  await page.waitForFunction(() => [...document.querySelector('inbox-annotate').shadowRoot.querySelectorAll('.ghosts .pin')].some(n => n.textContent === 'F40.1 ✓'), null, { timeout: 3000 });
  assert.deepEqual(await mine(), ['F40.1 ✓']);
  const md = rig.cli('feedback', 'F40');
  assert.match(md, /## Pin 1 · done\n\n> legacy on a\n\n- Page: `\/routes#\/a`/);
  assert.match(md, /the page it was drawn on was not recorded/);
  assert.deepEqual(page.errors, []);
  await page.context().close();
});

test('the unsent draft spans routes, survives reloads once, and stays with its app', opts, async () => {
  const page = await rig.page('routes#/a');
  await overlay.toggle(page);
  await pin(page, '#item', 'draft a');
  await hash(page, '#/b');
  await pin(page, '#item', 'draft b');

  for (let i = 0; i < 2; i++) {
    await page.reload();
    await page.waitForFunction(() => window.__inboxAnnotate);
    assert.match(await overlay.toast(page), /Restored 2 pins/);
    assert.deepEqual((await overlay.pins(page)).map(p => [p.note, p.route]), [['draft a', '/routes#/a'], ['draft b', '/routes#/b']]);
    assert.deepEqual(await shown(page), ['2']);
  }
  // A full load of another path in the same tab: the same draft.
  await page.goto(`${rig.appUrl}/routes/other`);
  await page.waitForFunction(() => window.__inboxAnnotate);
  assert.equal((await overlay.pins(page)).length, 2);
  assert.deepEqual(await shown(page), []);
  // Another app on the same port (another Vite root): not its draft.
  await page.goto(`${rig.appUrl}/routes/other?root=/tmp/another-app`);
  await page.waitForFunction(() => window.__inboxAnnotate);
  assert.deepEqual(await overlay.pins(page), []);
  await page.goto(`${rig.appUrl}/routes#/a`);
  await page.waitForFunction(() => window.__inboxAnnotate);
  assert.deepEqual((await overlay.pins(page)).map(p => p.note), ['draft a', 'draft b']);
  await page.context().close();
});

test('a draft saved before routes is moved over once, with its routes', opts, async () => {
  const page = await rig.page('routes/legacy');
  const app = rig.appUrl;
  await page.evaluate(app => {
    sessionStorage.setItem('inbox-annotate:draft:/routes/legacy', JSON.stringify({
      pins: [
        { n: 1, note: 'old here', url: `${app}/routes/legacy`, path: '/routes/legacy', tag: 'button', selector: '#item', point: { x: 50, y: 120 }, rect: { x: 24, y: 100, width: 80, height: 40 }, fx: 0.5, fy: 0.5 },
        { n: 2, note: 'old hash', url: `${app}/routes/legacy#/x`, path: '/routes/legacy', tag: 'button', selector: '#item', point: { x: 60, y: 120 }, rect: { x: 24, y: 100, width: 80, height: 40 }, fx: 0.5, fy: 0.5 },
      ],
      shapes: [{ type: 'box', path: '/routes/legacy', x: 10, y: 10, width: 50, height: 50 }],
      note: 'old note',
    }));
  }, app);
  await page.reload();
  await page.waitForFunction(() => window.__inboxAnnotate);
  const st = await page.evaluate(() => ({
    pins: window.__inboxAnnotate.state.pins.map(p => [p.note, p.route, 'path' in p]),
    shapes: window.__inboxAnnotate.state.shapes.map(s => [s.route, 'path' in s]),
    note: window.__inboxAnnotate.state.note,
    keys: Object.keys(sessionStorage).filter(k => k.includes('draft')).sort(),
  }));
  assert.deepEqual(st.pins, [['old here', '/routes/legacy', false], ['old hash', '/routes/legacy#/x', false]]);
  assert.deepEqual(st.shapes, [['/routes/legacy', false]]);
  assert.equal(st.note, 'old note');
  assert.deepEqual(st.keys, [`inbox-annotate:draft:v2:${ROOT}`]);
  await page.reload();
  await page.waitForFunction(() => window.__inboxAnnotate);
  assert.equal((await overlay.pins(page)).length, 2, 'not duplicated');
  await page.context().close();
});
