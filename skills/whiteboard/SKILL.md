---
name: whiteboard
description: Quickly review a large code change (branch, PR, commit range, or uncommitted work) through a diagram-led page with two zoom levels — a 30-second view (verdict, one sentence, the before/after picture with the top risks pinned on it) and a Deep view (one picture per chapter, every pin, a change map, evidence and code) — plus an evidence-backed merge verdict and a PR description. Use when the user says "whiteboard", asks to explain/visualize/walk through a diff, branch or PR, wants to understand a large (often agent-written) change without reading it line by line, or wants a PR description for a big change.
argument-hint: "[PR number | base..head | --worktree] [focus]"
---

# Whiteboard

Your primary objective is to make large, often agent-written PRs quick for a human to review and decide on, without hiding uncertainty. The user knows the existing architecture. Show what changes, how the changed pieces fit together, which decisions matter, and whether the evidence supports merging.

**The page is diagram-led: pictures carry the story, text annotates them.** The reader looks at a diagram, reads at most two sentences under it, and sees numbered pins on the exact nodes where the risks and decisions live. Detail sits behind a click on a node. If you find yourself writing a paragraph, draw it instead, or move it into a node note. `render` enforces word budgets and refuses a spec that breaks them.

**The page has two zoom levels.** It opens at **30 s**; `z` (or `1`/`2`, or the toggle at the top) switches, and the choice is remembered per viewer.

- **30 s** answers "what changed, is it safe, what do I do?" on one screen: the **verdict strip** (the call, the one-sentence **tagline**, the top pin numbers and the evidence tally), the **before/after architecture** with only its **top 1-2 pins** on it and listed under it, and a strip-sized **change map** colored by role.
- **Deep** adds, and never restates: the verdict's `because`, every other pin, the full change map with its **bulk groups** (copied, generated, mechanical changes, one line each), the **chapters** (one diagram each, a caption of at most two sentences, its pins, and its **key spots**: the few changed lines behind each meaningful node, pinned ones first, opened in a drawer from the diagram), the **Main risks** and **Main decisions** indexes, **Evidence** (checks, what was not verified, coverage) and the PR description.

The change map is a treemap `wb.py` computes from the diff: one box per file sized by changed lines, colored by role (logic, tests, docs, copied/generated, formatting-only) or by risk. Clicking a box, a pin number or anything else only Deep shows opens Deep.

**Say each fact once.** A risk or decision is a pin, written in one place, on the node it concerns. The verdict strip and the end indexes only point at it by number. Never repeat a pin's point in a caption, a note, the tagline or the verdict; `render` rejects any field that repeats six words in a row from another.

The work splits cleanly:

- **`wb.py collect`** (mechanical): splits the diff into addressable hunks, maps each to the symbols it touches, and uses difftastic (tree-sitter structural diff) to flag likely formatting/comment-only hunks. This is a structural classification, not proof that a change is irrelevant.
- **You** (understanding): read the change and write `spec.json`: the 30-second view first, then the chapters, pins, notes, short captions and bulk lines Deep adds.
- **`wb.py render`** (mechanical): validates the spec against the real diff and the word budgets, computes the change map, renders `index.html` and `pr-description.md`, and opens the browser.

Code shown on the page always comes from git, never from your spec. Your job is the pictures and the pointers.

**The diagram is the way into the code.** A node can name the handful of changed lines it stands for (`"code": {"Check the host": "server.py:L552-557"}`), and a pin can name the lines behind its point (`"lines": [...]`). `render` slices those lines out of the real diff, and the page turns them into the chapter's **key spots**, one per node, named by a row of chips under the diagram. A spot whose node carries a pin leads with the pin's badge and color and shows the pin's own lines first; pinned spots come first, most severe first. The diagram keeps the full width: selecting a node, a chip or a pin, or pressing `←`/`→`, opens a drawer on the right with that spot's lines, highlights the node, and moves the picture out from under the drawer. `✕`, `Esc` or scrolling past the picture shuts it. A chapter's full diff is never shown by default: one quiet "All N hunks" link under the diagram keeps every hunk reachable.

Script: `wb.py` in this skill's directory (stdlib Python; uses `difft` and `chromium` when present).

