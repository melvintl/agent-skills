# Answering questions about a whiteboard report

Part of the whiteboard skill (`SKILL.md`). Read this when a request says `answer question Q2 on the report in <folder>` or `answer my follow-up on question Q2 …`.

The user can ask about a pin, the verdict, a chapter or the whole change from the report's page when the Screenshot Inbox serves it. You get `Use the whiteboard skill: answer question Q2 on the report in <folder>` (or `answer my follow-up on question Q2 …`), typed in by the inbox or pasted by the user. You are not writing a report now; don't re-run `collect` or `render`.

```sh
screenshot-inbox questions <folder>                      # every question, its context and conversation
screenshot-inbox questions <folder> --q 2 --reply "..."  # your answer; the page shows it under the question
```

1. Read the question, its `About` line (`pin:3`, `verdict`, `ch:<id>` or `report`) and the quoted context. The context is what the user saw when they asked: if `pin:3` in `spec.json` is now a different pin, answer about the context. For a follow-up, read the whole conversation.
2. Answer from evidence: the pin, chapter or verdict in `<folder>/spec.json`, the hunks it cites in `hunks.json`, and the code at the revision the report shows: old-file lines against `meta.merge_base` in `hunks.json`, new-file lines against `meta.head_sha` (`git show <sha>:<path>`); for uncommitted work, the collected patch and the quoted excerpt. The checkout the header names may have moved on: say so when your answer depends on what it holds now. Keep the report's rules: say what is observed, what is inferred and what is unknown; never present a guess as the author's intent. If you would need to run something to know, say so, or run it when it is cheap and read-only.
3. Reply in a few sentences of markdown; `code` names that match a symbol or file become links to the code on the page. Answer every question marked waiting.
4. Don't change code or the report because of a question. If the answer shows the report is wrong, or a change is needed, say so in the reply and leave the decision to the user. A review is different: see `review.md`.
