// inbox-annotate/vite: a dev-only Vite plugin that lets you annotate the
// running app and send the notes to Screenshot Inbox.
//
//   import annotate from 'inbox-annotate/vite'
//   export default defineConfig({ plugins: [react(), annotate()] })
//
// It does two things, and only under `vite` (dev), never in a build:
//
// - Stamps every host (DOM) element written as JSX with its source location,
//   e.g. data-src="src/components/PlanCard.tsx:42:7", relative to the Vite
//   root. Components and fragments are left alone. It wraps the JSX dev
//   runtime, which gets each element's location from whatever compiles the
//   JSX (esbuild, SWC or Oxc). @vitejs/plugin-react 4 and 5 run Babel first
//   and prepend lines, which would shift those locations, so there a small
//   Babel plugin, added through plugin-react's `api.reactBabel` hook, stamps
//   the elements from the original source instead.
// - Adds <script src="http://localhost:8877/annotate.js"> to index.html: the
//   overlay, served by Screenshot Inbox. Alt+A toggles it.
//
// No dependencies; works with Vite 5 and later.

import { execFileSync } from 'node:child_process';
import path from 'node:path';

const NAME = 'inbox-annotate';
const PREFIX = '\0inbox-annotate:';
// react/jsx-dev-runtime, and the same for other JSX import sources such as
// @emotion/react/jsx-dev-runtime.
const RUNTIME = /(^|\/)jsx-dev-runtime$/;

export function inboxUrl(options = {}, env = process.env) {
  const url = options.inbox || env.SCREENSHOT_INBOX_URL || `http://localhost:${env.SCREENSHOT_INBOX_PORT || 8877}`;
  return url.replace(/\/+$/, '');
}

// The repo, worktree and branch the app is served from, named the way
// `screenshot-inbox push` names them, or {} outside git.
export function gitContext(cwd) {
  const git = (...args) => {
    try {
      return execFileSync('git', args, { cwd, encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'], timeout: 5000 }).trim();
    } catch {
      return null;
    }
  };
  const lines = (git('rev-parse', '--path-format=absolute', '--git-common-dir', '--show-toplevel') || '').split('\n');
  if (lines.length !== 2) return {};
  const common = path.resolve(lines[0]), top = path.resolve(lines[1]);
  const main = path.basename(common) === '.git' ? path.dirname(common) : common;
  return {
    project: path.basename(main).replace(/\.git$/, ''),
    worktree: top === main ? 'main' : path.basename(top),
    branch: git('symbolic-ref', '--short', '-q', 'HEAD') || '',
    toplevel: top,
  };
}

const rootPrefix = root => root.replace(/\/+$/, '') + '/';

export function relative(file, root) {
  file = String(file).split('?')[0];
  const prefix = rootPrefix(root);
  return file.startsWith(prefix) ? file.slice(prefix.length) : file;
}

// The module that stands in for `<source>/jsx-dev-runtime` in app code.
export function runtimeShim(source, root, attr) {
  return `import { jsxDEV as __jsxDEV, Fragment } from ${JSON.stringify(source)};
const ROOT = ${JSON.stringify(rootPrefix(root))};
const ATTR = ${JSON.stringify(attr)};
export { Fragment };
export function jsxDEV(type, props, key, isStatic, source, self) {
  if (typeof type === 'string' && source && source.fileName && !(props && ATTR in props)) {
    let file = String(source.fileName);
    if (file.startsWith(ROOT)) file = file.slice(ROOT.length);
    props = { ...props, [ATTR]: file + ':' + source.lineNumber + ':' + source.columnNumber };
  }
  return __jsxDEV(type, props, key, isStatic, source, self);
}
`;
}

// A Babel plugin that adds the attribute to lowercase JSX tags. Babel columns
// are 0-based; the runtime's are 1-based, so add one to match.
export function babelStamp(root, attr) {
  return ({ types: t }) => ({
    name: NAME,
    visitor: {
      JSXOpeningElement(p, state) {
        const { name, attributes, loc } = p.node;
        if (!loc || name.type !== 'JSXIdentifier' || !/^[a-z]/.test(name.name)) return;
        if (attributes.some(a => a.type === 'JSXAttribute' && a.name.name === attr)) return;
        const value = `${relative(state.filename || '', root)}:${loc.start.line}:${loc.start.column + 1}`;
        attributes.push(t.jsxAttribute(t.jsxIdentifier(attr), t.stringLiteral(value)));
      },
    },
  });
}

export default function annotate(options = {}) {
  const attr = options.attribute || 'data-src';
  const inbox = inboxUrl(options);
  let root = process.cwd();
  let ctx = {};
  // The config file and vite-annotate may both add the plugin: the first wins.
  let off = false;

  const plugin = {
    name: NAME,
    apply: 'serve',
    enforce: 'pre',

    configResolved(config) {
      off = config.plugins.find(p => p.name === NAME) !== plugin;
      root = config.root;
      ctx = { attr, root, ...gitContext(root) };
    },

    configureServer(server) {
      if (off) return;
      server.httpServer?.once('listening', async () => {
        try {
          const r = await fetch(`${inbox}/api/ping`, { signal: AbortSignal.timeout(1500) });
          if (r.ok) return;
        } catch {}
        server.config.logger.warn(
          `[${NAME}] Screenshot Inbox is not answering at ${inbox}; the overlay loads from there. Start it with: screenshot-inbox`,
        );
      });
    },

    api: {
      // Called by @vitejs/plugin-react 4 and 5 for each file Babel compiles.
      reactBabel(babelOptions) {
        if (!off) babelOptions.plugins.push(babelStamp(root, attr));
      },
    },

    resolveId(source, importer, opts) {
      // Another plugin's virtual module (\0...) is not ours to wrap.
      if (off || opts?.ssr || !RUNTIME.test(source) || !importer || source.startsWith('\0')) return null;
      // The shim itself and dependencies import the real runtime.
      if (importer.startsWith(PREFIX) || importer.includes('/node_modules/')) return null;
      return PREFIX + source;
    },

    load(id) {
      if (!id.startsWith(PREFIX)) return null;
      return runtimeShim(id.slice(PREFIX.length), root, attr);
    },

    transformIndexHtml() {
      if (off) return;
      return [
        {
          tag: 'script',
          children: `window.__INBOX_ANNOTATE__ = ${JSON.stringify(ctx).replace(/</g, '\\u003c')};`,
          injectTo: 'head',
        },
        { tag: 'script', attrs: { src: `${inbox}/annotate.js`, defer: true }, injectTo: 'body' },
      ];
    },
  };
  return plugin;
}

export { annotate };