## 1. Collect

Pick the range from the user's request:

| Request | Command |
|---|---|
| current branch vs main | `wb.py collect` (base guessed: origin/HEAD, main, master) |
| uncommitted / agent's working tree | `wb.py collect --worktree` |
| explicit range | `wb.py collect --base A --head B` |
| GitHub PR N | `git fetch origin pull/N/head:pr-N`, base = `origin/$(gh pr view N --json baseRefName -q .baseRefName)`, then `--base … --head pr-N`. If the PR is already merged, the merge-base equals head; use `--base pr-N~<commits>` or the PR's base commit instead. |

Run from inside the repo (or pass `--repo`). Output goes to `~/.cache/whiteboard/<repo>/<head>/` unless you pass `--out`. The printed listing shows every hunk id (`path#N`), its +/- counts, the symbols it touches (`added`/`removed`/modified), and `NOISE` for hunks with no detected structural change. Binary changes, renames, mode changes and files with no textual patch get addressable metadata hunks too; these count toward coverage and are never noise. Their code cards show Git's change metadata rather than a textual diff.

## 2. Understand the change

Read the actual diff (`git diff <merge-base> <head> -- <paths>`), not just the listing. Read surrounding code where a hunk's meaning depends on callers or callees. For large diffs, investigate in coherent groups, but present behavior and dependency order, not file order. Inspect source and tests together: tests are evidence of intended contracts, not proof that the implementation satisfies them.

Treat the PR description and the author's or agent's explanation as claims to investigate. Reconstruct behavior independently. Distinguish observed behavior, documented intent, inferred rationale, and unknowns. Never present a plausible reason as the author's verified decision. Link consequential claims to code or test hunks; for unchanged supporting code, cite its path and symbol or line in the explanation.

Discover the repository's existing validation commands from its own configuration and documentation. Run relevant tests, lint and type checks when practical. Run them against the collected revision or working-tree snapshot, not an unrelated current checkout. If the checkout differs, use an existing matching checkout or report the checks as blocked; never overwrite user changes. Recollect if the reviewed snapshot changes during analysis. Record the command, actual result and scope; distinguish tests read from tests run. Do not automatically install dependencies, access credentials, or run checks requiring external services. Report blocked or skipped checks and unrelated failures honestly. Browser verification in step 4 checks the page, not the PR.

After drafting the explanation, perform a separate **challenge pass**: seek contradictions, unreachable new code, wiring gaps, old paths bypassing new behavior, deleted guarantees, regressions, and changes unnecessary for the stated goal. Check at least one concrete end-to-end scenario through the changed pieces, including a relevant failure path. Record what you investigated and any remaining uncertainty; this pass need not use another agent.

Find out, and write down only what you verified:
- What the change does in behavior terms, and what *doesn't* change. Sketch the before/after architecture first: which boxes and arrows are new, which moved, which went away.
- For each behavior-oriented chapter: the trigger, outcome or side effect, failure behavior, and relevant test evidence. These become nodes, branches and pins in its diagram, not paragraphs.
- The order a reader needs: what the new concept is, then where it's wired in, then what tests cover it. Use dependency order, not file order.
- The call paths a request or event takes through changed code.
- Which tests exercise new behavior and which only pin existing behavior. Agent-written PRs often have a lot of the second kind.
- Which hunks are copied, generated or mechanical. Verify that claim (diff against the source, regenerate), then give them one bulk line instead of a chapter.
- Non-obvious decisions, behavior changes at the edges, and anything a human must judge. Each becomes one pin on one node.

## 3. Write `<out>/spec.json`

**Write the 30-second view first, diagram first.** Before any chapter:
1. Draw `architecture`: the one picture that best shows the change. Usually a before/after pair; omit `before` when a single diagram (a flow, a sequence) shows it better. Make sure the top risks have a node to sit on.
2. Pick the **top 1-2 pins** (the most severe: a blocker, else the highest risks) and put them on that picture with `"top": true`. Nothing left for Deep may outrank them.
3. Write the `tagline`: one sentence, ≤25 words, what changes and what doesn't. Set `verdict.call`.

