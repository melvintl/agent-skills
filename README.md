# agent-skills

The skills I write or vendor by hand for my coding agents (Claude Code and
pi), symlinked into each agent's skills directory. Skills a tool installs and
updates itself (Omarchy, hunk, workmux) are not kept here.

It also holds [Screenshot Inbox](screenshot-inbox/README.md), a web app for
passing screenshots, feedback and plans between me and agents on a remote dev
box.

`pi-plugins/` also holds Pi Roam integrations, including the read-only
[Aven Task Queue session widget](pi-plugins/aven-task-queue/README.md).

## Setup

```sh
git clone git@github.com:melvintl/agent-skills.git
cd agent-skills
make link
```

`make link` is safe to re-run after `git pull`: it only changes links that
point into this repo and reports anything else in the way. `make help` lists
the other targets.

## Adding a skill

1. Create `skills/<name>/SKILL.md` with `name` (matching the directory) and
   `description` in its frontmatter.
2. If it is not for every agent, add a line to `skills.conf`.
3. If it is copied from another repo, record the source in `UPSTREAM.md`.
4. Run `make check` and `make link`.

To support another agent, add a line to `AGENT_DIRS` in `bin/link.sh`.
