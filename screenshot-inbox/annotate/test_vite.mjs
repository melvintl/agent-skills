// Tests for the inbox-annotate Vite plugin and vite-annotate. Node's own
// test runner, no dependencies: node --test screenshot-inbox/annotate/

import assert from 'node:assert/strict';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { test } from 'node:test';
import { pathToFileURL } from 'node:url';
import annotate, { babelStamp, inboxUrl, relative, runtimeShim } from './vite.mjs';
import { findVite, parseArgs } from './vite-annotate.mjs';

const ROOT = '/home/me/app';

function resolved(...plugins) {
  for (const p of plugins) p.configResolved({ root: ROOT, plugins });
  return plugins;
}

test('the inbox URL comes from the option, then the environment', () => {
  assert.equal(inboxUrl({}, {}), 'http://localhost:8877');
  assert.equal(inboxUrl({}, { SCREENSHOT_INBOX_PORT: '9000' }), 'http://localhost:9000');
  assert.equal(inboxUrl({}, { SCREENSHOT_INBOX_URL: 'http://localhost:7000/' }), 'http://localhost:7000');
  assert.equal(inboxUrl({ inbox: 'http://127.0.0.1:1234//' }, { SCREENSHOT_INBOX_URL: 'x' }), 'http://127.0.0.1:1234');
});

test('dev only, and the JSX dev runtime of app code goes through the shim', () => {
  const [p] = resolved(annotate());
  assert.equal(p.apply, 'serve');
  assert.equal(p.resolveId('react/jsx-dev-runtime', `${ROOT}/src/App.tsx`, {}), '\0inbox-annotate:react/jsx-dev-runtime');
  assert.equal(p.resolveId('@emotion/react/jsx-dev-runtime', `${ROOT}/src/App.tsx`, {}), '\0inbox-annotate:@emotion/react/jsx-dev-runtime');
  assert.equal(p.resolveId('react/jsx-dev-runtime', `${ROOT}/node_modules/lib/index.js`, {}), null);
  assert.equal(p.resolveId('react/jsx-dev-runtime', '\0inbox-annotate:react/jsx-dev-runtime', {}), null);
  assert.equal(p.resolveId('react/jsx-dev-runtime', `${ROOT}/src/App.tsx`, { ssr: true }), null);
  assert.equal(p.resolveId('\0other:react/jsx-dev-runtime', `${ROOT}/src/App.tsx`, {}), null);
  assert.equal(p.resolveId('react/jsx-runtime', `${ROOT}/src/App.tsx`, {}), null);
  assert.equal(p.resolveId('react', `${ROOT}/src/App.tsx`, {}), null);
  assert.match(p.load('\0inbox-annotate:react/jsx-dev-runtime'), /from "react\/jsx-dev-runtime"/);
  assert.equal(p.load(`${ROOT}/src/App.tsx`), null);
});

