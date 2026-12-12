---
name: screenshot-inbox
description: Read screenshots the user pasted into their Screenshot Inbox, act on UI feedback they annotated in the browser, and publish screenshots or mocks you make so the user can review them. Use when the user refers to a screenshot by letter ("screenshot C", "see screenshot B", "look at D in the inbox"), says "the screenshot I just pasted" or "the latest screenshot", refers to feedback by number ("feedback F3", "address F2", "my latest feedback", "the annotations I sent", "the pins I just sent"), asks for a visual or design mock (an image of a UI, not a test mock), asks you to screenshot or capture a running app, or when you want to show them a visual result. Also use it to put a plan or spec up for the user's review before you start ("let me review the plan first", "put the plan up for review", "plan P3", "address the notes on plan P3", "plan P3 is approved"), in Claude Code or pi, in or out of plan mode.
---

# Screenshot Inbox

The user works on this machine over SSH and sees screenshots in a browser page served by `screenshot-inbox`. The directions:

- **The user to you**: they paste screenshots into their inbox, labelled A, B, C… You read them as files.
- **The user's feedback on a running app**: they pin elements and draw on the app in their browser, write a note per pin and press Send. Each batch is labelled F1, F2… and says which source file and line each pin is on.
- **You to the user**: you push images you made or captured, with metadata, and they review them in the Agent Screenshots carousel.
- **Your plan, reviewed before you start**: you publish a markdown plan as P1, P2…; the user comments on it in their browser, then requests changes or approves. Their decision reaches you as a new turn.

Command: `screenshot-inbox` (on PATH). If it is not found, run the `screenshot-inbox` file next to this SKILL.md.

## Reading the user's screenshots

Letters restart at A whenever the user clears the inbox, so resolve a letter every time it comes up. Never reuse a path from earlier in the conversation.

```sh
screenshot-inbox path C          # prints the image file; then read that file
screenshot-inbox path B C        # several at once
screenshot-inbox path latest     # the newest paste
screenshot-inbox list --inbox    # every current letter, its age, size and note
```

Then open the printed path with your file-reading tool so you actually see the image. The page copies a prompt like `Use the screenshot-inbox skill and look at screenshot A (/tmp/screenshot-inbox/inbox/A.png)` for the user to paste: when the message already includes the path, read that file directly. A note on a screenshot (shown by `list --inbox`) is part of what the user is telling you. If a letter does not exist, the command says which letters do. Tell the user; do not guess.

If the user means several screenshots ("the ones I just pasted"), run `list --inbox` and take the newest ones; `path latest` gives only one.

If the inbox looks empty but the user says they pasted something, the viewer probably keeps its data somewhere else: it uses `$SCREENSHOT_INBOX_DIR` (default `/tmp/screenshot-inbox`), and your shell may not have the same value. Ask the user where the viewer's data is (the viewer prints it as `data` when it starts) and set `SCREENSHOT_INBOX_DIR` to that for your commands.

## Acting on feedback from the browser

The prompt, `Use the screenshot-inbox skill and address feedback F3 (/tmp/screenshot-inbox/feedback/F3)`, reaches you either typed into your session by the inbox (through workmux, when you run in the checkout the app is served from) or pasted by the user. Like letters, F numbers restart when the user clears their feedback, so resolve them each time; when the prompt has the folder, pass that instead of the label.

```sh
screenshot-inbox feedback F3        # the batch as Markdown (or the folder path from the prompt)
screenshot-inbox feedback latest    # the newest batch from the checkout you are in
screenshot-inbox feedback list      # every batch: age, pins, how many are open, page, worktree
screenshot-inbox feedback list --here   # only batches from the checkout you are in
```

Every worktree sees the same batches. Each batch belongs to the checkout whose dev server the user annotated, and its source paths are files in that checkout. `latest` picks the newest batch from your checkout; when there is none it takes the newest from anywhere and says so on stderr. `list` marks the batches from your checkout with "this checkout".

The Markdown has a header (page URL, project and worktree, Vite root, viewport, screenshot path and how it was captured) and one section per pin:

- the user's note, as a quote: what to change;
- `Source`: `file:line:col` relative to the Vite root, and what is at it: the element itself, its nearest stamped ancestor, or the place a component is used. `Also` gives a second candidate. A location marked "the line may be off" is a hint, so confirm it in the file;
- the component chain (nearest first), the element's tag, text, selector, box, key computed styles and an HTML snippet;
- drawings tied to the pin (a box around it, an arrow at it). Drawings tied to no pin are listed at the end with what they cover.

Work through it:

