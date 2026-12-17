// The overlay in and around modals, in a real browser. See browser.mjs for
// the set-up; run with:
//
//   node --test screenshot-inbox/annotate/test_browser_modal.mjs

import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import { loadPlaywright, overlay, skipUnless, startRig } from './browser.mjs';

const { pw, why } = await loadPlaywright();
const opts = skipUnless(why);
let rig;
before(async () => { if (pw) rig = await startRig(pw); });
after(async () => { if (rig) await rig.stop(); });

const NOTE = 'Pad it 12px, not 8: "tight", isn\'t it?';

// With Inspect on, pin the element and write NOTE in its editor.
async function pinAndWrite(page, selector, note = NOTE) {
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
}

test('control: with no modal, pin, type and send', opts, async () => {
  const page = await rig.page('modal.html');
  await overlay.toggle(page);
  const pin = await pinAndWrite(page, '#plain');
  assert.equal(pin.note, NOTE);
  const toast = await overlay.send(page);
  assert.match(toast, /Sent as F\d+/);
  const batch = rig.batch(toast.match(/F\d+/)[0]);
  assert.equal(batch.pins[0].source.file, 'src/Page.tsx');
  assert.equal((await overlay.host(page)).parent, 'html');
  await page.context().close();
});

test('a native modal open before the toolbar opens: pin, type and send', opts, async () => {
  const page = await rig.page('modal.html');
  await overlay.clickAt(page, '#open');
  assert.equal(await page.evaluate(() => document.getElementById('dlg').matches(':modal')), true);
  await overlay.toggle(page);
  assert.equal(await overlay.isOpen(page), true);
  assert.equal(await overlay.tool(page), 'inspect');
  const pin = await pinAndWrite(page, '#inside');
  assert.equal(pin.tag, 'button');
  assert.equal(pin.note, NOTE);
  assert.match(pin.text, /Inside button/);
  const toast = await overlay.send(page);
  assert.match(toast, /Sent as F\d+/);
  const label = toast.match(/F\d+/)[0];
  const batch = rig.batch(label);
  assert.equal(batch.pins.length, 1);
  assert.equal(batch.pins[0].note, NOTE);
  assert.equal(batch.pins[0].source.file, 'src/Dialog.tsx');
  assert.deepEqual(page.errors, []);
  await page.context().close();
});

test('inside a native modal, Escape closes the note and stops the tool, not the dialog', opts, async () => {
  const page = await rig.page('modal.html');
  await overlay.clickAt(page, '#open');
  await overlay.toggle(page);
  await overlay.clickAt(page, '#inside');
  await page.waitForFunction(() => document.querySelector('inbox-annotate').shadowRoot.activeElement?.localName === 'textarea');
  await page.keyboard.type('x');
  await page.keyboard.press('Escape');                   // closes the note, keeps the pin
  assert.equal(await page.evaluate(() => document.getElementById('dlg').open), true);
  assert.equal((await overlay.pins(page)).length, 1);
  await page.keyboard.press('Escape');                   // stops inspecting
  assert.equal(await overlay.tool(page), null);
  assert.equal(await page.evaluate(() => document.getElementById('dlg').open), true);
  await page.context().close();
});

test('a native modal opened while the toolbar is open', opts, async () => {
  const page = await rig.page('modal.html');
  await overlay.toggle(page);
  await page.keyboard.press('Escape');                 // stop inspecting: use the app
  assert.equal(await overlay.tool(page), null);
  await overlay.clickAt(page, '#open');
  assert.equal(await page.evaluate(() => document.getElementById('dlg').open), true);
  await page.locator('inbox-annotate .bar [data-tool=inspect]').click();
  const pin = await pinAndWrite(page, '#inside');
  assert.equal(pin.note, NOTE);
  assert.equal((await overlay.host(page)).count, 1);
  await page.context().close();
});

