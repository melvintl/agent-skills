# Screenshot Inbox

Pass screenshots between you and your coding agents when they run on a remote
dev box. Run it on the box, open it in your laptop's browser through an SSH
tunnel.

- **Screenshot Inbox** tab: a paste box. Press ⌘V anywhere, click the box
  (it reads the clipboard; Chrome asks once for permission) or drop an image,
  and it lands on the box as `A.png`, `B.png`, `C.png`… The clipboard then
  holds a ready prompt — `Use the screenshot-inbox skill and look at
  screenshot C (/tmp/screenshot-inbox/inbox/C.png)` — so you switch to the
  agent and press ⌘V. Clicking a card copies its prompt again.
- **Agent Screenshots** tab: what agents published, in one section per
  worktree (the most recently active first, newest first inside each), with
  search, time filters (5m, 15m, 1h, 4h, Today, Any) and project / worktree
  filters. Each card names its worktree in a coloured pill (`repo / worktree`,
  or just the worktree once a project is picked; click it to see only that
  worktree) and says MOCK or LIVE. Click a card to zoom in, then step through
  that worktree's screenshots with the ‹ › buttons or ← →; ↑ ↓ move to the
  next worktree.

One Python file, standard library only (Python 3.10+). The agent side is the
[`screenshot-inbox` skill](../skills/screenshot-inbox/SKILL.md).

## Run

```sh
make link            # from the repo root, once: links the skill and ~/.local/bin/screenshot-inbox
screenshot-inbox     # serves http://127.0.0.1:7777
```

From your laptop:

```sh
ssh -N -L 7777:127.0.0.1:7777 devbox
```

then open http://localhost:7777. The server only listens on localhost and has
no login; the tunnel is the access control.

| Setting | Default |
| --- | --- |
| `SCREENSHOT_INBOX_DIR` | `/tmp/screenshot-inbox` (gone after a reboot) |
| `SCREENSHOT_INBOX_PORT` or `--port` | `7777` |
| `--host` | `127.0.0.1` |

## Commands

| Command | What it does |
| --- | --- |
| `screenshot-inbox` | Serve the page |
| `screenshot-inbox push IMG... --kind live\|mock --title "..."` | Publish agent screenshots; also `--desc`, `--url`, `--tags`, `--ref C`, `--project`, `--worktree`, `--agent`, `--json` |
| `screenshot-inbox path C` | Print the file of inbox screenshot C (`latest` for the newest) |
| `screenshot-inbox list [--inbox]` | List agent screenshots, or your inbox |
| `screenshot-inbox prune --older-than 7d` | Delete old agent screenshots and archived inboxes |

`push` reads the repo and worktree from git: the repo is named after the main
checkout (through `git rev-parse --git-common-dir`), the worktree after its
directory, which is what workmux calls its handle. The main checkout shows as
`main`.

## Keys

| Agent Screenshots | | Zoom view | | Screenshot Inbox | |
| --- | --- | --- | --- | --- | --- |
| arrows | move | `←` `→` | previous / next in the worktree | `⌘V` | paste, anywhere |
| `↵` or click | zoom in | `↑` `↓` | previous / next worktree | arrows | move |
| `/` | search | `Home` | newest | `↵` | open |
| `1`–`6` | 5m · 15m · 1h · 4h · Today · Any | `f` or click | fit / actual size | `c` or click | copy prompt |
| `c` | copy file path | `i` | full description | `n` | edit note |
| `Del` | delete | `esc` | back to the grid | `Del` | delete |
| `esc` | clear search, then worktree | | | | |

`Tab` switches tabs, `?` shows the keys.

## Data

```
inbox/<label>.<ext> + <label>.json      what you pasted
archive/<stamp>/                        cleared inboxes
agent/<repo>/<worktree>/<stamp>-<kind>-<slug>.<ext> + .json
.thumbs/<id>                            thumbnails, made by the browser
```

The JSON next to each image is the source of truth; delete both to remove a
screenshot by hand. Thumbnails are made in the browser (there is no image
library on the server) the first time an image is seen, and kept.

## Tests

```sh
python3 -m unittest discover -s screenshot-inbox -p 'test_*.py'
```
