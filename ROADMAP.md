# Roadmap

## TODO

### screenshot-inbox: push channel for browser feedback

Today, clicking **Send** in the annotate overlay stores the batch (F1, F2…) and
copies `Use the screenshot-inbox skill and address feedback F3` to the
clipboard; you paste that into Claude Code by hand. A push channel removes the
paste: the batch arrives in the running session as a message, like Telegram
messages do, and Claude starts on it.

Sketch:

- **Channel server.** A stdio MCP server Claude Code launches per session. It
  subscribes to the inbox server and emits a channel notification per new
  batch (label, origin, pin count, first line of each note, "run
  `screenshot-inbox feedback <label>`"). Model it on the installed Telegram
  plugin, and check the current docs for how a custom channel is declared and
  enabled at launch before building.
- **Inbox side.** A subscribe endpoint (SSE or long-poll) with a cursor, so a
  reconnect or restart neither drops nor repeats batches.
- **Routing.** Several sessions run at once, one per worktree. A session takes
  only batches from its own dev-server port, or whose `data-src` paths resolve
  inside its project; an env var or server arg overrides. Unmatched batches
  stay in the inbox for the pull flow, and the overlay says whether a batch
  was delivered or only stored.
- **Back channel.** MCP tools to set a pin's status (done / question /
  wontfix) with a reply, shown next to the pins in the overlay.
- **Docs.** Registering the server, the launch flag or setting, making every
  `workmux` session get it, SSH port forwards, troubleshooting.

When building it in a worktree: don't run `make link` there (it links
`~/.claude/skills` and `~/.local/bin` into the worktree), and stop any dev or
inbox servers you start.
