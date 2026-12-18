# Agentation gap analysis for the annotate overlay

Status: proposal, phase 1 (analysis only). Nothing here is built yet.

This compares Screenshot Inbox's annotate overlay and feedback loop with
[Agentation](https://github.com/benjitaylor/agentation). It lists what Agentation
does that we don't, whether each gap matters for our setup, and how we would close
the ones that do. Our setup: the app runs on a remote dev box, the browser reaches
it through an SSH tunnel, batches go to the agent with `workmux send`, and the
agents are Claude Code and pi.

Sources: Agentation at commit `f27a3d8` (5 Dec 2026, toolbar 3.1.2): its READMEs,
the docs site sources under `package/example/src/app/`, the JSON schema, the
changelog, its two skills, the Claude Code hook and the toolbar and MCP source.
Our side: `screenshot-inbox/annotate/annotate.js`, `vite.mjs`,
`vite-annotate.mjs`, the feedback parts of `screenshot_inbox.py`,
`web/inbox.js`, `skills/screenshot-inbox/SKILL.md`, the README and `ROADMAP.md`.

**Licence.** Agentation is under PolyForm Shield 1.0.0, which is not an OSI
licence. These proposals take ideas only. Every design below is our own and
written for our code. Whoever implements them must not copy Agentation's code,
CSS or text, and should not keep its source open while writing ours.

## Ranked proposals

Ranked by value for our workflow relative to effort. Effort: S is up to a day,
M is two to four days, L is a week or more.

| # | Proposal | Effort | Value | Why this rank |
|---|---|---|---|---|
| 1 | [Pin lifecycle: "picked up" and "declined"](#1-pin-lifecycle-picked-up-and-declined) | S | High | You can't currently tell whether the agent has started, and it has no honest way to say "I won't do this". Small change, used on every batch. |
| 2 | [Overlay inside modals and native dialogs](#2-overlay-inside-modals-and-native-dialogs) | M (S to confirm) | High if confirmed | A native modal `<dialog>` makes the overlay unusable, and focus traps probably steal focus from the note box. Most apps have modals. Confirm with a test first. |
| 3 | [Pin selected text](#3-pin-selected-text-and-the-accessible-name) | S–M | Medium–high | Copy edits and typos are common feedback. The selected string is the best thing for an agent to grep. |
| 4 | [Freeze the page](#4-freeze-the-page) | M | Medium | Toasts, spinners, carousels and delayed menus can't be pinned today. |
| 5 | [Boxes that list what they enclose, and group pins](#5-boxes-that-list-what-they-enclose-and-group-pins) | S + M | Medium | "Make these three cards the same height" today needs three pins and cross-references. |
| 6 | [`feedback watch` for sessions workmux can't reach](#6-feedback-watch-for-sessions-workmux-cant-reach) | S–M | Medium–low | Replaces the clipboard fallback for agents without a tmux pane, or with several in one worktree. Overlaps with `ROADMAP.md`. |
| 7 | [Hash routes](#7-hash-routes) | S | Low | Only matters for hash-routed apps, but it's cheap. |
| 8 | [Open the source in your editor](#8-open-the-source-in-your-editor) | S | Low | The agent edits the code, so you rarely need to open it yourself. |
| 9 | [Shadow DOM and same-origin iframes](#9-shadow-dom-and-same-origin-iframes) | M | Low | Only for web components and Storybook-style iframes, which our React apps rarely use. |

Proposals 2 to 5, 7 and 9 change browser behaviour that the current tests don't
cover. The [test harness note](#a-browser-test-harness-for-annotatejs) at the
end describes the smallest harness that covers them (S–M). Build it with
whichever of those proposals comes first.

## Feature comparison

| Area | Agentation | Screenshot Inbox overlay |
|---|---|---|
| Installing it | A React component added to the app's code (React 18+), kept out of production by a dev-only guard the user writes | Nothing in the app: the Vite plugin or the `vite-annotate` wrapper injects the script, or a bookmarklet adds it. Works with any DOM, and the source stamping needs React |
| Picking elements | Click; text selection; Cmd/Ctrl-click to pick several; drag to pick several or an empty area; reaches into open shadow roots and same-origin iframes | Click (Inspect). No text selection, no multi-pick, no shadow DOM or iframe descent |
| Drawing | None beyond area selection | Box, arrow and pen, each tied to the nearest pin or to what it covers |
| Layout ideas | Layout mode: drag 65+ component types onto the page, reorder sections, wireframe a new page; sent as `placement` / `rearrange` annotations | None, apart from boxes and arrows with a note |
| Pausing motion | Pauses CSS animations, Web Animations, timers, `requestAnimationFrame` and video | None |
| Source location | React debug info, for Vite, Next.js, webpack and Turbopack | `data-src` stamped at compile time by the Vite plugin (exact). Falls back to React `_debugSource` / `_debugStack` mapped through source maps |
| Element context | Selector, classes, bounding box, nearby text, nearby elements, computed styles, accessibility, chosen `data-*` attributes, React component chain (four detail levels) | Selector (prefers ids and test ids), text, HTML snippet, box, key computed styles, React component chain, alternative source (`also`) |
| Screenshot | None. Its docs say the output is text only | Tab capture through `getDisplayMedia`, else a DOM render; pins and drawings painted on |
| Transport | Local HTTP server (port 4747) plus an MCP server over stdio, SSE events, optional webhooks; or copy and paste | Inbox server on the box, `screenshot-inbox feedback` CLI, delivery by `workmux send`, clipboard fallback |
| Getting it to the agent | The agent calls `watch_annotations` in a loop, a `UserPromptSubmit` hook prints pending notes, or you ask the agent | Pushed: the prompt is typed into the agent of the checkout the app is served from |
| Agent responses | Acknowledge, resolve with a summary, dismiss with a reason, reply in a thread | `done`, `question`, reply. No acknowledge, no dismiss |
| Your answers to the agent | Replies are stored on the server; as far as the toolbar code shows, the page does not show them | Pins in the page show the agent's replies; answering a question or saying "not fixed" reopens the pin and sends it to the agent |
| Scope | One session per page (and per hash route if opted in) | A batch can hold pins from several pages, plus a batch note |
| Unsent work | `localStorage`, kept 7 days | `sessionStorage`, survives a reload |
| Routing | Hash routes kept apart (opt-in) | Pathname only |
| Modals | `portalContainer` prop, top-layer popover surface | Nothing |
| Network policy | Loopback by default; CORS allows dev origins, including private-network addresses; `--host` and `AGENTATION_CORS_ORIGINS` open it to other machines | Loopback only; three feedback paths answer `localhost` / `127.0.0.1` / `[::1]` origins; every other write needs `X-Screenshot-Inbox` |

## Where we are already ahead

Don't rebuild these to match Agentation:

- **Screenshots.** Every batch carries a picture of what you saw, with the pins
  and drawings on it. Agentation sends text only.
- **Drawing.** Box, arrow and pen, each tied to a pin by position.
- **Exact source lines.** The Vite plugin stamps each JSX element at compile
  time, so most pins get the exact `file:line:col`, not one inferred at runtime.
- **No change to the app.** `vite-annotate` runs the project's own Vite with the
  plugin added. Nothing is committed to the app and nothing can leak into a
  production build. The bookmarklet covers pages that aren't served by Vite.
- **Push delivery that knows the checkout.** A batch goes to the agent working in
  the worktree the app is served from. Batches from another checkout get a
  "Heads up" line. With Agentation, the agent has to be watching or prompted.
- **A conversation you can see.** Agent replies appear on the pins in the page
  and in the inbox, and your answer reopens the pin and reaches the agent.
- **Works with any agent.** The agent side is a CLI and a skill, so pi works
  without MCP and Claude Code needs no server registration.
- **Fits the SSH tunnel.** Two forwarded ports. CORS stays loopback-only, while
  Agentation's remote setup asks you to widen its origins or bind other
  interfaces.
- **Several pages in one batch,** with a batch note for anything not tied to
  one element.

## Gaps not worth closing

- **Layout mode** (component palette, section reordering, wireframes). Effort L
  or more. Its own docs say placements are rough hints that agents interpret
  differently. Boxes and arrows with a note already say "put a sidebar here,
  about this wide". Reconsider only if wireframing new pages becomes a real use.
- **An MCP server.** The CLI plus the skill already give the agent everything,
  and work for pi. An MCP server would add a process to register per agent and
  a second path to keep in sync. The one thing MCP gives Agentation, an agent
  that waits for feedback, is proposal 6 without MCP.
- **Webhooks.** One person, one box. Nothing to notify.
- **Intent and severity fields** (fix/change/question/approve,
  blocking/important/suggestion). One person writes the notes and can say
  "minor" in words. Add a "blocking" flag later if batches get long enough to
  need triage.
- **Copy formats, app name, props and callbacks.** These exist because
  Agentation is a component that others embed. Our consumer is the CLI.
- **Self-driving critique** (an agent drives a headed browser to add
  annotations). An agent that can see the page can fix it, or publish a
  screenshot with its critique. Routing its critique through pins adds nothing.
- **Live SSE updates.** We poll `/api/feedback/status` every 2.5 s, and only
  while a batch has open pins. That's quick enough over loopback.
- **Draggable toolbar, 7-day local drafts.** Nice to have. The bar is centred at
  the bottom and can be closed. Sent batches persist on the server, and drafts
  survive reloads. Revisit if the bar covers app UI in practice.

## Proposals

### 1. Pin lifecycle: "picked up" and "declined"

**Gap.** Agentation's agent can acknowledge a note and dismiss it with a reason.
Ours can only mark a pin `done` or `question`. After you press Send, you can't
tell whether the agent has started, especially when delivery fell back to the
clipboard and you pasted the prompt somewhere. An agent that decides a pin
shouldn't be done has to misuse `done` or `question`.

**What you see.**
- A toast when the agent first reads the batch: "F3 picked up by the agent in
  `agentation-gap`". Pins of a picked-up batch show `F3.2 …` in blue, not grey.
  The inbox Feedback tab shows the same.
- A new pin state, **declined** (struck-through grey `F3.2 ✗`), with the agent's
  reason. The pin popup offers **Do it anyway**, which reopens the pin with your
  answer, the same as **Not fixed** on a done pin.

**Design.**
- Picked up costs the agent nothing extra. When `screenshot-inbox feedback F3`
  (or `latest`) prints a batch, and stdout is not a terminal, it records
  `picked_up_at` and the reader's worktree in `status.json`. The stdout check
  means an agent's shell tool, not you reading it in a terminal. `--peek`
  prints the batch without recording anything.
- `PIN_STATUSES` becomes `open, done, question, declined`. `--status declined`
  requires `--reply` (the reason). Whiteboard reviews already have `not-a-bug`
  with a reason, so this follows an existing pattern.
- Declined counts as closed wherever "open" is counted: `feedback list`'s
  "N open", the markdown's closing line, the overlay's `waiting()`.
- `/api/feedback/status` adds `picked_up_at` per batch. `announce()` fires on
  the first change to it, the same way it does for pin statuses.

**Files.** `screenshot_inbox.py` (`PIN_STATUSES`, `set_pin`, `read_feedback`
caller in `cmd_feedback`, `_feedback_summary`, `_feedback_status`,
`feedback_markdown`, argparse), `annotate/annotate.js` (`announce`,
`renderGhosts`, `showGhost` verbs, CSS), `web/inbox.js` (`PIN_MARK`, counts,
filters), `skills/screenshot-inbox/SKILL.md` (when to decline, keep the reason
to one sentence), README data section.

**Effort.** S.

**Risks.**
- No new endpoints. The picked-up record is written by the CLI on the box. The
  status endpoint gains one timestamp, sent only to the origin that sent the
  batch, as now.
- The `isatty` check is a heuristic. A user piping `feedback F3 | less` marks the
  batch read. That's acceptable, and `--peek` exists.
- An older overlay that doesn't know `declined` shows it as open. The server and
  the overlay ship together, so that only lasts until the page reloads.

**Tests.** Unit: reading through a non-TTY stdout records `picked_up_at`, and
`--peek` does not. `--status declined` without `--reply` is refused. Declined
pins aren't counted as open in `feedback list`, and the markdown says so. The
status endpoint returns `picked_up_at`. Answering a declined pin reopens it
(extend `test_the_conversation_reopens_the_pin_and_the_agent_sees_it`). Manual:
send a batch, run `feedback F3 | cat`, see the toast.

### 2. Overlay inside modals and native dialogs

**Gap.** Agentation handles host modals: its UI can be placed inside the modal's
focus boundary, and it uses the browser top layer. Our host element is appended
to `<html>`. Two failures follow:

- A native `<dialog>` opened with `showModal()` makes everything outside it
  inert, by the HTML spec. While it's open, the toolbar, the pins and the note
  box should take no clicks or keys. This is expected from the spec, but nobody
  has observed it yet.
- Focus-trap libraries (Radix `FocusScope`, which shadcn's Dialog and Sheet use,
  and vaul and react-focus-lock) pull focus back into the modal on `focusout`.
  Typing a note on an element inside a shadcn dialog will probably lose focus
  after the first key or never get it. This is likely, not confirmed:
  `annotate.js` stops `focusin` at its shadow root, which may or may not be
  enough.

**First step (S).** Build a fixture page with a native modal dialog and a Radix
dialog, and try to pin and type in each. If both work, drop this proposal.

**What you see.** Pinning and typing work inside any open modal. The toolbar
stays on top of the modal and isn't clipped by it.

**Design.**
- Track the active modal boundary. That is the topmost `dialog` matching
  `:modal`, else the last visible `[aria-modal="true"]` element. The existing
  400 ms tick in `setOpen` finds it, and a `MutationObserver` on `<body>`
  (attributes `open` and `aria-modal`, child list) reacts at once.
- While a boundary exists and the toolbar is open, move `host` into it. Make the
  host a manual popover (`host.popover = 'manual'; host.showPopover()`) so it
  renders in the top layer, unaffected by the modal's `transform` or `overflow`.
  Inside the modal's subtree it isn't inert, and the focus trap sees focus stay
  inside its container.
- When the modal closes, React usually removes its subtree, and our host with
  it. On `!host.isConnected`, or when the boundary goes away, re-append the host
  to `<html>` and show the popover again. All state lives in `S`, so nothing is
  lost. The capture stream's `<video>` was never in the DOM.
- Without the Popover API (Chrome 114+, Safari 17+, Firefox 125+ have it), move
  the host anyway and accept possible clipping.

**Files.** `annotate/annotate.js` only (boot, `setOpen`, a new `followModal()`),
plus a README line under "Annotate a running app".

**Effort.** M.

**Risks.**
- Putting a foreign node inside a React-managed subtree: React tolerates extra
  trailing children, but a reconciliation that moves nodes could reorder ours.
  It must still be found again by `isConnected` and the tick.
- The app's own `MutationObserver`s or "click outside" logic may see our node as
  inside the modal. Events are already stopped at the shadow root.
- No security change. No new requests, the same origin rules.

**Tests.** Browser (harness below): a fixture with a native `<dialog>` opened by
`showModal()` and a hand-written focus trap that refocuses on `focusout`. In
each, pin a button and type a note, and the note keeps every character. Click
Send and the batch arrives. Close the modal and the toolbar is back on `<html>`
and still works. Manual: a shadcn Dialog in a real app.

### 3. Pin selected text and the accessible name

**Gap.** Agentation records selected text with a note. We have no way to point
at a word inside a paragraph: Inspect pins the whole element, and the glass
blocks text selection. A typo or a copy edit is the commonest small note, and
the exact string is the best thing for an agent to grep, even when there's no
source line. Agentation also records accessibility info. An `aria-label` or
`alt` is another greppable string that we drop.

**What you see.** A **Text** tool (key `T`). With it on, the page is selectable
as usual. Select some text, release the mouse, and a pin appears at the end of
the selection with the note box open. The note header shows "on “Settigns”".
In the agent's markdown: `Selected text: "Settigns" (in “Dashboard Settigns
Profile”)`.

**Design.**
- `host.dataset.tool = 'text'` leaves the glass passive (no `pointer-events`),
  like having no tool on, so the app gets the drag and the browser makes the
  selection.
- A capture-phase `pointerup` on `document` reads `getSelection()`. If it isn't
  collapsed and isn't inside our host, `addPin` runs on the range's common
  ancestor element. The pin's point is the end of the last client rect, and it
  gets `selected` (≤ 300 characters) and `around` (about 40 characters either
  side, from the ancestor's text).
- Every pin also gets `role` and `name`: the explicit `role` or the tag's
  implicit one for common tags, and the accessible name from `aria-label`,
  `aria-labelledby`, `alt` or `title`, in that order. Skip pins where both
  would be empty.
- Selections inside `<input>` and `<textarea>` are left for later.

**Files.** `annotate/annotate.js` (tool button, key, `addPin` options,
`renderEditorHead`), `screenshot_inbox.py` (`feedback_markdown`: print
selected text, around and name, plus a line "grep for the selected text when
the Source is missing or approximate"), `skills/screenshot-inbox/SKILL.md`
(the selected text is literal page text: find it in the source, and mind
i18n files), README tool list.

**Effort.** S–M.

**Risks.**
- Selecting across a link can start a link drag. The user can retry, and the
  docs should say to start inside plain text.
- Selected text is page content, as the HTML snippet already is. It goes to the
  same local store, limited by `clamp()`. No security change.

**Tests.** Unit: a batch with `selected`, `around`, `role` and `name` renders
those lines, and one without them is unchanged. Browser: select a word in the
fixture with the Text tool, and the posted batch has the pin with `selected`
equal to that word and a source on its element.

### 4. Freeze the page

**Gap.** Agentation can pause CSS animations, Web Animations, timers,
`requestAnimationFrame` and video, so a moving or short-lived state can be
annotated. With our overlay, a toast disappears while you write the note, a
carousel moves away from the pinned slide, and the screenshot catches a
different frame.

**What you see.** A **Freeze** button (key `F`) and a menu item **Freeze in 3 s**.
The delayed version gives you time to open a menu or trigger a toast, then the
page stops. A "Frozen" badge sits on the toolbar. Pressing `F` again resumes.
A batch sent while frozen says "page frozen" in its header.

**Design (our own).**
- Freeze pauses every `Animation` from `document.getAnimations()`, which covers
  CSS animations, CSS transitions and Web Animations together, and remembers
  them. It also pauses playing `<video>` and `<audio>` elements. The existing
  400 ms tick pauses animations that start while frozen.
- On the first freeze only (lazily, so pages that never freeze are untouched),
  wrap `setTimeout`, `setInterval` and `requestAnimationFrame`. A callback that
  comes due while frozen is queued, not run. Resume replays the queue in order
  through the original `setTimeout(…, 0)`, then plays the remembered animations
  and media.
- The overlay keeps its own references to the original functions, taken at
  boot. Every timer in `annotate.js` uses them: `toast`, the `setOpen` tick,
  the hover and scroll `requestAnimationFrame`, `sleep` and `frames` in the
  capture, and the reply poll. Otherwise tab capture would wait forever.
- Known limits, stated in the README: timers set before the first freeze keep
  running, and so do `setInterval`s created at startup. `:hover` styles go away
  when the glass covers the page. Animation libraries that compute from
  `performance.now()` jump forward on resume.

**Files.** `annotate/annotate.js` (a freeze module, toolbar button, menu item,
key, `batchOf` gets `frozen: true`), `screenshot_inbox.py` (`feedback_markdown`
header line), README (keys and limits), SKILL.md (one line: a frozen batch
shows a moment that may not be the resting state).

**Effort.** M.

**Risks.**
- Wrapping global timers is invasive. A bug there breaks the app being
  annotated, which is why the wrappers install lazily. Vite's HMR client
  uses timers for its ping, so HMR updates wait until resume. Say so.
- Closing the toolbar must resume first, so a page is never left frozen.
- No security change.

**Tests.** Browser: a fixture with a CSS keyframe spinner, a `setInterval`
counter started after load, a `requestAnimationFrame` counter and a CSS
transition. After freezing, the values read 500 ms apart are equal and
`getAnimations()` are all paused. After resuming, they advance. Send while
frozen completes, so the overlay's own timers still run, and the batch has
`frozen: true`. Unit: markdown shows the frozen line.

### 5. Boxes that list what they enclose, and group pins

**Gap.** Agentation can pick several elements for one note (Cmd/Ctrl-click, or
drag). Our box records only the element at its centre when no pin is near, and
one pin is one element. "Align these three cards" needs three pins and a
cross-reference.

**What you see.**
- **Phase A (S).** A box drawn around several elements, with no pin in it, lists
  each enclosed element in the agent's markdown with its source. The overlay
  doesn't change.
- **Phase B (M).** With Inspect on, Shift+click adds an element to the pin whose
  note is open. All members get the highlight outline and the pin's number. The
  note applies to all of them.

**Design.**
- Phase A: in `endShape`, for boxes, collect the topmost elements fully inside
  the box (an element whose parent isn't fully inside), capped at 12. For each,
  record tag, selector, rect and the quick `data-src` lookup. `attach()` is
  unchanged. `_shape_text` prints the list.
- Phase B: a pin gets `members: [{tag, selector, text, rect, source}]`. The
  source comes from `locate()`, computed in the background like the main one.
  `pinElement` follows the first member. The markdown section says "Applies to
  N elements" and lists each member's Source.

**Files.** `annotate/annotate.js` (`endShape`, pointerdown with `shiftKey`,
`renderPins` member outlines, `batchOf`), `screenshot_inbox.py`
(`_shape_text`, the pin section of `feedback_markdown`), SKILL.md (a group pin
means one change applied consistently).

**Effort.** S (phase A) + M (phase B).

**Risks.**
- Batch size grows with members. `clamp()` already limits lists and the request
  to 64 MB, so 12 members is well inside.
- No security change.

**Tests.** Unit: a box with `encloses: [...]` and a pin with `members` render
as described, and old batches are unchanged. Browser: draw a box around three
fixture cards and the batch lists three elements. Shift+click two cards and one
pin has two members.

### 6. `feedback watch` for sessions workmux can't reach

**Gap.** Agentation's agent can block on `watch_annotations` until feedback
arrives. Our push needs exactly one agent in a tmux pane of that checkout, not
in a dialog. Otherwise the prompt goes to the clipboard. `ROADMAP.md` already
describes this problem for plans (`plan P7 --wait`) and pi (an inbox bridge).
This is the feedback version, sharing the mechanism.

**What you see.** You tell the agent "watch for my feedback". It runs
`screenshot-inbox feedback watch --here` in the background, as Claude Code does
with `run_in_background`. When you press Send, the toast says "Sent F4 to the
waiting agent in `agentation-gap`", and the agent wakes with the batch.

**Design.**
- `feedback watch [--here] [--timeout 1h]` writes
  `feedback/.watch/<pid>.json` with its checkout, pid and start time. It then
  polls (1 s) for a batch or an answer from that checkout created after it
  started, prints the prompt and the markdown, removes its record and exits.
- `deliver_feedback` checks for a live watcher of the batch's checkout before
  `workmux send`. Live means its pid exists and its record is fresh. If one is
  found, delivery reports `{"sent": true, "via": "watch"}` and skips workmux.
  Stale records are removed.
- The skill says when to use it: when the user asks to watch, or when the user
  says their feedback keeps landing on the clipboard.

**Files.** `screenshot_inbox.py` (`cmd_feedback` subcommand, `deliver_feedback`,
`answer` delivery), SKILL.md, README "Handing work to agents", and a pointer
from `ROADMAP.md` once the plan version is built.

**Effort.** S–M.

**Risks.**
- Two agents watching one checkout: the first to see the batch takes it.
  Recording which watcher took it avoids double work.
- The local-only model is unchanged: the watcher is a local process reading
  local files, and no HTTP path is added.
- Overlaps with the roadmap items. Build it together with `plan --wait`, or
  when the clipboard fallback starts getting in the way.

**Tests.** Unit: with a live watcher record, `deliver_feedback` doesn't call
workmux and reports `via: watch`. A stale record is ignored and removed.
`feedback watch` exits with the batch when one is added (run it in a thread
with a short timeout). Timeout exits non-zero with a message.

### 7. Hash routes

**Gap.** Agentation can keep notes apart per hash route. We key everything by
`location.pathname`: the draft key, which pins and drawings show (`herePins`,
`paint`), navigation detection (`pathSeen`) and reply ghosts (`ghostPins`). In
a hash-routed app (`/#/inbox`, `/#/settings`), pins from every route show on
every route.

**What you see.** In a hash-routed app, pins and replies stay on the route they
were made on.

**Design.** One `routeKey()`: `pathname`, plus the hash when it starts with
`#/` or `#!/`. Plain anchors (`#section`) stay part of the same page. Use it
everywhere `pathname` is used now, and store it on pins and shapes as `path`.
The server needs no change, since `url` already includes the hash.

**Files.** `annotate/annotate.js`.

**Effort.** S.

**Risks.** Drafts saved under the old key aren't restored after the upgrade.
That only affects one tab's unsent pins. No security change.

**Tests.** Browser: a fixture with a hash router. Pin on `#/a`, go to `#/b`, and
the pin is hidden and the count says "1 on other pages". Back on `#/a`, it
shows. `#a-heading` anchors don't split the page.

### 8. Open the source in your editor

**Gap.** Agentation offers an "Open in editor" action through a host callback.
Our pin popup and the inbox show `file:line` as text only.

**What you see.** If you set `SCREENSHOT_INBOX_EDITOR_URL`, the source in the
pin popup and in the inbox's batch details becomes a link that opens your
editor at that line. For example, with VS Code Remote-SSH, set it to
`vscode://vscode-remote/ssh-remote+devbox{path}:{line}:{column}`.

**Design.** The server reads the template from the environment and gives it to
its own pages and, through `/annotate.js` (as a `window.__INBOX_EDITOR__`
prefix), to the overlay. `{path}` is the batch's home joined with the file. The
link is built only when the joined path resolves inside that home, and each
path segment is percent-encoded.

**Files.** `screenshot_inbox.py` (serve the template, compute absolute paths in
summaries), `annotate/annotate.js` (`renderEditorHead`, `showGhost`),
`web/inbox.js` (`feedbackDetails`), README settings table.

**Effort.** S.

**Risks.**
- The template is the server owner's. The path comes from a batch that any
  loopback page can post, so it must be confined to the batch's home and
  encoded to keep it from reshaping the URL.
- Editor URL handlers run locally on click only, never automatically.

**Tests.** Unit: the absolute path is built and confined (`../` and absolute
`file` values give no link), and the template is substituted and encoded.
Manual: click in VS Code with Remote-SSH.

### 9. Shadow DOM and same-origin iframes

**Gap.** Agentation picks elements inside open shadow roots and same-origin
iframes. `elementAt` uses `document.elementsFromPoint`, which stops at a shadow
host or an `<iframe>`. `selectorFor` walks `parentElement`, which doesn't cross
either.

**What you see.** Pinning inside a web component (Shoelace, Lit) or a
same-origin iframe (Storybook's preview) pins the inner element.

**Design.** `elementAt` descends: if the hit has an open `shadowRoot`, ask
`shadowRoot.elementsFromPoint`. If it's a same-origin `<iframe>`, translate the
point by the frame's content box and ask its `contentDocument`. The selector
becomes a chain, `host-selector >>> inner-selector` or `iframe-selector |>
inner-selector`, with a markdown line explaining it. `pinElement` resolves the
chain. Source lookup works unchanged inside a frame that has its own
`data-src`.

**Files.** `annotate/annotate.js` (`elementAt`, `selectorFor`, `pinElement`,
`pinViewport` for frame offsets), `screenshot_inbox.py` (selector note in
markdown).

**Effort.** M.

**Risks.** Cross-origin frames stay opaque, and the code must catch the
`SecurityError` and pin the frame itself. No change to our own origin rules.

**Tests.** Browser: a fixture with an open-shadow custom element and a
same-origin iframe. Pin inside each, and the batch has the inner tag and a
chain selector that resolves after a reload.

## A browser test harness for annotate.js

Proposals 2 to 5, 7 and 9 change browser behaviour. The current tests cover
the Vite plugin (`annotate/test_vite.mjs`) and the server, but not the overlay
in a browser. The smallest harness that covers them:

- `screenshot-inbox/annotate/fixtures/*.html`: static pages, one per scenario
  (modal, text, freeze, cards, hash routes, shadow and iframe). Each loads
  `annotate.js` from a test inbox the way the bookmarklet does.
- `screenshot-inbox/annotate/test_overlay.mjs`: starts `screenshot_inbox.py serve`
  on a free port with a temporary data directory, serves the fixtures, and
  drives Chromium through Playwright (`npx playwright`, as the skill already
  uses for screenshots). It presses `Alt+A`, acts, sends, and reads
  `feedback/F1/batch.json`.
- It runs on demand (`node --test screenshot-inbox/annotate/test_overlay.mjs`),
  skips with a message when Playwright or Chromium is missing, and adds no
  dependency to the package. Tests set the capture preference
  (`localStorage['inbox-annotate:capture']`) to `none`, so they need no
  network and no `getDisplayMedia` prompt. One opt-in test uses `dom`, which
  loads modern-screenshot from jsDelivr.

Effort S–M. Build it with whichever of proposals 2 to 5 comes first.