test('closing or removing the modal returns the overlay to the page, with the draft', opts, async () => {
  const page = await rig.page('modal.html');
  await overlay.clickAt(page, '#open');
  await overlay.toggle(page);
  await pinAndWrite(page, '#inside', 'inside');

  // Closed (hidden, still in the DOM).
  await page.evaluate(() => document.getElementById('dlg').close());
  await page.waitForFunction(() => document.querySelector('inbox-annotate').parentElement === document.documentElement);
  await pinAndWrite(page, '#plain', 'plain after close');

  // Opened again, then removed with the overlay inside it.
  await page.keyboard.press('Escape');
  await overlay.clickAt(page, '#open');
  await page.locator('inbox-annotate .bar [data-tool=inspect]').click();
  await page.waitForFunction(() => document.querySelector('inbox-annotate').parentElement.id === 'dlg');
  await page.evaluate(() => document.getElementById('dlg').remove());
  await page.waitForFunction(() => document.querySelector('inbox-annotate')?.parentElement === document.documentElement);
  await pinAndWrite(page, '#after', 'after removal');

  const pins = await overlay.pins(page);
  assert.deepEqual(pins.map(p => p.note), ['inside', 'plain after close', 'after removal']);
  assert.deepEqual(await overlay.host(page), { count: 1, parent: 'html', popover: false });
  // The pins sit on their elements.
  const placed = await page.evaluate(() => {
    const host = document.querySelector('inbox-annotate');
    const pin = [...host.shadowRoot.querySelectorAll('.pins .pin')].find(n => n.textContent === '2');
    const p = pin.getBoundingClientRect(), r = document.getElementById('plain').getBoundingClientRect();
    return { x: p.left + p.width / 2, y: p.top + p.height / 2, r: { l: r.left, t: r.top, rr: r.right, b: r.bottom } };
  });
  assert.ok(placed.x >= placed.r.l && placed.x <= placed.r.rr && placed.y >= placed.r.t && placed.y <= placed.r.b, JSON.stringify(placed));
  assert.deepEqual(page.errors, []);
  await page.context().close();
});

test('stacked modals opened in another order than the DOM: the top one wins', opts, async () => {
  const page = await rig.page('modal.html');
  await overlay.clickAt(page, '#open-stack');           // base
  await overlay.clickAt(page, '#open-top');             // top, earlier in the DOM
  await overlay.toggle(page);
  const pin = await pinAndWrite(page, '#top-btn', 'on top');
  assert.equal(pin.note, 'on top');
  assert.equal((await overlay.host(page)).parent, 'top');

  await page.keyboard.press('Escape');                  // use the app: close the top one
  await overlay.clickAt(page, '#top-close');
  await page.locator('inbox-annotate .bar [data-tool=inspect]').click();
  await page.waitForFunction(() => document.querySelector('inbox-annotate').parentElement.id === 'base');
  await pinAndWrite(page, '#base-btn', 'on base');
  assert.deepEqual((await overlay.pins(page)).map(p => p.note), ['on top', 'on base']);
  assert.equal((await overlay.host(page)).count, 1);
  await page.context().close();
});

test('a transformed, overflow-clipped modal: pins and toolbar stay in viewport coordinates', opts, async () => {
  const page = await rig.page('modal.html');
  await overlay.clickAt(page, '#open-clip');
  await overlay.toggle(page);
  await pinAndWrite(page, '#clip-btn', 'clipped');
  const geo = await page.evaluate(() => {
    const root = document.querySelector('inbox-annotate').shadowRoot;
    const bar = root.querySelector('.bar').getBoundingClientRect();
    const pin = root.querySelector('.pins .pin').getBoundingClientRect();
    const btn = document.getElementById('clip-btn').getBoundingClientRect();
    return { bar: { l: bar.left, r: bar.right, b: bar.bottom }, pin: { x: pin.left + pin.width / 2, y: pin.top + pin.height / 2 }, btn: { l: btn.left, t: btn.top, r: btn.right, b: btn.bottom }, vw: innerWidth, vh: innerHeight };
  });
  // The toolbar is centred at the bottom of the viewport, not of the dialog.
  assert.ok(Math.abs((geo.bar.l + geo.bar.r) / 2 - geo.vw / 2) < 2, JSON.stringify(geo));
  assert.ok(Math.abs(geo.bar.b - (geo.vh - 16)) < 2, JSON.stringify(geo));
  assert.ok(geo.pin.x >= geo.btn.l && geo.pin.x <= geo.btn.r && geo.pin.y >= geo.btn.t && geo.pin.y <= geo.btn.b, JSON.stringify(geo));
  // Send is reachable with a real click.
  const toast = await overlay.send(page);
  assert.match(toast, /Sent as F\d+/);
  await page.context().close();
});

