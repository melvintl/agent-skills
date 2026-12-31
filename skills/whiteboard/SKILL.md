---
name: whiteboard
description: Quickly review a large code change (branch, PR, commit range, or uncommitted work) through a diagram-led page with two zoom levels — a 30-second view (the merge call with its risk and what is left to do, one sentence, one picture of the change with the top risks pinned on it) and a Deep view (a review route, one picture or table per chapter, every pin, a change map, evidence and code) — plus an evidence-backed merge verdict and a PR description. Use when the user says "whiteboard", asks to explain/visualize/walk through a diff, branch or PR, wants to understand a large (often agent-written) change without reading it line by line, or wants a PR description for a big change.
argument-hint: "[PR number | base..head | --worktree] [focus]"
---

# Whiteboard

Your primary objective is to make large, often agent-written PRs quick for a human to review and decide on, without losing the information they need or hiding uncertainty. The user knows the existing architecture. Show what changes, how the changed pieces fit together, which decisions matter, whether the evidence supports merging, and what the reader should do next.

**The page is diagram-led: pictures carry the story, text annotates them.** The reader looks at a diagram, reads at most two sentences under it, and sees numbered pins on the exact nodes where the risks and decisions live. Detail sits behind a click on a node. If you find yourself writing a paragraph, draw it instead, or move it into a node note. `render` enforces word budgets and refuses a spec that breaks them.

**The page has two zoom levels.** It opens at **30 s**; `z` (or `1`/`2`, or the toggle at the top) switches, and the choice is remembered per viewer.

- **30 s** answers "which change is this, can I merge it, how risky, what do I do?" on one screen:
  - an **identity line**: repository, PR number and merged state, head commit and date, size, and when the page was made (it ages while open and turns amber after a day);
  - the **verdict strip**: the call as the largest thing on the page, with the risk level and what is left to do beside it ("1 check · 2 rollout steps", counted from the review route and linking to it); the one-sentence **tagline**; the top pin numbers; what Deep still holds, by kind ("+4 low risks and 4 decisions in Deep"); and the evidence tally: checks that ran and passed as one count, code that was only read as a separate neutral count ("2 read, not run"), every check that did not pass by name, each opening its rows in place;
  - **one picture of the change**, full width, with only its **top 1-2 pins** on it, each ending in the reader's action after an arrow;
  - the **change map** as one proportional bar: how much is product code, tests, docs, build and copied files;
  - a footer that says only what Deep is and how long it takes.
- **Deep** adds, and never restates: the verdict's `because`, the **review route** (one stop per action, judgments first, each with a tick box; the same tick sits in the drawer beside the stop's code), one folded list of **all pins**, the optional Before picture, the change map as a treemap with its **bulk groups**, the **chapters** (one diagram or table each, an optional caption of at most two sentences, its pins, and its **key spots**: the few lines behind each meaningful node, opened in a drawer from the diagram), **Evidence** (results grouped by how they were obtained, what was not verified, coverage by how closely each hunk was read) and the PR description.

**Say each fact once, and count each thing once.** A risk or decision is a pin, written in one place, on the node it concerns. The verdict strip, the review route and the folded pin list only point at it. An action is one stop on the review route however many findings support it, and every count of the reader's work (strip, sidebar, route, PR description) is that route. Never repeat a pin's point in a caption, a note, the tagline or the verdict; `render` rejects any field that repeats six words in a row from another.

**Never drop something the reader needs to keep a budget.** Operating limits, deliberate omissions, new dependencies and requirements, upgrade steps and anything else a maintainer would ask about belong on the page: as a pin if it needs a judgment, as a node note if it explains a step, in `verdict.unverified` if it was not checked, and always in the PR description. The budgets shape where a fact goes, never whether it is kept.

The work splits cleanly:

- **`wb.py collect`** (mechanical): splits the diff into addressable hunks, maps each to the symbols it touches, uses difftastic (tree-sitter structural diff) to flag likely formatting/comment-only hunks, and records which change this is (repository, PR, merged state, dates). The structural flag is a classification, not proof that a change is irrelevant.
- **You** (understanding): read the change and write `spec.json`: the 30-second view first, then the chapters, pins, notes, short captions and bulk lines Deep adds.
- **`wb.py render`** (mechanical): validates the spec against the real diff and the word budgets, computes the change map and the coverage, writes `index.html` and `pr-description.md`, and checks the page in a browser.

Code shown on the page always comes from git, never from your spec. Your job is the pictures and the pointers.

**The diagram is the way into the code.** A node can name the handful of lines it stands for (`"code": {"Check the host": "server.py:L552-557"}`), and a pin can name the lines behind its point (`"lines": [...]`). `render` slices those lines out of the real diff, and the page turns them into the chapter's **key spots**, one per node, named by a row of chips under the diagram. Selecting a node, a chip or a pin, or pressing `←`/`→`, opens a drawer on the right with that spot's lines, the pin's claim and action above them, and the node highlighted and scrolled into view. A chapter's full diff is never shown by default: one quiet "All N hunks" link under the diagram keeps every hunk reachable.