Read those three back as a reviewer with 30 seconds. If they don't answer "what changed, is it safe, what do I do?", fix them before writing Deep. Deep then adds only what 30 s left out.

```jsonc
{
  "title": "Short name of the change",                 // `backticks` render as code
  "risk": "low|medium|high",
  "tagline": "≤25 words, the 30-second sentence: what changes; say so if behavior does NOT change",
  "verdict": {
    "call": "ready to merge|changes needed|insufficient evidence",
    "because": "≤40 words, Deep: the evidence that decides it",
    "evidence": [{ "command": "exact command attempted or skipped, with cwd", "status": "passed|failed|blocked|skipped", "result": "≤25 words" }],
    "unverified": "≤40 words: what was not verified; say 'nothing identified' explicitly if so"
  },
  "architecture": {                                   // the 30-second picture; required
    "before": DIAGRAM,                                // optional; omit for a single picture
    "after": DIAGRAM                                  // mark nodes :::added, :::changed, :::removed
  },
  "chapters": [{
    "id": "slug",
    "title": "≤12 words, a claim: \"Option now tracks explicit names\"",
    "risk": "low|medium|high",
    "diagram": DIAGRAM,                               // exactly one, required
    "caption": "≤2 sentences, ≤45 words, shown under the diagram",
    "hunks": ["path#N", "path#2-5", "whole/file.py"], // all the code behind this chapter, behind "All N hunks"
    "hunk_notes": { "path#N": "optional one-line note shown above that hunk" }
  }],
  "bulk": [{                                          // copied, generated or mechanical changes: one line each
    "label": "≤6 words", "text": "≤25 words, including how you verified it",
    "role": "bulk|docs|tests|logic",                  // change-map color; default bulk (copied/generated)
    "hunks": ["path", "dir/file#1-9"]
  }],
  "pr_description": "markdown PR body; end with the attribution line from the system prompt if one is given"
}

DIAGRAM = {
  "title": "…",
  "mermaid": "flowchart LR\n  A[\"Check the command\"] --> B[\"Run it\"]:::added",
  "links": { "exact node text": "path#N" },            // node opens that hunk; defaults to its code's hunk
  "code": { "exact node text": ["path:L18-24"] },      // key spot: the changed lines that node stands for
                                                      // (new-file numbers; a string or a list; [] = none on purpose)
  "notes": { "exact node text": "≤50 words, revealed on hover and click" },
  "pins": [{
    "node": "exact node text",                        // the pin is drawn on this node's corner
    "kind": "blocker|risk|question|decision",
    "level": "low|medium|high",                       // risk pins only
    "basis": "documented|inferred|unknown",           // decision pins only
    "top": true,                                      // 1-2 per page, architecture only: shown at 30 s
    "label": "≤8 words: the point",
    "text": "≤30 words (≤20 if top): consequence for the reader, and what to do",
    "hunks": ["path#N"],                              // optional; defaults to its lines' hunks, else the node's link
    "lines": ["path:L18-24"]                          // optional: the lines behind the point, shown first in the
                                                      // node's spot with the pin badge; [] = about a whole area
  }]
}
```

