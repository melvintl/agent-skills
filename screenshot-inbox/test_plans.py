"""Tests for inboxapp/plans.py: a plan's versions and decisions, its picture
from the whiteboard block, the plan command, the review page's routes and
the plan-mode hook."""

import http.client
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import screenshot_inbox as si  # noqa: E402
from test_screenshot_inbox import SCRIPT, git, png  # noqa: E402


PLAN = """# Prune old reports

Reports pile up.

## Approach

1. Add a `--reports` flag.
2. Delete the report folder and its questions.

## Open questions

- Should the tab list archived reports?
"""


class PlanStoreTest(unittest.TestCase):
    """Plans: versions per file or session, the user's decisions, the guard."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.plans = si.Plans(self.tmp / "data")
        self.top = self.tmp / "repo"
        (self.top / "plans").mkdir(parents=True)
        self.ctx = {"project": "repo", "worktree": "feat", "branch": "feat", "toplevel": str(self.top)}
        self.src = {"kind": "file", "path": str(self.top / "plans" / "prune.md"), "name": "plans/prune.md"}

    def publish(self, text=PLAN, **kw):
        return self.plans.publish(text, kw.pop("source", self.src), kw.pop("context", self.ctx), **kw)

    def test_the_same_file_gets_versions_and_another_file_a_new_plan(self):
        folder, plan = self.publish(agent="claude", gate=True)
        self.assertEqual((folder.name, plan["title"], len(plan["versions"]), plan["gate"]), ("P1", "Prune old reports", 1, True))
        self.assertEqual((folder / "v1.md").read_text(), PLAN)
        with self.assertRaisesRegex(si.UserError, "P1 v1 already has this text"):
            self.publish()
        folder2, plan = self.publish(PLAN + "\n- Keep reports with waiting questions?\n")
        self.assertEqual((folder2, len(plan["versions"]), plan["gate"]), (folder, 2, True))
        other = {**self.src, "path": str(self.top / "plans" / "other.md"), "name": "plans/other.md"}
        self.assertEqual(self.publish("Just text", source=other)[0].name, "P2")
        self.assertEqual(self.plans.read(self.plans.dir / "P2")["title"], "plans/other.md")
        # The same path in another checkout is another plan.
        self.assertEqual(self.publish(PLAN, context={**self.ctx, "toplevel": "/elsewhere"})[0].name, "P3")
        # Numbers continue after a delete.
        shutil.rmtree(self.plans.dir / "P3")
        self.assertEqual(self.publish("x", source={**self.src, "path": "/x.md"})[0].name, "P4")
        with self.assertRaisesRegex(si.UserError, "empty"):
            self.publish("  \n")
        with self.assertRaisesRegex(si.UserError, "larger than"):
            self.publish("x" * (si.MAX_PLAN + 1), source={**self.src, "path": "/big.md"})

    def test_messages_and_plan_mode_sessions(self):
        msg = {"kind": "message", "path": "", "name": "message"}
        self.assertEqual(self.publish("# A\n", source=msg)[0].name, "P1")
        self.assertEqual(self.publish("# B\n", source=msg)[0].name, "P2")
        self.assertEqual(self.publish("# A v2\n", source=msg, label="P1")[1]["versions"][-1]["v"], 2)
        pm = {"kind": "plan-mode", "path": "", "name": "ExitPlanMode"}
        self.assertEqual(self.publish("# C\n", source=pm, session="s1")[0].name, "P3")
        self.assertEqual(self.publish("# C2\n", source=pm, session="s1")[0].name, "P3")
        self.assertEqual(self.publish("# D\n", source=pm, session="s2")[0].name, "P4")
        with self.assertRaisesRegex(si.UserError, "no plan P9"):
            self.publish("# E\n", source=msg, label="P9")

    def test_decisions_numbered_notes_and_status(self):
        folder, plan = self.publish()
        self.assertEqual(si.plan_status(plan), "waiting")
        with self.assertRaisesRegex(si.UserError, "add a note"):
            self.plans.decide(folder, 1, "changes", [])
        for bad, why in [([{"kind": "shout", "quote": "x", "text": "y"}], "kind must be"),
                         ([{"kind": "comment", "quote": "", "text": "y"}], "needs the text"),
                         ([{"kind": "comment", "quote": "x", "text": " "}], "empty"),
                         ("notes", "at most")]:
            with self.assertRaisesRegex(si.UserError, why):
                self.plans.decide(folder, 1, "changes", bad)
        review = self.plans.decide(folder, 1, "changes", [
            {"kind": "comment", "quote": "Delete the report  folder", "text": "Archive it instead."},
            {"kind": "remove", "quote": "Add a --reports flag."},
            {"kind": "answer", "quote": "Should the tab list archived reports?", "text": "No."},
            {"kind": "general", "text": "Keep it small."},
        ])
        self.assertEqual([n["n"] for n in review["notes"]], [1, 2, 3, 4])
        self.assertEqual(review["notes"][0]["quote"], "Delete the report folder")
        with self.assertRaisesRegex(si.UserError, "decided already"):
            self.plans.decide(folder, 1, "approved", [])
        plan = self.plans.read(folder)
        self.assertEqual(si.plan_status(plan), "changes")
        _, plan = self.publish(PLAN.replace("Delete", "Archive"))
        self.assertEqual(si.plan_status(plan), "waiting")
        with self.assertRaisesRegex(si.UserError, "newer version, v2"):
            self.plans.decide(folder, 1, "approved", [])
        self.plans.decide(folder, 2, "approved", [])
        summary = self.plans.summary(folder, self.plans.read(folder))
        self.assertEqual((summary["status"], summary["v"], summary["decisions"], summary["notes_before"]), ("approved", 2, ["changes", "approved"], 4))
        self.assertEqual((summary["source"], summary["source_name"], summary["url"], summary["excerpt"]), ("file", "plans/prune.md", "/plan/P1", "Reports pile up."))

    def test_markdown_tells_the_agent_what_to_do(self):
        folder, plan = self.publish(gate=True)
        md = si.plan_markdown(folder, plan)
        self.assertIn("# Plan P1: Prune old reports", md)
        self.assertIn("Source: file plans/prune.md · checkout " + str(self.top) + " (repo › feat)", md)
        self.assertIn("edits in the checkout are held", md)
        self.assertIn("Wait for the user's review", md)
        self.plans.decide(folder, 1, "changes", [{"kind": "comment", "quote": "Delete the report folder", "text": "Archive it.\nNever rm."},
                                                  {"kind": "general", "text": "Small."}])
        plan = self.plans.read(folder)
        md = si.plan_markdown(folder, plan, here=self.tmp)
        self.assertIn("## Changes requested on v1", md)
        self.assertIn("1. Comment on “Delete the report folder”\n   > Archive it.\n   > Never rm.\n2. On the whole plan\n   > Small.", md)
        self.assertIn(f"publish it again with `screenshot-inbox plan {self.src['path']}`", md)
        self.assertIn("Heads up: this plan belongs to", md)
        self.assertEqual(si.plan_prompt(plan, folder, "changes"), f"Use the inbox-plan skill and address the notes on plan P1 ({folder})")
        self.publish(PLAN + "\nmore\n")
        self.plans.decide(folder, 2, "approved", [{"kind": "general", "text": "Mind the tests."}])
        plan = self.plans.read(folder)
        md = si.plan_markdown(folder, plan)
        self.assertIn("## Approved on v2", md)
        self.assertIn("Earlier: v1 changes requested (2 notes)", md)
        self.assertIn("take the notes above into account", md)
        self.assertEqual(si.plan_prompt(plan, folder, "approved"), f"Use the inbox-plan skill: plan P1 v2 is approved ({folder}). Go ahead. Read my notes on it first.")

    def test_resolving_a_plan(self):
        f1, _ = self.publish()
        f2, _ = self.publish("# Other\n", context={**self.ctx, "toplevel": "/elsewhere"})
        self.assertEqual(self.plans.folder("P1"), f1)
        self.assertEqual(self.plans.folder("p2"), f2)
        self.assertEqual(self.plans.folder("1"), f1)
        self.assertEqual(self.plans.folder(str(f1)), f1)
        self.assertEqual(self.plans.folder("latest"), f2)
        self.assertEqual(self.plans.folder("latest", here=self.top), f1)
        with self.assertRaisesRegex(si.UserError, r"no plan P7 \(current: P1, P2\)"):
            self.plans.folder("P7")

    def test_the_guard_holds_edits_in_the_checkout_until_approval(self):
        git(self.top, "init", "-q", "-b", "main")
        def guard(path, cwd=None):
            return si.plan_guard({"tool_name": "Edit", "cwd": str(cwd or self.top), "tool_input": {"file_path": str(path)}}, self.plans)
        folder, _ = self.publish()
        self.assertIsNone(guard(self.top / "app.py"))  # no gate
        self.plans.update(folder, gate=True)
        reason = guard(self.top / "app.py")
        self.assertIn("Plan P1 (Prune old reports) is waiting for the user's review", reason)
        self.assertIn("screenshot-inbox plan P1 --release", reason)
        self.assertIsNotNone(guard("app.py"))  # relative to cwd
        self.assertIsNone(guard(self.top / "plans" / "prune.md"))  # the plan file itself
        self.assertIsNone(guard(self.tmp / "scratch.txt"))  # outside the checkout
        other = self.tmp / "other"
        other.mkdir()
        git(other, "init", "-q", "-b", "main")
        self.assertIsNone(guard(other / "x.py", cwd=other))  # another checkout
        self.plans.decide(folder, 1, "changes", [{"kind": "general", "text": "x"}])
        self.assertIn("not approved yet (changes requested)", guard(self.top / "app.py"))
        self.publish(PLAN + "\n")
        self.plans.decide(folder, 2, "approved", [])
        self.assertIsNone(guard(self.top / "app.py"))

    def test_clear_archives_every_plan_and_numbers_keep_counting(self):
        f1, _ = self.publish()
        self.publish("# Other\n", source={**self.src, "path": "/other.md"})
        self.plans.decide(f1, 1, "approved", [])
        (self.plans.dir / ".next").unlink()  # still counts on from the plans it moves
        self.assertEqual(self.plans.clear(), (2, 3))
        self.assertEqual(self.plans.names(), [])
        [moved] = list(self.plans.archive.glob("*/plans"))
        self.assertEqual(sorted(p.name for p in moved.iterdir()), ["P1", "P2"])
        self.assertTrue((moved / "P1" / "v1.md").is_file())
        self.assertEqual(self.publish()[0].name, "P3")
        self.assertEqual(self.plans.clear(), (1, 4))
        self.assertEqual(si.Plans(self.tmp / "empty").clear(), (0, 1))

    def test_prune_deletes_only_approved_plans_unchanged_for_long(self):
        old = "2020-01-01T00:00:00.000Z"
        approved_old, _ = self.publish("# A\n", source={**self.src, "path": "/a.md"})
        approved_new, _ = self.publish("# B\n", source={**self.src, "path": "/b.md"})
        waiting_old, _ = self.publish("# C\n", source={**self.src, "path": "/c.md"})
        changes_old, _ = self.publish("# D\n", source={**self.src, "path": "/d.md"})
        for f in (approved_old, approved_new):
            self.plans.decide(f, 1, "approved", [])
        self.plans.decide(changes_old, 1, "changes", [{"kind": "general", "text": "x"}])
        for f in (approved_old, waiting_old, changes_old):
            self.plans.update(f, updated_at=old)
        self.assertEqual([i["label"] for i in self.plans.prune(86400, dry_run=True)], ["P1"])
        self.assertTrue(approved_old.exists())
        self.assertEqual([i["label"] for i in self.plans.prune(86400)], ["P1"])
        self.assertEqual(self.plans.names(), ["P2", "P3", "P4"])

    def test_a_hook_waits_only_while_its_process_lives(self):
        folder, _ = self.publish()
        plan = self.plans.update(folder, hook={"pid": os.getpid(), "v": 1})
        self.assertTrue(si.plan_hook_waiting(plan))
        self.assertFalse(si.plan_hook_waiting({**plan, "hook": {"pid": 2 ** 22 + 12345, "v": 1}}))
        self.assertFalse(si.plan_hook_waiting({**plan, "hook": {"pid": os.getpid(), "v": 2}}))


def picture(**over):
    """A plan's whiteboard spec: Today and After, two steps."""
    spec = {
        "goal": "Prune old reports on a timer; nothing else changes.",
        "architecture": {
            "before": {"mermaid": 'flowchart TD\n  A["Inbox"] --> B["Reports"]'},
            "after": {
                "mermaid": 'flowchart TD\n  A["Inbox"]:::changed --> P["Pruner"]:::added\n  P -->|"older than 7 days"| B["Reports"]',
                "notes": {"Pruner": "Runs at start-up."},
                "code": {"Pruner": "+app/prune.py::prune"},
                "pins": [
                    {"id": "keep", "node": "Pruner", "kind": "risk", "level": "high", "top": True, "label": "Deletes a report still open", "text": "Skip reports with waiting questions."},
                    {"id": "days", "node": "P", "kind": "question", "ask": 1, "label": "How old?", "options": ["7 days", "30 days"]},
                ],
            },
        },
        "files": [{"path": "app/main.py", "symbols": {"start": "changed"}}],
        "steps": [
            {"id": "prune", "section": "1. Prune", "title": "A pruner", "touches": ["+app/prune.py::prune", "app/main.py::start"]},
            {"id": "docs", "section": "2. Docs", "title": "Docs say so", "touches": ["README.md", "app/main.py"]},
        ],
    }
    spec.update(over)
    return spec


