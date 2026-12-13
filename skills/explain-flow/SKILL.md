---
name: explain-flow
description: "Too dense? Re-explain the last answer in simple words, with a few bullets and an ASCII flow."
argument-hint: "[sequence | diagram | words] [what to explain]"
disable-model-invocation: true
---

# Explain flow

The user found your last answer too dense. Explain it again the way they would sketch it in Notepad for a colleague: simple words, a few bullets that name the key pieces, then an arrow flow that shows how those pieces connect. The goal is for them to understand, not to keep a record, so drop any detail the picture does not need.

## Arguments

All arguments are optional, and they can be combined (`/explain-flow sequence the verifier part`).

- `sequence`: add a sequence diagram (see [Detailed diagram](#detailed-diagram)).
- `diagram`: add a box-and-arrow flow diagram.
- `words`: simple words only, with no flow and no diagram.
- Anything else names what to explain ("the verifier part", "plan P3", a file). Without it, explain your last substantive answer. If that covers several separate topics, explain the main one and list the rest in one closing line ("Also covered: X, Y").

Without `sequence`, `diagram` or `words`, decide for yourself whether a detailed diagram is needed.

## Rules

- Only re-explain what was already said. Do not run tools, research or add new facts. If the source hedged, keep the hedge.
- Do not publish a page or use the inbox: the answer is plain text in the terminal.
- Use simple words in short sentences. Replace jargon with everyday words. If a technical term must stay, say what it means in a few words the first time.
- Leave out headings, tables, file paths, line numbers and exact figures unless one of them is the point.

## Shape

1. **Gist.** One bold sentence, about 20 words at most. If the source answered a question, start with the answer ("Yes, but…", "No:…").
2. **Three or four bullets**, each one sentence of about 20 words at most. Bold each key piece the first time it appears (aim for 3–5 pieces). The flow uses these names, so nothing in the flow is new to the reader.
3. **The flow**, in a code block:
   - Use the bolded names exactly, joined with `->`. Branch with `├─` and `└─`.
   - Put each `├─` directly under the step it branches from. A step that goes back says where it goes ("-> Agent fixes Spec") instead of drawing a long return line.
   - Show one main path per block. A second loop or side path goes in its own block.
   - At most about 12 lines and 70 columns, so it does not wrap in a terminal.
   - Pick the shape that fits the content:
     - steps in order: `A -> B -> C`
     - a decision: a tree with the condition on each branch
     - a loop: an arrow back to the start, with problems marked where they happen
     - a change or fix: a `Before:` line and an `After:` line
     - options: one line each with its cost, and the recommended one marked
   - Two small blocks are better than one big one, such as a flow followed by an options list.
4. **Detailed diagram**, only when asked for or needed (see below).
5. **One closing line**, either:
   - **Remember:** the one idea that makes the rest make sense, or
   - **Your call:** the open decision from the source, as a choice with your recommendation.

Keep the reply to one screen (about 30 lines), or about 50 with a detailed diagram.

With `words`, skip steps 3 and 4: after the gist, write one short paragraph (about 5 sentences) that tells it as a story, in order, as you would say it out loud. Still end with the closing line.

## Detailed diagram

Add one when the user asks for it. Otherwise, add one when any of these is true:

- Three or more parties hand work or messages to each other, such as a script, an agent, a browser and the user. Draw a **sequence diagram**: each party is a column, time goes down, and each arrow is labelled with what is sent.
- The process has a loop, or more than one decision point. Draw a **flow diagram**: boxes for steps, and a labelled arrow for each branch.
- The short flow needed a return line or a second block to fit. That is a sign the picture is bigger than one line.

Skip it only when the source is one straight line of steps, or a list of options.

The detailed diagram shows what the short flow could not, such as who sends what to whom. Do not repeat the short flow's branches in it. If a step only happens under a condition ("only when the inbox serves the page"), write the condition on that arrow. Put the diagram after the short flow, under the line `In more detail:`. Keep it to about 25 lines and 70 columns, use only names already in the bullets, and count columns so the lifelines and box edges line up.

## Example

Source: a 70-line diagram of the build-verify skill.

**One agent builds; a second decides what "done" means from the spec alone, before seeing any code, then checks the build.**

- **Builder** and **Verifier** both start from the same **Spec**, at the same time.
- The Verifier writes its **Claims** before seeing any code, then they are locked.
- Only after the lock does it see the build, and it re-runs every check itself.
- Failures go back to the Builder; questions about the spec go to **You**.

```
Spec ─┬─> Builder  -> code + PR ──────┐
      └─> Verifier -> Claims -> LOCK ─┴─> Verifier checks build
                                            │
   ┌────────────────────────────────────────┘
   ├─ failed       -> Builder fixes, check again (max 3 rounds)
   ├─ spec unclear -> You decide
   ├─ blocked      -> You run it, accept it or drop it
   └─ all pass     -> report -> You merge (never automatic)
```

**Remember:** the lock is the trick. "Done" comes from the spec, not from what got built.
