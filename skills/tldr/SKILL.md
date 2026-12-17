---
name: tldr
description: "Too long. Say it short, in the shape that fits: a status, the main points, or a flow."
argument-hint: "[flow | short] [your question]"
disable-model-invocation: true
---

# TL;DR

The user did not read your last message. Tell them what they need in order to act, in the shape that fits what the message was. Do not ask which shape they want.

## Pick the shape

Look at your last substantive message and at any question the user typed.

| The message was… | Shape |
|---|---|
| a report on work you did, or the user asks where things stand ("all good?", "what's left?", "are you waiting for me?") | **Status** |
| an explanation of how something works, why something happens, or a process with steps, parties, branches or a loop | **Flow** |
| anything else: findings, a review, a comparison, options, advice | **Points** |

A work report that also explains a mechanism is still a Status. When two shapes fit, pick the one that answers what the user must do next.

## Arguments

- `flow`: use the Flow shape whatever the message was.
- `short`: never draw anything; use Status or Points.
- Anything else is the user's question. Answer it in the first line.

## Rules for every shape

- Only restate what was already said. Do not run tools or add new facts. Keep any hedge. If the earlier message was wrong, say so in the first line.
- Use simple words in short sentences. Leave out headings, tables, file paths, commit hashes and test counts unless one of them is the point.
- No jargon. Swap a specialist term for everyday words: "safe to run twice" for "idempotent", "it peeks at data from the future" for "non-causal". If the user needs the term itself, to search for it or to find it on screen, keep it and explain it in a few words the first time.
- When the message was a finding, a result or an explanation rather than a work report, add one line just before the last line that starts "So:" and says what it means for the user in practice: what they would now do, stop doing or watch for. Take it only from what was already said. If the message gave no practical upshot, write "So: the message did not say what to do with this."
- The last line is always one of:
  - **Need from you:** the open decisions, numbered, each with your recommended default, so the user can reply "go with the defaults".
  - **Nothing needed from you.**

## Status

At most about 100 words and 8 lines.

1. **Answer.** One bold sentence. Start with "Yes", "No" or "Partly: 5 of 8" when that fits.
2. **State.** One line: what is committed, pushed or merged, and how it was checked, or "not checked".
3. **Up to three bullets**, only for things that change what the user does next: what is not done, a risk, a surprise. No bullets is fine.
4. The last line.

Example:

**Partly: 5 of 8 are fixed.**
State: one commit each on the branch, nothing pushed. The full test run passes.

- The three left all need a design choice on how orders fill at the open.
- My last message said six were fixed. That was wrong.

**Need from you:** 1. Push and open a PR for the five? (yes) 2. Fill at the open price or the next bar? (next bar)

## Points

At most about 100 words and 8 lines.

1. **Gist.** One bold sentence. If the message answered a question, start with the answer.
2. **Up to three bullets**, most important first, one sentence each. For options, one bullet per option with its cost, and mark the one you recommend.
3. The last line.

## Flow

Read `../explain-flow/SKILL.md` (next to this skill's folder) and follow it in full, including its rule for when to add a detailed diagram. Reading that file is the one tool call allowed. Its length limits apply instead of the ones above. After its closing line, add the last line from this skill only when the message was waiting on the user.
