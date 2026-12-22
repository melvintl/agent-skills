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
you route by verdicts. The checks are kept, so they can be run again once a
batch has merged.

Never read the diff or the changed code, even though the coordinator skill
says to review output before merging: under this skill, the verdicts are that
review. Once you read the code you start judging it, and disputes get settled
by you instead of by evidence. If a verdict looks wrong, send it back to the
reviewer with your reason.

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

Verdicts: **verified**; **failed**; **unverified** (no runnable check, or a
test that still passes with the behaviour broken); **blocked** (the check
can't run here: credentials, hardware, a UI the reviewer can't drive);
**spec-ambiguous**; **pre-existing** (an N claim that fails on the base too).

## Pick a level

Say which level you picked, in one line, when you dispatch.

- **Light (default).** The worker ends with claims (template W). A reviewer,
  if you use one, starts once the work is committed (R2, with no V claims).
- **Strict.** Also start a reviewer at dispatch time that writes its own
  claims before any build exists (R1), then checks the build (R2). Use it when
  the change alters a rule much other code relies on (pricing, ordering,
  persistence, concurrency, data repair), when it spans many files, or when
  the user asks. Overkill for a small, contained fix. In practice this is
  where the reviewer's claims catch what the builder's miss: a fix proven on
  the one case it was tested on.

## Reviewers

Any agent can review. A different model or harness from the builder's gives
a more independent read.

- **Know what its sandbox allows** when you spawn it, and adapt:
  - Writing outside its worktree (`mktemp -d /tmp/...`) raises a prompt:
    when you spawn it, before R1 (or the first R2 at the light level), make
    `.workmux/tmp/` (scratch) in its worktree.
  - It can't check out commits in its worktree: you do it before each round,
    `git -C <reviewer worktree> checkout -f --detach <sha>`, and name the SHA
    in R2.
  - It can't check out the base either, yet R2 needs the base to show a fix
    failing without it. Before the first R2, export the base source into its
    worktree: make `.workmux/base/` there, then
    `git -C <reviewer worktree> archive <base> <source dirs> | tar -x -C
    <reviewer worktree>/.workmux/base`. Tell it to put `.workmux/base`
    first on the import path for a base run and print which copy loaded: a
    base run that quietly loads the branch's source shows a fix "passing"
    on the base.
  - It can't run code: it writes each check as a script in its worktree, and
    you run them from there and send it the output. Read such a script only
    for safety (what it writes or deletes), never to judge the claim.
  - A test that fails only inside its sandbox fails on the base too, so the
    base comparison in R2 already discounts it.
- **Never answer another agent's permission prompt,** by keystroke or by
  script: those prompts are the user's control over that agent. Write
  prompts that need no command that raises one (stage what it needs, as
  above). If one stalls on a prompt anyway, tell the user which command it
  wants and let them decide.
- **Independence is by instruction.** A reviewer that can read the builder's
  worktree, or run `workmux`, `tmux` or `gh`, could look at the build early.
  R1 tells it not to.
- **Don't let a quota stall the batch.** Run at most a few reviewers at once
  on one harness or account (3 is a sane default) and queue the rest. If a
  reviewer stops on a quota or usage error, tell the user and recommend moving
  that review to another agent, which starts from the saved claims, rather
  than waiting for the reset.

## Dispatch

- Write the task into the worker's prompt as usual, then append template W.
- If the project records rules that must always hold (in CLAUDE.md or
  AGENTS.md, a doc, or property tests), name the ones this area touches in R1,
  or in R2 at the light level.