Line refs in `code` and pin `lines`, `path:L18-24` or `path:L18`, number lines as in the new file (what the reader's editor shows) and must include at least one added or removed line; `render` exits 1 on one that names none. A range may span hunks; each piece becomes its own excerpt, with removals between kept lines included and shared indentation hidden. Code on the architecture picture shows only in Deep, as chips under it that open the same drawer.

Hunk refs: `path#N` (one hunk), `path#N-M` (inclusive range; every hunk must exist), `path` (all hunks in a file, including metadata hunks). They work in `hunks` lists, diagram `links`, pin `hunks`, bulk `hunks`, and markdown links of the form `[plain words](#hunk:path#N)`. `render` validates all of them.

Fields of earlier versions (`summary`, `briefing`, `review`, `overview_diagrams`, `decisions`, `check`, `tldr`, `risks`, and per chapter `narrative`, `review_hints`, `under_the_hood`, `trace`, `diagrams`, `card`, `detail`) are rejected with a message naming their replacement.

## Pick the diagram for the change

Every chapter gets exactly one diagram. Choose it by what the reader must understand, not by what is easiest to draw:

| The change… | Draw | Pin risks on |
|---|---|---|
| adds a component, rewires who talks to whom, moves a responsibility | `flowchart` with `:::added` / `:::changed` / `:::removed` nodes (the architecture pair is this) | the new or rewired node |
| changes a runtime path: a request, an event, a command calling other parts | `sequenceDiagram` (`participant X as Plain Name`) | the participant whose behavior changed |
| adds branching: guards, validation, "what happens when…" | `flowchart TD` decision tree, one node per outcome | the outcome node where it can go wrong |
| changes a lifecycle or status field | `stateDiagram-v2` | the new or changed transition's target state |
| changes data shapes: types, schemas, config formats | `classDiagram` or `erDiagram`, changed parts marked | the field or entity |
| routes inputs to targets: config, flags, permissions, who-gets-what | `flowchart LR` from inputs to targets | the rule with the surprising default |
| adds or reshapes tests | `sequenceDiagram` of one test: what's faked, what's real, what's asserted | the real part nobody tests |
| adds a pipeline, build or CI stage | `flowchart LR` of stages | the stage that can fail silently |
| refactors without behavior change | before/after structure (`flowchart`), same leaves | only real behavior risks |
| copies, generates or mechanically edits files | no diagram: a **bulk** line | — |

Diagram rules:
- **≤15 nodes, labels are plain steps** ("Check the command", "Jump to that pane"), never function names. The node link reaches the code.
- **Architecture pair renders at half width, about 300px tall at 30 s.** Prefer `flowchart TD`, ≤8 nodes each, so it stays legible side by side.
- **Status classes:** append `:::added`, `:::changed` or `:::removed` to flowchart, class and state nodes. The page colors them and shows a legend. Don't write your own `classDef`.
- **Links, notes and pins key on the node's rendered text** (case-insensitive), so keep those labels on one line with no `<br/>`. `render --check` reports any label it can't find.
- **Key spots are the code layer.** Every risk, blocker, question and decision gets its code: put the lines that prove the pin in its `lines` (they lead the spot, badged), and give `code` to the 2-6 nodes a reviewer must read to trust the picture: the guard, the default, the wiring the caption relies on, and the test that proves it. Don't repeat a pin's lines in its node's `code`. Point at the lines that carry the point, about 3-20 changed lines per spot and never a whole file; `render` names a spot over 40 changed lines. A pin about an area rather than lines (such as "page code untested") gets `"lines": []`. A node with code selects its spot instead of opening a popover, and its note shows above the lines. A chapter with no pins still gets its spots, in spec order.
- **Notes are the click-to-reveal layer.** Put mechanisms, edge cases and the "how" there, in plain words. A node with a note or pins opens a popover; a node with only a link jumps to code.
- **Mermaid hygiene:** quote labels with punctuation (`A["foo(bar)"]`); don't use `end` as a node id.

## Word budgets and voice

| Field | Max |
|---|---|
| **30 s view in total** (tagline + top pins) | **75 words** |
| tagline | 25 words |
| top pin label / text | 8 / 20 words |
| verdict `because`, `unverified` | 40 words each |
| chapter title | 12 words |
| caption | 2 sentences, 45 words |
| pin label / text | 8 / 30 words |
| node note | 50 words |
| bulk label / text | 6 / 25 words |
| evidence result | 25 words |

`render` exits 1 on any overrun or restated fact and prints `words: 30s N · deep +M`. Aim for **500 words or fewer added by Deep**; node notes don't count, because they're hidden until clicked. When over, turn sentences into nodes, branches and pins.

The reader knows the project but hasn't read this PR. In every visible field:
- **Lead with the effect.** "Anything chained after a harmless start still runs", not "the regex is anchored with `^`".
- **Use everyday words for the things in the code** and let links reach the code: `[the safety check](#hunk:…)`. Internal identifiers stay out; commands and file names the reader would type are fine in backticks.
- **Phrase pins as consequences** plus what to do: "Link from a worktree, delete it, and both agents lose every skill."
- **Make concrete examples beat abstractions.** "`ls && npm test` gets through" lands; "chained commands bypass the prefix check" doesn't.

`render` prints a `plain language:` warning for a visible field with more than 5 code terms per 100 words. Rewrite it.

### Authoring rules
- **Cover every non-noise hunk, including metadata hunks**, in a chapter or a bulk group. Explain binary assets, renamed paths, executable-bit changes and empty-file changes where applicable. `render` lists leftovers, and the page outlines them in red on the change map and in an "Unexplained changes" section. Never stretch a chapter to absorb a hunk you don't understand; leaving it unexplained is the honest result.
- **Bulk is for verified copies, generated files and mechanical edits only.** Say how you verified it in the bulk text. Anything with new behavior gets a chapter.
- **Use as few chapters as the behavior requires.** Each states a claim, not a file topic. Four is often plenty.
- **Give an evidence-backed verdict.** `changes needed` requires a `blocker` pin: a concrete correctness, security, compatibility or operational defect. Stylistic preferences are low risks, not blockers. Use `insufficient evidence` when critical behavior remains unverified; do not fabricate a defect. `ready to merge` means the investigated scope supports merging, not a guarantee; blocker pins or unexplained hunks rule it out.
- **Pins are selective.** One per risk, decision or open question that a human must judge. Label inferred rationale with `basis: inferred`. Don't pin what everyone already knows. A blocker is always a top pin.
- **Record the challenge pass as evidence:** the scenario you ran becomes an evidence row (for example "`HOME=<temp> bash bin/link.sh` with a second clone"). What it found becomes pins.
- **Coverage is accounting, not correctness.** 100% coverage is never a reason to approve.

## 4. Render and verify

```
wb.py render --out <out> --check
```

- Exit 1 means invalid hunk refs, a line ref that names no changed line, a retired field, a missing diagram, a broken word budget, a restated fact, misplaced or missing top pins, malformed pins or evidence, or an inconsistent verdict. Fix the spec and re-run.
- `code:` prints per diagram its spots, the changed lines the first spot opens on, and the lines in all spots against the chapter's total (`page 5 spots, opens 5, 30/1657`); it names pins with no code (no `lines` and no `code` on their node) and spots over 40 changed lines. Treat these like word overruns: fix them before you finish.
- `words:` over target and `plain language:` lines are not errors, but treat them like unexplained hunks: fix them before you finish.
- The check expands all code cards and verifies diff rendering, every diagram, and every link, note and pin label.
- Exit 2 means verification failed: rendering errors, node labels not found, unavailable page libraries, or no Chromium-based browser. Read the reported reason, fix it and re-run; a missing browser is not successful verification.
- Markdown is sanitized before display. The page needs network access to load marked, DOMPurify, Mermaid and diff2html from their CDNs.
- Use `--shot` to also write `<out>/screenshot.png` (the 30-second view on a 1400×900 screen) and `screenshot-deep.png`. Read `screenshot.png` every time: all of the 30-second view must fit, the top pins must sit on the right nodes, and the architecture must be legible. If it overflows, shorten the tagline or simplify the picture.
- Drop `--no-open` on the final run so the page opens in the user's browser. Use `--no-open` while iterating.

## 5. Report back

Tell the user, briefly:
- The page path (`<out>/index.html`) and `pr-description.md`.
- The verdict and the evidence that decides it, plus material validation limits.
- The word count per level (`30s N · deep +M`).
- The coverage line (chapters / bulk / structurally unchanged / unexplained), explicitly an accounting check rather than proof of correctness, and the visible word count.
- The top pins, one line each, by number.
- If the Screenshot Inbox runs, its Whiteboard tab lists the report; opened from there (`http://localhost:8877/wb/<repo>/<report>/`), the page has Ask buttons that put questions to you, and a Review panel (`r`) for comments on changed lines and pins, sent to you as one review. Say so on first use.
- On first use, mention the page's keys: `z` switches between 30 s and Deep, `j`/`k` move between chapters, `←`/`→` open a chapter's key spots and step through them, `/` jumps to any file or symbol, `u` goes back after a jump, `c` recolors the change map by risk, and `?` lists the rest. Clicking a highlighted node reveals its detail.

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
