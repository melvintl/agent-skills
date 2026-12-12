# Screenshot Inbox

Pass screenshots between you and your coding agents when they run on a remote
dev box. Run it on the box, open it in your laptop's browser through an SSH
tunnel.

- **Screenshot Inbox** tab: a paste box. Press ⌘V anywhere, click the box
  (it reads the clipboard; Chrome asks once for permission) or drop an image,
  and it lands on the box as `A.png`, `B.png`, `C.png`… The clipboard then
  holds a ready prompt — `Use the screenshot-inbox skill and look at
  screenshot C (/tmp/screenshot-inbox/inbox/C.png)` — so you switch to the
  agent and press ⌘V. Click a card to zoom in; its Copy prompt button (or `c`)
  copies the prompt again.
- **Agent Screenshots** tab: what agents published, in one section per
  worktree (the most recently active first, newest first inside each), with
  search, time filters (5m, 15m, 1h, 4h, Today, Any) and project / worktree
  filters. Each section is headed by its worktree in a coloured pill
  (`repo / worktree`, or just the worktree once a project is picked; click it
  to see only that worktree), and each card says MOCK or LIVE. Click a card to
  zoom in, then step through
  that worktree's screenshots with the ‹ › buttons or ← →; ↑ ↓ move to the
  next worktree.