PLAN_WITH_STEPS = "# Prune old reports\n\n## Steps\n\n### 1. Prune\n\nA pruner.\n\n### 2. Docs\n\nSay so.\n\n## Open questions\n\n- How old is old?\n"


def with_block(spec, body=PLAN_WITH_STEPS):
    return body + "\n```whiteboard\n" + (spec if isinstance(spec, str) else json.dumps(spec)) + "\n```\n"


class PlanPictureTest(unittest.TestCase):
    """The ```whiteboard block: parsing, warnings, the checks, footprint, diff."""

    def test_the_block_is_split_off_and_parsed(self):
        body, src = si.plan_split(with_block(picture()))
        self.assertEqual(body, PLAN_WITH_STEPS)
        self.assertEqual(json.loads(src)["goal"], picture()["goal"])
        self.assertEqual(si.plan_split(PLAN), (PLAN, None))
        self.assertEqual(si.plan_spec(PLAN), (None, []))
        spec, warnings = si.plan_spec(with_block(picture()))
        self.assertEqual((spec["goal"], warnings), (picture()["goal"], []))
        # Two blocks: the last one is drawn, and the page says so.
        two = with_block({"x": 1}) + "\n```whiteboard\n" + json.dumps(picture()) + "\n```\n"
        spec, warnings = si.plan_spec(two)
        self.assertEqual(spec["goal"], picture()["goal"])
        self.assertIn("more than one whiteboard block", warnings[0])

    def test_a_broken_block_is_a_warning_never_an_error(self):
        for text, why in [(with_block("{not json"), "not valid JSON"), (with_block("[1]"), "must be a JSON object"),
                          (with_block({"goal": "x"}), "no architecture.after"),
                          (with_block({"architecture": {"after": {"mermaid": " "}}}), "no architecture.after")]:
            spec, warnings = si.plan_spec(text)
            self.assertIsNone(spec)
            self.assertIn(why, warnings[0])
            self.assertIn("text only", warnings[0])

    def test_warnings_name_what_is_wrong(self):
        spec = picture()
        after = spec["architecture"]["after"]
        after["pins"] += [{"id": "keep", "node": "Nowhere", "kind": "worry", "label": "Odd"},
                          {"id": "q2", "node": "Inbox", "kind": "question", "ask": 4, "label": "Which?"}]
        after["notes"]["Ghost"] = "no such node"
        spec["steps"][1]["section"] = "9. Missing"
        spec["files"].append({"path": "x.py", "change": "moved"})
        _, warnings = si.plan_spec(with_block(spec))
        text = "\n".join(warnings)
        for part in ["pin “Odd” is on “Nowhere”, which is not a node", "pin “Odd” has kind 'worry'", "two pins have the id 'keep'",
                     "question “Which?” has ask 4, but the plan lists 1 open question", "notes for “Ghost”",
                     "section “9. Missing” is not a heading", "x.py has change 'moved'"]:
            self.assertIn(part, text)
        # A pin may name its node by label or by id ("P" above); both are fine.
        self.assertNotIn("How old?", text)

    def test_question_options_and_the_recommended_one(self):
        spec = picture()
        q = spec["architecture"]["after"]["pins"][1]
        # Options are text or {label, description}; recommended names one by label.
        q["options"] = ["7 days", {"label": "30  Days", "description": "Keeps a month of reports."}]
        q["recommended"] = "30 days"
        self.assertEqual(si.plan_spec(with_block(spec))[1], [])
        q["options"].append({"description": "no label"})
        q["recommended"] = "90 days"
        text = "\n".join(si.plan_spec(with_block(spec))[1])
        self.assertIn("question “How old?” has an option that is neither text nor an object with a label", text)
        self.assertIn("question “How old?” recommends “90 days”, which is not one of its options", text)

    def test_what_agents_write_without_being_told(self):
        # A step listing pins drawn on a diagram by id, and + on a files path:
        # both read naturally, so both are accepted.
        spec = picture(files=[{"path": "+app/prune.py"}])
        spec["steps"][0]["pins"] = ["keep", "days"]
        spec["steps"][1]["pins"] = ["nope"]
        _, warnings = si.plan_spec(with_block(spec))
        self.assertEqual(warnings, ["step:docs: lists pin 'nope', which no diagram or step defines"])
        self.assertEqual(si.plan_targets(spec)["app/prune.py"]["change"], "added")

    def test_mermaid_nodes(self):
        flow = 'flowchart LR\n  A["Check it"] --> B{"OK?"}\n  B -->|yes| C(Run)\n  B -- no --> D\n  D --> E[(Store)]:::added\n  classDef x fill:#fff\n  %% a comment\n'
        self.assertEqual(si.mermaid_nodes(flow), {"A": "Check it", "B": "OK?", "C": "Run", "E": "Store", "D": "D"})
        state = 'stateDiagram-v2\n  [*] --> Waiting\n  Waiting --> Done: approve\n  state "Changes asked" as Changes\n  Waiting --> Changes'
        self.assertEqual(si.mermaid_nodes(state), {"Changes": "Changes asked", "Waiting": "Waiting", "Done": "Done"})
        seq = "sequenceDiagram\n  participant S as Inbox server\n  actor U\n  S->>U: hi"
        self.assertEqual(si.mermaid_nodes(seq), {"S": "Inbox server", "U": "U"})

    def test_checks_against_the_checkout(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        top = Path(tmp.name)
        (top / "app").mkdir()
        (top / "app" / "main.py").write_text("PAGE = 1\n\n\ndef start(store, deliver=None):\n    pass\n")
        (top / "README.md").write_text("x\n")
        git(top, "init", "-q", "-b", "main")
        git(top, "add", ".")
        spec = picture(files=[{"path": "app/main.py", "symbols": {"start": "changed", "PAGE": "changed", "deliver": "added", "gone": "changed"}},
                              {"path": "README.md", "change": "added"}, {"path": "lib/x.py", "change": "changed"}])
        warnings, lines = si.plan_spec_checks(spec, top)
        self.assertEqual(lines, {"app/main.py::PAGE": 1, "app/main.py::start": 4})
        text = "\n".join(warnings)
        self.assertIn("README.md is marked new, but it already exists", text)
        self.assertIn("lib/x.py does not exist", text)
        self.assertIn("gone is not defined in app/main.py", text)
        # `deliver` only appears as a parameter, so a new `deliver` is fine.
        self.assertNotIn("deliver", text)
        # The plan's own new file (+app/prune.py) is not there yet, which is right.
        self.assertNotIn("prune", text)
        # Outside git: the symbols are not checked, and the page says so.
        plain = tempfile.TemporaryDirectory()
        self.addCleanup(plain.cleanup)
        (Path(plain.name) / "app").mkdir()
        (Path(plain.name) / "app" / "main.py").write_text("def start(): pass\n")
        warnings, _ = si.plan_spec_checks(picture(), Path(plain.name))
        self.assertIn("symbols: not checked", "\n".join(warnings))

    def test_footprint_counts_the_steps_that_touch_each_file(self):
        rows = si.plan_footprint(picture())
        self.assertEqual([(r["path"], r["steps"], r["change"], r["role"]) for r in rows], [
            ("app/main.py", 2, "changed", "logic"), ("README.md", 1, "changed", "docs"), ("app/prune.py", 1, "added", "logic")])
        spec = picture(steps=[{"id": "t", "touches": ["tests/test_prune.py", "app/main.py", "app/main.py::start"]}])
        rows = {r["path"]: r for r in si.plan_footprint(spec)}
        self.assertEqual(rows["app/main.py"]["steps"], 1)  # one step, however often it names the file
        self.assertEqual(rows["tests/test_prune.py"]["role"], "tests")
        self.assertEqual(rows["app/prune.py"]["steps"], 0)  # named only on a node, in no step

    def test_the_diff_between_versions(self):
        old, new = picture(), json.loads(json.dumps(picture()))
        a = new["architecture"]["after"]
        a["mermaid"] = ('flowchart TD\n  A["Inbox"]:::changed --> P["Report pruner"]:::added\n'
                        '  P --> B["Reports"]\n  P --> L["Log"]:::added')
        a["notes"] = {"Report pruner": "Runs every hour."}
        q = a["pins"][1]
        q.update(kind="decision", basis="documented", label="30 days")
        a["pins"][0]["level"] = "medium"
        a["pins"].append({"id": "log", "node": "Log", "kind": "risk", "level": "low", "label": "Log grows"})
        new["architecture"]["before"]["mermaid"] = 'flowchart TD\n  A["Inbox"] --> B["Reports"]'
        d = si.plan_spec_diff(old, new)
        after = d["diagrams"]["after"]
        self.assertEqual(after["added"], ["Log"])
        self.assertEqual(after["removed"], [])
        self.assertEqual(after["renamed"], {"Report pruner": "Pruner"})  # same id P, new label
        self.assertIn("Report pruner", after["changed"])
        self.assertFalse(d["diagrams"]["before"]["redrawn"])
        self.assertEqual(d["pins"], {"days": "answered", "keep": "high → medium", "log": "new"})
        a["mermaid"] = 'flowchart TD\n  A["Inbox"] --> B["Reports"]'
        self.assertEqual(si.plan_spec_diff(old, new)["diagrams"]["after"]["removed"], [{"id": "P", "label": "Pruner"}])
        self.assertEqual(si.plan_spec_diff(None, new), {"diagrams": {}, "pins": {}})


class PlanPictureStoreTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.top = self.tmp / "repo"
        (self.top / "app").mkdir(parents=True)
        (self.top / "app" / "main.py").write_text("def start():\n    pass\n")
        (self.top / "README.md").write_text("x\n")
        git(self.top, "init", "-q", "-b", "main")
        self.plans = si.Plans(self.tmp / "data")
        self.ctx = {"project": "repo", "worktree": "main", "branch": "main", "toplevel": str(self.top)}
        self.src = {"kind": "file", "path": str(self.top / "plan.md"), "name": "plan.md"}

    def test_published_with_its_picture(self):
        spec = picture()
        spec["files"][0]["symbols"]["stop"] = "changed"  # not defined: a warning
        folder, plan = self.plans.publish(with_block(spec), self.src, self.ctx)
        self.assertEqual(plan["versions"][0]["lines"], {"app/main.py::start": 1})
        self.assertIn("stop is not defined", plan["versions"][0]["checks"][0])
        full = self.plans.full(folder)
        v1 = full["versions"][0]
        self.assertEqual(v1["text"], PLAN_WITH_STEPS)  # the Text tab shows the plan without its block
        self.assertNotIn("checks", v1)
        self.assertEqual((v1["spec"]["goal"], v1["has_block"], v1["diff"]), (spec["goal"], True, None))
        self.assertIn("stop is not defined", "\n".join(v1["warnings"]))
        self.assertEqual(v1["footprint"][0]["path"], "app/main.py")
        card = self.plans.summary(folder, plan)
        self.assertEqual(card["excerpt"], "A pruner.")
        self.assertEqual(card["picture"], {"goal": spec["goal"], "questions": 1, "risks": 1, "top_risk": "high", "steps": 2, "files": 3})
        # v2 answers the question: the page gets the diff against v1.
        spec["architecture"]["after"]["pins"][1].update(kind="decision", label="7 days")
        self.plans.publish(with_block(spec).replace("A pruner.", "A pruner, hourly."), self.src, self.ctx)
        v2 = self.plans.full(folder)["versions"][1]
        self.assertEqual(v2["diff"]["pins"], {"days": "answered"})
        # A plan without a block, or with a broken one, is published as text.
        other = {**self.src, "path": str(self.top / "b.md"), "name": "b.md"}
        folder, plan = self.plans.publish(PLAN, other, self.ctx)
        v = self.plans.full(folder)["versions"][0]
        self.assertEqual((v["spec"], v["warnings"], v["has_block"], self.plans.summary(folder, plan)["picture"]), (None, [], False, None))
        folder, _ = self.plans.publish(with_block("{oops"), {**other, "path": "/c.md"}, self.ctx)
        v = self.plans.full(folder)["versions"][0]
        self.assertEqual((v["spec"], v["has_block"]), (None, True))
        self.assertIn("not valid JSON", v["warnings"][0])

    def test_notes_on_the_picture_keep_their_anchor(self):
        folder, plan = self.plans.publish(with_block(picture()), self.src, self.ctx)
        review = self.plans.decide(folder, 1, "changes", [
            {"kind": "comment", "quote": "Pruner", "text": "Hourly?", "anchor": {"type": "node", "diagram": "after", "id": "P", "label": "Pruner", "x": "dropped"}},
            {"kind": "remove", "quote": "Deletes a report still open", "text": "", "anchor": {"type": "pin", "pin": "keep"}},
            {"kind": "answer", "quote": "How old is old?", "text": "30 days", "anchor": {"type": "question", "pin": "days", "ask": 1}},
            {"kind": "comment", "quote": "A pruner.", "text": "Say where.", "anchor": {"type": "elsewhere"}},
            {"kind": "general", "text": "Fine otherwise.", "anchor": {"type": "pin", "pin": "keep"}},
        ])
        notes = review["notes"]
        self.assertEqual(notes[0]["anchor"], {"type": "node", "diagram": "after", "id": "P", "label": "Pruner"})
        self.assertEqual(notes[2]["anchor"], {"type": "question", "pin": "days", "ask": 1})
        self.assertNotIn("anchor", notes[3])  # not a node, pin or question
        self.assertNotIn("anchor", notes[4])  # a note on the whole plan has no place
        text = si.plan_markdown(folder, self.plans.read(folder))
        self.assertIn("1. Comment on “Pruner” (node P in the after diagram of the whiteboard block)", text)
        self.assertIn("2. Remove “Deletes a report still open” (pin keep in the whiteboard block)", text)
        self.assertIn("3. Answer to “How old is old?” (question pin days in the whiteboard block)", text)
        self.assertIn("4. Comment on “A pruner.”\n", text)
        self.assertIn("Update the whiteboard block too: keep each pin's id", text)


class PlanCliTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.data = self.tmp / "data"
        self.work = self.tmp / "myrepo"
        (self.work / "plans").mkdir(parents=True)
        git(self.work, "init", "-q", "-b", "main")
        (self.work / "plans" / "prune.md").write_text(PLAN)

    def cli(self, *args, stdin=None, cwd=None):
        env = {**os.environ, "SCREENSHOT_INBOX_DIR": str(self.data), "SCREENSHOT_INBOX_PORT": "9"}
        env.pop("CLAUDECODE", None)
        return subprocess.run([sys.executable, str(SCRIPT), *args], cwd=cwd or self.work, env=env,
                              input=stdin, capture_output=True, text=True)

    def test_publish_read_list_and_release(self):
        r = self.cli("plan", "plans/prune.md", "--gate", "--agent", "pi")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Plan P1 v1 is up for review: http://localhost:9/plan/P1", r.stdout)
        self.assertIn("End your turn now", r.stdout)
        self.assertIn("Edits in this checkout are held until P1 is approved", r.stdout)
        r = self.cli("plan", "plans/prune.md")
        self.assertEqual(r.returncode, 1)
        self.assertIn("P1 v1 already has this text", r.stderr)
        plan = json.loads((self.data / "plans" / "P1" / "plan.json").read_text())
        self.assertEqual((plan["source"]["name"], plan["context"]["project"], plan["context"]["worktree"], plan["agent"]), ("plans/prune.md", "myrepo", "main", "pi"))
        # From another directory of the checkout, the file is the same plan.
        (self.work / "plans" / "prune.md").write_text(PLAN + "\nv2\n")
        r = self.cli("plan", "prune.md", cwd=self.work / "plans")
        self.assertIn("Plan P1 v2 is up for review", r.stdout)
        r = self.cli("plan", "P1")
        self.assertIn("Version: v2 · waiting for the user's review", r.stdout)
        r = self.cli("plan", "list")
        self.assertRegex(r.stdout, r"P1 +just now +v2 +waiting for review +Prune old reports +\(myrepo › main, this checkout\)")
        self.assertIn("No plans from this checkout", self.cli("plan", "list", "--here", cwd=self.tmp).stdout)
        r = self.cli("plan", "P1", "--release")
        self.assertIn("P1: edits are no longer held", r.stdout)
        self.assertFalse(json.loads((self.data / "plans" / "P1" / "plan.json").read_text())["gate"])
        self.assertEqual(json.loads(self.cli("plan", "1", "--json").stdout)["versions"][1]["text"], PLAN + "\nv2\n")
        self.assertIn("--gate, --title and --plan go with publishing", self.cli("plan", "P1", "--gate").stderr)
        self.assertIn("no plan P5", self.cli("plan", "P5").stderr)
        self.assertIn("nope.md: No such file", self.cli("plan", "nope.md").stderr)

    def test_a_plan_with_a_picture_is_never_refused(self):
        (self.work / "app.py").write_text("def start():\n    pass\n")
        spec = picture(files=[{"path": "app.py", "symbols": {"start": "changed", "stop": "changed"}}])
        (self.work / "plans" / "pic.md").write_text(with_block(spec))
        r = self.cli("plan", "plans/pic.md")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("The page draws its picture from the whiteboard block;", r.stdout)
        self.assertIn("stop is not defined in app.py", r.stdout)
        (self.work / "plans" / "bad.md").write_text(with_block("{not json"))
        r = self.cli("plan", "plans/bad.md")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("The page shows the text only; 1 warning", r.stdout)
        self.assertIn("Plan P2 v1 is up for review", r.stdout)

    def test_a_message_on_stdin(self):
        r = self.cli("plan", "-", "--title", "Plan from the chat", stdin="1. Do it.\n")
        self.assertIn("Plan P1 v1 is up for review", r.stdout)
        r = self.cli("plan", "-", "--plan", "P1", stdin="1. Do it better.\n")
        self.assertIn("Plan P1 v2 is up for review", r.stdout)
        plan = json.loads(self.cli("plan", "P1", "--json").stdout)
        self.assertEqual((plan["source"], plan["title"]), ("message", "Plan from the chat"))
        plans = si.Plans(self.data)
        plans.decide(plans.dir / "P1", 2, "changes", [{"kind": "general", "text": "Shorter."}])
        md = self.cli("plan", "P1").stdout
        self.assertIn("Source: the agent's message · checkout", md)
        self.assertIn("`screenshot-inbox plan - --plan P1` with the revised text on stdin", md)

    def test_clear_and_prune(self):
        self.cli("plan", "plans/prune.md")
        r = self.cli("prune", "--older-than", "7d")
        self.assertIn("Deleted 0 agent screenshot(s), 0 archived inbox(es) and 0 approved plan(s) older than 7d.", r.stdout)
        r = self.cli("plan", "clear")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout, r"Moved 1 plan to .*/archive/<stamp>/plans/; the next plan is P2\.")
        self.assertIn("No plans yet", self.cli("plan", "list").stdout)

    def test_the_guard_hook(self):
        self.cli("plan", "plans/prune.md", "--gate")
        event = {"tool_name": "Write", "cwd": str(self.work), "tool_input": {"file_path": str(self.work / "app.py"), "content": "x"}}
        out = json.loads(self.cli("plan-guard", stdin=json.dumps(event)).stdout)
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "PreToolUse")
        for stdin in ("not json", json.dumps({**event, "tool_name": "Read"}), json.dumps({**event, "tool_input": {"file_path": str(self.work / "plans" / "prune.md")}})):
            r = self.cli("plan-guard", stdin=stdin)
            self.assertEqual((r.returncode, r.stdout), (0, ""), stdin)


