---
name: claims
description: Make worktree agents report checkable claims, and decide when their work is done from the verdicts on those claims. Use alongside the coordinator skill whenever you dispatch build, fix or review work to worktree agents, or when the user asks for claims or claims-first review. Not for work done in a single session.
---

# Claims

This skill adds to the `coordinator` skill, which still spawns, waits, sends
and cleans up. This one decides what goes into the prompts you write and when
a piece of work is done.

A claim is one observable thing that is now true, with a check someone else
can run. Workers end with claims, reviewers give each claim one verdict, and
you route by verdicts. A probe is a script a reviewer writes to check a claim.
Checks and probes are kept, so they can be run again once a batch has merged.

Never read the diff or the changed code, even though the coordinator skill
says to review output before merging: under this skill, the verdicts are that
review. Once you read the code you start judging it, and disputes get settled
by you instead of by evidence. If a verdict looks wrong, send it back to the
reviewer with your reason.

Never answer another agent's permission prompt, by keystroke or by script,
even though the coordinator skill says to capture a waiting dialog "before
answering it yourself": those prompts are the user's control over that agent.
If an agent stalls on one, tell the user which command it wants.

## Claim format

```
- id: B1
  claim: <one observable behaviour, one sentence>
  source: <the task line it comes from, or "extra" if beyond the task>
  check: <exact command, test id, or UI step, plus what to look at>
  evidence: <what running the check showed; for a fix, the same check failing on the base too>
```

IDs: B = the worker's. V = the reviewer's, written before it saw the build.
N = the reviewer's, found while reviewing. Each claim gets one verdict:

```
- verified: the check ran and shows the claim.
- failed: the check ran and shows otherwise.
- unverified: no runnable check, or a test that still passes with the behaviour broken.
- blocked: the check can't run here (credentials, hardware, a UI you can't drive).
- spec-ambiguous: the claim holds under one reading of the task and fails under another.
- pre-existing: an N claim that fails on the base too.
```

## Pick a level

Say which level you picked, in one line, when you dispatch.

- **Light (default).** The worker ends with claims (template W). Once its
  work is committed, a reviewer checks them (template Check).
- **Strict.** A reviewer also writes its own V claims before any build exists
  (template Pre), then checks the build (Check). Use it when the change
  alters a rule much other code relies on (pricing, ordering, persistence,
  concurrency, data repair), when it spans many files, or when the user
  asks: its V claims catch a fix proven only on the case it was tested on.
- **Not yet.** When the work is exploratory (a design, a UI variation, a
  prototype whose value is undecided), show the user the result first and
  spawn no reviewer until they say keep. Once they do, pick Light or Strict
  as usual.

## Dispatch

- Confirm `.workmux/` is git-ignored (`git check-ignore -q .workmux/x`), or
  add it to the repo's `.git/info/exclude`: the templates say it is, and an
  unignored claims file fails the clean-tree test at collection.
- Record the base SHA (`git rev-parse <base>`); Land needs it.
- Write the task into the worker's prompt as usual, then append template W.
- If the project records rules that must always hold (in CLAUDE.md or
  AGENTS.md, a doc, or property tests), name the ones this area touches in
  Pre, or in Check at the light level.
- If checks will read files that can change during the batch (a data
  directory, a cache, anything a user's job writes to), tell the user at
  dispatch that changing them mid-batch invalidates verdicts.
- Any agent can review; a different model or harness from the worker's reads
  more independently. Give the reviewer its own worktree (e.g.
  `review-<handle>`) on the same base, never forked from your session or the
  worker's. Strict: spawn it with Pre in the same turn as the worker. Light:
  spawn it without a prompt once the work is committed; Check comes after
  the steps under "Review and route".
- Right after spawning it, make `.workmux/tmp/` (scratch) in its worktree:
  writing outside the worktree can raise a permission prompt.
- Don't show the worker the reviewer's V claims. A worker that sees the test
  builds to the test.
- Don't let a quota stall the batch: run at most a few reviewers at once on
  one harness or account (3 is a sane default) and queue the rest. If one
  stops on a quota or usage error, tell the user and recommend moving that
  review to another agent, which starts from the saved claims, rather than
  waiting for the reset.

## Collect claims

When the worker is done, read `.workmux/CLAIMS.md` in its worktree. Send it
back if:

- a claim breaks a rule of W's Claims paragraph that you can test without the
  code: no runnable check, no base evidence for a fix, a check script kept
  outside the repo and `.workmux/checks/`;
- `git status --porcelain` there isn't empty (the reviewer sees only
  committed work);
- `## Not done` lists part of the task (or ask the user whether to land
  without it).

A choice between readings of the task that changes what gets built is the
user's. Look for one in the worker's `## Not done` and, at strict, in Pre's
`## Ambiguities` as soon as Pre finishes, while the worker builds. Ask in one
batch before the first review round and send the answer to both agents.