test('closing the toolbar inside a modal, then removing it: the overlay comes back', opts, async () => {
  const page = await rig.page('modal.html');
  await overlay.clickAt(page, '#open');
  await overlay.toggle(page);
  await pinAndWrite(page, '#inside', 'kept');
  await page.locator('inbox-annotate .bar [data-act=close]').click();
  assert.equal(await overlay.isOpen(page), false);
  await page.evaluate(() => document.getElementById('dlg').remove());
  assert.deepEqual(await overlay.host(page), { count: 1, parent: 'html', popover: false });
  // The corner button reopens it.
  await page.locator('inbox-annotate .fab').click();
  assert.equal(await overlay.isOpen(page), true);
  assert.deepEqual((await overlay.pins(page)).map(p => p.note), ['kept']);
  // So does the shortcut, after closing again.
  await overlay.toggle(page);
  await overlay.toggle(page);
  assert.equal(await overlay.isOpen(page), true);
  await page.context().close();
});

test('with the toolbar closed, the modal keeps its own Tab, Escape, focus return and backdrop click', opts, async () => {
  const page = await rig.page('modal.html');
  // Open and close the toolbar once, so the overlay has been active.
  await overlay.toggle(page);
  await overlay.toggle(page);
  await overlay.clickAt(page, '#open');
  const order = [];
  for (let i = 0; i < 4; i++) {
    await page.keyboard.press('Tab');
    order.push(await page.evaluate(() => document.activeElement.id || document.activeElement.localName));
  }
  for (const id of order) assert.ok(['inside', 'field', 'close', 'body'].includes(id), `Tab left the dialog: ${order}`);
  await page.keyboard.press('Escape');
  assert.equal(await page.evaluate(() => document.getElementById('dlg').open), false);
  assert.equal(await page.evaluate(() => document.activeElement.id), 'open', 'focus went back to the opener');

  await overlay.clickAt(page, '#open');
  await page.mouse.click(5, 5);                          // the backdrop
  assert.equal(await page.evaluate(() => document.getElementById('dlg').open), false);
  assert.ok((await page.evaluate(() => window.events)).includes('backdrop-close'));
  await page.context().close();
});

test('a capture-phase focus trap: pin, type and send inside it', opts, async () => {
  const page = await rig.page('modal.html');
  await overlay.clickAt(page, '#open-trap');
  assert.equal(await page.evaluate(() => document.activeElement.id), 'trap-a');
  await overlay.toggle(page);
  const pin = await pinAndWrite(page, '#trap-a');
  assert.equal(pin.note, NOTE);
  assert.equal(await page.evaluate(() => document.getElementById('trap').hidden), false, 'the trap stayed open');
  const toast = await overlay.send(page);
  assert.match(toast, /Sent as F\d+/);
  await overlay.toggle(page);
  assert.equal((await overlay.host(page)).parent, 'html');
  await page.context().close();
});

test('with the toolbar closed, the focus trap keeps its own Tab, Escape, focus return and outside click', opts, async () => {
  const page = await rig.page('modal.html');
  await overlay.toggle(page);
  await overlay.toggle(page);
  await overlay.clickAt(page, '#open-trap');
  const order = [];
  for (let i = 0; i < 4; i++) {
    await page.keyboard.press('Tab');
    order.push(await page.evaluate(() => document.activeElement.id));
  }
  assert.deepEqual(order, ['trap-field', 'trap-b', 'trap-a', 'trap-field']);
  await page.keyboard.press('Escape');
  assert.equal(await page.evaluate(() => document.getElementById('trap').hidden), true);
  assert.equal(await page.evaluate(() => document.activeElement.id), 'open-trap');
  await overlay.clickAt(page, '#open-trap');
  await overlay.clickAt(page, 'h1');
  assert.ok((await page.evaluate(() => window.events)).includes('trap-close:outside'));
  await page.context().close();
});

test('an inbox that refuses or cannot be reached keeps the pins, inside a modal too', opts, async () => {
  const page = await rig.page('modal.html');
  await overlay.clickAt(page, '#open');
  await overlay.toggle(page);
  await pinAndWrite(page, '#inside', 'keep me');
  await page.route(`${rig.inboxUrl}/api/feedback`, r => r.fulfill({ status: 403, contentType: 'application/json', body: '{"error": "cross-origin requests are not allowed here"}' }));
  assert.match(await overlay.send(page), /Could not send.*not allowed/);
  await page.unroute(`${rig.inboxUrl}/api/feedback`);
  await page.route(`${rig.inboxUrl}/api/feedback`, r => r.abort('connectionrefused'));
  assert.match(await overlay.send(page), /Could not send/);
  assert.deepEqual((await overlay.pins(page)).map(p => p.note), ['keep me']);
  await page.unroute(`${rig.inboxUrl}/api/feedback`);
  assert.match(await overlay.send(page), /Sent as F\d+/);
  assert.deepEqual(await overlay.pins(page), []);
  await page.context().close();
});