- **Plans** tab: plans and docs agents put up for your review, as P1, P2…,
  one section per worktree, each with where it came from (a file, the
  agent's message, plan mode), its versions and whether it waits for you.
  A card opens the plan's [review page](#review-a-plan).
- **Feedback** tab: what you annotated in a running app with the
  [overlay](#annotate-a-running-app), as batches F1, F2… Each card shows the
  page, the worktree and how many pins the agent has done or asked about; zoom
  in and press `i` for every pin with its source and the agent's reply.
  Batches are grouped by the worktree of the app they came from, under the
  same coloured pills as the Agent Screenshots tab, with its branch, how many
  batches and open pins it has, and when the latest arrived.
- **Whiteboard** tab: the reports the [`whiteboard`
  skill](../skills/whiteboard/SKILL.md) wrote, one section per repo, each
  with its verdict, risk and how many of your questions wait for the agent.
  A card opens the report, served by the inbox at `/wb/<repo>/<report>/`,
  where you can [ask the agent about it](#ask-about-a-whiteboard-report) or
  [review it](#review-a-whiteboard-report).

The Plans, Feedback and Whiteboard tabs have the same two filter rows as
Agent Screenshots: search and time (Any by default) with a status beside them,
then the project and its worktrees as chips (a whiteboard report's branches).
The status is whether a batch has open pins, questions or every pin done; a
report's verdict; or whether a plan waits for you, has changes requested or is
approved. A section's pill filters to it. Each tab remembers its filters in the
browser; the waiting counts and the Plans tab's dot ignore them, and **Clear**
still clears everything.

The server is Python, standard library only (Python 3.10+):
`screenshot_inbox.py` is the command and the server, with plans in
`inboxapp/plans.py` and the helpers they share in `inboxapp/util.py`. Its
two pages, the inbox and a plan's review page, are plain HTML, CSS and JS in
`web/`, read on every request: an edit shows on reload, without a build step
or a restart. The overlay (`annotate/annotate.js`) and the Vite plugin
(`annotate/`) have no dependencies either. The agent side is the
[`screenshot-inbox` skill](../skills/screenshot-inbox/SKILL.md), and the
[`inbox-plan` skill](../skills/inbox-plan/SKILL.md) for plans.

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

## Commands

| Command | What it does |
| --- | --- |
| `screenshot-inbox` | Serve the page; `--no-deliver` stops handing feedback to agents through workmux |
| `screenshot-inbox push IMG... --kind live\|mock --title "..."` | Publish agent screenshots; also `--desc`, `--url`, `--tags`, `--ref C`, `--project`, `--worktree`, `--agent`, `--json` |
| `screenshot-inbox path C` | Print the file of inbox screenshot C (`latest` for the newest) |
| `screenshot-inbox list [--inbox]` | List agent screenshots, or your inbox |
| `screenshot-inbox feedback F3` | Print feedback batch F3 as Markdown for an agent (`latest` for the newest from the checkout you are in, or the batch's folder) |
| `screenshot-inbox feedback list [--here]` | List feedback batches, marking those from the checkout you are in (`--here`: only those) |
| `screenshot-inbox feedback F3 --pin 2 --status done\|question\|open --reply "..."` | Record the agent's answer to a pin; the overlay shows it |
| `screenshot-inbox questions REPORT` | Print your questions on a whiteboard report as Markdown for an agent (`REPORT` is its folder or `<repo>/<report>`; `list` lists the reports) |
| `screenshot-inbox questions REPORT --q 2 --reply "..."` | Record the agent's answer to Q2; the report's page shows it |
| `screenshot-inbox review REPORT [R1]` | Print a review of a whiteboard report as Markdown for an agent (the latest without `R1`) |
| `screenshot-inbox review REPORT R1 --c 2 --status will-change\|done\|not-a-bug\|question --reply "..."` | Record the agent's verdict on comment C2; the report's page shows it |
| `screenshot-inbox plan FILE [--gate]` | Put a markdown plan up for review as P7 (say); run it again on the same file for v2. `-` reads stdin (`--plan P7` for its next version) |
| `screenshot-inbox plan P7` | Print the plan's state and your notes as Markdown for an agent (`latest`, `list`, `list --here`); `--release` stops holding edits |
| `screenshot-inbox plan-guard` / `plan-hook` | The optional Claude Code hooks, see [Hold edits and plan mode](#hold-edits-and-plan-mode) |
| `screenshot-inbox plan clear` | Move every plan to `archive/<stamp>/plans/`, as **Clear plans** in the Plans tab does; numbers keep counting |
| `screenshot-inbox prune --older-than 7d` | Delete old agent screenshots, archived inboxes, and approved plans unchanged for that long |

`push` reads the repo and worktree from git: the repo is named after the main
checkout (through `git rev-parse --git-common-dir`), the worktree after its
directory, which is what workmux calls its handle. The main checkout shows as
`main`.

## Ask about a whiteboard report

Open a report from the Whiteboard tab (not the `index.html` file: a page
opened as a file can't reach the inbox, so it has no Ask buttons). Every pin,
the verdict and each chapter get an **Ask** button, and the top bar a
**Questions** button (or `q`) for the whole change. Write the question and
press Send (⌘↵):

1. The inbox adds it to `questions.json` next to the report, as Q1, Q2…, with
   what it is about (the pin's text, the verdict or the chapter).
2. It types `Use the whiteboard skill: answer question Q2 on the report in
   <folder>` into the workmux agent of the checkout the report was made in,
   the same way it hands over [feedback](#annotate-a-running-app). Without one
   it copies the prompt and the toast says why.
3. The agent reads the question with `screenshot-inbox questions <folder>`
   and answers with `--q 2 --reply "..."`.
4. The page checks every 3 seconds: the answer appears under the question,
   or as a toast when the panel is closed, and the Ask button gets a dot
   until you read it. **Follow up** continues the same question.

Questions belong to the commit the report was made from. When the agent makes
the report again for a new commit (same branch, same folder), the old ones
leave the page, and the next question moves them to
`questions-<commit>.json` next to it. Made again from the same commit, a
question stays on its pin only while the pin keeps its label; otherwise it is
listed under Questions as gone.

## Review a whiteboard report

A question never changes code. A review can: it is a set of comments the
agent gives a verdict on, then acts on. On a report opened from the
Whiteboard tab:

- **Comment on code**: click a line number in a key spot or a hunk, or drag
  (or Shift-click) across several, then pick a kind and write the comment:
  **Change** (do this), **Concern** (this may be wrong) or **Nit** (minor).
  **Add to review** (⌘↵) puts it in the draft, shown under its lines.
- **Comment on a pin**: its **Comment** button, next to Ask.
- The **Review** button (or `r`) opens the draft. It is kept in this
  browser until you press **Send review**, which sends every comment at once,
  with an optional note on the whole review.

1. The inbox adds the review to `reviews.json` next to the report, as R1,
   R2…, each comment C1, C2… with its file and lines (new-file numbers, or
   old ones for removed lines) and the lines you saw.
2. It types `Use the whiteboard skill: address review R1 on the report in
   <folder>` into the report's agent, or copies the prompt, as for a question.
3. The agent reads it with `screenshot-inbox review <folder> R1` and gives
   every comment a verdict before it changes any code: `will-change`,
   `not-a-bug` (with evidence) or `question` (it needs your input). `done`
   is refused until every comment has one. Once it has changed the code it
   marks those `done`, naming the commit or a `file:line`.
4. The page checks every 3 seconds. Each verdict and the agent's reply show
   in the Review panel, under the comment's lines and on the Review button.
   **Reply** on a comment answers a question or disputes a verdict; the agent
   gets `answer my reply on comment C3 of review R1 …`.

Reviews belong to the report's commit, like questions: made again from
another commit, they leave the page, and the next review moves them to
`reviews-<commit>.json`.

## Review a plan

An agent writes its plan to a markdown file and runs `screenshot-inbox plan
plans/prune.md`; the plan shows up in the Plans tab as P7, and the agent ends
its turn. It works the same for Claude Code and pi, in or out of plan mode.
The agent does this through the `inbox-plan` skill, which runs only when you
name the inbox or a plan (P7); ordinary planning and Claude Code plan mode keep
their own approval, unless the plan-mode hook below is installed.

1. Open P7. Select text and choose **Comment** (say what should change) or
   **Remove**; `↵` saves the note. Items under an `Open questions` heading get
   an answer box. A note on the whole plan goes under the notes.
2. Press **Request changes**. The inbox stores the numbered notes and types
   `Use the inbox-plan skill and address the notes on plan P7 (…)` into
   the workmux agent of the checkout the plan came from, the way it hands over
   [feedback](#annotate-a-running-app); without one it copies the prompt and
   the toast says why. The agent reads them with `screenshot-inbox plan P7`.
3. The agent revises the same file and publishes it again: it is P7 v2. The
   page picks it up within a few seconds, shows how many lines changed (click
   it for the diff), and lists your notes on v1 against the new text: changed,
   removed, or unchanged and worth a look.
4. Press **Approve**: the agent gets `plan P7 v2 is approved (…). Go ahead.`
   the same way. Notes you add on approval go with it.

A plan the agent already wrote in the chat can go up the same way, from stdin:
`screenshot-inbox plan - --title "…"`. The inbox does not read the agent's
session log for its last message: Claude Code's transcript format is not a
documented interface, and pi keeps its own, so the agent sends the text
itself.

### A picture of the plan

A plan whose markdown ends in a ```` ```whiteboard ```` block (see the
inbox-plan skill for its shape) gets a picture, in the style of a
whiteboard report: **30 s** shows the goal, a Today and an After diagram with
the top risks and up to three open questions pinned on their nodes, the
questions as cards to answer, and a footprint of the files the plan touches,
sized by how many steps touch each. **Deep** adds every pin and one chapter
per step, with its diagram if it has one, else its text. **Text** is the plan
as written, as before; the block itself is not shown there.

- The plan's card in the Plans tab shows its After diagram, once the plan's
  page has been opened for that version: the page draws a PNG and saves it
  (`POST /api/plans/P<n>/thumb?v=<k>`), so the tab never loads Mermaid.
- Click a node or a pin to comment on it or mark it for removal; answer a
  question on its card. These are notes like any other, and the agent reads
  which node, pin or question each one is about.
- On v2 the picture shows what changed since v1: nodes tagged new or changed,
  dropped nodes as ghosts, answered questions turned into decisions, pins whose
  level changed. Your notes on v1 are checked against it.
- Publishing stays fast. The page draws the picture in the browser with
  Mermaid, loaded from the same pinned CDN file as whiteboard reports, and only
  for a plan that has a block. `screenshot-inbox plan` checks only that the
  block parses, that pins sit on real nodes, and the named files and symbols
  (one `git grep`). Every problem is a warning on the page; the plan is always
  published, as text if the block can't be drawn.

### Hold edits and plan mode

Both are Claude Code hooks, off unless you add them to
`~/.claude/settings.json` (`make link` puts `screenshot-inbox` on PATH):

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

- **plan-guard** holds edits for plans you gate: published with `--gate`, or
  with **Hold edits until I approve** turned on on the page. While such a plan
  from a checkout is not approved, Edit and Write on files in that checkout
  are refused with a reason the agent can act on; the plan file itself, and
  files outside the checkout, stay editable. **Release edits** (the switch) or
  `screenshot-inbox plan P7 --release` lifts it. A shell command that writes
  files is not stopped: it keeps an agent from editing by mistake, nothing
  more. pi has no such hook here yet.
- **plan-hook** puts the plan Claude hands to `ExitPlanMode` up for review and
  waits. Request changes answers with your notes as the reason it was not
  approved; Claude revises and calls `ExitPlanMode` again, which is v2 of the
  same plan. Approve lets it leave plan mode; notes on the approval still go
  as a new turn, because an approval carries no message. If the inbox is not
  running, the hook steps aside and Claude Code asks as usual; the same
  happens when no decision comes within the timeout (Claude Code's default
  for a hook is 10 minutes, hence `86400` above).

## Annotate a running app

Instead of screenshotting the app and describing what is wrong, point at it:
press `Alt+A` in the app, click elements to drop numbered pins, write a note
on each, draw boxes, arrows or freehand marks, and press Send. The batch lands
in the inbox as F3 (say) and goes straight to the agent: if a
[workmux](https://github.com/raine/workmux) agent runs in the checkout the app
is served from, the inbox types `Use the screenshot-inbox skill and address
feedback F3 (…/feedback/F3)` into it (`workmux send`), and the toast says
"Sent F3 to the agent in feat-plans". Otherwise, with no workmux, no agent,
several agents in that worktree, or one waiting on a dialog, the toast says
why and the clipboard holds the prompt for you to paste. `⋯` → Send turns
the hand-off off. The agent gets each pin's note with the source file and line of the element,
its React components, selector, HTML and key styles, plus the screenshot.

Nothing is installed in the browser: the overlay is a script the app's page
loads from the inbox server, so it works on a locked-down company laptop.

### Setup

On the dev box, with `screenshot-inbox` running, start the app's dev server in
one of two ways.

**Without touching the project** (`make link` puts `vite-annotate` on PATH;
it needs Node 18+):

```sh
cd ~/code/myapp
vite-annotate            # instead of `vite` / `npm run dev`; takes --port, --host, --open, --mode, --config…
```

It runs the project's own Vite with its own `vite.config` and adds the plugin.

**Or add the plugin to `vite.config`**, for a repo where you want it always:

```sh
npm i -D ~/agent-skills/screenshot-inbox/annotate     # package inbox-annotate
```

```ts
import annotate from 'inbox-annotate/vite'
export default defineConfig({ plugins: [react(), annotate()] })
```

The plugin only applies to `vite` (dev), never to `vite build`. Its options:
`annotate({ inbox: 'http://localhost:8877', attribute: 'data-src' })`; the
inbox URL also comes from `$SCREENSHOT_INBOX_URL` or `$SCREENSHOT_INBOX_PORT`.
It is the URL as the browser reaches it.

From the laptop, forward both ports, keeping the app's port the same on both
ends (the inbox matches replies to the page by its origin):

```sh
ssh -N -L 5173:localhost:5173 -L 8877:localhost:8877 devbox
```

and open http://localhost:5173. A small button sits in the bottom-right
corner; `Alt+A` opens the toolbar.

### The toolbar

| Key | Tool |
| --- | --- |
| `Alt+A` | Open or close (also the corner button) |
| `I` | Inspect: hover shows the element, its component and source; click pins it and opens its note (`↵` saves, `⇧↵` new line, `esc` cancels an empty one) |
| `B` `A` `P` | Box, arrow, pen. Each drawing is tied to the pin it encloses or points at; otherwise to what it covers |
| `I` `B` `A` `P` again, or `esc` | Stop the tool and use the app normally (to open a menu before pinning in it, say) |
| `⌘Z` / `Ctrl+Z` | Undo |

The note button adds a note for the whole batch. `⋯` chooses how the
screenshot is taken and whether to show replies. Pins stay on their elements
when the page scrolls or Vite hot-reloads; an unsent batch survives a full
reload of the tab. After the agent answers, the overlay shows the earlier
pins of that page as `F3.2 ✓` (done) or `F3.4 ?` (question); click one for
the conversation about it. Answer a question there, or press **Not fixed**
on a done pin (with a word on what is still wrong, if you like): the pin
opens again and your answer goes to the agent the same way a batch does
(workmux, else the clipboard). The agent sees the whole conversation in
`screenshot-inbox feedback F3`. While a batch you sent from the tab has open pins, the overlay
checks every few seconds, open or closed, and pops up each answer as it
comes in, so you can keep using the app while the agent works.

### Where a pin's source location comes from

- **`data-src`** (with the plugin): every DOM element written as JSX carries
  `data-src="src/components/PlanCard.tsx:42:7"`, relative to the Vite root.
  The plugin wraps the JSX dev runtime, so it works whether esbuild, SWC or
  Oxc compiles the JSX (@vitejs/plugin-react 6, plugin-react-swc). With
  plugin-react 4 or 5, whose Babel pass shifts those lines, it adds a small
  Babel plugin through plugin-react's `api.reactBabel` hook instead. Tested
  with React 18 (Vite 5, plugin-react 4) and React 19 (Vite 8, plugin-react 6).
- **React's own debug info**, for DOM that a component library made (no
  `data-src` of its own) and for pages without the plugin: the nearest
  element or component written in app code, from `_debugSource` in React 18
  or `_debugStack` in React 19, mapped back through the dev server's source
  maps. The nearest `data-src` ancestor is given as well.
- Otherwise there is only the selector and the HTML.

### The screenshot

Send first asks the browser to capture the tab (`getDisplayMedia` with
`preferCurrentTab`), and the capture is exact, with your pins and drawings
and without the toolbar. The browser asks on the first Send; later Sends
reuse the capture until you close the toolbar or stop sharing, and the
browser shows the tab as shared meanwhile. If that is refused or blocked
by policy, the overlay renders the page from the DOM with
[modern-screenshot](https://github.com/qq15725/modern-screenshot), loaded
from jsDelivr, or else html2canvas, and draws the pins on top. The toast says
which was used, and so does the batch. Choose "Page render only" in `⋯` to
skip the prompt. Limits of the fallback: it needs jsDelivr to be reachable,
fonts and effects can differ a little, and html2canvas cannot draw `oklch()`
colours (Tailwind 4). If every method fails, the batch is sent without a
screenshot and says why.

### Pages not served by Vite

Make this a bookmark; click it on a page to load the overlay (again to toggle
it). Pins get a selector and HTML, and a source location if the page is a
React dev build.

```
javascript:(()=>{const s=document.createElement('script');s.src='http://localhost:8877/annotate.js?'+Date.now();document.documentElement.append(s)})()
```

A page with a strict Content-Security-Policy will refuse the script.

### Security

`POST /api/feedback`, `POST /api/feedback/answer` (only for batches the same
page sent) and `GET /api/feedback/status` are the only paths that answer a
cross-origin request, and only from `http://localhost:*`,
`127.0.0.1` or `[::1]` pages, which is where the app runs through the tunnel.
Every other write still needs the `X-Screenshot-Inbox` header that other
origins cannot send.

`POST /api/plans/P<n>/decide`, `/gate` and `/thumb` answer only the inbox's
own pages: they are not CORS paths, so no other page can add the write header.
A plan's page renders its markdown with its own small renderer that escapes
the text first. A plan without a picture loads nothing from a CDN; one with a
picture loads Mermaid from the same pinned file, with its integrity hash, as
whiteboard reports, and draws with Mermaid's strict security level. A
thumbnail must be a PNG of at most 200 KB and is served as an image.

`POST /api/wb/ask` and `POST /api/wb/review` answer only the inbox's own pages (the reports it
serves), and only names reports in the whiteboard directory. A report's page
is served from the inbox's origin, so the libraries it loads from CDNs
(marked, DOMPurify, Mermaid, diff2html, highlight.js styles) run with the
inbox's API in reach. The template pins each to an exact version with an
integrity hash, so the browser refuses a file that changed on the CDN.
Reports made before that pinning load floating versions; make them again
before asking about them on a machine you share.

Handing batches to agents means a page on a localhost port can start an
agent turn: the prompt is fixed, but the notes it points the agent at are
whatever the page sent. That is the same trust as before (you pasted the
prompt without reading the batch), minus your click. Run
`screenshot-inbox --no-deliver` if other people's pages can reach your
localhost ports.

## Keys

| Agent Screenshots | | Zoom view | | Screenshot Inbox | |
| --- | --- | --- | --- | --- | --- |
| arrows | move | `←` `→` | previous / next in the worktree | `⌘V` | paste, anywhere |
| `gg` `G` | first / last | `↑` `↓` or `{` `}` | previous / next worktree | arrows | move |
| `0` `$` | start / end of the row | `Home` or `gg` | newest | `gg` `G` | first / last |
| `{` `}` | previous / next worktree | `End` or `G` | oldest | `0` `$` | start / end of the row |
| `↵` or click | zoom in | `f` or click | fit / actual size | `↵` or click | open |
| `/` | search | `i` | full description | `c` `y` | copy prompt |
| `1`–`6` | 5m · 15m · 1h · 4h · Today · Any | `c` `y` | copy path or prompt | `n` | edit note |
| `c` `y` | copy file path | `esc` | back to the grid | `Del` | delete |
| `Del` | delete | | | | |
| `esc` | clear search, then worktree, then project | | | | |

In the Plans tab, arrows move and `↵` opens the plan's review page.

The Feedback tab has the inbox's keys for moving (across its worktree
sections), opening, copying the prompt and deleting; in its zoom view `i`
lists every pin.

In the Whiteboard tab, arrows move and `↵` opens the report in a new tab.

Plans, Feedback and Whiteboard also have the filter keys of Agent Screenshots:
`/`, `1`–`6` (time, not tabs) and `esc`.

`Tab` cycles the tabs in tab-bar order (Inbox, Agent Screenshots, Plans,
Feedback, Whiteboard), `?` shows the keys. The page follows the system's light or dark setting.

## Data

```
inbox/<label>.<ext> + <label>.json      what you pasted
archive/<stamp>/                        cleared inboxes
archive/<stamp>/plans/                  cleared plans
agent/<repo>/<worktree>/<stamp>-<kind>-<slug>.<ext> + .json
feedback/F<n>/batch.json + screenshot.png   a batch from the overlay
feedback/F<n>/status.json               each pin's status and its conversation with the agent
plans/P<n>/plan.json + v<k>.md          a plan: where it came from, each version's text, your decisions and notes
plans/P<n>/thumb-v<k>.png               a picture's thumbnail for its card, drawn by the plan page
.thumbs/<id>                            thumbnails, made by the browser
```

Questions on a whiteboard report live with the report, not in this directory:
`<whiteboard dir>/<repo>/<report>/questions.json`, each with its conversation,
and reviews in `reviews.json` next to it, each comment with its verdict and
conversation.

Feedback numbers continue after a delete and restart at F1 when you clear the
feedback (it moves to `archive/<stamp>/feedback/`). Batches are not split by
worktree: each records the checkout its app is served from (`context.toplevel`,
or the Vite root outside git), `feedback latest` prefers batches from the
checkout you run it in, and `feedback F3` warns when F3 came from another.

The JSON next to each image is the source of truth; delete both to remove a
screenshot by hand. Thumbnails are made in the browser (there is no image
library on the server) the first time an image is seen, and kept.

## Tests

```sh
python3 -m unittest discover -s screenshot-inbox -p 'test_*.py'
node --test screenshot-inbox/annotate/test_vite.mjs
```
