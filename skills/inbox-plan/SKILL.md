---
name: inbox-plan
description: >-
  Put a plan or spec up for the user's review in their Screenshot Inbox, and act on their notes or approval from it. Use only when the user names the inbox or a plan label ("put the plan in the inbox", "review it in the inbox", "plan P3", "address the notes on plan P3", "plan P3 is approved"). Not for ordinary planning, and not for Claude Code plan mode: those use Claude Code's own plan approval unless the user names the inbox.
---

# Inbox plan

The user reviews your plan in their Screenshot Inbox before you start: you publish a markdown plan as P1, P2…, they comment on it in their browser, then request changes or approve. Their decision reaches you as a new turn. It works the same in Claude Code and pi.

Use it only when the user asks for the inbox, or a prompt names a plan label (P3). When they only ask you to plan something, or to show the plan before you start, plan as you normally would.

**Claude Code plan mode.** Do not run `screenshot-inbox plan` or write a plan file: call ExitPlanMode as usual. If the user installed the inbox's ExitPlanMode hook, that call puts the plan up for review by itself, and the user's notes come back as the reason it was not approved: revise and call ExitPlanMode again.

Command: `screenshot-inbox` (on PATH). If it is not found, run the `screenshot-inbox` file next to this SKILL.md.

## Putting a plan up for review

1. Write the plan as markdown to a file in the repo, for example `plans/<slug>.md` (or wherever the repo keeps plans or specs). The first heading is its title. Put what you need the user to decide as items under a heading named `Open questions`: the page gives each one an answer box. End each item with the answer you recommend and why, in one sentence ("Recommended: 8h, because a review that outlasts a working day is usually forgotten."). Leave it out only when you have no real preference.
2. Publish it, and end your turn:

   ```sh
   screenshot-inbox plan plans/<slug>.md           # prints "Plan P7 v1 is up for review: <link>"
   screenshot-inbox plan plans/<slug>.md --gate    # also hold your edits until the user approves
   ```

   Tell the user the link, then stop. Do not start on the work while it waits. Use `--gate` when the user asks for it.
3. The decision reaches you as a new turn, typed in by the inbox (through workmux) or pasted by the user: `Use the inbox-plan skill and address the notes on plan P7 (…/plans/P7)`, or `… plan P7 v2 is approved (…). Go ahead.` Pass the folder from the prompt when it has one:

   ```sh
   screenshot-inbox plan P7          # the plan's state and the user's notes, numbered, each with the text it is about
   screenshot-inbox plan list        # every plan; --here: only those from this checkout
   ```

4. **Changes requested**: revise the same file to address every note. A comment asks for a change to the text it quotes; a remove asks you to take that text out; an answer settles an open question, so turn it into a decision; a note on the whole plan applies throughout. A note on the picture names its node, pin or question in the block: change that part of the block too. Then publish the same file again. It becomes the next version of the same plan (P7 v2), and the user sees what changed and their notes checked against it. Do not publish it unchanged, and keep the title. End your turn again.
5. **Approved**: go ahead with that version. Notes on an approval are for the implementation: take them into account.

## A picture of the plan (optional)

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
         "label": "the question, short", "recommended": "one answer",
         "options": [{"label": "one answer", "description": "≤15 words: what it costs, and why you'd pick it"},
                     {"label": "another", "description": "≤15 words: its trade-off"}]}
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
- **Question options**: give each option a `description` of its trade-off, so the user can choose without reading the plan, and name your pick in `recommended` (its `label`); the page lists it first and tags it. Make the recommended option's description say why it wins. Omit `recommended` when you have no real preference rather than guessing.
- **Files and symbols** replace a diff: refs are `path`, `path::symbol` or `path:120`; a leading `+` marks something the plan adds. The command checks them against the checkout with one `git grep`: a changed symbol must exist, a new one must not. The footprint sizes each file by how many steps touch it.
- **Steps** are optional, one per step under `section`, the heading they illustrate. A step can have its own `diagram`; without one the page shows its text, files and `pins`.

**When you revise**, update the block with the text: keep each pin's `id`, turn an answered question into a `decision` pin with the same `id` (when the user chose against your recommendation, its text says so), and keep a node's Mermaid id when you rename it. The page then shows what changed on the picture, and checks the user's notes on nodes and pins against it.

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
