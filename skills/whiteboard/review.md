# Addressing a review of a whiteboard report

Part of the whiteboard skill (`SKILL.md`). Read this when a request says `address review R1 on the report in <folder>` or `answer my reply on comment C3 of review R1 …`.

The user can also review the change from the report's page: comments on changed lines (a file and line range, with the lines they saw) and on pins, each a **Change** (do this), a **Concern** (this may be wrong) or a **Nit** (minor). They arrive together as R1, R2…: `Use the whiteboard skill: address review R1 on the report in <folder>`, or `answer my reply on comment C3 of review R1 …` when the user answers one of your verdicts. Unlike a question, a review may lead to code changes, but only after every comment has a verdict.

```sh
screenshot-inbox review <folder> R1                                     # the review: each comment, its lines and conversation
screenshot-inbox review <folder> R1 --c 2 --status VERDICT --reply "..."  # your verdict on C2; the page shows it next to the comment
```

1. Read every comment before you touch anything. Read its lines at the revision the report shows, not only the quoted excerpt: old-file lines ("before this change") against `meta.merge_base` in `hunks.json`, new-file lines against `meta.head_sha` (`git show <sha>:<path>`); for uncommitted work, use the collected patch and the quoted excerpt. The same line number in the checkout may be other code, so read the checkout separately before you propose or make an edit. For a pin, read the pin in `spec.json`.
2. Give every comment a verdict, still without changing code:
   - `will-change`: you agree and will change it. Say what you will do, in a sentence.
   - `not-a-bug`: the code is right as it is. Give the evidence: a `file:line`, a test, or a command you ran and what it printed. A Concern often ends here.
   - `question`: you need the user's input to decide. Ask one specific question.
   `done` is refused while any comment still has no verdict.
3. Then make the changes, for the `will-change` comments only, and verify them as the repository's own checks do. Commit if the user's workflow commits; otherwise point at the lines.
4. Record each one: `--status done --reply "Done in <commit>: …"`, naming the commit or a `file:line`; the CLI refuses a done reply that names neither. Say what you changed in a sentence or two.
5. When the user replies on a comment (`answer my reply on comment C3 …`), run `review <folder> R1`, read that comment's conversation and record a verdict again the same way. A reply on a `not-a-bug` that disagrees gets a fresh look, not a repeat.

Don't re-run `collect` or `render` for a review: its comments belong to the report's commit, and remaking the report from a new commit moves them off the page.