1. Read the screenshot (its path is in the header) so you see what the user saw. A page render may differ slightly from the real page; a tab capture is exact.
2. For each pin that is not done: open the `Source` file at that line, find the element (the selector, text and HTML confirm it is the right one), and make the change the note asks for. Styles tell you the current values; change the code that produces them (the class, the styled component, the CSS module), not the computed value.
3. Record each pin as you finish it. The user sees the status and reply next to the pin when they open the overlay again:

   ```sh
   screenshot-inbox feedback F3 --pin 2 --status done --reply "Padding is now 12px (PlanCard.module.css)"
   screenshot-inbox feedback F3 --pin 4 --status question --reply "Primary as in filled blue, like Save?"
   ```

   Use `question` when the note is ambiguous instead of guessing, and keep replies to one or two sentences.

   The user can answer you from the page: reply to a question, or say a done pin is not fixed. That opens the pin again, and you get `Use the screenshot-inbox skill: I answered you on pin 2 of feedback F3 (…)`. Run `feedback F3`: the pin's `Conversation` ends with their answer. Act on it and record the pin again the same way.
4. If the header has a "Heads up" line, the batch came from another checkout than the one you are in. Edit the files in the checkout it names, or ask the user before making the change in yours; never quietly edit your own copy of the same path.
5. When you are done, summarise per pin. If you can capture the result, push a `live` screenshot and name the batch in `--desc` (for example "After feedback F3, pins 1–3"); `--ref` is for inbox letters only.

If `feedback` says there is none but the user sent some, the overlay may post to another inbox (see the data directory note above), or the Send failed: ask them what the overlay said.

## Putting a plan up for review

Use this when the user wants to see a plan before you act on it: they ask you to plan something and put it up for review, say not to start until they approve, or ask to review a plan or spec you wrote. It works the same in Claude Code and pi, and needs no plan mode. Do not use it for small changes the user did not ask to review.

1. Write the plan as markdown to a file in the repo, for example `plans/<slug>.md` (or wherever the repo keeps plans or specs). The first heading is its title. Put what you need the user to decide as items under a heading named `Open questions`: the page gives each one an answer box.
2. Publish it, and end your turn:

   ```sh
   screenshot-inbox plan plans/<slug>.md           # prints "Plan P7 v1 is up for review: <link>"
   screenshot-inbox plan plans/<slug>.md --gate    # also hold your edits until the user approves
   ```

   Tell the user the link, then stop. Do not start on the work while it waits. Use `--gate` when the user asks for it.
3. The decision reaches you as a new turn, typed in by the inbox (through workmux) or pasted by the user: `Use the screenshot-inbox skill and address the notes on plan P7 (…/plans/P7)`, or `… plan P7 v2 is approved (…). Go ahead.` Pass the folder from the prompt when it has one:

   ```sh
   screenshot-inbox plan P7          # the plan's state and the user's notes, numbered, each with the text it is about
   screenshot-inbox plan list        # every plan; --here: only those from this checkout
   ```

4. **Changes requested**: revise the same file to address every note. A comment asks for a change to the text it quotes; a remove asks you to take that text out; an answer settles an open question, so turn it into a decision; a note on the whole plan applies throughout. A note on the picture names its node, pin or question in the block: change that part of the block too. Then publish the same file again. It becomes the next version of the same plan (P7 v2), and the user sees what changed and their notes checked against it. Do not publish it unchanged, and keep the title. End your turn again.
5. **Approved**: go ahead with that version. Notes on an approval are for the implementation: take them into account.

### A picture of the plan (optional)

For a plan that changes how parts of the system fit together, end the markdown with a ```` ```whiteboard ```` block: JSON the page draws as a picture, in the shape of a whiteboard spec. The user sees the goal in one sentence, a Today and an After diagram with the risks and open questions pinned on their nodes, and can comment on a node or a pin. Skip it for small or linear plans.

**Keep it quick.** Write the block once, in the same pass as the plan, with about 40 lines: two diagrams of at most 8 nodes, a few pins. Don't render it, preview it or redraw it; the page draws it in the browser. Publishing never fails because of the block: anything wrong with it shows as a warning on the page and in the command's output. Fix a warning only when it takes a moment (a typo in a node or symbol name); otherwise leave it.

````
```whiteboard
{
  "goal": "≤25 words: what changes, and what stays the same",
  "architecture": {
    "before": {"mermaid": "flowchart TD\n  S[\"Inbox server\"] --> W[\"workmux send\"]"},
    "after": {
      "mermaid": "flowchart TD\n  S[\"Inbox server\"]:::changed --> R[\"Delivery router\"]:::added",
      "notes": {"Delivery router": "≤50 words, shown when the node is clicked"},
      "code": {"Delivery router": "screenshot-inbox/screenshot_inbox.py::deliver_feedback"},
      "pins": [
        {"id": "stale", "node": "Delivery router", "kind": "risk", "level": "high", "top": true,
         "label": "≤8 words", "text": "≤20 words: the consequence, and what to do"},
        {"id": "who", "node": "Delivery router", "kind": "question", "ask": 1,
         "label": "the question, short", "options": ["one answer", "another"]}
      ]
    }
  },
  "files": [{"path": "screenshot-inbox/screenshot_inbox.py", "symbols": {"Agents": "added", "deliver_feedback": "changed"}}],
  "steps": [{"id": "router", "section": "3. One delivery router", "title": "≤12 words",
             "touches": ["screenshot-inbox/screenshot_inbox.py::deliver_feedback", "+screenshot-inbox/pi/bridge.ts"]}]
}
```
````

- **Diagrams**: Mermaid, as in the whiteboard skill. Mark nodes `:::added`, `:::changed` or `:::removed`, and keep labels plain and on one line. `before` is optional; `after` is required.
- **Pins** sit on a node, named by its label or its Mermaid id: `risk` (with `level`), `decision`, or `question`. A question's `ask` is its number under `## Open questions` in the markdown, so its answer is the same note in the Text tab. Give every pin an `id`. At most 3 questions show at first; mark the 1-2 worst risks `"top": true`.
- **Files and symbols** replace a diff: refs are `path`, `path::symbol` or `path:120`; a leading `+` marks something the plan adds. The command checks them against the checkout with one `git grep`: a changed symbol must exist, a new one must not. The footprint sizes each file by how many steps touch it.
- **Steps** are optional, one per step under `section`, the heading they illustrate. A step can have its own `diagram`; without one the page shows its text, files and `pins`.