- If checks will read files that can change during the batch (a data
  directory, a cache, anything a user's job writes to), tell the user at
  dispatch that changing them mid-batch invalidates verdicts.
- Strict: spawn the reviewer with R1 in the same turn as the worker, in its own
  worktree (e.g. `review-<handle>`) on the same base. Never fork it from your
  session or the worker's.
- Don't show the worker the reviewer's V claims. A worker that sees the test
  builds to the test.

## Collect claims

When the worker is done, read `.workmux/CLAIMS.md` in its worktree. Send it
back if:

- a claim is activity, or has no check someone else can run;
- a claim says more than its check shows (a general claim checked on one
  case);
- a fix claim has no evidence that its check failed on the base;
- a check runs a script kept outside the repo and the worktree's
  `.workmux/checks/` (a session scratch dir, /tmp): the reviewer may not be
  able to read it, and the batch re-run won't find it;
- `git status --porcelain` in its worktree isn't empty (the reviewer checks
  out the branch, so it can't see uncommitted work).

Copy the worker's claims, and at the strict level the reviewer's V claims, to
`.workmux/claims/<handle>.md` in your own checkout (confirm it's ignored with
`git check-ignore -q .workmux/x`), and its `.workmux/checks/` to
`.workmux/claims/probes/<handle>/builder/`. Copy R1's output before you send
R2: from then on the V claims are fixed. The reviewer may add N claims but not
drop or reword V claims.

## Review and route

Send the reviewer R2. When it reports, check that every V, B and N claim has
exactly one verdict and that its `## Commit` equals `git rev-parse <branch>`.
If not, send it back. Copy its verdicts into the claims file, and its probes
from `<reviewer worktree>/.workmux/probes/` to `.workmux/claims/probes/<handle>/`.

Route by verdict:

- **failed / unverified** (including N claims this change introduced): send
  the worker template F with only those claims and the reviewer's evidence.
  Copy only the probe files their checks use into the worker's worktree
  (`.workmux/fix-r<n>/`) and point F there, not at the whole probes
  directory: the rest check V claims the worker mustn't build to. When it's
  done, start the next round.
- **pre-existing:** doesn't block. Log it where the project logs bugs, or
  report it. Later rounds don't re-check it.
- **failed V or B claim with source "extra":** the reviewer's expectation,
  not the task's. Report it; it blocks only if the user says so. This never
  covers an N claim this change introduced, whatever its source says: a
  regression (slower, a broken edge case) goes to the worker, or past the
  round cap to the user.
- **blocked:** the user decides whether to run it, accept it unchecked, or
  drop it. Never send it to the worker. Record an accepted one as `blocked
  (accepted: <the user's condition>)`, never as verified, and never tell a
  reviewer to mark it verified. Check the condition (e.g. CI green) when you
  land.
- **spec-ambiguous:** the user decides. Don't answer it yourself, because the
  answer changes the task. Send their answer to both agents.

**Rounds converge, or stop.**

- Round 1 hunts the whole change. From round 2 on, the reviewer re-runs every
  claim but hunts only in what the fix rounds changed. Without that, each
  round digs deeper into code the last one already passed, and the rounds
  never end. What this misses is the batch re-run's job.
- **Ask for a redesign, not another patch,** when the same behaviour fails in
  two rounds, even under a new claim ID (an N claim in the area a claim
  failed in last round counts), or a fix round breaks the behaviour it was
  fixing: send template F with its redesign line.
- **Review round 3 is the last** without the user's say. If it still has
  failed or unverified claims, ask with concrete options: land the verified
  part and drop the rest, ask for a redesign, or allow N more rounds (say how
  many). Only an answer to that question approves more rounds; "keep going"
  doesn't, and approval for one more round covers only that round.

**Done** when every V and B claim is verified (or blocked and accepted by the
user) and no failed N claim is left, whatever its source. Landing with one
needs the user's answer to a question that names it; reporting it afterwards
isn't enough. Report each piece of work in one line, e.g. "fix-parser: 9 of 9
claims verified, 1 old bug logged", plus any open decision.

## Land

Land it however the project and the user say. If the branch is rebased after
its last review, compare the patch with what was reviewed
(`git range-diff <old-base>..<reviewed-sha> <new-base>..<branch>`):

- unchanged: land it;
- changed (a conflict, a moved hunk that now does something else): send the
  reviewer those hunks for one focused round, in which it re-runs every claim.

## After a batch merges

Once the pieces of work in a batch have all merged, spawn one fresh agent on
the updated base with every saved claims file and its probes:

```
These claims come from separate pieces of work that have now all merged.
Their probes are in <path>/probes/. Run every check on the current base, in
this worktree. Give each claim one verdict (verified / failed / blocked) with
a one-line reason. For each failure, name the claims file it came from and say
what the check showed. Change nothing.
```

A failure here usually means two merged changes interact. Treat it as a new
bug against the piece of work that owns the claim. Once the re-run shows no
new failure, delete the batch's claims files, except for each finding you
logged as a bug: keep its claim and probe under `.workmux/claims/logged/`
until that bug is fixed, and give them to whoever fixes it as the
reproduction.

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
Claim observable behaviour, not activity, and claim only what the check
shows: a claim about a whole class of cases needs a check that covers the
class, not one example. Give every claim a check someone else can run, and
keep any script a check runs in the repo or under `.workmux/checks/` in your
worktree, never in /tmp or a session scratch dir. For a fix, the evidence
includes the check failing on the base. Mark anything beyond the task
`source: extra`.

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
not look for it: don't open other worktrees, branches or PRs, don't use
`workmux`, `tmux` or `gh` to look at other agents or PRs, and avoid commands
that list them (`git log --all`, `git branch -a`).

<the task, verbatim, as the worker got it>

<if it's sandboxed: "Use `.workmux/tmp/` for scratch. Run no command that
raises a permission prompt; nobody will answer it.">

Read the code to learn its shape, tests and conventions. Then write
`.workmux/V-CLAIMS.md` at your worktree root (git-ignored; don't commit it):

## Claims
V1, V2, ...: in this format, with evidence left empty:
<claim format block>
Cover the required behaviours, across the cases the task implies, not only
its example; edge cases; what must not change (the task's non-goals and <the
named project rules, or "the project's documented rules this area
touches">); and anything a user sees, checked the way the user would see it.

## Ambiguities
A1, A2, ...: each place the task admits more than one reading, with the
readings.

Don't write code. Then stop; the build comes later.
```

### R2: reviewer, check the build

```
Review branch <branch> (base <base>), round <n>.
<If you check out for it: "Your worktree is already at <sha>.">
<strict: Your claims are fixed as written in <path>. You may add N claims,
but not drop or reword V claims.>
The builder's claims are in <path>.
<light: "The task, verbatim as the builder got it:" and the task.>
<decisions the user settled since dispatch, marked as settled: an
ambiguity one of them settles isn't spec-ambiguous.>
<if you staged the base: "The base source is in `.workmux/base`. For a base
run, put it first on the import path and print which copy loaded. Use
`.workmux/tmp/` for scratch. Run no command that raises a permission prompt;
nobody will answer it.">
<round 2+: Pre-existing findings already logged, don't re-check: <IDs>.>

- Work only in your own worktree. <Else: "Check out the branch detached
  (`git checkout -f --detach <branch>`).> Record `git rev-parse HEAD`.
- The builder's evidence is a pointer, not proof. Re-run every check.
- For a fix, show the check fails with the fix reverted and passes with it.
- <strict: For each V claim checked by a test, break the behaviour it covers
  and show the test fails, then revert. A test that still passes is an
  unverified claim.>
- Run the project's full test suite. A failure counts only if it doesn't
  also fail on the base.
- Save every probe you write under `.workmux/probes/` in your worktree (not
  /tmp), so the checks outlive this review, one file per claim where you
  can, and point each claim's check at it. If a probe reads files that can
  change while you work (a data directory, a cache), copy them into a temp
  dir first and record where they came from.
- Then hunt for what the change broke, <round 1: "anywhere it reaches" /
  round 2+: "only in what changed since round <n-1>
  (`git diff <previous sha>..HEAD`) and the behaviour those lines feed">.
  Report each problem as N1, N2, ... in the claim format, and say whether
  this change introduced it or it is already on the base (show it on the
  base).
- Change what you like while checking, but never commit or push.

Write `.workmux/VERDICTS-r<n>.md` at your worktree root:

## Commit
<the SHA you recorded>

## Verdicts
| ID | pairs with | verdict | one-line reason |
One row per V, B and N claim. Verdict: verified / failed / unverified /
blocked / spec-ambiguous / pre-existing (N only: fails on the base too).

## Evidence
For each claim that isn't verified: the command, what you expected, what
you got.

## Suite
<command>: <N passed, M failed>
```

### F: worker, fix round

```
The reviewer found these problems. Fix them, add a repo test for each one
your change introduced (from the reviewer's probe in `.workmux/fix-r<n>/`,
if it has one), update `.workmux/CLAIMS.md`, commit, push if this work has a
PR, and stop.

<redesign, when the same behaviour failed twice or the fix broke what it
fixed:
"Patching each case hasn't converged. Before changing code, find the root
cause these failures share, and fix it with a design change rather than
another special case. Say in CLAIMS.md what the root cause was.">

<only the failed and unverified claims, and the N claims this change
introduced, each with the reviewer's evidence>
```
