---
name: claims
description: Make worktree agents report checkable claims, and decide when their work is done from the verdicts on those claims. Use alongside the coordinator skill whenever you dispatch build, fix or review work to worktree agents, or when the user asks for claims or claims-first review. Not for work done in a single session.
---

# Claims

This skill adds to the `coordinator` skill; it doesn't replace it. The
coordinator still spawns, waits, sends and cleans up. This skill decides what
goes into the prompts you write and when a piece of work is done.

A claim is one observable thing that is now true, with a check someone else
can run. Workers end with claims, reviewers give each claim one verdict, and
you route by verdicts instead of judging the diff. The checks are kept, so
they can be run again once a batch has merged.

Never read the diff or the changed code, even though the coordinator skill
says to review output before merging: under this skill, the verdicts are that
review. Once you read the code you start judging it, and disputes get settled
by you instead of by evidence. If a verdict looks wrong, send it back to the
reviewer with your reason. Running a sandboxed reviewer's scripts for it is
fine; it still decides the verdict.

## Claim format

```
- id: B1
  claim: <one observable behaviour, one sentence>
  source: <the task line it comes from, or "extra" if beyond the task>
  check: <exact command, test id, or UI step, plus what to look at>
  evidence: <what running the check showed; for a fix, the same check failing on the base too>
```

IDs: B = builder. V = reviewer, written before it saw the build. N = reviewer,
found while reviewing. "Implemented X", "refactored Y" and "tests pass" are
activity, not claims.

## Pick a level

Say which level you picked, in one line, when you dispatch.

- **Light (default).** The worker ends with claims (template W). A reviewer,
  if you use one, starts once the work is committed (template R2, with no V
  claims).
- **Strict.** Also start a reviewer at dispatch time that writes its own
  claims before any build exists (R1), then checks the build (R2). Use it when
  the change alters a rule much other code relies on (pricing, ordering,
  persistence, concurrency, data repair), when it spans many files, or when
  the user asks. Overkill for a small, contained fix.

The reviewer can be any agent. A different model or harness from the
builder's gives a more independent read. If the reviewer can't run code
(a sandbox), ask it to write each check as a script file; run them yourself
from the reviewer's worktree and send it the output.

## Dispatch

- Write the task into the worker's prompt as usual, then append template W.
- If the project records rules that must always hold (in CLAUDE.md or
  AGENTS.md, a doc, or property tests), name the ones this area touches in R1,
  or in R2 at the light level.
- Strict: spawn the reviewer with R1 in the same turn as the worker, in its own
  worktree (e.g. `review-<handle>`) on the same base. Never fork it from your
  session or the worker's: it must not see the build.
- Don't show the worker the reviewer's V claims. A worker that sees the test
  builds to the test.

## Collect claims

When the worker is done, read `.workmux/CLAIMS.md` in its worktree. Send it
back if:

- a claim is activity, or has no check someone else can run;
- a fix claim has no evidence that its check failed on the base;
- `git status --porcelain` in its worktree isn't empty (the reviewer checks
  out the branch, so it can't see uncommitted work).

Copy the worker's claims, and at the strict level the reviewer's V claims, to
`.workmux/claims/<handle>.md` in your own checkout (confirm it's ignored with
`git check-ignore -q .workmux/x`). Copy R1's output before you send R2: from
then on the V claims are fixed. The reviewer may add N claims but not drop or
reword V claims.

## Review and route

Send the reviewer R2. When it reports, check that every V, B and N claim has
exactly one verdict and that its `## Commit` equals `git rev-parse <branch>`.
If not, send it back.

Route by verdict:

- **failed / unverified:** send the worker template F with only those claims
  and the reviewer's evidence. When it's done, send R2 again as the next
  round. The reviewer re-runs every claim, not just the failed ones.
- **N, introduced by this change:** treat as failed.
- **N, already on the base:** doesn't block. Log it where the project logs
  bugs, or report it.
- **failed, with source "extra":** the reviewer's expectation, not the
  task's. Report it; it blocks only if the user says so.