Script: `wb.py` in this skill's directory (stdlib Python; uses `difft` and a Chromium-based browser when present).

## 1. Collect

Pick the range from the user's request:

| Request | Command |
|---|---|
| current branch vs main | `wb.py collect` (base guessed: origin/HEAD, main, master) |
| uncommitted / agent's working tree | `wb.py collect --worktree` |
| explicit range | `wb.py collect --base A --head B` |
| GitHub PR N, open | `git fetch origin pull/N/head:pr-N`, base = `origin/$(gh pr view N --json baseRefName -q .baseRefName)`, then `--base … --head pr-N --pr N` |
| GitHub PR N, merged with a merge commit `M` | `wb.py collect --base 'M^1' --head M` (the PR number is read from the merge subject) |
| GitHub PR N, squash-merged as commit `S` | `wb.py collect --base 'S^' --head S` (the number is read from a `(#N)` subject; else pass `--pr N`) |

Run from inside the repo (or pass `--repo`). Without `--out`, output goes to `~/.cache/whiteboard/<repo>/<head>-<sha>-from-<base>/` (for uncommitted work, `<head>-wt-<digest of the patch>`): one folder per comparison. **A page is a snapshot.** When the change gains commits, or the working tree changes, collect into a new folder and write a new spec; never reuse a spec across snapshots without re-reading the diff. `collect` refuses to write into a folder that holds another comparison's page unless you pass `--replace`. Review ticks in the browser are kept per snapshot (base, head and, for uncommitted work, the patch itself), so they never carry over to different code.

The printed listing (also saved as `<out>/listing.txt`) is your reference sheet; copy from it instead of counting lines. Per file: a short id (`F3`), the path, its size and **the role the change map will give it**. Per hunk: its id (`path#N`), +/- counts, **the exact lines it changes on each side** (`new L120-131,L140  old L118-125`), the symbols it touches (`added`/`removed`/modified), and `NOISE` for hunks with no detected structural change. Anywhere the spec takes a path you may write the short id: `F3`, `F3#2`, `F3:L120-131`, `F3:L40-52@head`. Binary changes, renames, mode changes and files with no textual patch get addressable metadata hunks too; these count toward coverage and are never noise.

## 2. Understand the change

Read the actual diff (`git diff <merge-base> <head> -- <paths>`), not just the listing. Read surrounding code where a hunk's meaning depends on callers or callees. For large diffs, investigate in coherent groups, but present behavior and dependency order, not file order. Inspect source and tests together: tests are evidence of intended contracts, not proof that the implementation satisfies them.

Treat the PR description and the author's or agent's explanation as claims to investigate. Reconstruct behavior independently. Distinguish observed behavior, documented intent, inferred rationale, and unknowns. Never present a plausible reason as the author's verified decision.

Discover the repository's existing validation commands from its own configuration and documentation. Run relevant tests, lint and type checks when practical, against the collected revision or working-tree snapshot, not an unrelated current checkout (`git archive <head> | tar -x -C <scratch>` gives a clean copy without touching anyone's checkout). Record the exact command, the actual result and the scope. Do not automatically install dependencies, access credentials, or run checks requiring external services. Report blocked or skipped checks and unrelated failures honestly. Note what a check needs that a reader may not have (a runtime version, a browser, an installed dependency): that goes in the evidence row and the PR description.

A result you obtained earlier **on this same commit** may be reused without re-running; mark the row `reused` with where it comes from. Never present an earlier result as run for this page, and never reuse a result from another commit.

**Every command you print must work as printed.** Take script and target names from the repository's own files (`package.json` scripts, the Makefile, the CI workflow), not from memory, and name the directory each runs in. If a setup command changes directory, the commands after it run there: check that the target exists there.

After drafting the explanation, perform a separate **challenge pass**. Its findings become pins and evidence rows. At minimum:

1. **Walk one concrete example through both pictures.** For every arrow, name the thing that crosses it (a new record, or an answer on an existing one? the same id?). If you cannot say what crosses, read the code until you can; then make the arrow label say it.
2. **Trace every cleanup, migration and conversion through a failed write.** Where the change deletes, moves or converts stored data, read the write path it relies on, including unchanged code: does it report failure, or swallow it? What is lost if the write fails and the cleanup still runs?
   Then follow your own advice through that path: if you tell the reader to reload, restart or retry, check what that step does when the write has already failed. Never write that a risk "ends" at a step you have not traced.
