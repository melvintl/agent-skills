# Roadmap

Ideas that are worked out but not built yet, and what would make each one worth building.

## Later

- **Inbox bridge for pi.** A small pi extension registers each pi session with the Screenshot Inbox and receives feedback batches, questions and plan notes through pi's own message queue (`pi.sendMessage` with deliverAs follow-up, steer or next turn), instead of `workmux send` typing into a tmux pane. This removes the "copy the prompt" fallbacks for an agent in a dialog, several agents in one worktree, or no agent running, and lets the inbox show which agents are connected. Keep the CLI and workmux as fallbacks so Claude Code behaves the same. Build it when those fallbacks start getting in the way, or once pi is used more.
- **Side questions to the session that wrote the change.** A question on a whiteboard report can go to a read-only fork of the agent session that made the change (`pi -p --fork <session> --tools read,grep,find,ls`), so the answer can explain why the code was written that way without interrupting the main session. On hold: each fork re-sends the whole session (token cost not measured), and that flag combination has never been run together.
