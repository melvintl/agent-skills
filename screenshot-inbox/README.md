# Screenshot Inbox

Pass screenshots between you and your coding agents when they run on a remote
dev box. Run it on the box, open it in your laptop's browser through an SSH
tunnel.

- **Screenshot Inbox**: paste or drop an image and it lands on the box as
  `C.png`, with a ready prompt for the agent on your clipboard.
- **Agent Screenshots**: what agents published, grouped by worktree.
- **Plans**: plans agents put up for review, with a page to comment, request
  changes and approve.
- **Feedback**: batches you pinned on a running app with the
  [overlay](#annotate-a-running-app).
- **Whiteboard**: reports from the [`whiteboard`
  skill](../skills/whiteboard/SKILL.md), served at `/wb/<repo>/<report>/` so
  you can ask about them and review them.

`?` on the page shows the keys. The agent side is the
[`screenshot-inbox`](../skills/screenshot-inbox/SKILL.md) and
[`inbox-plan`](../skills/inbox-plan/SKILL.md) skills; `screenshot-inbox -h`
lists the commands.

Python 3.10+, standard library only. `screenshot_inbox.py` is the command and
the server, with plans in `inboxapp/plans.py` and shared helpers in
`inboxapp/util.py`. The pages are plain HTML, CSS and JS in `web/`, read on
every request, so an edit shows on reload. The overlay and Vite plugin in
`annotate/` have no runtime dependencies; only their browser tests use
Playwright (see [Tests](#tests)).

## Run

```sh
make link            # from the repo root, once: links the skill and ~/.local/bin/screenshot-inbox
screenshot-inbox     # serves http://127.0.0.1:8877
```

From your laptop:

```sh
ssh -N -L 8877:127.0.0.1:8877 devbox
```

then open http://localhost:8877. The server only listens on localhost and has
no login; the tunnel is the access control.

| Setting | Default |
| --- | --- |
| `SCREENSHOT_INBOX_DIR` | `/tmp/screenshot-inbox` (gone after a reboot) |
| `SCREENSHOT_INBOX_PORT` or `--port` | `8877` |
| `WHITEBOARD_DIR` | `~/.cache/whiteboard` (`$XDG_CACHE_HOME/whiteboard`), where the whiteboard skill writes |
| `--host` | `127.0.0.1` |

## Handing work to agents

Sending feedback, a question or review on a whiteboard report, or a plan
decision types a fixed prompt (`Use the screenshot-inbox skill and address
feedback F3 (…)`) into the [workmux](https://github.com/raine/workmux) agent of
the checkout it came from, with `workmux send`. With no workmux, no agent,
several agents in that worktree, or one waiting on a dialog, the prompt goes
to the clipboard and the toast says why. `screenshot-inbox --no-deliver` turns
this off.

## Plan hooks

Two optional Claude Code hooks, off unless you add them to
`~/.claude/settings.json`:

```json
{
  "hooks": {
    "PreToolUse": [
      {"matcher": "Edit|Write|MultiEdit|NotebookEdit",
       "hooks": [{"type": "command", "command": "screenshot-inbox plan-guard", "timeout": 10}]}
    ],
    "PermissionRequest": [
      {"matcher": "ExitPlanMode",
       "hooks": [{"type": "command", "command": "screenshot-inbox plan-hook", "timeout": 86400}]}
    ]
  }
}
```

- **plan-guard** refuses Edit and Write in a checkout while a gated plan from
  it (`--gate`, or **Hold edits** on the page) is not approved. Shell commands
  that write files are not stopped. pi has no such hook yet.
- **plan-hook** puts the plan Claude hands to `ExitPlanMode` up for review and
  waits for your decision. If the inbox is not running, or no decision comes
  before the timeout (10 minutes by default, hence `86400`), Claude Code asks
  as usual.

## Annotate a running app

Press `Alt+A` in the app, pin elements, draw, write notes, press Send. The
batch lands as F3 and is handed to the agent, with each pin's source file and
line, React components, selector, HTML and key styles, plus a screenshot.
Nothing is installed in the browser: the app's page loads the overlay from the
inbox server.

On the dev box, with `screenshot-inbox` running, start the app's dev server
either with `vite-annotate` (on PATH after `make link`, Node 18+), which runs
the project's own Vite and config with the plugin added:

```sh
cd ~/code/myapp
vite-annotate            # instead of `vite` / `npm run dev`; takes --port, --host, --open, --mode, --config…
```

or with the plugin in `vite.config`:

```sh
npm i -D ~/agent-skills/screenshot-inbox/annotate     # package inbox-annotate
```

```ts
import annotate from 'inbox-annotate/vite'
export default defineConfig({ plugins: [react(), annotate()] })
```

The plugin applies only to `vite` dev, never `vite build`. Options:
`annotate({ inbox: 'http://localhost:8877', attribute: 'data-src' })`; the
inbox URL (as the browser reaches it) also comes from `$SCREENSHOT_INBOX_URL`
or `$SCREENSHOT_INBOX_PORT`.

Forward both ports, keeping the app's port the same on both ends (the inbox
matches replies to the page by its origin), and open http://localhost:5173:

```sh
ssh -N -L 5173:localhost:5173 -L 8877:localhost:8877 devbox
```

For a page not served by Vite, use this bookmarklet. Pins get a selector and
HTML, and a source location on a React dev build; a strict
Content-Security-Policy refuses it.

```
javascript:(()=>{const s=document.createElement('script');s.src='http://localhost:8877/annotate.js?'+Date.now();document.documentElement.append(s)})()
```

**Source locations.** The plugin tags every JSX element with
`data-src="src/components/PlanCard.tsx:42:7"` by wrapping the JSX dev runtime
(any compiler, plugin-react 6), or through a Babel plugin with plugin-react 4
and 5. Elsewhere the overlay falls back to React's debug info
(`_debugSource` in 18, `_debugStack` in 19) mapped through the dev server's
source maps. Tested with React 18 + Vite 5 and React 19 + Vite 8.

**Screenshots.** Send captures the tab with `getDisplayMedia`. If that is
refused, it renders the DOM with modern-screenshot from jsDelivr, else
html2canvas (which can't draw `oklch()` colours); the batch says which.

**Replies.** The agent records each pin with
`screenshot-inbox feedback F3 --pin N --status S --reply "…"`. A pin is
**open** (the agent's to do), **question** (the agent asked; waiting for you),
**done** (✓) or **declined** (✕: the agent won't make the change, and its
reply says why; declining without a reason is refused). Done and declined
close a pin; the overlay stops polling once every pin it watches is closed or
waits on you. In the overlay, open a sent pin to answer a question, say a done
pin is not fixed, or **Reopen** a declined one with your reason; the thread
keeps the agent's reason, the pin opens again and goes back to the agent like
any answer (or to the clipboard). Reading a batch (`feedback F3`, `latest`,
`list`, `--json`) changes nothing. Counts keep done and declined apart:
`feedback list` says `2 done, 1 declined`, and a batch's Markdown never says
"Every pin is done" when one was declined. The Feedback tab's filters are
Open (a pin for the agent, or only drawings), Questions, Done (every pin
done), Declined (some pin declined) and Closed (every pin done or declined);
a batch can be in several. An inbox page or app tab loaded before an update
to these states shows them wrongly until it is reloaded. The CLI and the
server lock `feedback/F<n>/.lock` while they update a pin, so neither loses
the other's write.

**Pages.** One batch can hold pins and drawings from several pages of the
app. Each remembers its page: the URL's path, plus the hash when a hash router
owns it (`#/inbox`, `#!/inbox`). Ordinary anchors (`#section`) and the query
string don't make another page. Pins show only on their page, replies come
back on the page each pin was made on, and the batch tells the agent which
pins come from another page. The screenshot shows only the page you pressed
Send on. The unsent draft is kept per tab and per app (its Vite root) until
Send, so a reload or another page keeps it. A draft left by an older overlay
is moved over if the tab reloads on the page it started on; a reply from an
older batch shows on its pin's own URL when the pin recorded one, else on the
batch's page.

**Modals.** While the toolbar is open, the overlay moves into the modal you
are working in, so you can pin, type and send there: the native `<dialog>`
opened last with `showModal()`, or an element with `aria-modal="true"` that
holds the page's focus (a focus trap). It shows itself there as a popover, in
the browser's top layer, so the modal's transform or overflow does not move or
clip it, and goes back to the page when the modal closes or you close the
toolbar. With the toolbar closed, modals behave exactly as without the overlay;
the corner button can't be clicked while a native modal is open, but `Alt+A`
works. Limits:

- Needs `:modal` (Chrome 105, Safari 15.6, Firefox 103) to find native modals,
  and the Popover API (Chrome 114, Safari 17, Firefox 125) to escape them.
  Without popovers the overlay still moves into the modal, but the modal's
  transform or overflow can offset or clip it.
- Dialogs already open when the overlay loads are ranked in page order; ones
  opened later, in the order they open.
- Tested with native dialogs and a hand-written focus trap, not with specific
  dialog libraries. A trap that decides "outside" without looking through
  shadow roots (`composedPath()`, or the retargeted `event.target`) still
  closes when you click the overlay.

## Security

- Only `POST /api/feedback`, `POST /api/feedback/answer` (for batches the same
  page sent) and `GET /api/feedback/status` answer cross-origin requests, and
  only from `localhost`, `127.0.0.1` or `[::1]` pages. Every other write needs
  the `X-Screenshot-Inbox` header, which other origins cannot send.
- Plan writes (`decide`, `gate`, `thumb`) and `POST /api/wb/ask` and
  `/api/wb/review` answer only the inbox's own pages. A thumbnail must be a PNG
  of at most 200 KB.
- A plan's markdown is escaped before rendering. Mermaid, and the libraries a
  whiteboard report loads (marked, DOMPurify, diff2html, highlight.js styles),
  are pinned to exact versions with integrity hashes, because report pages run
  on the inbox's origin with its API in reach. Reports made before that
  pinning load floating versions; remake them before asking about them on a
  shared machine.
- Handing batches to agents means a page on a localhost port can start an
  agent turn with a fixed prompt pointing at notes the page wrote. Run
  `--no-deliver` if other people's pages can reach your localhost ports.

## Data

```
inbox/<label>.<ext> + <label>.json      what you pasted
archive/<stamp>/                        cleared inboxes, plans and feedback
agent/<repo>/<worktree>/<stamp>-<kind>-<slug>.<ext> + .json
feedback/F<n>/batch.json + screenshot.png   a batch from the overlay
feedback/F<n>/status.json               each pin's status and conversation
feedback/F<n>/.lock                     held while a pin's status or conversation is written
plans/P<n>/plan.json + v<k>.md          a plan, its versions, your decisions and notes
plans/P<n>/thumb-v<k>.png               its card's thumbnail, drawn by the plan page
.thumbs/<id>                            thumbnails, made by the browser
```

The JSON next to each image is the source of truth; delete both to remove a
screenshot by hand. Questions and reviews on a whiteboard report live with the
report, in `questions.json` and `reviews.json`, and move to
`questions-<commit>.json` / `reviews-<commit>.json` when the report is remade
from a new commit.

## Tests

```sh
python3 -m unittest discover -s screenshot-inbox -p 'test_*.py'
node --test screenshot-inbox/annotate/test_vite.mjs
```

The overlay's browser tests drive the real `annotate.js` in Chromium through
[Playwright](https://playwright.dev), a dev dependency of the `annotate`
package only:

```sh
cd screenshot-inbox/annotate
npm ci                            # once
npx playwright install chromium   # once, about 100 MB
npm run test:browser              # node --test test_browser_*.mjs
```

Each test file starts its own inbox on a free loopback port, with a temporary
data directory and `--no-deliver` (workmux is never called), serves the pages
in `annotate/fixtures/` from a second loopback port so requests are really
cross-origin, blocks every other host, and sets the screenshot option to
none. Without Playwright or its Chromium the tests skip and say why;
`INBOX_BROWSER_TESTS=require` turns that into a failure. `make check` runs
them whenever Playwright is installed, and CI installs it.