3. **Check every consumer of a new state.** When the change adds a value to a status, enum, message type or format, find each reader of it, including code that is not in the diff, and include **the previous release still running**: a browser tab opened before the update, an old client, a worker mid-deploy. What does the old reader do with the new value? **Write the answer per consumer and per case**, exactly as traced: "the old app toasts a single refusal as done; the old inbox counts it open in one total and leaves it out of the cards". Two readers rarely agree, and one reader often differs between one item and several; "old code treats it as X" is a claim about all of them.
4. **Sort the tests**: which exercise new behaviour, which only pin old behaviour, and which behaviour has no test. Count them exactly; do not write "four tests" from memory. Write down **what the test rig switches off or fakes** (capture disabled, network blocked, delivery stubbed): a green end-to-end test proves nothing about the parts it turned off, and the reader must be told which.
5. **Walk every "if" in a fallback.** For each compatibility or fallback rule, name the condition it needs and what happens without it ("its own URL, if one was saved; otherwise the batch's page"). A table cell or note that states a fallback without its condition is a promise the code does not make.
6. Seek contradictions, unreachable new code, wiring gaps, old paths bypassing new behaviour, deleted guarantees and changes unnecessary for the stated goal. Check at least one failure path end to end.

Rank what you found by **the worst consequence the evidence supports** (lost data, wrong state shown as success, broken access, then degraded behaviour, then cosmetics), not by how visible the feature is or how much of the diff it takes. State the conditions a consequence needs, as the code has them: a precondition you inferred ("needs a nearly full store") is an example, not the condition ("needs the write to fail").

Find out, and write down only what you verified:
- What the change does in behavior terms, and what *doesn't* change. Sketch the picture first: which boxes and arrows are new, which moved, which went away.
- **What was deliberately left out**: features considered and dropped, cases declared out of scope. Look in the PR body, proposal or design notes the change adds. A reader comparing the change with its stated goal needs this.
- **Limits and operating conditions the change documents**: unsupported environments, fallbacks, timers and polling intervals, new dependencies, hard-coded paths. These are not prose to trim; see "Never drop something the reader needs".
- For each behavior-oriented chapter: the trigger, outcome or side effect, failure behavior, and relevant test evidence. These become nodes, branches and pins in its diagram, not paragraphs.
- The order a reader needs: what the new concept is, then where it's wired in, then what tests cover it.
- Which hunks are copied, generated or mechanical. Verify that claim by a comparison you can name (diff against the source, regenerate and diff), then give them one bulk line instead of a chapter. A generated file you read but did not compare is not "mechanical": list it under the chapter it belongs to.
- How closely you read each part. Be honest: a 600-line test file you ran but only skimmed is `sampled`, not read.
- Non-obvious decisions, behavior changes at the edges, and anything a human must judge. Each becomes one pin on one node.

## 3. Write `<out>/spec.json`

**Write the 30-second view first, diagram first.** Before any chapter:
1. Draw `architecture.after`: **one picture of the change as it is now**, a flowchart of at most 8 nodes that reads at full width. Show what was replaced on the same picture as `:::removed` nodes instead of drawing a second diagram. Add `architecture.before` only when the old structure cannot be shown that way; it appears in Deep only. Make sure the top risks have a node to sit on.
2. Pick the **top 1-2 pins** by worst supported consequence (a blocker, else the highest risks) and put them on that picture with `"top": true`. Nothing left for Deep may outrank them, and nothing in Deep should sit at their level either: a finding that only explains a top pin's risk (the failure path behind "drafts can be lost") is not a second pin. Name it in the top pin's text, put its lines in the top pin's `lines`, and keep the mechanism in the note of the node or row it happens on. Give each top pin a `do`: what the reader does about it, verb first, at most 8 words ("Try a pin in your dialog library"), and `when` it applies.
3. Write the `tagline`: one sentence, ≤25 words, what changes and what doesn't. Set `verdict.call`.

Read those three back as a reviewer with 30 seconds. If they don't answer "what changed, is it safe, what do I do?", fix them before writing Deep. Deep then adds only what 30 s left out.