# Runs plan.js against a document with just enough of a DOM to render, and
# prints the HTML of the picture's tabs and of the decision controls.
RENDER_PLAN = """
const fs = require('fs'), vm = require('vm'), els = {};
const el = () => ({innerHTML: '', textContent: '', value: '', children: [], dataset: {}, style: {setProperty() {}},
  classList: {add() {}, remove() {}, toggle() {}}, setAttribute() {}, addEventListener() {}, append() {},
  querySelector: () => null, querySelectorAll: () => []});
const document = {...el(), body: el(), head: el(), documentElement: el(), createElement: el, getElementById: id => els[id] ||= el()};
const ctx = vm.createContext({document, window: {__PLAN__: {plan: JSON.parse(fs.readFileSync(0, 'utf8'))}}, CSS: {},
  addEventListener() {}, setInterval() {}, setTimeout() {}, clearTimeout() {}});
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), ctx);
const out = {glance: els.vis.innerHTML, decide: els.decide.innerHTML};
vm.runInContext("setTab('deep')", ctx);
console.log(JSON.stringify({...out, deep: els.vis.innerHTML}));
process.exit(0);
"""


class PlanServerTest(unittest.TestCase):
    """The Plans tab's data, the review page and the user's decision."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.store = si.Store(self.tmp / "data")
        self.handed = []
        def deliver(item, prompt=None):
            self.handed.append((item, prompt))
            return {"sent": True, "worktree": "feat"}
        self.server = si.Server(("127.0.0.1", 0), si.make_handler(self.store, "127.0.0.1", 0, deliver))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.ctx = {"project": "repo", "worktree": "feat", "branch": "feat", "toplevel": str(self.tmp)}
        self.folder, _ = self.store.plans.publish(PLAN, {"kind": "file", "path": str(self.tmp / "p.md"), "name": "p.md"}, self.ctx, agent="claude")

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=5)
        conn.request(method, path, body=body, headers=headers or {})
        r = conn.getresponse()
        data = r.read()
        conn.close()
        return r, data

    def decide(self, body, headers=None):
        r, data = self.request("POST", "/api/plans/P1/decide", json.dumps(body),
                               {"X-Screenshot-Inbox": "1", "Content-Type": "application/json", **(headers or {})})
        return r, json.loads(data)

    def test_lists_plans_and_serves_the_review_page(self):
        [item] = self.store.snapshot()[0]["plans"]
        self.assertEqual((item["label"], item["status"], item["source"], item["agent"]), ("P1", "waiting", "file", "claude"))
        r, body = self.request("GET", "/")
        self.assertIn(b'data-tab="plans"', body)
        self.assertIn(b'"label":"P1"', body)
        r, body = self.request("GET", "/plan/P1")
        self.assertEqual(r.status, 200)
        self.assertIn(b"Delete the report folder", body)
        self.assertNotIn(b"null/*__PLAN__*/", body)
        r, body = self.request("GET", "/api/plans/P1")
        self.assertEqual(json.loads(body)["versions"][0]["text"], PLAN)
        self.assertEqual(self.request("GET", "/plan/P2")[0].status, 404)
        self.assertEqual(self.request("GET", "/plan/../etc")[0].status, 404)
        r, _ = self.request("GET", "/plan/")
        self.assertEqual((r.status, r.getheader("Location")), (302, "/#p"))

    def test_a_block_with_wrong_types_still_publishes_and_lists(self):
        def after(**over):
            return {"architecture": {"after": {"mermaid": 'flowchart TD\n A["Aa"]', **over}}}

        def pin(**over):
            return after(pins=[{"id": "a", "node": "Aa", "kind": "question", "label": "x", **over}])

        cases = {
            "steps": {**after(), "steps": 5}, "files": {**after(), "files": True}, "goal": {**after(), "goal": ["x"]},
            "pins": after(pins=True), "notes": after(notes=["x"]), "code": after(code="a.py"),
            "level": pin(kind="risk", level=["high"]), "id": pin(id=["a"]), "options": pin(options=3),
            "touches": {**after(), "steps": [{"id": "s", "touches": 1}]},
            "diagram": {**after(), "steps": [{"id": "s", "diagram": [1]}]},
            "symbols": {**after(), "files": [{"path": "a.py", "symbols": 1}]},
            "architecture": {"architecture": []}, "mermaid": {"architecture": {"after": {"mermaid": ["x"]}}},
        }
        for field, spec in cases.items():
            with self.subTest(field):
                folder, plan = self.store.plans.publish(with_block(spec), {"kind": "message", "path": "", "name": "m"}, self.ctx)
                self.assertTrue(any(f"{field} must be" in w for w in si.plan_spec(with_block(spec))[1]))
                for path in ("/", "/api/items", f"/plan/{plan['label']}"):
                    self.assertEqual(self.request("GET", path)[0].status, 200, path)

    def test_a_block_that_no_response_can_carry_shows_as_text(self):
        def strict(name):
            raise AssertionError(f"{name} is not JSON")

        def risk(**over):
            pin = {"id": "a", "node": "Aa", "kind": "risk", "level": "high", "label": "x", **over}
            return {"goal": "g", "architecture": {"after": {"mermaid": 'flowchart TD\n A["Aa"]', "pins": [pin]}}}

        cases = {
            "surrogate goal": json.dumps({**risk(), "goal": "\ud83d x"}), "surrogate level": json.dumps(risk(level="\ud800")),
            "surrogate label": json.dumps(risk(label="\ud800")), "surrogate key": json.dumps({**risk(), "\ud800": 1}),
            "NaN": json.dumps(risk(level=float("nan"))), "Infinity": json.dumps(risk(level=float("-inf"))),
            "1e999": json.dumps(risk(level="BIG")).replace('"BIG"', "1e999"), "NaN ask": json.dumps(risk(kind="question", ask=float("nan"))),
            "deep": '{"goal": ' + "[" * 200000 + "]" * 200000 + "}",
        }
        for name, block in cases.items():
            with self.subTest(name):
                self.store.plans.clear()  # so each case fails on its own
                _, plan = self.store.plans.publish(with_block(block), {"kind": "message", "path": "", "name": "m"}, self.ctx)
                label = plan["label"]
                for path in ("/", f"/plan/{label}"):
                    self.assertEqual(self.request("GET", path)[0].status, 200, path)
                r, body = self.request("GET", "/api/items")
                self.assertEqual(r.status, 200)
                self.assertIn(label, [p["label"] for p in json.loads(body, parse_constant=strict)["plans"]])
                r, body = self.request("GET", f"/api/plans/{label}")
                self.assertEqual(r.status, 200)
                [version] = json.loads(body, parse_constant=strict)["versions"]
                self.assertIsNone(version["spec"])
                self.assertIn("Prune old reports", version["text"])
                self.assertIn("is not valid JSON", version["warnings"][0])

    @unittest.skipUnless(shutil.which("node"), "node not found")
    def test_the_page_draws_numbers_and_booleans_where_text_belongs(self):
        pins = [{"id": 1, "node": "Aa", "kind": "risk", "level": "high", "top": True, "label": 11, "text": 12},
                {"id": 2, "node": "Aa", "kind": "question", "label": 13, "text": True, "recommended": 14, "options": [{"label": 14, "description": 15}]}]
        spec = {"goal": True, "architecture": {"after": {"title": 16, "mermaid": 'flowchart TD\n A["Aa"]', "pins": pins}},
                "steps": [{"id": 3, "title": 17, "caption": 18}, {"section": 19, "title": True, "caption": 20, "diagram": {"mermaid": 5}}]}
        for goal in (True, 5):
            _, plan = self.store.plans.publish(with_block({**spec, "goal": goal}), {"kind": "message", "path": "", "name": "m"}, self.ctx)
            boot = self.request("GET", f"/api/plans/{plan['label']}")[1].decode()
            r = subprocess.run(["node", "-e", RENDER_PLAN, str(Path(si.__file__).parent / "web" / "plan.js")], input=boot, capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, r.stderr)
            out = json.loads(r.stdout)
            self.assertIn(f'<p class="goal">{json.dumps(goal)}</p>', out["glance"])
            for text in ("<b>11</b>", "12", "<b>13</b>", '<span class="l">14', '<span class="d">15</span>'):
                self.assertIn(text, out["glance"])
            for text in ("<h3>17</h3>", "<p>18</p>", "<h3>true</h3>", '<div class="caption">20</div>'):
                self.assertIn(text, out["deep"])
            self.assertIn('id="approve"', out["decide"])

    def test_a_plan_that_cannot_be_summarised_leaves_the_rest_listed(self):
        folder, plan = self.store.plans.publish("# Broken", {"kind": "message", "path": "", "name": "m"}, self.ctx)
        data = json.loads((folder / "plan.json").read_text())
        data["updated_at"] = data["created_at"] = "not a date"
        (folder / "plan.json").write_text(json.dumps(data))
        with unittest.mock.patch("sys.stderr") as err:
            for _ in range(2):
                r, body = self.request("GET", "/api/items")
                self.assertEqual(r.status, 200)
                self.assertEqual([p["label"] for p in json.loads(body)["plans"]], ["P1"])
        said = "".join(c.args[0] for c in err.write.call_args_list)
        self.assertEqual(said.count("P2 is not listed"), 1)

    def test_request_changes_then_approve_reach_the_agent(self):
        r, out = self.decide({"v": 1, "decision": "changes", "notes": [{"kind": "comment", "quote": "Delete the report folder", "text": "Archive it."}]})
        self.assertEqual(r.status, 200, out)
        self.assertEqual((out["via"], out["delivery"]["sent"], out["plan"]["status"]), ("turn", True, "changes"))
        item, prompt = self.handed[-1]
        self.assertEqual(item, {"toplevel": str(self.tmp)})
        self.assertEqual(prompt, f"Use the inbox-plan skill and address the notes on plan P1 ({self.folder})")
        self.assertEqual(self.decide({"v": 1, "decision": "approved", "notes": []})[0].status, 400)
        self.store.plans.publish(PLAN + "\n", {"kind": "file", "path": str(self.tmp / "p.md"), "name": "p.md"}, self.ctx)
        r, out = self.decide({"v": 2, "decision": "approved", "notes": []})
        self.assertEqual(self.handed[-1][1], f"Use the inbox-plan skill: plan P1 v2 is approved ({self.folder}). Go ahead.")
        self.assertEqual(self.store.snapshot()[0]["plans"][0]["decisions"], ["changes", "approved"])

    def test_a_waiting_plan_mode_hook_gets_the_decision_instead(self):
        self.store.plans.update(self.folder, hook={"pid": os.getpid(), "v": 1})
        r, out = self.decide({"v": 1, "decision": "changes", "notes": [{"kind": "general", "text": "No."}]})
        self.assertEqual((out["via"], "delivery" in out, self.handed), ("hook", False, []))

    def test_approval_notes_still_reach_a_plan_mode_agent_as_a_turn(self):
        self.store.plans.update(self.folder, hook={"pid": os.getpid(), "v": 1})
        r, out = self.decide({"v": 1, "decision": "approved", "notes": [{"kind": "general", "text": "Mind the tests."}]})
        self.assertEqual((out["via"], out["delivery"]["sent"]), ("hook", True))
        self.assertIn("Read my notes on it first.", self.handed[-1][1])

    def test_the_plan_page_saves_a_thumbnail_for_the_card(self):
        def post(v, body, write=True):
            h = {"Content-Type": "image/png", **({"X-Screenshot-Inbox": "1"} if write else {})}
            r, data = self.request("POST", f"/api/plans/P1/thumb?v={v}", body, h)
            return r.status, json.loads(data)
        # A plan with a picture: the card has no thumbnail until the page saves one.
        self.store.plans.publish(with_block(picture()), {"kind": "file", "path": str(self.tmp / "p.md"), "name": "p.md"}, self.ctx)
        self.assertEqual(self.store.snapshot()[0]["plans"][0]["thumb"], "")
        self.assertEqual(post(2, png(), write=False)[0], 403)
        self.assertEqual(post(2, b"<svg/>"), (400, {"error": "a plan's thumbnail is a PNG"}))
        self.assertEqual(post(2, png() + b"x" * si.MAX_PLAN_THUMB)[1], {"error": "a plan's thumbnail is at most 200 KB"})
        self.assertEqual(post(3, png()), (400, {"error": "P1 has no v3"}))
        self.assertEqual(self.request("POST", "/api/plans/P1/thumb", png(), {"X-Screenshot-Inbox": "1"})[0].status, 400)
        self.assertEqual(post(2, png()), (200, {"thumb": "/api/plans/P1/thumb/2"}))
        r, body = self.request("GET", "/api/plans/P1/thumb/2")
        self.assertEqual((r.status, r.getheader("Content-Type"), body), (200, "image/png", png()))
        self.assertEqual(self.request("GET", "/api/plans/P1/thumb/1")[0].status, 404)
        self.assertEqual(self.store.snapshot()[0]["plans"][0]["thumb"], "/api/plans/P1/thumb/2")
        self.assertEqual([v["thumb"] for v in self.store.plans.full(self.folder)["versions"]], [False, True])
        # A new version has no thumbnail until the page draws it.
        self.store.plans.publish(with_block(picture(goal="Another goal.")), {"kind": "file", "path": str(self.tmp / "p.md"), "name": "p.md"}, self.ctx)
        self.assertEqual(self.store.snapshot()[0]["plans"][0]["thumb"], "")

    def test_clear_plans_from_the_page(self):
        r, _ = self.request("POST", "/api/plans/clear", "", {"Content-Length": "0"})
        self.assertEqual(r.status, 403)
        r, data = self.request("POST", "/api/plans/clear", "", {"X-Screenshot-Inbox": "1"})
        self.assertEqual((r.status, json.loads(data)), (200, {"cleared": 1, "next": "P2"}))
        self.assertEqual(self.store.snapshot()[0]["plans"], [])
        r, body = self.request("GET", "/")
        self.assertIn(b'id="plclear"', body)

    def test_the_gate_and_what_is_refused(self):
        r, data = self.request("POST", "/api/plans/P1/gate", json.dumps({"gate": True}), {"X-Screenshot-Inbox": "1"})
        self.assertEqual((r.status, json.loads(data)["gate"]), (200, True))
        r, _ = self.request("POST", "/api/plans/P1/decide", json.dumps({"v": 1, "decision": "approved"}), {"Content-Type": "application/json"})
        self.assertEqual(r.status, 403)
        r, _ = self.request("OPTIONS", "/api/plans/P1/decide", headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "POST"})
        self.assertEqual(r.status, 403)
        self.assertEqual(self.decide({"v": "1", "decision": "approved"})[0].status, 400)
        self.assertEqual(self.decide({"v": 1, "decision": "maybe"})[0].status, 400)
        r, _ = self.request("POST", "/api/plans/P9/decide", "{}", {"X-Screenshot-Inbox": "1"})
        self.assertEqual(r.status, 404)
        self.assertEqual(self.handed, [])


class PlanHookTest(unittest.TestCase):
    """The ExitPlanMode hook, run as Claude Code would, against a live inbox."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.store = si.Store(self.tmp / "data")
        self.server = si.Server(("127.0.0.1", 0), si.make_handler(self.store, "127.0.0.1", 0))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = str(self.server.server_address[1])

    def hook(self, plan, port=None):
        env = {**os.environ, "SCREENSHOT_INBOX_DIR": str(self.tmp / "data"), "SCREENSHOT_INBOX_PORT": port or self.port}
        event = {"session_id": "s1", "cwd": str(self.tmp), "hook_event_name": "PermissionRequest", "tool_name": "ExitPlanMode",
                 "tool_input": {"plan": plan}}
        p = subprocess.Popen([sys.executable, str(SCRIPT), "plan-hook", "--poll", "0.05", "--timeout", "20"], env=env,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        p.stdin.write(json.dumps(event))
        p.stdin.close()
        self.addCleanup(lambda: p.poll() is None and p.kill())
        return p

    def wait_for_hook(self, label, v):
        for _ in range(200):
            try:
                plan = self.store.plans.read(self.store.plans.dir / label)
                if (plan.get("hook") or {}).get("v") == v:
                    return plan
            except (OSError, ValueError):
                pass
            threading.Event().wait(0.05)
        self.fail(f"the hook never waited on {label} v{v}")

    def test_deny_with_the_notes_then_allow_the_revision(self):
        p = self.hook(PLAN)
        self.wait_for_hook("P1", 1)
        folder = self.store.plans.dir / "P1"
        self.assertEqual(self.store.snapshot()[0]["plans"][0]["source"], "plan-mode")
        self.assertTrue(self.store.snapshot()[0]["plans"][0]["hook"])
        self.store.plans.decide(folder, 1, "changes", [{"kind": "remove", "quote": "Add a --reports flag.", "text": "Not needed."}])
        out, err = p.communicate(timeout=10)
        decision = json.loads(out)["hookSpecificOutput"]["decision"]
        self.assertEqual(decision["behavior"], "deny")
        self.assertIn("Plan P1 v1 was not approved", decision["message"])
        self.assertIn("1. Remove “Add a --reports flag.”\n   > Not needed.", decision["message"])
        self.assertIn("is waiting for review: http://localhost:", err)
        self.assertIsNone(self.store.plans.read(folder).get("hook"))
        # The revision from the same session is v2 of the same plan.
        p = self.hook(PLAN.replace("Add a", "Add one"))
        self.wait_for_hook("P1", 2)
        self.store.plans.decide(folder, 2, "approved", [])
        decision = json.loads(p.communicate(timeout=10)[0])["hookSpecificOutput"]["decision"]
        self.assertEqual(decision, {"behavior": "allow", "updatedInput": {"plan": PLAN.replace("Add a", "Add one")}})
        # Sent again unchanged, it is answered from the decision at once.
        decision = json.loads(self.hook(PLAN.replace("Add a", "Add one")).communicate(timeout=10)[0])["hookSpecificOutput"]["decision"]
        self.assertEqual(decision["behavior"], "allow")

    def test_steps_aside_without_an_inbox(self):
        out, _ = self.hook(PLAN, port="9").communicate(timeout=10)
        self.assertEqual(out, "")
        self.assertFalse((self.tmp / "data" / "plans").exists())


if __name__ == "__main__":
    unittest.main()
