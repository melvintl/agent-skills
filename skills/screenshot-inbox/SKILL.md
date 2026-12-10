---
name: screenshot-inbox
description: Read screenshots the user pasted into their Screenshot Inbox, and publish screenshots or mocks you make so the user can review them. Use when the user refers to a screenshot by letter ("screenshot C", "see screenshot B", "look at D in the inbox"), says "the screenshot I just pasted" or "the latest screenshot", asks for a visual or design mock (an image of a UI, not a test mock), asks you to screenshot or capture a running app, or when you want to show them a visual result.
---

# Screenshot Inbox

The user works on this machine over SSH and sees screenshots in a browser page served by `screenshot-inbox`. The two directions:

- **The user to you**: they paste screenshots into their inbox, labelled A, B, C… You read them as files.
- **You to the user**: you push images you made or captured, with metadata, and they review them in the Agent Screenshots carousel.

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
