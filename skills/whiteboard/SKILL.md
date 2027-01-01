---
name: whiteboard
description: Quickly review a large code change (branch, PR, commit range, or uncommitted work) through a diagram-led page with two zoom levels — a 30-second view (the merge call with its risk and what is left to do, one sentence, the Before and After pictures side by side with the top risks pinned on After, and a strip of the change map) and a Deep view (a review route, one picture or table per chapter, every pin, a change map, evidence and code) — plus an evidence-backed merge verdict and a PR description. Use when the user says "whiteboard", asks to explain/visualize/walk through a diff, branch or PR, wants to understand a large (often agent-written) change without reading it line by line, or wants a PR description for a big change.
argument-hint: "[PR number | base..head | --worktree] [focus]"
---

# Whiteboard

Your objective is to make a large, often agent-written change quick for a human to review and decide on, without losing information they need or hiding uncertainty. The reader knows the existing architecture and has not read this change.

The page has two zoom levels, and you write both:

- **30 s** answers "can I merge it, how risky, what do I do?" on one screen. You write the `tagline`, the verdict, the Before and After pictures (`architecture.before`, `architecture.after`) and After's 1-2 **top pins**, each with the reader's action. The pair is what the reader judges the change from; `render` adds a strip of the change map (folders, a box per file) under it.
- **Deep** adds what 30 s left out. You write the chapters (one picture or table each, with pins, notes and the lines of code behind its nodes), the evidence rows and the bulk groups.

**Pictures carry the story; text annotates them.** If you are writing a paragraph, draw it, or move it into a node note.

**One owner per finding and per action.** A risk or decision is one pin, on the node it concerns. An action is one `do`, on one pin. Other fields point at them. Repeat a condition only where leaving it out would change the verdict or make an instruction unsafe to follow on its own.

**A budget decides where a fact goes, never whether it is kept.** Limits, deliberate omissions, new dependencies, upgrade steps and anything else a maintainer would ask about stay on the page: a pin if it needs a judgment, a node note if it explains a step, `verdict.unverified` if it was not checked, and always the PR description. Cut words that only point elsewhere, restate a title or give advice nobody asked for; never a limit, a condition or a count.