```jsonc
{
  "title": "Short name of the change",                 // `backticks` render as code
  "risk": "low|medium|high",
  "tagline": "≤25 words, the 30-second sentence: what changes; say so if behavior does NOT change",
  "verdict": {
    "call": "ready to merge|changes needed|insufficient evidence",
    "because": "≤40 words, Deep: the strongest result, the most consequential gap, and why the worst risk does not block",
    "scope": "≤25 words, optional: the revision and directory the commands ran in, said once for all rows",
    "evidence": [{
      "command": "run, ci: the raw command, ready to paste (no backticks, no notes). manual, inspection: what you did, in prose",
      "status": "passed|failed|blocked|skipped",      // never on an inspection: a reading is not a check that passed
      "kind": "run|ci|manual|inspection",             // how it was obtained; default run (see Evidence below)
      "reused": "≤8 words, optional: where an earlier result on this same commit comes from",
      "label": "≤5 words naming the check",            // required unless passed: shown on the first screen
      "result": "≤25 words: counts and scope; for an inspection, what the code does"
    }],
    "unverified": "≤40 words: what was not verified; say 'nothing identified' explicitly if so"
  },
  "architecture": {                                   // the 30-second picture; required
    "after": DIAGRAM,                                 // a mermaid flowchart; nodes :::added, :::changed, :::removed
    "before": DIAGRAM                                 // optional, Deep only
  },
  "chapters": [{
    "id": "slug",
    "title": "≤12 words, a claim: \"Option now tracks explicit names\"",
    "risk": "low|medium|high",
    "group": "optional subsystem heading in the sidebar: consecutive chapters with the same group sit under it",
    "diagram": DIAGRAM,                               // exactly one, required: a mermaid picture or a table
    "caption": "optional, ≤2 sentences, ≤45 words, shown under the diagram; leave it out when the picture says it all",
    "hunks": ["path#N", "path#2-5", "whole/file.py"], // all the code behind this chapter, behind "All N hunks"
    "sampled": ["tests/big_test.py"],                 // optional: those of its hunks you ran or skimmed but did not read in full
    "hunk_notes": { "path#N": "optional one-line note shown above that hunk" }
  }],
  "bulk": [{                                          // changes that need no chapter: one line each
    "label": "≤6 words", "text": "≤25 words: what it is and what you read of it",
    "basis": "mechanical|reference|sampled",          // required: copy/generated/mechanical edit proved by a comparison;
                                                      // documents read for reference; or sampled, not read in full
    "compared": "≤15 words, with mechanical only and required there: what you compared it with, and the result",
    "role": "logic|tests|docs|build|bulk",            // optional change-map colour; default: by path, or
                                                      // "bulk" (copied/generated) when basis is mechanical
    "hunks": ["path", "dir/file#1-9"]
  }],
  "roles": { "path/to/file or F7": "logic|tests|docs|build|bulk" },  // optional: correct the change map (see below)
  "pr_description": "markdown PR body WITHOUT a verification section; end with the attribution line from the system prompt if one is given"
}

DIAGRAM = {
  "title": "…",
  "mermaid": "flowchart LR\n  A[\"Check the command\"] --> B[\"Run it\"]:::added",
  // …or, instead of mermaid, a comparison table whose rows act as nodes:
  "table": { "columns": ["Status", "Who sets it", "What you see"],          // 2-6 columns
             "rows": [{ "label": "declined", "cells": ["agent", "amber pin"], "status": "added" }] },  // 2-8 rows, ≤12 words a cell
  "links": { "exact node text": "path#N" },            // node opens that hunk; defaults to its code's hunk
  "code": { "exact node text": ["path:L18-24"] },      // key spot: the lines that node stands for
                                                      // (a string or a list; [] = none on purpose)
  "notes": { "exact node text": "≤50 words, revealed on hover and click" },
  "pins": [{
    "node": "exact node text",                        // the pin is drawn on this node's corner (or table row)
    "kind": "blocker|risk|question|decision",
    "level": "low|medium|high",                       // risk pins only
    "basis": "documented|inferred|unknown",           // decision pins only
    "top": true,                                      // 1-2 per page, architecture only: shown at 30 s
    "label": "≤8 words: the point",
    "text": "the consequence for the reader, with its conditions",
    "do": "≤8 words, verb first: what the reader does",   // required on top pins; text + do ≤30 words (≤20 if top)
    "when": "before merge|after merge",               // with do; default before merge. after merge = a rollout step
    "hunks": ["path#N"],                              // optional; defaults to its lines' hunks, else the node's link
    "lines": ["path:L18-24"]                          // optional: the lines behind the point, shown first in the
                                                      // node's spot with the pin badge; [] = about a whole area
  }]
}
```