- **blocked** (needs credentials, hardware, or a UI the reviewer can't drive):
  the user decides whether to run it, accept it unchecked, or drop it. Never
  send it to the worker.
- **spec-ambiguous:** the user decides. Don't answer it yourself, because the
  answer changes the task. Send their answer to both agents.

**Done** when every V and B claim is verified (or blocked and accepted by the
user) and every N claim the change introduced is verified fixed. Then land it
however the project and the user say. If round 3 still has failed or
unverified claims, stop and report to the user instead of starting round 4.

Report each piece of work in one line, e.g. "fix-parser: 9 of 9 claims
verified, 1 old bug logged", plus any open decision.

## After a batch merges

Once the pieces of work in a batch have all merged, spawn one fresh agent on
the updated base with every saved claims file from the batch:

```
These claims come from separate pieces of work that have now all merged.
Run every check on the current base, in this worktree. Give each claim one
verdict (verified / failed / blocked) with a one-line reason. For each
failure, name the claims file it came from and say what the check showed.
Change nothing.
```

A failure here usually means two merged changes interact. Treat it as a new
bug against the piece of work that owns the claim. Delete a batch's claims
files once its re-run passes.

## Templates

Fill in the `<...>` parts. Use absolute paths for files in another worktree.

### W: worker footer

```
When done, commit your work and write `.workmux/CLAIMS.md` at your worktree
root (git-ignored; don't commit it). If the project lands work through PRs,
put the same two sections in the PR body.

## Claims
One entry per thing that is now true, IDs B1, B2, ..., in this format:
<claim format block>
Claim observable behaviour, not activity. Give every claim a check someone
else can run. For a fix, the evidence includes the check failing on the
base. Mark anything beyond the task `source: extra`.

## Not done
Parts of the task you didn't do or aren't sure about. A gap listed here is
fine; a gap a reviewer finds in something you claimed is a failed claim.

If the task is ambiguous in a way that changes what you build, ask rather
than guess.
```

### R1: reviewer, before the build (strict only)

```
You will review a change being built elsewhere. First, write the claims that
must be true if the task below is done. You haven't seen the build and must
not look for it: don't open other worktrees, branches or PRs, and avoid
commands that list them (`git log --all`, `git branch -a`, `gh pr list`).

<the task, verbatim, as the worker got it>

Read the code to learn its shape, tests and conventions. Then write
`.workmux/V-CLAIMS.md` at your worktree root (git-ignored; don't commit it):

## Claims
V1, V2, ...: in this format, with evidence left empty:
<claim format block>
Cover the required behaviours; edge cases the task implies; what must not
change (the task's non-goals and <the named project rules, or "the
project's documented rules this area touches">); and anything a user sees,
checked the way the user would see it.

## Ambiguities
A1, A2, ...: each place the task admits more than one reading, with the
readings.

Don't write code. Then stop; the build comes later.
```

### R2: reviewer, check the build

```
Review branch <branch> (base <base>), round <n>.
<strict: Your claims are fixed as written in <path>. You may add N claims,
but not drop or reword V claims.>
The builder's claims are in <path>.

- Work only in your own worktree. Check out the branch detached
  (`git checkout -f --detach <branch>`) and record `git rev-parse HEAD`.
- The builder's evidence is a pointer, not proof. Re-run every check.
- For a fix, show the check fails with the fix reverted and passes with it.
- <strict: For each V claim checked by a test, break the behaviour it covers
  and show the test fails, then revert. A test that still passes is an
  unverified claim.>
- Run the project's full test suite. A failure counts only if it doesn't
  also fail on the base.
- Then look beyond the claims and hunt for what the change broke. Report
  each problem as N1, N2, ... in the claim format, and say whether this
  change introduced it or it is already on the base (show it on the base).
- Change what you like while checking, but never commit or push.

Write `.workmux/VERDICTS-r<n>.md` at your worktree root:

## Commit
<the SHA you recorded>

## Verdicts
| ID | pairs with | verdict | one-line reason |
One row per V, B and N claim. Verdict: verified / failed / unverified
(no runnable check, or a test that passes with the behaviour broken) /
blocked / spec-ambiguous.

## Evidence
For each claim that isn't verified: the command, what you expected, what
you got.

## Suite
<command>: <N passed, M failed>
```

### F: worker, fix round

```
The reviewer found these problems. Fix them, update `.workmux/CLAIMS.md`,
commit, push if this work has a PR, and stop.

<only the failed and unverified claims, and the N claims this change
introduced, each with the reviewer's evidence>
```