Copy the worker's claims to `.workmux/claims/<handle>.md` in your own
checkout, and again after each fix. At strict, add the reviewer's V claims
before the first review round: from then on they are fixed.

## Review and route

A round is one use of template Check; a fix (template F) answers the round
before it. Before each round:

1. Check that the worker's tree is clean and its claims passed collection.
2. Check out the worker's commit in the reviewer's worktree, which it may
   not be able to do itself:
   `git -C <reviewer worktree> checkout -f --detach <sha>`.
3. Copy the worker's `.workmux/checks/` (a fix can add a script) to the same
   path in the reviewer's worktree, so each check runs as written, and to
   `.workmux/claims/probes/<handle>/worker/` in your checkout.
4. Round 1 only: export the base there, because Check needs base runs. Make
   `.workmux/base/` in the reviewer's worktree, then
   `git -C <reviewer worktree> archive <base> <source directories> |
   tar -x -C <reviewer worktree>/.workmux/base`. Check has it print which
   copy loaded: a base run that quietly loads the branch's source shows a
   fix "passing" on the base.

Send Check. When the reviewer reports, send it back unless every V, B and N
claim has exactly one verdict and its `## Commit` equals
`git rev-parse <branch>`. Copy its verdicts into the claims file, and
`.workmux/probes/` from its worktree to `.workmux/claims/probes/<handle>/`.

Route by verdict:

- **failed / unverified** (including N claims this change introduced): send
  the worker template F with only those claims and the reviewer's evidence.
  If round 2 or a later one still has a failed or unverified claim, the F
  that follows carries its redesign line. When the worker is done, start the
  next round.
- **pre-existing:** doesn't block, unless a V or B claim fails on it: then
  the task covers it, and it goes to the worker with that claim. Otherwise
  log it where the project logs bugs, or report it. Later rounds don't
  re-check it.
- **failed V or B claim with source `extra`:** the reviewer's expectation,
  not the task's. Report it; it blocks only if the user says so. An N claim
  is never extra.
- **blocked:** the user decides whether to run it, accept it unchecked, or
  drop it. Never send it to the worker. Record an accepted one as `blocked
  (accepted: <the user's condition>)`, never as verified, and check the
  condition when you land.
- **spec-ambiguous**, or a worker's question that changes what gets built:
  the user decides. Don't answer it yourself, because the answer changes the
  task. Send their answer to both agents.

**Rounds converge, or stop.**

- Round 1 hunts the whole change. From round 2 on, the reviewer re-runs every
  claim but hunts only in what the fixes changed. Without that, each round
  digs deeper into code the last one already passed, and the rounds never
  end.
- **Round 3 is the last** without the user's say. If it still has failed or
  unverified claims, ask with concrete options: land the verified part and
  drop the rest, ask for a redesign, or allow N more rounds (say how many).
  Only an answer to that question approves more rounds; "keep going"
  doesn't, and approval for one more round covers only that round.

**Done** when every V and B claim is verified, blocked and accepted by the
user, or a failed `extra` claim you have reported, and no N claim this change
introduced is failed or unverified. Landing with one of those needs the
user's answer to a question that names it; reporting it afterwards isn't
enough. Report each piece of work in one line, e.g. "fix-parser: 9 of 9
claims verified, 1 old bug logged", plus any open decision.

## Land

Land it however the project and the user say. If that rebases the branch,
have the worker rebase first, as a step of its own
(`workmux send <handle> --skill rebase`): the coordinator skill's merge
rebases and merges in one go, which leaves no moment to check what the rebase
did to the reviewed patch. Then run
`git range-diff <base SHA from dispatch>..<reviewed sha> <base>..<branch>`.
If every line is marked `=`, land it. If not, don't judge the change
yourself: stage the new base for the reviewer and send it one more round,
outside the round cap, in which it re-runs every claim and hunts only in the
commits not marked `=`.

## After a batch merges

Once every piece of work in a batch has merged, spawn one fresh agent on the
updated base with this prompt. Skip it for a batch of one: a failure here
usually means two merged changes interact.

```
These claims come from separate pieces of work that have now all merged:
<the saved claims files>. Run every check on the current base, in this
worktree. Where a check names `.workmux/probes/...` or `.workmux/checks/...`,
use the saved copy under <your .workmux/claims>/probes/<handle>/ (for
`.workmux/checks/`, the `worker/` directory inside it). Where a probe has a
base mode, run the current source only. Give each claim one verdict
(verified / failed / blocked) with a one-line reason, except these, which
are logged and expected to fail again: mark them `known`: <IDs>. For each
failure, name the claims file it came from and say what the check showed.
Write the table to `.workmux/BATCH-RERUN.md`. Change nothing.
```