`wb.py` (in this skill's directory; stdlib Python, uses `difft` and a Chromium-based browser when present) does the mechanical work. `collect` splits the diff into addressable hunks. You read the change and write `spec.json`. `render` validates the spec against the diff, slices every excerpt from git (code on the page never comes from your spec), and writes `index.html` and `pr-description.md`. `render` refuses a spec that breaks a rule below and says what to change, so this file does not list its messages.

## 1. Collect

| Request | Command |
|---|---|
| current branch vs main | `wb.py collect` (base guessed: origin/HEAD, main, master) |
| uncommitted / agent's working tree | `wb.py collect --worktree` |
| explicit range | `wb.py collect --base A --head B` |
| GitHub PR N, open | `git fetch origin pull/N/head:pr-N`, base = `origin/$(gh pr view N --json baseRefName -q .baseRefName)`, then `--base … --head pr-N --pr N` |
| GitHub PR N, merged with a merge commit `M` | `wb.py collect --base 'M^1' --head M` (the PR number is read from the merge subject) |
| GitHub PR N, squash-merged as commit `S` | `wb.py collect --base 'S^' --head S` (the number is read from a `(#N)` subject; else pass `--pr N`) |

Run inside the repo (or pass `--repo`). Without `--out`, output goes to `~/.cache/whiteboard/<repo>/`, one folder per comparison.

**A page is a snapshot** of one base, one head and, for uncommitted work, one patch. When the change gains commits or the working tree changes, collect into a new folder and write a new spec from a fresh reading of the diff. `collect` will not write over another comparison's page without `--replace`. Everything the page shows comes from the snapshot: for uncommitted work, context lines are rebuilt from the base commit and the collected patch, so a later edit on disk never appears.

The printed listing (saved as `<out>/listing.txt`) is your reference sheet; copy from it instead of counting lines. Per file: a short id (`F3`), the path, its size and the role the change map will give it. Per hunk: its id (`path#N`), +/- counts, the exact lines it changes on each side, the symbols it touches, and `NOISE` where difftastic found no structural change (a classification, not proof the hunk is irrelevant). Binary changes, renames and mode changes get metadata hunks; they count toward coverage and are never noise.

## 2. Understand the change

Read the actual diff (`git diff <merge-base> <head> -- <paths>`), and the surrounding code where a hunk's meaning depends on callers or callees. Investigate in coherent groups; present behavior and dependency order, not file order. Tests are evidence of intended contracts, not proof the implementation meets them.

Treat the PR description and the author's or agent's explanation as claims to investigate, and reconstruct the behavior independently. Distinguish observed behavior, documented intent, inferred rationale and unknowns; never present a plausible reason as the author's decision.

**Run the checks.** Find the repository's own validation commands in its configuration and documentation, and run the relevant ones against the snapshot, not an unrelated checkout (`git archive <head> | tar -x -C <scratch>` gives a clean copy). Do not install dependencies, use credentials or call external services unasked. Record the exact command, the result and its scope; report blocked, skipped and unrelated-failing checks as they are, and, in the evidence row and the PR description, what a check needs that a reader may lack (a runtime version, a browser). A result obtained earlier on this same snapshot may be reused if the row says so; never one from other code.

**Every command you print must work as printed.** Take script and target names from the repository's files, not from memory, and name the directory each runs in; after a command that changes directory, check that the next target exists there.

After drafting the explanation, do a separate **challenge pass**. Its findings become pins and evidence rows:

1. **Trace one concrete example** from the overview picture through its chapter and its failure path. For every arrow, name what crosses it (a new record, or an answer on an existing one? the same id?); where that is not obvious, the arrow's label says it.
2. **Trace every cleanup, migration and conversion through a failed write.** Read the write path it relies on, including unchanged code: does it report failure or swallow it? What is lost if the write fails and the cleanup still runs? Then follow your own advice through that path: if you tell the reader to reload or retry, check what that does once the write has failed. Never write that a risk "ends" at a step you have not traced.
3. **Check every consumer of a new state.** When the change adds a value to a status, enum, message type or format, find each reader of it, including code outside the diff and **the previous release still running** (a tab opened before the update, an old client, a worker mid-deploy). Write what each does, per consumer and per case (one reader often differs between one item and several): "the old app toasts a single refusal as done; the old inbox counts it open in one total and leaves it out of the cards". "Old code treats it as X" is a claim about all of them.
4. **Sort the tests**: which exercise new behaviour, which only pin old behaviour, what has no test. Count exactly. Write down what the test rig switches off or fakes: a green end-to-end test proves nothing about the parts it turned off.
5. **Walk every "if" in a fallback.** Name the condition each compatibility rule needs and what happens without it ("its own URL, if one was saved; otherwise the batch's page").
6. Look for contradictions, unreachable new code, wiring gaps, old paths that bypass new behaviour, deleted guarantees and changes the stated goal does not need. Check at least one failure path end to end.

Rank findings by **the worst consequence the evidence supports** (lost data, wrong state shown as success, broken access, then degraded behaviour, then cosmetics), not by how visible the feature is. State a consequence's conditions as the code has them: "needs a nearly full store" is an example; "needs the write to fail" is the condition.

Write down only what you verified:
- What the change does in behavior terms, and what does not change.
- What was deliberately left out, and the limits and operating conditions the change documents (unsupported environments, fallbacks, timers, new dependencies, hard-coded paths). Look in the PR body and any design notes the change adds.
- Per behavior: trigger, outcome, failure behavior and test evidence. These become nodes, branches and pins.
- Which hunks are copied, generated or mechanical. Prove it by a comparison you can name (diff against the source, regenerate and diff); a generated file you read but did not compare belongs to a chapter.
- How closely you read each part. The page says a chapter's hunks were read line by line unless you list them as `sampled`: a 600-line test file you ran but skimmed is `sampled`.
- Non-obvious decisions, edge behavior and anything a human must judge: one pin each.
- The order a reader needs: the new concept, where it is wired in, what tests cover it.

## 3. Write `<out>/spec.json`

**Write the 30-second view first:**
1. Draw the pair, shown side by side, each with its own Enlarge: `architecture.before`, the old structure with no status classes, and `architecture.after`, the same flow as it is now with `:::added`, `:::changed` and `:::removed` on what differs and a node for each top risk to sit on. Keep each to 8 nodes or fewer, `TD`, with matching labels for what did not change so the eye finds the difference. Leave `before` out only when nothing existed before.
2. Put the **one or two most severe findings** on it as pins with `"top": true`, each with a `do`; one is enough when nothing else is close. The `label` names the effect and the `text` adds what the label lacks: who is affected or when it happens, the condition that changes what the reader does ("If copying a draft fails, reloading again before saving loses it"). Never spend the text on restating the label. Only the implementation goes behind the click, in the note of the node or row where it happens. A finding that only explains a top pin is not a second pin: put its lines in the top pin's `lines`. Never raise or lower a severity to fit two slots: independent findings of equal severity stay in Deep at their true level, and the strip counts them.
3. Write the `tagline` and set `verdict.call`.

Read those back as a reviewer with 30 seconds. If they do not answer "can I merge it, how risky, what do I do?", fix them before writing Deep.

```jsonc
{
  "title": "Short name of the change",                 // `backticks` render as code
  "risk": "low|medium|high",
  "tagline": "≤25 words: what changes; say so if behavior does NOT change",
  "verdict": {
    "call": "ready to merge|changes needed|insufficient evidence",
    "because": "≤40 words: the strongest result, the most consequential gap, why the worst risk does not block",
    "scope": "≤25 words, optional: the revision and directory the commands ran in, said once for all rows",
    "evidence": [{
      "kind": "run|ci|manual|inspection",             // default run; see Evidence
      "command": "run, ci: the exact command on one line, nothing else. manual, inspection: what you did, in prose",
      "status": "passed|failed|blocked|skipped",      // not on an inspection
      "reused": "≤8 words, optional: where an earlier result on this snapshot comes from",
      "label": "≤5 words naming the check",            // required unless passed
      "result": "≤25 words: counts and scope; for an inspection, what the code does"
    }],
    "unverified": "≤40 words: what was not verified; say 'nothing identified' if so"
  },
  "architecture": { "before": DIAGRAM, "after": DIAGRAM },   // the pair; after is required
  "chapters": [{
    "id": "slug",
    "title": "≤12 words, a claim: \"Option now tracks explicit names\"",
    "risk": "low|medium|high",
    "group": "optional sidebar heading shared by consecutive chapters",
    "diagram": DIAGRAM,                               // exactly one
    "caption": "optional, ≤2 sentences, ≤45 words; leave it out when the picture says it all",
    "hunks": ["path#N", "path#2-5", "whole/file.py"], // all the code behind this chapter
    "sampled": ["tests/big_test.py"],                 // every hunk not read in full; the page calls the rest "read line by line"
    "hunk_notes": { "path#N": "optional one-line note above that hunk" }
  }],
  "bulk": [{                                          // changes that need no chapter
    "label": "≤6 words", "text": "≤25 words: what it is and what you read of it",
    "basis": "mechanical|reference|sampled",
    "compared": "≤15 words, with mechanical only and required there: compared with what, and the result",
    "role": "logic|tests|docs|build|bulk",            // optional change-map colour; default by path, or "bulk" when mechanical
    "hunks": ["path", "dir/file#1-9"]
  }],
  "roles": { "path or F7": "logic|tests|docs|build|bulk" },  // optional: correct the change map
  "pr_description": "markdown PR body; end with the attribution line from the system prompt if one is given"
}

DIAGRAM = {
  "title": "…",
  "mermaid": "flowchart LR\n  A[\"Check the command\"] --> B[\"Run it\"]:::added",
  // …or a comparison table whose rows act as nodes: 2-6 columns, 2-8 rows, ≤12 words a cell
  "table": { "columns": ["Status", "Who sets it", "What you see"],
             "rows": [{ "label": "declined", "cells": ["agent", "amber pin"], "status": "added" }] },
  "links": { "exact node text": "path#N" },            // node opens that hunk; defaults to its code's hunk
  "code": { "exact node text": ["path:L18-24"] },      // key spot: the lines that node stands for ([] = none on purpose)
  "notes": { "exact node text": "aim for ≤50 words (over 75 is refused), shown on hover and click" },
  "pins": [{
    "node": "exact node text",                        // or table row label
    "kind": "blocker|risk|question|decision",
    "level": "low|medium|high",                       // risk pins only
    "basis": "documented|inferred|unknown",           // decision pins only
    "top": true,                                      // at most 2, on architecture.after
    "label": "≤8 words: the point",
    "text": "the consequence for the reader, with its conditions",
    "do": "≤8 words, verb first",                      // required on top pins; text + do ≤30 words (≤20 if top)
    "when": "before merge|after merge",               // with do; default before merge
    "lines": ["path:L18-24"],                         // the lines that prove the point ([] = about a whole area)
    "see": "chapter-id/node or row label",            // optional: the key spot elsewhere that proves or limits it
    "hunks": ["path#N"]                               // optional; defaults to its lines' hunks
  }]
}
```

The first screen holds **80 words** in total: the tagline, the top pins with their actions, and the labels of the checks it names. Aim for 150 visible words or fewer per chapter (title, caption, pins, table cells). Evidence rows and node notes are counted apart.

### References

Write a file as its path from the repository root or its short id: `F3`, `F3#2`, `F3:L120-131`.

- **Hunks:** `path#N`, `path#N-M`, or `path` (every hunk of the file). Used in `hunks`, `links` and markdown links `[plain words](#hunk:path#N)`. A hunk listed in two chapters counts once, under the first and at that chapter's depth. Code a chapter's spots show from another chapter's hunk is linked there automatically.
- **Changed lines:** `path:L18-24`, numbered as in the new file, including at least one added or removed line. A range may span hunks.
- **Context:** `path:L18-24@head` shows lines the change did not touch, marked "unchanged, for context" (a caller, the handler that swallows a failure). `path:L18-24@base` shows the code as it was, marked "before this change", in old-file line numbers. Up to 40 lines, from any text file in the snapshot. Use it when the proof is in unchanged code; `render` compares the two revisions and refuses `@head` on a line the change added or rewrote.
- The same ref may appear on several pictures.

### Pins and actions

A pin is a consequence with its conditions (`text`: "Link from a worktree, delete it, and both agents lose every skill") plus, where the reader can act, what to do (`do`). Pins with a `do` are the **review route**, the one list every count of the reader's work is taken from: `before merge` pins are checks, most severe first; `after merge` pins are rollout steps, in the order you wrote them. `render` adds the route to the PR description.

- **One action, one stop.** Several findings can support one action: it goes on the most severe pin and the others carry no `do`. The same action twice in one phase is refused; two that merely read alike get a warning, and two real steps (staging, then production) stay two.
- Write a rollout action as the whole ordered sequence, so no step can be read out of order.
- For a check, show the assertion that tells the reader it passed: put it in the pin's `lines`, or name the key spot that holds it with `see`. The spot then shows the pin's number as a way back, so a reader who starts in that chapter finds the warning.
- Pins are selective: one per risk, decision or open question a human must judge. Do not pin what everyone already knows. Mark inferred rationale `basis: inferred`.

### Evidence

| `kind` | Use for | `command` |
|---|---|---|
| `run` (default) | a command you ran for this review, against the snapshot | the exact command, one per row |
| `ci` | an earlier CI or PR check you read and did not re-run | the exact command; say which run in `result` |
| `manual` | a scenario you drove by hand | prose: what you did |
| `inspection` | something established by reading code | prose: what you read. No `status`; what the code does goes in `result`, and a problem it found is a pin |

One row per check (the scenario you drove in the challenge pass is a `manual` row); never trim a result to save words. `reused` on a `run` or `manual` row marks a result obtained earlier on this snapshot. Give exact counts in `result` ("22 of 22: 12 dialog, 6 page, 4 declined") and what the check does not cover when that is not obvious ("capture and delivery are off in the rig"). A row that did not pass needs a `label` and a `result` that says why and what covered the same ground; the first screen names up to two of them, failures first, and counts the rest.

### The change map

The first screen shows the map as a strip: a labelled box per folder, a box per file sized by its changed lines and coloured by role, and each role's line total under it. `render` guesses each file's role from its path. Read the `map:` line it prints and move what the path rules got wrong with `roles`: a test helper beside the source, a proposal taken for code, a generated file with an ordinary name.

### Coverage and the verdict

- **Cover every non-noise hunk**, metadata hunks included, in a chapter or a bulk group. Never stretch a chapter over a hunk you do not understand; leaving it unexplained is the honest result, and the page shows it in red.
- **Bulk** is for copies, generated files and mechanical edits you compared (`mechanical`, with `compared`), documents read as context (`reference`), and files not read in full (`sampled`). Anything with new behavior gets a chapter. A line of policy that a pin turns on is a link from that pin, not only a bulk line.
- **As few chapters as the behavior requires**, each a claim about one contract, in dependency order. Merge chapters that describe one contract from two sides. Four is often plenty; give a very large change a `group` per subsystem.
- **`changes needed` requires a `blocker` pin**: a concrete correctness, security, compatibility or operational defect the evidence supports under conditions users will meet. Style is a low risk. Use `insufficient evidence` when critical behavior is unverified; do not invent a defect. `ready to merge` means the investigated scope supports merging; blockers or unexplained hunks rule it out. Set the call the same way for a change already merged; the page words it "Merged · no blocker found" or "Merged · needs a fix". Coverage is accounting: 100% is never a reason to approve.

## Pick the diagram for the change

Choose by what the reader must understand, not by what is easiest to draw:

| The change… | Draw | Pin risks on |
|---|---|---|
| adds a component, rewires who talks to whom, moves a responsibility | `flowchart` with `:::added` / `:::changed` / `:::removed` nodes | the new or rewired node |
| changes a runtime path: a request, an event, a command calling other parts | `sequenceDiagram` (`participant X as Plain Name`) | the participant whose behavior changed |
| adds branching: guards, validation, "what happens when…" | `flowchart` decision tree, one node per outcome | the outcome where it can go wrong |
| changes a lifecycle or status field | a `flowchart` of the states (never `stateDiagram-v2`: it takes no status colours), or a `table` with one row per state | the new or changed state |
| compares cases: old and new behaviour per input, fallbacks per kind, who can do what | a `table`, one row per case | the row with the surprising outcome |
| changes data shapes: types, schemas, config formats | `classDiagram` or `erDiagram`, or a `table` of fields | the field or entity |
| routes inputs to targets: config, flags, permissions | `flowchart` from inputs to targets, or a `table` | the rule with the surprising default |
| adds or reshapes tests | `sequenceDiagram` of one test: what is faked, what is real, what is asserted | the real part nobody tests |
| adds a pipeline, build or CI stage | `flowchart` of stages | the stage that can fail silently |
| refactors without behavior change | before/after structure (`flowchart`), same leaves | only real behavior risks |
| copies, generates or mechanically edits files | no diagram: a **bulk** line | — |

- **Size and direction.** Labels must read at 12 px or more (the Before / After pair is exempt: its panels are read with Enlarge), and a chapter's picture must share one 1440×900 screen with its pins. Use `LR` for up to 5 boxes in a row and `TD` for longer chains; when a picture is still too wide or too tall, use fewer nodes (move a step into a note) or a table. At most 15 nodes outside the overview.
- **Labels are plain steps** ("Check the command"), never function names, on one line with no `<br/>`: links, notes and pins key on the rendered text. Quote labels with punctuation (`A["foo(bar)"]`); do not use `end` as a node id or write your own `classDef`.
- **Arrows say what crosses**, wherever that is not obvious: "an answer on the same batch". Draw an arrow only where something really passes; things affected by an event without receiving it (old tabs, saved data) hang off their own branch.
- **Cases with different outcomes get separate nodes or rows.** A table cell states its condition ("own URL, if saved"); a cell that differs by reader names the readers ("Inbox: open; app: answered").
- **The first click lands on the decisive lines.** Every pin gets the lines that prove it; give `code` to the 2-6 nodes a reviewer must read to trust the picture (the guard, the default, the wiring, the test). Point at the operation or assertion that carries the point, not setup or a neighbouring test; check the first and last line of each range against the listing, then open the excerpt and check it shows what its label claims. About 3-20 changed lines per spot, never a whole file.
- **Notes are the click-to-reveal layer**: mechanisms, edge cases, limits and the "how", in plain words. When you replace a note, check that the fact it held is still on the page.

## Voice

In every visible field:
- **Lead with the effect.** "Anything chained after a harmless start still runs", not "the regex is anchored with `^`".
- **Everyday words for the things in the code**; links reach the code: `[the safety check](#hunk:…)`. Internal identifiers stay out. Commands, flags and file names the reader would type go in backticks.
- **Concrete examples beat abstractions.** "`ls && npm test` gets through", not "chained commands bypass the prefix check".

### The PR description

`pr_description` must keep, in full: what changed and what did not (a new guarantee, such as a lock, is a change); what was deliberately left out; known limits and operating conditions as the change documents them; new dependencies and requirements with versions; and the exact commands to set up and run the checks, each complete and with its directory. Write neither the reviewer's actions nor the results of checks: `render` opens the description with a count of the recorded checks and appends the actions and "Verification (generated)" from the route and the evidence rows, so they always match the page. Whatever you write about testing is kept as your own summary beside that record; describe tests the change adds, and leave results to the rows.

## 4. Render and verify

```
wb.py render --out <out> --check --no-open          # while the spec or a picture is still changing
wb.py render --out <out> --check --shot --no-open   # once the check passes
```

- **Exit 1**: the spec was refused. Every problem is listed in one pass with what to change.
- **Exit 2**: the page failed its browser check (a label under 12 px outside the Before / After pair, overlapping or cut-off arrow labels, a node label or status colour that matched nothing, a first screen taller than 900 px, or no browser: name one with `--browser PATH` or `WB_BROWSER`). The message gives the measured size. The page needs network access for its CDN libraries.
- Lines that begin `words:`, `plain language:`, `actions:`, `repeat:`, `code:` or `check: warning:` are not errors. Each names one thing that is long, repeated, missing code or too tall; fix it, or leave it when the fact needs the room.
- `--shot` writes `screenshot.png` (30 s), `screenshot-drawer.png` (Deep with a key spot open), `screenshot-deep.png` (the whole page) and, once the check passes, `screenshot-ch-<id>.png` per chapter. **Read the first two and every chapter shot on the final run.** First screen: the call, the risk and what is left to do read at a glance, nothing is said twice, the pins sit on the right nodes. Chapter shots: picture, caption and pins on one screen. Drawer: the excerpt shows the decisive lines and the selected node is in view beside it.
- Drop `--no-open` on the final run so the page opens in the user's browser.

## 5. Report back

Tell the user, briefly:
- The page path (`<out>/index.html`) and `pr-description.md`.
- The verdict, the evidence that decides it and the material limits of that evidence.
- The review route, one line per stop, in order.
- The `words:` and `coverage:` lines, the second as accounting rather than proof of correctness.
- On first use, the keys: `z` switches 30 s and Deep, `j`/`k` move between chapters, `←`/`→` step through a chapter's key spots, `/` searches, `u` goes back, `c` recolors the change map by risk, `?` lists the rest. The address bar always links to the open pin, spot or hunk, so a copied link lands there. If the Screenshot Inbox runs, its Whiteboard tab serves the report (`http://localhost:8877/wb/<repo>/<report>/`) with Ask buttons and a Review panel (`r`).

Do not paste the walkthrough into the terminal; the page is the deliverable.

## Requests that arrive from a report

Neither is page-writing; do not run `collect` or `render` for them.

- `answer question Q2 on the report in <folder>` (or a follow-up): read `questions.md` beside this file.
- `address review R1 on the report in <folder>` (or a reply on one of its comments): read `review.md` beside this file.