**Line refs** in `code` and pin `lines`:
- `path:L18-24` or `path:L18` number lines as in the new file (what the reader's editor shows) and must include at least one added or removed line. A range may span hunks; each piece becomes its own excerpt, with removals between kept lines included and shared indentation hidden.
- `path:L18-24@head` shows lines **the change did not touch**, as they stand at head, marked "unchanged, for context": the caller, the error handler that swallows a failure, the function a new guard relies on. `path:L18-24@base` shows the code **as it was before**, marked "before this change", for a pin about removed or old behaviour (old-file line numbers). Up to 40 lines each; any file in the repository, changed or not.
- The same ref may appear on several pictures: the architecture's spot and a chapter's spot can open the same lines.

- `@head` is for lines the change left alone: `render` refuses it on a line this change adds or edits (drop the suffix and the line shows as the change it is). A ref that names no changed line is refused with the nearest changed lines of that file.

Hunk refs: `path#N` (one hunk), `path#N-M` (inclusive range; every hunk must exist), `path` (all hunks in a file, including metadata hunks). They work in `hunks` lists, diagram `links`, pin `hunks`, bulk `hunks`, and markdown links of the form `[plain words](#hunk:path#N)`. A hunk may be listed in more than one chapter; coverage counts it once, under the first, at that chapter's depth. Code a chapter's spots or pins show from a hunk another chapter owns is listed under the chapter automatically as a link, so "All N hunks" always reaches the implementation behind the picture; you do not list it twice.

Fields of earlier versions (`summary`, `briefing`, `review`, `overview_diagrams`, `decisions`, `check`, `tldr`, `risks`, and per chapter `narrative`, `review_hints`, `under_the_hood`, `trace`, `diagrams`, `card`, `detail`) are rejected with a message naming their replacement.

### Pins carry the reader's action

A pin is a consequence plus what to do about it. `text` says what happens and under which conditions; `do` says the action, verb first, and the page prints it after an arrow in the same place on every pin. Pins with a `do` form the **review route**: `before merge` ones are the checks the reader settles before approving (most severe first), `after merge` ones are rollout steps ("Reload inbox and app tabs after updating"). The route is the single list of the reader's work: the strip's count, the sidebar's progress, the tick boxes and the PR description's action sections are all read from it, and for a merged change they are titled "To check" and "Rollout".

**One action, one stop.** Several findings can support one action; the action goes on one pin (the most severe) and the others carry no `do`, or fold into that pin. `render` refuses two pins whose actions are the same step ("Send drafts, update, then reload" and "Send open drafts before updating"). Write a rollout action as the whole ordered sequence, so no step of it can be read out of order. Give a `do` to every pin the reader can act on; a pin that only records a decision needs none.

### Evidence rows say how the result was obtained

| `kind` | Use for |
|---|---|
| `run` (default) | a command you ran for this review against the collected revision |
| `ci` | an earlier CI or PR check you read but did not re-run; say which run |
| `manual` | a scenario you drove by hand; the command is what you typed |
| `inspection` | something you established by reading code, not running it. It takes **no `status`**: a reading is not a check that passed, least of all when it found a problem. Its `result` says what the code does; the problem itself is a pin |

One row per check: the scenario from the challenge pass is a `manual` row. `reused` on a `run` or `manual` row says the result was obtained earlier on this same commit ("first review, 30 Dec"). The page counts only checks that ran and passed as "N passed" ("N passed earlier" when none ran for this page), counts readings apart as "N read, not run", and groups the rows, here and in the PR description, as: run for this review; earlier result on this commit, reused; hand-run scenario; earlier CI; read, not run; not run. Adding an inspection can never raise the passed count.

For `run` and `ci` the `command` is the raw command and nothing else, so it can be pasted; say the revision and directory once in `verdict.scope`. Give exact counts in `result` ("22 of 22: 12 dialog, 6 page, 4 declined"), and what the check does not cover when that is not obvious ("capture and delivery are off in the rig"). Any row that did not pass needs a `label`; the first screen shows "skipped: full local check" instead of a bare count, and the row's `result` says why and what covered the same ground. Evidence rows have their own word count and never eat the prose budget, so never trim a result to save words. `render` writes the PR description's verification section from these rows; do not write one yourself.

### The change map: check the roles

`render` guesses each file's role from its path: tests (test files, fixtures, mocks, e2e folders), docs, build and CI (workflows, check scripts, package manifests), copied/generated (lockfiles, vendored and minified files), else product code. The first screen states "N lines of product code" from this, so read the `map:` line `render` prints and move every file the path rules got wrong with `roles`: a test helper that lives beside the source, a proposal the path rules took for code, a generated file with an ordinary name. A bulk group with `basis: mechanical` colours its files copied/generated; `reference` and `sampled` groups keep each file's own role.

## Pick the diagram for the change

Every chapter gets exactly one diagram. Choose it by what the reader must understand, not by what is easiest to draw:

| The change… | Draw | Pin risks on |
|---|---|---|
| adds a component, rewires who talks to whom, moves a responsibility | `flowchart` with `:::added` / `:::changed` / `:::removed` nodes | the new or rewired node |
| changes a runtime path: a request, an event, a command calling other parts | `sequenceDiagram` (`participant X as Plain Name`) | the participant whose behavior changed |
| adds branching: guards, validation, "what happens when…" | `flowchart TD` decision tree, one node per outcome | the outcome node where it can go wrong |
| changes a lifecycle or status field | a `flowchart` of the states (never `stateDiagram-v2`: it takes no status colours and its return arrows collide), or a `table` with one row per state | the new or changed state |
| compares cases: old and new behaviour per input, fallbacks per kind, who can do what | a `table`, one row per case | the row with the surprising outcome |
| changes data shapes: types, schemas, config formats | `classDiagram` or `erDiagram`, or a `table` of fields | the field or entity |
| routes inputs to targets: config, flags, permissions, who-gets-what | `flowchart LR` from inputs to targets, or a `table` | the rule with the surprising default |
| adds or reshapes tests | `sequenceDiagram` of one test: what's faked, what's real, what's asserted | the real part nobody tests |
| adds a pipeline, build or CI stage | `flowchart TD` of stages (`LR` only for 5 stages or fewer) | the stage that can fail silently |
| refactors without behavior change | before/after structure (`flowchart`), same leaves | only real behavior risks |
| copies, generates or mechanically edits files | no diagram: a **bulk** line | — |

Diagram rules:
- **Every label must read at 12 px or more.** The page never shrinks a picture below that (it scrolls instead) and `render --check` fails a diagram that would need to: use fewer nodes, shorter labels, `TD` instead of a long `LR` chain, or a table. It also fails on arrow labels drawn over each other and on a `:::status` that coloured no node. An arrow label that is cut off fails the check too.
- **The 30-second picture is one flowchart of at most 8 nodes** and must fit, with the verdict strip and the top pins, on one 1440×900 screen; `--check` fails when it does not. A wide, shallow picture (3-4 nodes across, 2-3 rows) uses the space best.
- **A chapter's picture shares the screen with its pins.** The page never enlarges a picture past 14 px labels and keeps a chapter picture to about 60% of the window height; `--check` warns (`chapter picture … is N px tall`) when one cannot fit at 12 px. Fix it: `LR` for a chain of up to 5 boxes, fewer nodes (move a step into a note), or a table. A tall tree with a pin list under it is two screens, and the reader loses the link between a pin's number and its text.
- **≤15 nodes elsewhere, labels are plain steps** ("Check the command", "Jump to that pane"), never function names. The node link reaches the code.
- **Arrows say what crosses.** Label an arrow whenever the thing passed is not obvious: "an answer on the same batch", not a bare arrow that reads as "a new batch". Draw an arrow only where something really passes: an arrow from "the agent answers" to "old drafts" says drafts read answers. Things that are affected by an event without receiving it (old tabs, saved data at update time) hang off their own branch. Group cases with different outcomes into separate nodes or table rows; never fold three fallbacks into one node that names one of them. In a table, a cell states its condition ("own URL, if saved"); a cell that differs by reader names the readers ("Inbox: open; app: answered").
- **Status classes:** append `:::added`, `:::changed` or `:::removed` to flowchart and class nodes; table rows take `"status"`. The page colours them and builds the legend from what the picture uses. Don't write your own `classDef`.
- **Links, notes and pins key on the node's rendered text** (case-insensitive), so keep those labels on one line with no `<br/>`. `render --check` reports any label it can't find.
- **Key spots are the code layer, and the first click must land on the decisive lines.** Every risk, blocker, question and decision gets its code: put the lines that prove the pin in its `lines` (they lead the spot, badged). Point at the operation or assertion that carries the point (the call that moves the element, the `assert` that checks the outcome), not at setup, a nearby helper or a neighbouring test; open the excerpt you named and check it shows what the label claims. Give `code` to the 2-6 nodes a reviewer must read to trust the picture: the guard, the default, the wiring the caption relies on, and the test that proves it. An excerpt that stops one line before the assertion, or starts one line after the call, proves nothing: check the first and last line of every range against the listing's changed lines. About 3-20 changed lines per spot and never a whole file; `render` names a spot over 40 changed lines. Use `@head` context when the proof is in unchanged code. A pin about an area rather than lines gets `"lines": []`.
- **Notes are the click-to-reveal layer.** Put mechanisms, edge cases, limits and the "how" there, in plain words. A node with a note or pins opens a popover; a node with only a link jumps to code. Search (`/`) finds pins, spots and notes at either zoom level.
- **Mermaid hygiene:** quote labels with punctuation (`A["foo(bar)"]`); don't use `end` as a node id.

## Word budgets and voice

| Field | Max |
|---|---|
| **30 s view in total** (tagline + top pins with their actions + labels of checks that did not pass) | **80 words** |
| tagline | 25 words |
| top pin label / text + do | 8 / 20 words |
| pin `do` | 8 words |
| verdict `because`, `unverified` | 40 words each |
| chapter title | 12 words |
| caption | 2 sentences, 45 words |
| pin label / text + do | 8 / 30 words |
| node note | 50 words |
| table cell | 12 words |
| bulk label / text / compared | 6 / 25 / 15 words |
| evidence label / result / reused | 5 / 25 / 8 words |
| verdict `scope` | 25 words |

`render` exits 1 on any overrun or restated fact, listing every one in a single pass, and prints `words: 30s N (max 80) · deep +M · K behind node notes · E in evidence rows`. Evidence rows and node notes are counted apart and have no total. Aim for **150 visible words or fewer per chapter** (title, caption, pins, table cells); `render` names a chapter over it. When over, turn sentences into nodes, rows and pins, or move mechanism into a note; do not delete a fact the reader needs.

**Cut scaffolding before facts.** Words that only point elsewhere ("covered next", "three kinds, three fallbacks"), restate the title, or offer advice nobody asked for are the first to go; a caption that adds nothing to its picture is left out. A limit, a condition or a count is never the thing to cut. When you replace a note, check that the fact it held is still somewhere on the page.

The reader knows the project but hasn't read this PR. In every visible field:
- **Lead with the effect.** "Anything chained after a harmless start still runs", not "the regex is anchored with `^`".
- **Use everyday words for the things in the code** and let links reach the code: `[the safety check](#hunk:…)`. Internal identifiers stay out. Commands, flags and file names the reader would type go in backticks and never count as jargon, so give the exact command rather than describing it.
- **Phrase pins as consequences** with their conditions: "Link from a worktree, delete it, and both agents lose every skill."
- **Make concrete examples beat abstractions.** "`ls && npm test` gets through" lands; "chained commands bypass the prefix check" doesn't.

`render` prints a `plain language:` warning for a visible field with more than 5 bare code terms per 100 words. Rewrite it.

### The PR description

`pr_description` is yours up to the actions and the verification section. It must keep, in full: what changed and what did not; **what was deliberately left out**; **known limits and operating conditions** exactly as the change documents them (unsupported environments, fallbacks, timers); **new dependencies and requirements** with versions; and the **exact commands** to set up and run the checks, each complete (`tool subcommand TARGET --flag`, never a fragment) and with the directory it runs in. A new guarantee (a lock, a check) is a change: list it under what changes. Do not write the reviewer's actions or rollout steps yourself: `render` appends the review route ("Before merging" and "After merging", or "To check" and "Rollout" once merged), each action once and in order, and "Verification" (the scope line, the evidence rows grouped by how they were obtained, then what was not verified), so those always match the page. A verification, test-plan or checks-run heading of your own is refused in any markdown form.

### Authoring rules
- **Cover every non-noise hunk, including metadata hunks**, in a chapter or a bulk group. `render` lists leftovers, and the page outlines them in red on the change map and in an "Unexplained changes" section. Never stretch a chapter to absorb a hunk you don't understand; leaving it unexplained is the honest result.
- **Say how closely each part was read.** Chapter hunks count as read line by line unless listed in `sampled`; bulk groups state a `basis`. The page shows "read / sampled / reference / mechanical" counts, so a reader never takes "mapped" for "reviewed".
- **Bulk is for copies, generated files and mechanical edits you compared, reference documents, and files you only sampled.** `mechanical` needs `compared`: what you checked it against and the result. Anything with new behavior gets a chapter. Put a reference document where its content is judged: a line of policy that a pin or row turns on is a link from that row, not only a bulk line.
- **Use as few chapters as the behavior requires, grouped by the contract they change.** Each states a claim, not a file topic. Merge chapters that describe one contract from two sides (a status and the counts that report it). Four is often plenty; for a very large change give chapters a `group` per subsystem, in dependency order.
- **Give an evidence-backed verdict.** `changes needed` requires a `blocker` pin: a concrete correctness, security, compatibility or operational defect that the evidence supports under conditions users will meet. Stylistic preferences are low risks, not blockers. Use `insufficient evidence` when critical behavior remains unverified; do not fabricate a defect. `ready to merge` means the investigated scope supports merging, not a guarantee; blocker pins or unexplained hunks rule it out. When head is already merged the page says "Merged · no blocker found" (or "needs a fix") for you.
- **Pins are selective.** One per risk, decision or open question that a human must judge. Label inferred rationale with `basis: inferred`. Don't pin what everyone already knows. A blocker is always a top pin.
- **Coverage is accounting, not correctness.** 100% coverage is never a reason to approve.

## 4. Render and verify

```
wb.py render --out <out> --check --shot --no-open
```

- Exit 1 means the spec was refused. Every problem is listed in one pass: invalid hunk refs, line refs that name no changed line (the message says when `@head` is what you want), `@head` refs on changed lines, retired fields, missing diagrams, broken word budgets, restated facts, misplaced or missing top pins or actions, the same action on two pins, a status on an inspection, a `mechanical` group with no comparison, malformed pins, evidence or tables, roles for files not in the diff, or an inconsistent verdict. Fix them all and re-run.
- `code:` prints per diagram its spots, the changed lines the first spot opens on, and the lines in all spots against the chapter's total; it names pins with no code and spots over 40 changed lines. Fix these like word overruns.
- `map:` prints changed lines per role. Check it against what you know of the files; correct it with `roles`.
- `words:` per-chapter lines over target and `plain language:` lines are not errors, but fix them before you finish.
- `coverage:` prints hunks by how closely they were read.
- The check loads the page at both zoom levels and fails (exit 2) on: rendering errors, node labels not found, a diagram whose labels fall under 12 px, overlapping arrow labels, a status colour that reached no node, a 30-second view taller than one screen, unavailable page libraries, or no browser. A missing browser is not successful verification: the check looks on `PATH` and in `/Applications` (Chrome, Chromium, Edge, Brave); name one with `--browser PATH` or `WB_BROWSER`.
- `check: warning:` lines (a chapter picture too tall to share a screen with its pins) do not fail the run; fix them as you would a word overrun.
- `--shot` writes `screenshot.png` (the 30-second view, 1440×900), `screenshot-drawer.png` (Deep with the first chapter's first key spot open), one `screenshot-ch-<id>.png` per chapter (that chapter at the top of a 1440×900 window) and `screenshot-deep.png` (the whole Deep page, for the record). **Read the first two and every chapter shot, every time**; you do not need to cut up the long one. In the first: the call, risk and what is left to do read at a glance, nothing is said twice, the picture is legible, the pins sit on the right nodes. In each chapter shot: the picture, its caption and its pins are on the one screen. In the drawer shot: the excerpt shows the decisive lines and the selected node is in view.
- Markdown is sanitized before display. The page needs network access to load marked, DOMPurify, Mermaid and diff2html from their CDNs.
- Drop `--no-open` on the final run so the page opens in the user's browser.

## 5. Report back

Tell the user, briefly:
- The page path (`<out>/index.html`) and `pr-description.md`.
- The verdict and the evidence that decides it, plus material validation limits.
- The review route, one line per stop, in order: checks first, then rollout steps.
- The word count per level (`30s N · deep +M`) and the coverage line (read / sampled / reference / mechanical / unexplained), explicitly an accounting check rather than proof of correctness.
- If the Screenshot Inbox runs, its Whiteboard tab lists the report; opened from there (`http://localhost:8877/wb/<repo>/<report>/`), the page has Ask buttons that put questions to you, and a Review panel (`r`) for comments on changed lines and pins, sent to you as one review. Say so on first use.
- On first use, mention the page's keys: `z` switches between 30 s and Deep, `j`/`k` move between chapters, `←`/`→` open a chapter's key spots and step through them, `/` jumps to any pin, note, file or symbol, `u` or the browser's Back returns after a jump, `c` recolors the change map by risk, and `?` lists the rest. The address bar always links to the open pin, spot or hunk, so a copied link lands there.

Don't paste the walkthrough into the terminal; the page is the deliverable.

## Answering questions about a report

The user can ask about a pin, the verdict, a chapter or the whole change from the report's page when the Screenshot Inbox serves it. You get `Use the whiteboard skill: answer question Q2 on the report in <folder>` (or `answer my follow-up on question Q2 …`), typed in by the inbox or pasted by the user. You are not writing a report now; don't re-run `collect` or `render`.

```sh
screenshot-inbox questions <folder>                      # every question, its context and conversation
screenshot-inbox questions <folder> --q 2 --reply "..."  # your answer; the page shows it under the question
```

1. Read the question, its `About` line (`pin:3`, `verdict`, `ch:<id>` or `report`) and the quoted context. The context is what the user saw when they asked: if `pin:3` in `spec.json` is now a different pin, answer about the context. For a follow-up, read the whole conversation.
2. Answer from evidence: the pin, chapter or verdict in `<folder>/spec.json`, the hunks it cites in `hunks.json`, and the code in the checkout the header names. Keep the report's rules: say what is observed, what is inferred and what is unknown; never present a guess as the author's intent. If you would need to run something to know, say so, or run it when it is cheap and read-only.
3. Reply in a few sentences of markdown; `code` names that match a symbol or file become links to the code on the page. Answer every question marked waiting.
4. Don't change code or the report because of a question. If the answer shows the report is wrong, or a change is needed, say so in the reply and leave the decision to the user. A review is different: see below.

## Addressing a review

The user can also review the change from the report's page: comments on changed lines (a file and line range, with the lines they saw) and on pins, each a **Change** (do this), a **Concern** (this may be wrong) or a **Nit** (minor). They arrive together as R1, R2…: `Use the whiteboard skill: address review R1 on the report in <folder>`, or `answer my reply on comment C3 of review R1 …` when the user answers one of your verdicts. Unlike a question, a review may lead to code changes, but only after every comment has a verdict.

```sh
screenshot-inbox review <folder> R1                                     # the review: each comment, its lines and conversation
screenshot-inbox review <folder> R1 --c 2 --status VERDICT --reply "..."  # your verdict on C2; the page shows it next to the comment
```

1. Read every comment before you touch anything. Read its lines in the checkout the header names, not only the quoted excerpt; for a pin, read the pin in `spec.json`.
2. Give every comment a verdict, still without changing code:
   - `will-change`: you agree and will change it. Say what you will do, in a sentence.
   - `not-a-bug`: the code is right as it is. Give the evidence: a `file:line`, a test, or a command you ran and what it printed. A Concern often ends here.
   - `question`: you need the user's input to decide. Ask one specific question.
   `done` is refused while any comment still has no verdict.
3. Then make the changes, for the `will-change` comments only, and verify them as the repository's own checks do. Commit if the user's workflow commits; otherwise point at the lines.
4. Record each one: `--status done --reply "Done in <commit>: …"`, naming the commit or a `file:line`; the CLI refuses a done reply that names neither. Say what you changed in a sentence or two.
5. When the user replies on a comment (`answer my reply on comment C3 …`), run `review <folder> R1`, read that comment's conversation and record a verdict again the same way. A reply on a `not-a-bug` that disagrees gets a fresh look, not a repeat.

Don't re-run `collect` or `render` for a review: its comments belong to the report's commit, and remaking the report from a new commit moves them off the page.