Treat a new failure as a bug against the piece of work that owns the claim.
Once the re-run shows none, delete the batch's claims files, except for each
finding you logged as a bug: keep its claim and what its probe needs to run
under `.workmux/claims/logged/` until that bug is fixed, and cite that path
in the bug entry as the reproduction.

## Templates

Fill in the `<...>` parts, except under the `##` headings of the verdicts
file, which are the reviewer's to fill. `<claim format>` and `<verdict list>`
are the two fenced blocks under "Claim format". Use absolute paths for files
in another worktree.

### W: worker footer

```
When done, commit your work and write `.workmux/CLAIMS.md` at your worktree
root (git-ignored; don't commit it).

## Claims
One entry per thing that is now true, IDs B1, B2, ..., in this format:
<claim format>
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

### Pre: reviewer, before the build (strict only)

```
You will review a change being built elsewhere. First, write the claims that
must be true if the task below is done. You haven't seen the build and must
not look for it: don't open other worktrees, branches or PRs, don't use
`workmux`, `tmux` or `gh` to look at other agents or PRs, and avoid commands
that list them (`git log --all`, `git branch -a`).

<the task, verbatim, as the worker got it>

Use `.workmux/tmp/` for scratch, never /tmp. Run no command that raises a
permission prompt; nobody will answer it.

Read the code to learn its shape, tests and conventions. Then write
`.workmux/V-CLAIMS.md` at your worktree root (git-ignored; don't commit it):

## Claims
V1, V2, ...: in this format, with evidence left empty:
<claim format>
Cover the required behaviours, across the cases the task implies, not only
its example; edge cases; what must not change (the task's non-goals and <the
named project rules, or "the project's documented rules this area
touches">); and anything a user sees, checked the way the user would see it.

## Ambiguities
A1, A2, ...: each place the task admits more than one reading that changes
what gets built, with the readings.

Don't write code. Then stop; the build comes later.
```

### Check: reviewer, checks the build

```
Review branch <branch> (base <base>), round <n>. Your worktree is already at
<sha>; don't check out anything.
<strict: "Your claims are fixed as written in <V claims file>. You may add N
claims, but not drop or reword V claims.">
The worker's claims are in <its claims file>. Scripts its checks run are in
`.workmux/checks/` in your worktree.
The task, verbatim as the worker got it: <task>
<light: "What must not change:" and the named project rules>
<decisions the user settled since dispatch, marked as settled: an ambiguity
one of them settles isn't spec-ambiguous>
The base source is in `.workmux/base`. Run base checks against that copy and
print which copy loaded (e.g. in Python, the module's `__file__`).
<round 2+: "Carry these forward as pre-existing without re-running: <IDs>.">
Use `.workmux/tmp/` for scratch, never /tmp. Run no command that raises a
permission prompt; nobody will answer it.

- Work only in your own worktree. Record `git rev-parse HEAD`.
- The worker's evidence is a pointer, not proof. Re-run every check.
- For a fix, show the check fails with the fix reverted and passes with it.
- <strict: "For each V claim checked by a test, break the behaviour it
  covers and show the test fails, then revert. A test that still passes is
  an unverified claim.">
- Run the project's full test suite. A failure counts only if it doesn't
  also fail on the base.
- Save every probe you write under `.workmux/probes/` in your worktree (not
  /tmp), so the checks outlive this review, and point each claim's check at
  it. If a probe reads files that can change while you work (a data
  directory, a cache), copy them into `.workmux/tmp/` first and record where
  they came from.
- Then hunt for what the change broke, <round 1: "anywhere it reaches" /
  round 2+: "only in what changed since round <n-1>
  (`git diff <previous sha>..HEAD`) and the behaviour those lines feed">.
  Report each problem as N1, N2, ... in the format of the worker's claims,
  and say whether this change introduced it or it is already on the base
  (show it on the base).
- Change what you like while checking, but never commit or push.

Write `.workmux/VERDICTS-r<n>.md` at your worktree root:

## Commit
<the SHA you recorded>

## Verdicts
| ID | pairs with | verdict | one-line reason |
One row per V, B and N claim. "Pairs with" names the other claims about the
same behaviour. Verdicts:
<verdict list>

## Evidence
For each claim that isn't verified: the command, what you expected, what
you got.

## Suite
<command>: <N passed, M failed>
```

### F: worker, fix round

```
The reviewer found these problems. Fix them, add a repo test for each one
your change introduced (from the reviewer's probe, if it has one), update
`.workmux/CLAIMS.md`, commit, push if this work has a PR, and stop.

<the redesign line, when "Review and route" calls for it:
"Patching each case hasn't converged. Before changing code, find the root
cause these failures share, and fix it with a design change rather than
another special case. Say in CLAIMS.md what the root cause was.">

<only the failed and unverified claims, and the N claims this change
introduced, each with the reviewer's evidence and the absolute path of its
probe>
```