**When you revise**, update the block with the text: keep each pin's `id`, turn an answered question into a `decision` pin with the same `id`, and keep a node's Mermaid id when you rename it. The page then shows what changed on the picture, and checks the user's notes on nodes and pins against it.

A plan you already wrote in the chat: when the user asks to review it in the inbox, publish the text from stdin, and revise it the same way with `--plan`:

```sh
screenshot-inbox plan - --title "Prune old whiteboard reports" <<'EOF'
…the plan…
EOF
screenshot-inbox plan - --plan P8 <<'EOF'
…the revised plan…
EOF
```

If an Edit or Write is refused because a plan "is waiting for the user's review", the user turned on its edit guard. Do not get around it (for example with a shell command that writes the file). Keep reading and planning, and tell the user what you would change once they approve. Editing the plan file itself is allowed.

In Claude Code plan mode with the inbox's ExitPlanMode hook installed, there is nothing to run: calling ExitPlanMode puts the plan up for review, and the user's notes come back as the reason it was not approved. Revise and call ExitPlanMode again.

## Publishing screenshots

Publish only images meant for the user: anything they asked to see, mocks they asked for, and visual results you want them to check. Do not publish captures taken along the way, such as test runs, debugging and intermediate states.

```sh
screenshot-inbox push IMAGE... --kind live|mock --title "..." \
    [--desc "..."] [--url URL] [--tags a,b] [--ref C]
```

### `--kind`: the user relies on this, so get it right

- **live**: a real capture of the actual app or site, rendered by the real code and taken by you just now. Only use it if you really captured it.
- **mock**: anything else. Design mocks, HTML or code prototypes written to show an idea, generated or drawn images, edited or annotated screenshots.

When in doubt, it is a mock. Never label a mock as live. If you cannot capture the live app (no browser, the app will not start, auth blocks you), tell the user so instead of presenting a mock.

### The other fields

- `--title` (required): at most 60 characters, saying what it shows. Example: `Billing page — new plan card`.
- `--desc`: 1 to 3 sentences on what it shows, what changed and what to look at, plus the state that matters, such as the logged-in user, the viewport or the data. For live captures, say how you took it.
- `--url`: for live captures, the page or app URL you captured.
- `--ref C`: the image responds to the user's inbox screenshot C. The reference is only the letter, and letters restart when the user clears the inbox, so use it only when you answer a screenshot from the current inbox.
- `--tags`: optional short tags.
- Several images in one push stay together in order. Use this for before/after pairs or a sequence, and give the files meaningful names (`before.png`, `after.png`) because the original name is shown.
- Formats: PNG (preferred), JPEG, WebP and GIF. The command copies the file, so a temporary path is fine.
- Run `push` from inside the repo or worktree you are working in: the project and worktree are detected from git. If you are not Claude Code, add `--agent <your name>`.

### Capturing a live screenshot

Use the project's own browser tooling if it has some. Otherwise, with the dev server running:

```sh
npx playwright screenshot --viewport-size=1440,900 --full-page http://localhost:3000/page /tmp/shot.png
```

If it says the browser is missing, run `npx playwright install chromium` once. Without Node, a Chromium-based browser works too: `chromium --headless --window-size=1440,900 --screenshot=/tmp/shot.png http://localhost:3000/page`. Look at the capture before you push it: a blank page, a login screen or an error overlay is not the result the user asked to see.

### After pushing

Tell the user the title and the `view:` link the command prints (for example `http://localhost:8877/#a/…`). Do not paste file paths unless they ask.

If `push` says the viewer is not running, the screenshot is still saved. Tell the user to start it with `screenshot-inbox`; do not start it yourself, because a server started from your shell stops when your session ends.

## Example

```sh
screenshot-inbox push /tmp/billing.png --kind live \
  --title "Billing page after the plan-card fix" \
  --desc "Captured from the dev server at 1440×900, logged in as the seeded admin. The price now sits on one line." \
  --url http://localhost:3000/settings/billing --ref C
```
