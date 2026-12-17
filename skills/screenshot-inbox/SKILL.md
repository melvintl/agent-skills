---
name: screenshot-inbox
description: Read screenshots the user pasted into their Screenshot Inbox, act on UI feedback they annotated in the browser, and publish screenshots or mocks you make so the user can review them. Use when the user refers to a screenshot by letter ("screenshot C", "see screenshot B", "look at D in the inbox"), says "the screenshot I just pasted" or "the latest screenshot", refers to feedback by number ("feedback F3", "address F2", "my latest feedback", "the annotations I sent", "the pins I just sent"), asks for a visual or design mock (an image of a UI, not a test mock), asks you to screenshot or capture a running app, or when you want to show them a visual result.
---

# Screenshot Inbox

The user works on this machine over SSH and sees screenshots in a browser page served by `screenshot-inbox`. The directions:

- **The user to you**: they paste screenshots into their inbox, labelled A, B, C… You read them as files.
- **The user's feedback on a running app**: they pin elements and draw on the app in their browser, write a note per pin and press Send. Each batch is labelled F1, F2… and says which source file and line each pin is on.
- **You to the user**: you push images you made or captured, with metadata, and they review them in the Agent Screenshots carousel.

Plans the user reviews in the inbox (P1, P2…) have their own skill, `inbox-plan`.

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

The Markdown has a header (page URL, project and worktree, Vite root, viewport, screenshot path and how it was captured) and one section per pin. A batch can span several pages of the app: a `Pages` line in the header names the pins made on another page than the one in the screenshot.

- the user's note, as a quote: what to change;
- `Page`: only on a pin made on another page than the screenshot's. Look at that page, not the screenshot, for it;
- `Source`: `file:line:col` relative to the Vite root, and what is at it: the element itself, its nearest stamped ancestor, or the place a component is used. `Also` gives a second candidate. A location marked "the line may be off" is a hint, so confirm it in the file;
- the component chain (nearest first), the element's tag, text, selector, box, key computed styles and an HTML snippet;
- drawings tied to the pin (a box around it, an arrow at it). Drawings tied to no pin are listed at the end with what they cover.

Work through it:

1. Read the screenshot (its path is in the header) so you see what the user saw. A page render may differ slightly from the real page; a tab capture is exact.
2. For each pin that is not done or declined: open the `Source` file at that line, find the element (the selector, text and HTML confirm it is the right one), and make the change the note asks for. Styles tell you the current values; change the code that produces them (the class, the styled component, the CSS module), not the computed value.
3. Record each pin as you finish it. The user sees the status and reply next to the pin when they open the overlay again:

   ```sh
   screenshot-inbox feedback F3 --pin 2 --status done --reply "Padding is now 12px (PlanCard.module.css)"
   screenshot-inbox feedback F3 --pin 4 --status question --reply "Primary as in filled blue, like Save?"
   screenshot-inbox feedback F3 --pin 5 --status declined --reply "Blue is reserved for links in tokens.css; a primary button would break that"
   ```

   Use `question` when the note is ambiguous or you need the user to decide, instead of guessing. Use `declined` only when you won't make the change and the user should know why: the reply is required and must give the concrete reason (what the change would break, or what rule it goes against), not just "won't fix". A declined pin is not fixed: never count it as done in your summary or anywhere else. Keep replies to one or two sentences.

   The user can answer you from the page: reply to a question, say a done pin is not fixed, or reopen a declined pin with their reason. That opens the pin again, and you get `Use the screenshot-inbox skill: I answered you on pin 2 of feedback F3 (…)`. Run `feedback F3`: the pin's `Conversation` ends with their answer. Act on it and record the pin again the same way.
4. If the header has a "Heads up" line, the batch came from another checkout than the one you are in. Edit the files in the checkout it names, or ask the user before making the change in yours; never quietly edit your own copy of the same path.
5. When you are done, summarise per pin, keeping declined pins (with their reason) apart from the ones you changed. If you can capture the result, push a `live` screenshot and name the batch in `--desc` (for example "After feedback F3, pins 1–3"); `--ref` is for inbox letters only.

If `feedback` says there is none but the user sent some, the overlay may post to another inbox (see the data directory note above), or the Send failed: ask them what the overlay said.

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