test('the shim stamps host elements only, relative to the root', async () => {
  const dir = mkdtempSync(path.join(tmpdir(), 'annotate-'));
  try {
    writeFileSync(path.join(dir, 'runtime.mjs'), 'export const Fragment = Symbol.for("react.fragment"); export function jsxDEV(type, props) { return { type, props }; }');
    writeFileSync(path.join(dir, 'shim.mjs'), runtimeShim(pathToFileURL(path.join(dir, 'runtime.mjs')).href, ROOT + '/', 'data-src'));
    const { jsxDEV, Fragment } = await import(pathToFileURL(path.join(dir, 'shim.mjs')).href);
    const src = { fileName: `${ROOT}/src/components/PlanCard.tsx`, lineNumber: 42, columnNumber: 7 };
    assert.equal(Fragment, Symbol.for('react.fragment'));
    assert.deepEqual(jsxDEV('div', { className: 'x' }, undefined, false, src).props, { className: 'x', 'data-src': 'src/components/PlanCard.tsx:42:7' });
    assert.deepEqual(jsxDEV('div', null, undefined, false, src).props, { 'data-src': 'src/components/PlanCard.tsx:42:7' });
    const Card = () => null;
    assert.deepEqual(jsxDEV(Card, { a: 1 }, undefined, false, src).props, { a: 1 });
    assert.deepEqual(jsxDEV(Fragment, { children: [] }, undefined, false, src).props, { children: [] });
    assert.deepEqual(jsxDEV('img', { 'data-src': 'lazy.png' }, undefined, false, src).props, { 'data-src': 'lazy.png' });
    assert.deepEqual(jsxDEV('p', {}, undefined, false, undefined).props, {});
    assert.equal(jsxDEV('p', {}, undefined, false, { ...src, fileName: '/elsewhere/x.tsx' }).props['data-src'], '/elsewhere/x.tsx:42:7');
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test('the Babel plugin stamps lowercase JSX tags from the original source', () => {
  const t = {
    jsxAttribute: (name, value) => ({ type: 'JSXAttribute', name, value }),
    jsxIdentifier: name => ({ type: 'JSXIdentifier', name }),
    stringLiteral: value => ({ type: 'StringLiteral', value }),
  };
  const { visitor } = babelStamp(ROOT, 'data-src')({ types: t });
  const el = (name, attributes = []) => ({ node: { name, attributes, loc: { start: { line: 6, column: 4 } } } });
  const state = { filename: `${ROOT}/src/App.tsx?v=1` };

  const h3 = el({ type: 'JSXIdentifier', name: 'h3' });
  visitor.JSXOpeningElement(h3, state);
  assert.deepEqual(h3.node.attributes.at(-1).value, { type: 'StringLiteral', value: 'src/App.tsx:6:5' });
  for (const name of [{ type: 'JSXIdentifier', name: 'PlanCard' }, { type: 'JSXMemberExpression' }, { type: 'JSXNamespacedName' }]) {
    const node = el(name);
    visitor.JSXOpeningElement(node, state);
    assert.deepEqual(node.node.attributes, []);
  }
  const img = el({ type: 'JSXIdentifier', name: 'img' }, [{ type: 'JSXAttribute', name: { name: 'data-src' } }]);
  visitor.JSXOpeningElement(img, state);
  assert.equal(img.node.attributes.length, 1);
  assert.equal(relative(`${ROOT}/src/a.tsx?t=1`, ROOT), 'src/a.tsx');
});

test('only the first of two plugin instances acts', () => {
  const [first, second] = resolved(annotate(), annotate());
  const options = { plugins: [] };
  first.api.reactBabel(options);
  second.api.reactBabel(options);
  assert.equal(options.plugins.length, 1);
  assert.equal(second.resolveId('react/jsx-dev-runtime', `${ROOT}/src/App.tsx`, {}), null);
  assert.equal(second.transformIndexHtml(), undefined);
});

test('index.html gets the context and the overlay script', () => {
  const [p] = resolved(annotate({ inbox: 'http://localhost:8899' }));
  const [ctx, script] = p.transformIndexHtml();
  assert.match(ctx.children, /^window\.__INBOX_ANNOTATE__ = \{"attr":"data-src","root":"\/home\/me\/app"/);
  assert.deepEqual(script.attrs, { src: 'http://localhost:8899/annotate.js', defer: true });
  assert.equal(script.injectTo, 'body');
});

test('vite-annotate takes vite dev flags and rejects others', () => {
  assert.deepEqual(parseArgs(['--port', '5174', '--host', '--strictPort']), { server: { port: 5174, host: true, strictPort: true } });
  assert.deepEqual(parseArgs(['dev', 'web', '--host=0.0.0.0', '-m', 'staging', '--open', '/plans']), {
    server: { host: '0.0.0.0', open: '/plans' }, root: 'web', mode: 'staging',
  });
  assert.deepEqual(parseArgs(['--clearScreen', 'false', '-c', 'vite.other.ts']), { server: {}, clearScreen: false, configFile: 'vite.other.ts' });
  assert.throws(() => parseArgs(['--bogus']), /unknown option --bogus/);
  assert.throws(() => parseArgs(['--port', 'x']), /not a number/);
  assert.throws(() => parseArgs(['--mode']), /needs a value/);
  assert.throws(() => parseArgs(['a', 'b']), /unexpected argument b/);
});

test('vite-annotate says so when there is no vite to run', () => {
  const dir = mkdtempSync(path.join(tmpdir(), 'annotate-'));
  try {
    assert.throws(() => findVite(dir), /no vite installed/);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});
