#!/usr/bin/env node
// vite-annotate: run a project's Vite dev server with the claude-annotate
// plugin added, without touching the project. Run it where you would run
// `vite`; it uses the project's own Vite and its vite.config.
//
//   vite-annotate [root] [--port N] [--host [HOST]] [--strictPort] [--open [PATH]]
//                 [--mode MODE] [--config FILE] [--base PATH] [--force]
//                 [--logLevel LEVEL] [--clearScreen false]

import { readFileSync, realpathSync } from 'node:fs';
import { createRequire } from 'node:module';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import annotate from './vite.mjs';

const USAGE = `usage: vite-annotate [root] [options]

Runs the Vite dev server of the project in the current directory (or root)
with the claude-annotate plugin added. Alt+A in the page opens the overlay.

options (as for \`vite\`):
  --port N            port
  --host [HOST]       listen on HOST, or on all addresses
  --strictPort        exit if the port is taken
  --open [PATH]       open the browser
  -m, --mode MODE     mode
  -c, --config FILE   config file (default: the one in root)
  --base PATH         public base path
  --force             re-bundle dependencies
  -l, --logLevel LVL  info, warn, error or silent
  --clearScreen BOOL  clear the screen when logging
  --inbox URL         Screenshot Inbox as the browser reaches it
                      (default $SCREENSHOT_INBOX_URL or http://localhost:8877)
`;

class UsageError extends Error {}

// Vite's own flags that make sense for `vite dev`. Anything else is an error,
// so a typo is not silently ignored.
export function parseArgs(argv) {
  const out = { server: {} };
  const take = (i, flag) => {
    const v = argv[i + 1];
    if (v === undefined || v.startsWith('-')) throw new UsageError(`${flag} needs a value`);
    return v;
  };
  const optional = i => (argv[i + 1] !== undefined && !argv[i + 1].startsWith('-') ? argv[i + 1] : undefined);
  for (let i = 0; i < argv.length; i++) {
    let arg = argv[i];
    const eq = arg.startsWith('--') ? arg.indexOf('=') : -1;
    if (eq > 0) {
      argv = [...argv.slice(0, i), arg.slice(0, eq), arg.slice(eq + 1), ...argv.slice(i + 1)];
      arg = argv[i];
    }
    switch (arg) {
      case '-h': case '--help': out.help = true; break;
      case '--port': {
        const v = take(i++, arg);
        if (!/^\d+$/.test(v)) throw new UsageError(`--port is not a number: ${v}`);
        out.server.port = Number(v);
        break;
      }
      case '--host': { const v = optional(i); out.server.host = v ?? true; if (v !== undefined) i++; break; }
      case '--strictPort': out.server.strictPort = true; break;
      case '--open': { const v = optional(i); out.server.open = v ?? true; if (v !== undefined) i++; break; }
      case '--cors': out.server.cors = true; break;
      case '-m': case '--mode': out.mode = take(i++, arg); break;
      case '-c': case '--config': out.configFile = take(i++, arg); break;
      case '--base': out.base = take(i++, arg); break;
      case '--force': out.force = true; break;
      case '-l': case '--logLevel': out.logLevel = take(i++, arg); break;
      case '--clearScreen': { const v = optional(i); out.clearScreen = v === undefined ? true : v !== 'false'; if (v !== undefined) i++; break; }
      case '--inbox': out.inbox = take(i++, arg); break;
      case 'dev': case 'serve': if (i === 0) break; // like `vite dev`
      // falls through
      default:
        if (arg.startsWith('-')) throw new UsageError(`unknown option ${arg} (edit vite.config to add the plugin if you need it)`);
        if (out.root) throw new UsageError(`unexpected argument ${arg}`);
        out.root = arg;
    }
  }
  return out;
}

// The project's own Vite, found from root the way `npx vite` would.
export function findVite(root) {
  const require = createRequire(path.join(path.resolve(root), 'package.json'));
  let pkgPath;
  try {
    pkgPath = require.resolve('vite/package.json');
  } catch {
    throw new UsageError(`no vite installed in ${path.resolve(root)} or above; run this in your app's directory (after npm install)`);
  }
  const pkg = JSON.parse(readFileSync(pkgPath, 'utf8'));
  let entry = pkg.exports?.['.'] ?? pkg.module ?? pkg.main;
  while (entry && typeof entry === 'object') entry = entry.import ?? entry.default;
  if (typeof entry !== 'string') throw new UsageError(`cannot find the entry point of ${pkgPath}`);
  return { url: pathToFileURL(path.join(path.dirname(pkgPath), entry)).href, version: pkg.version };
}

async function main(argv) {
  const args = parseArgs(argv);
  if (args.help) {
    process.stdout.write(USAGE);
    return;
  }
  const root = path.resolve(args.root || '.');
  const vite = findVite(root);
  const { createServer } = await import(vite.url);
  const server = await createServer({
    root,
    configFile: args.configFile,
    mode: args.mode,
    base: args.base,
    logLevel: args.logLevel,
    clearScreen: args.clearScreen,
    optimizeDeps: args.force ? { force: true } : undefined,
    server: args.server,
    plugins: [annotate({ inbox: args.inbox })],
  });
  await server.listen();
  server.printUrls();
  server.config.logger.info(`  ➜  Annotate: press Alt+A in the page (vite ${vite.version} + claude-annotate)`);
  server.bindCLIShortcuts?.({ print: true });
}

// Run as a command (also through a symlink on PATH), not when imported by the tests.
if (process.argv[1] && import.meta.url === pathToFileURL(realpathSync(process.argv[1])).href) {
  main(process.argv.slice(2)).catch(e => {
    process.stderr.write(`vite-annotate: ${e instanceof UsageError ? e.message : e.stack || e}\n`);
    process.exit(e instanceof UsageError ? 2 : 1);
  });
}
